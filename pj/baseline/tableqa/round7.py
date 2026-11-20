"""Re-read historical disagreements and retain improvements supported by both passes."""

import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path

from .answer_scope import validate_slots
from .cloud import QwenClient
from .disagreement import collect_disagreements, comparison_key
from .documents import file_hash, source_path
from .experiments import ensure_writable_run_directory
from .focused_context import read_raster_index, verified_main_table_rows
from .pipeline import Config, atomic_json, run
from .round5 import MODELS, answers, load_round, positive
from .round6 import document_sample, retry_inputs
from .schedule import matching_rows as verified_schedule_rows
from .schema import json_loads, validate_answer_format
from .source_calculations import verified_calculation_rows
from .xlsxio import id_key, validate_submission, write_submission
from .year_cells import verified_baseline_rows


DEFAULT_BASE = "runs/candidate_74_10_disagreement_reviewed/submission.xlsx"
LATEST_REVIEWED = "runs/candidate_74_10_source_audited/submission.xlsx"
REMAINING_BASE = "runs/candidate_74_10_scoped_fields/submission.xlsx"
SOURCE_REVIEWS = (
    "reviewed_allowance_amounts.json", "reviewed_array_content.json", "reviewed_content_fields.json",
    "reviewed_forecast_figures.json", "reviewed_region_content.json", "reviewed_scanned_pdf_content.json",
    "reviewed_table_edges_and_amounts.json", "reviewed_year_content.json", "reviewed_round7_content.json",
    "reviewed_round7_original_values.json", "reviewed_round7_table_scope.json", "reviewed_schedule_end.json",
    "reviewed_comparison_checks.json",
)


def read_source_resolutions(root, data, selected, *, latest_answers=None):
    from .structure_recover import verify_source

    questions = {id_key(q.id): q for q in selected}
    resolutions = {}
    for name in SOURCE_REVIEWS:
        path = root / "configs" / name
        if not path.is_file():
            continue
        encoded = path.read_bytes()
        review_sha = hashlib.sha256(encoded).hexdigest()
        for key, row in json_loads(encoded.decode("utf-8")).items():
            if key not in questions:
                continue
            question = questions[key]
            verify_source(question, source_path(data / "files", question.file_name), row)
            answer = row["answer"]
            if question.question_type == "structure" or not answer.strip() or not row["evidence"].strip():
                raise ValueError(f"第 {key} 题的原表内容复核不完整")
            validate_answer_format(answer, question.question_type, question.answer_format)
            validate_slots(question, answer)
            if latest_answers is not None and latest_answers[key] != answer:
                continue
            if key in resolutions:
                raise ValueError(f"第 {key} 题有多份第七轮原表复核记录")
            resolutions[key] = {"file": question.file_name, "source_sha256": row["source_sha256"],
                                "answer": answer, "evidence": row["evidence"], "review_file": name,
                                "review_sha256": review_sha}
    return {key: resolutions[key] for key in questions if key in resolutions}


def primary_directory(run, pending, source_resolutions):
    if not source_resolutions:
        return run / "primary"
    selection = ",".join(id_key(q.id) for q in pending)
    digest = hashlib.sha256(selection.encode()).hexdigest()[:12]
    return run / f"primary_reviewed_{digest}"


def apply_source_resolutions(merged, before, resolutions):
    decisions = []
    for key, resolution in resolutions.items():
        value = resolution["answer"]
        merged[key] = value
        decisions.append({"id": key, "file": resolution["file"], "decision": "source_reviewed",
                          "before": before[key], "after": value})
    return decisions


def proposal_questions(questions, before, primary):
    proposals = []
    for q in questions:
        key = id_key(q.id)
        result = primary[key]
        if (result["status"] == "ok" and result["answer"]
                and comparison_key(result["answer"], q) != comparison_key(before[key], q)):
            proposals.append(q)
    return proposals


def corroborate(proposals, before, primary, verification):
    merged, decisions = dict(before), []
    for q in proposals:
        key = id_key(q.id)
        candidate = primary[key]["answer"]
        second = verification.get(key)
        if not second:
            decision = "not_verified"
        elif second["status"] != "ok" or not second["answer"]:
            decision = "verification_unresolved"
        elif comparison_key(candidate, q) != comparison_key(second["answer"], q):
            decision = "different_answers"
        else:
            decision = "accepted"
            merged[key] = candidate
        decisions.append({"id": key, "file": q.file_name, "decision": decision, "before": before[key],
                          "primary": candidate, "verification": second["answer"] if second else None,
                          "verification_regions": (second or {}).get("crop", {}).get("plan", {}).get("regions", []),
                          "after": merged[key]})
    return merged, decisions


def useful_cache(folders, selected_ids, base_sha):
    best, score = None, 0
    for folder in sorted(folders):
        if not (folder / "run_report.json").is_file() or not (folder / "experiment.json").is_file():
            continue
        mark = json.loads((folder / "experiment.json").read_text(encoding="utf-8"))
        if mark["base_sha256"] == base_sha:
            report = json.loads((folder / "run_report.json").read_text(encoding="utf-8"))
            reusable = {id_key(row["id"]) for row in report["results"] if row["status"] == "ok" and row["answer"]}
            overlap = len(selected_ids.intersection(reusable))
            if overlap > score:
                best, score = folder, overlap
    return best


def deterministic_checks(root, data, before, questions, *, schedule=False):
    files = data / "files"
    raster = root / "runs/offline/raster_grid_audit.json"
    checks = {
        "main_table_verified_ids": (list(verified_main_table_rows(before, questions, files, read_raster_index(raster)))
                                    if raster.is_file() else []),
        "calculation_verified_ids": list(verified_calculation_rows(before, questions, files,
                                                                  root / "configs/calculation_bands.json")),
        "year_verified_ids": list(verified_baseline_rows(before, questions, files)),
    }
    if schedule:
        checks["schedule_verified_ids"] = list(verified_schedule_rows(before, questions, files,
                                                                       root / "runs/offline/image_ocr",
                                                                       root / "configs/schedule_grid.json"))
    return checks


def remaining_queue(root, data, questions, before, observations):
    from .source_review_audit import audit, collect_reviews

    _, _, retry = retry_inputs(root, data)
    _, _, legacy_base = load_round(root, data)
    by_id = {id_key(q.id): q for q in questions}
    retry_ids = [id_key(q.id) for q in retry]
    disagreement_ids = [row["id"] for row in observations
                        if row["status"] in {"needs_source_review", "source_review_disagrees"}]
    candidates = [by_id[key] for key in dict.fromkeys(retry_ids + disagreement_ids)]
    reviews, inputs = collect_reviews(root, data / "files", questions, legacy_base)
    statuses = audit(candidates, reviews, before)
    matched = [row["id"] for row in statuses if row["status"] in {"matches", "representation_only"}]
    missing = [row["id"] for row in statuses if row["status"] == "source_value_missing"]
    excluded = set(matched + missing)
    remaining = [q for q in candidates if id_key(q.id) not in excluded]
    checks = deterministic_checks(root, data, before, remaining, schedule=True)
    excluded.update(key for ids in checks.values() for key in ids)
    pending = [q for q in remaining if id_key(q.id) not in excluded]
    if any(file_hash(Path(path)) != digest for path, digest in inputs.items()):
        raise ValueError("生成剩余题目队列期间原表复核记录发生变化")
    return pending, {"replay_unresolved_questions": len(retry_ids), "historical_disagreement_questions": len(disagreement_ids),
                     "candidate_questions": len(candidates), "source_matched_questions": len(matched),
                     "held_missing_source_value_ids": missing, **checks,
                     "remaining_questions": len(pending), "remaining_ids": [id_key(q.id) for q in pending]}


def run_round(root, data, questions, selected, before, base, base_sha, family, directory,
              workers, budget, new_client, *, source_resolutions=None, queue=None):
    directory = ensure_writable_run_directory(directory)
    workbook = directory / "submission.xlsx"
    if workbook == base.resolve():
        raise ValueError("复核输出不能覆盖底稿")
    base_url = os.getenv("DASHSCOPE_BASE_URL", "")
    common = {"model": MODELS["max"], "base_url": base_url, "workers": workers,
              "field_prompts": True, "focused_ocr": True}
    selected_ids = {id_key(q.id) for q in selected}
    source_resolutions = source_resolutions or {}
    if not source_resolutions.keys() <= selected_ids:
        raise ValueError("原表复核题号超出第七轮范围")
    pending = [q for q in selected if id_key(q.id) not in source_resolutions]
    pending_ids = selected_ids - source_resolutions.keys()
    sample_dirs = [] if directory != family else sorted(family.parent.glob(f"{family.name}_sample*"))
    primary_report = {"results": [], "statuses": {}, "source_verified_ids": []}
    primary_requests, primary_usage, budget_left = 0, {}, budget
    if pending:
        primary_dir = primary_directory(directory, pending, source_resolutions)
        sample_primary = (path for p in sample_dirs for path in [p / "primary", *p.glob("primary_reviewed_*")])
        primary_cache = useful_cache(sample_primary, pending_ids, base_sha)
        primary_config = Config(**common, pdf_grid=True, pdf_bands=True)
        primary_client = new_client(primary_config, budget)
        primary_report = run(questions, data / "files", primary_dir, primary_config,
                             primary_client, ids=",".join(id_key(q.id) for q in pending), merge_from=base,
                             image_ocr_dir=root / "runs/offline/image_ocr",
                             image_grid_report=root / "runs/offline/raster_grid_audit.json",
                             verify_year_cells=True, verify_main_tables=True,
                             calculation_layout=root / "configs/calculation_bands.json", cache_from=primary_cache)
        primary_requests, primary_usage = primary_client.request_count, primary_client.usage
        budget_left = 0 if primary_client.stopped.is_set() else budget - primary_requests
    primary = {id_key(item["id"]): item for item in primary_report["results"]}
    proposals = proposal_questions(pending, before, primary)
    verification, verification_requests, verification_usage = {}, 0, {}
    if proposals:
        verify_ids = [id_key(q.id) for q in proposals]
        selection_hash = hashlib.sha256(",".join(verify_ids).encode()).hexdigest()[:12]
        verify_dir = directory / f"verification_{selection_hash}"
        candidates = [p for d in [directory, *sample_dirs] for p in d.glob("verification_*") if p != verify_dir]
        verify_cache = useful_cache(candidates, set(verify_ids), base_sha)
        # Read the original pages and higher-resolution source crops. This pass does not see
        # answers from the first pass, stored history, or its OCR and PDF table hints.
        if budget_left > 0 or verify_cache or (verify_dir / "run_report.json").is_file():
            config = Config(**common, crop=True, dpi=220, max_side=3000, max_pixels=9000000)
            client = new_client(config, budget_left)
            report = run(questions, data / "files", verify_dir, config, client,
                         ids=",".join(verify_ids), merge_from=base, cache_from=verify_cache)
            verification = {id_key(item["id"]): item for item in report["results"]}
            verification_requests, verification_usage = client.request_count, client.usage

    merged, decisions = corroborate(proposals, before, primary, verification)
    decisions = [*apply_source_resolutions(merged, before, source_resolutions), *decisions]
    changed = {key for key in merged if merged[key] != before[key]}
    approved = {row["id"] for row in decisions if row["decision"] in {"accepted", "source_reviewed"}
                and row["before"] != row["after"]}
    if changed != approved or not changed <= selected_ids:
        raise ValueError("复核合并后的变化超出原表确认和两轮一致的题目")
    if file_hash(base) != base_sha:
        raise ValueError("复核期间底稿发生变化")
    write_submission(workbook, questions, merged)
    if answers(workbook, questions) != merged:
        raise ValueError("复核版导出后逐题校验不一致")
    statuses = Counter(primary_report["statuses"])
    if source_resolutions:
        statuses["ok"] += len(source_resolutions)
    summary = {"base": str(base), "base_sha256": base_sha, "selected_questions": len(selected),
               "selected_ids": [id_key(q.id) for q in selected], "primary_statuses": dict(statuses),
               "primary_source_verified_ids": [*source_resolutions, *primary_report["source_verified_ids"]],
               "verification_statuses": dict(Counter(item["status"] for item in verification.values())),
               "merge_decisions": dict(Counter(row["decision"] for row in decisions)),
               "changed_questions": len(changed), "preserved_questions": len(questions) - len(changed),
               "request_budget": budget, "api_requests_this_run": primary_requests + verification_requests,
               "usage_primary_this_run": primary_usage, "usage_verification_this_run": verification_usage,
               "submission_check": validate_submission(questions, workbook), "sha256": file_hash(workbook),
               "platform_score": None, "output": str(workbook)}
    if queue is not None:
        summary["queue"] = queue
    atomic_json(directory / "run_report.json", {**summary, "decisions": decisions,
                                                "source_resolutions": source_resolutions})
    return summary


def main(root, data, argv):
    parser = argparse.ArgumentParser(prog="round7", allow_abbrev=False)
    default = root / DEFAULT_BASE
    parser.add_argument("--base", type=Path, help="用于合并的完整提交表")
    parser.add_argument("--remaining", action="store_true", help="合并失败回放和历史分歧，先排除有原表支持的答案")
    parser.add_argument("--limit", type=positive, help="从不同文档选 N 道试跑")
    parser.add_argument("--workers", type=positive, default=2)
    parser.add_argument("--max-requests", type=positive, help="两轮合计的 HTTP 请求上限")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if args.workers > 32:
        raise ValueError("workers 上限 32")
    base = (args.base or (root / REMAINING_BASE if args.remaining else default)).resolve()
    questions, before, report = collect_disagreements(root, data, base)
    base_sha = report["submission_sha256"]
    numbered = {id_key(q.id): q for q in questions}
    queue = None
    if args.remaining:
        eligible, queue = remaining_queue(root, data, questions, before, report["results"])
        if file_hash(base) != base_sha:
            raise ValueError("生成剩余题目队列期间底稿发生变化")
    else:
        eligible = [numbered[item["id"]] for item in report["results"] if item["status"] == "needs_source_review"]
    if not eligible:
        if queue is None:
            raise ValueError("底稿中没有尚待原图复核的历史分歧题")
        print(json.dumps({"eligible_questions": 0, "selected_questions": 0, "primary_model_questions": 0,
                          "api_requests_this_run": 0, "queue": queue, "base": str(base), "output": str(base)},
                         ensure_ascii=False, indent=2))
        return 0
    selected = document_sample(eligible, args.limit) if args.limit else eligible
    order = {id_key(q.id): i for i, q in enumerate(questions)}
    selected.sort(key=lambda q: order[id_key(q.id)])
    if args.remaining:
        selection_hash = hashlib.sha256(",".join(queue["remaining_ids"]).encode()).hexdigest()[:8]
        family = root / f"runs/round7_remaining{len(eligible)}_{base_sha[:8]}_{selection_hash}"
    else:
        suffix = "" if base == default.resolve() else f"_{base_sha[:8]}"
        family = root / f"runs/round7_disagreements{len(eligible)}{suffix}"
    directory = family if len(selected) == len(eligible) else family.with_name(f"{family.name}_sample{len(selected)}")
    latest = root / LATEST_REVIEWED
    resolutions = {}
    if queue is None and base == default.resolve() and latest.is_file():
        marker = json_loads(latest.with_name("run_report.json").read_text(encoding="utf-8"))
        digest = file_hash(latest)
        if marker["sha256"] != digest:
            raise ValueError("第七轮较新原表复核版与生成记录不一致")
        resolutions = read_source_resolutions(root, data, selected, latest_answers=answers(latest, questions))
        if file_hash(latest) != digest:
            raise ValueError("读取第七轮原表复核记录期间底稿发生变化")
    budget = args.max_requests or 3 * len(selected)
    if args.dry_run:
        pending = [q for q in selected if id_key(q.id) not in resolutions]
        checks = deterministic_checks(root, data, before, pending) if queue is None else {}
        model_count = len(pending) - len({key for ids in checks.values() for key in ids})
        print(json.dumps({"eligible_questions": len(eligible), "selected_questions": len(selected),
                          "selected_documents": len({q.file_name for q in selected}),
                          "unselected_questions": len(questions) - len(selected),
                          "selected_ids": [id_key(q.id) for q in selected], "request_budget": budget,
                          "api_requests_this_run": 0, **checks, "source_resolved_ids": list(resolutions),
                          "source_revised_ids": [key for key, row in resolutions.items() if row["answer"] != before[key]],
                          "primary_model_questions": model_count,
                          "base": str(base), "output": str(directory / "submission.xlsx"),
                          **({"queue": queue} if queue is not None else {})},
                         ensure_ascii=False, indent=2))
        return 0

    def client(config, max_requests):
        return QwenClient(os.getenv("DASHSCOPE_API_KEY", ""), config.base_url, config.model,
                          timeout=240, retries=1, max_requests=max_requests)

    result = run_round(root, data, questions, selected, before, base, base_sha, family, directory,
                       args.workers, budget, client, source_resolutions=resolutions, queue=queue)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    incomplete = (result["primary_statuses"].get("failed") or result["verification_statuses"].get("failed")
                  or result["merge_decisions"].get("not_verified"))
    return 2 if incomplete else 0
