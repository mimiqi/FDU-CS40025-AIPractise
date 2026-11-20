"""Paired Qwen model comparison and bounded reruns against the scored 71.60 workbook."""

from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path

from .documents import file_hash, source_path
from .document_batch import BATCH_HASH, plan_jobs
from .experiments import ensure_writable_run_directory
from .pdf_bands import extract_bands
from .pdf_grid import extract_grids, grid_summary
from .pipeline import atomic_json
from .review import canonical, load_manifest, read_labels
from .visual_fields import FAMILIES
from .xlsxio import id_key, read_rows, validate_submission, write_submission


MODELS = {"flash": "qwen3.8-flash", "max": "qwen4-max"}
SAMPLE_SCOPES = ("sample", "holdout")
SCOPES = (*SAMPLE_SCOPES, "extract", "thinking", "content", "structure", "visual-fields", "pdf-grid", "pdf-bands", "all")
TYPES = ("extract", "thinking", "structure")


def load_round(root, data):
    manifest, questions = load_manifest(root, data)
    directory = root / "runs/baseline_71_60"
    snapshot = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    base = directory / "submission.xlsx"
    if (snapshot.get("kind") != "baseline_snapshot" or snapshot.get("score") != 71.6
            or snapshot.get("parent_baseline_sha256") != manifest["inputs"]["baseline_sha256"]
            or snapshot.get("files_sha256", {}).get(base.name) != file_hash(base)):
        raise ValueError("71.60 冻结底稿与记录不一致")
    return manifest, questions, base


def select(scope, questions, manifest):
    if scope in SAMPLE_SCOPES:
        ids = {q["id"] for q in manifest["questions"] if scope == "sample" or q["split"] == "holdout"}
        return [q for q in questions if id_key(q.id) in ids]
    if scope == "visual-fields":
        return [q for q in questions if q.question in FAMILIES]
    types = {"content": {"extract", "thinking"}, "all": set(TYPES)}.get(scope, {scope})
    return [q for q in questions if q.question_type in types]


def run_directory(root, model, scope, grid=False, fields=False, batch_size=1, bands=False, ocr=False):
    suffix = "_evidence" if grid else ""
    if fields:
        suffix += "_fields"
    if bands:
        suffix += "_bands"
    if ocr:
        suffix += "_ocr"
    if batch_size > 1:
        suffix += f"_batch{batch_size}_{BATCH_HASH[:8]}"
    return root / "runs" / f"model_v5_{model}_{scope}{suffix}"


def positive(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("必须大于0")
    return number


def arguments(root, data, argv):
    parser = argparse.ArgumentParser(prog="round5", allow_abbrev=False)
    parser.add_argument("--variant", choices=MODELS, required=True)
    parser.add_argument("--scope", choices=SCOPES, default="sample")
    parser.add_argument("--workers", type=positive, default=2)
    parser.add_argument("--batch-size", type=positive, default=1)
    parser.add_argument("--retry-single", action="store_true")
    parser.add_argument("--max-requests", type=positive)
    parser.add_argument("--grid-evidence", action="store_true", help="在选题范围内给原图补充可用的 PDF 表格网格")
    parser.add_argument("--band-evidence", action="store_true", help="给内容题补充 PDF 横线内的对齐文字")
    parser.add_argument("--ocr-evidence", action="store_true", help="给图片内容题补充本机预生成的 OCR 位置证据")
    parser.add_argument("--field-prompts", action="store_true", help="对语言、列数、左右表头及标题题使用专项提示")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    manifest, questions, base = load_round(root, data)
    if args.scope == "pdf-grid":
        _, selected = inspect_pdf_grids(questions, data / "files")
        if not selected:
            raise ValueError("没有找到可用的 PDF 矢量网格")
    elif args.scope == "pdf-bands":
        files = data / "files"
        names = {q.file_name for q in questions if Path(q.file_name).suffix.lower() == ".pdf"}
        band_files = set()
        for name in sorted(names):
            path = source_path(files, name)
            if extract_grids(path) is None and extract_bands(path) is not None:
                band_files.add(name)
        selected = [q for q in questions if q.file_name in band_files and q.question_type != "structure"]
        if not selected:
            raise ValueError("没有找到可用的 PDF 横线表文字")
    else:
        selected = select(args.scope, questions, manifest)
    if args.batch_size > 24 or (args.retry_single and args.batch_size == 1):
        raise ValueError("batch-size 上限 24；retry-single 需要大于 1 的原分组设置")
    if args.batch_size > 1:
        commands = plan_jobs(selected, args.batch_size)
        first_pass = sum(1 if batched else 2 for batched, _ in commands)
        default_ceiling = first_pass + max(5, first_pass // 4)
    else:
        default_ceiling = len(selected) * 2 + sum(q.question_type == "structure" for q in selected) * 2
    ceiling = args.max_requests or default_ceiling
    directory_options = {"grid": args.grid_evidence, "fields": args.field_prompts,
                         "batch_size": args.batch_size, "bands": args.band_evidence, "ocr": args.ocr_evidence}
    command = ["--ids", ",".join(id_key(q.id) for q in selected),
               "--model", MODELS[args.variant], "--structure-strategy", "planned_v2",
               "--merge-from", str(base), "--output-dir", str(run_directory(
                   root, args.variant, args.scope, **directory_options)),
               "--workers", str(args.workers), "--max-requests", str(ceiling),
               "--timeout", "240", "--api-retries", "1"]
    original = run_directory(root, args.variant, args.scope, **{**directory_options, "ocr": False})
    if args.ocr_evidence and (original / "run_report.json").is_file():
        command += ["--cache-from", str(original)]
    elif args.scope != "holdout":
        cached_scope = "holdout" if args.scope == "sample" else "sample"
        cached = run_directory(root, args.variant, cached_scope, **directory_options)
        if cached_scope == "sample" and not (cached / "run_report.json").is_file():
            cached = run_directory(root, args.variant, "holdout", **directory_options)
        if (cached / "run_report.json").is_file():
            command += ["--cache-from", str(cached)]
    if args.dry_run:
        command.append("--dry-run")
    if args.grid_evidence:
        command.append("--pdf-grid")
    if args.band_evidence:
        command.append("--pdf-bands")
    if args.ocr_evidence:
        command += ["--image-ocr-dir", str(root / "runs/offline/image_ocr")]
    if args.field_prompts:
        command.append("--field-prompts")
    if args.batch_size > 1:
        command += ["--batch-size", str(args.batch_size)]
    if args.retry_single:
        command.append("--retry-single")
    return command


def inspect_pdf_grids(questions, files):
    names = sorted({q.file_name for q in questions if Path(q.file_name).suffix.lower() == ".pdf"})
    docs, question_counts, errors = {}, Counter(), {}
    for name in names:
        path = source_path(files, name)
        try:
            evidence = extract_grids(path)
        except (ValueError, OSError, RuntimeError, IndexError, TypeError) as exc:
            errors[name] = str(exc)
            continue
        if evidence is None:
            continue
        counts = Counter(q.question_type for q in questions if q.file_name == name)
        question_counts.update(counts)
        docs[name] = {**grid_summary(evidence), "questions": sum(counts.values()), "types": dict(counts),
                      "source_sha256": file_hash(path), "geometry": [
                          {**page, "tables": [{k: v for k, v in table.items() if k != "rows"}
                                              for table in page["tables"]]} for page in evidence["pages"]]}
    selected = [q for q in questions if q.file_name in docs]
    report = {"pdf_documents": len(names), "pdf_documents_with_grids": len(docs),
              "pdf_documents_with_grid_text": sum(doc["tables_with_text"] > 0 for doc in docs.values()),
              "questions_on_these_documents": len(selected), "by_type": dict(question_counts),
              "selected_ids": [id_key(q.id) for q in selected], "api_requests": 0,
              "coverage_means_document_has_grid_not_question_resolved": True, "documents": docs, "errors": errors}
    return report, selected


def audit_main(root, data, argv):
    parser = argparse.ArgumentParser(prog="pdf-grid-audit", allow_abbrev=False)
    parser.parse_args(argv)
    _, questions, base = load_round(root, data)
    report, _ = inspect_pdf_grids(questions, data / "files")
    report["baseline_sha256"] = file_hash(base)
    destination = root / "runs/offline/pdf_grid_audit.json"
    atomic_json(destination, report)
    print(json.dumps({**{k: v for k, v in report.items() if k not in {"documents", "selected_ids"}},
                      "report": str(destination)}, ensure_ascii=False, indent=2))
    return 0


def answers(path, questions):
    validate_submission(questions, path)
    return {id_key(row["id"]): "" if row["answer"] is None else str(row["answer"])
            for row in read_rows(path, {"id", "answer"})}


def completed_run(root, variant, scope, questions, selected_ids, base, base_answers):
    folder = run_directory(root, variant, scope)
    path = folder / "run_report.json"
    if not path.is_file():
        raise ValueError(f"缺少 {path}。请先完成对应的模型运行。")
    report = json.loads(path.read_text(encoding="utf-8"))
    if (report["config"]["model"] != MODELS[variant] or report["selected_ids"] != selected_ids
            or report["merge_from"]["sha256"] != file_hash(base)):
        raise ValueError(f"{folder.name} 的模型、选题或合并底稿不符合本轮设置")
    submitted = answers(folder / "submission.xlsx", questions)
    results = {id_key(row["id"]): row for row in report["results"]}
    if len(report["results"]) != len(selected_ids) or set(results) != set(selected_ids):
        raise ValueError(f"{folder.name} 题目记录不完整")
    if any(row["submitted_answer"] != submitted[key] for key, row in results.items()):
        raise ValueError(f"{folder.name} Excel 与运行记录不一致")
    if any(submitted[key] != base_answers[key] for key in submitted.keys() - results.keys()):
        raise ValueError(f"{folder.name} 改动了未选题")
    return report, submitted, results


def agreement(rows):
    compared = [row for row in rows if row["matches"] is not None]
    paired = [row for row in compared if row["flash_status"] == row["max_status"] == "ok"]
    return {"questions": len(rows), "reference_questions": len(compared), "both_generated_with_reference": len(paired),
            "baseline_matches": sum(row["matches"]["baseline"] for row in compared),
            "flash_matches": sum(row["matches"]["flash"] for row in compared),
            "max_matches": sum(row["matches"]["max"] for row in compared),
            "max_only_paired_ids": [r["id"] for r in paired if r["matches"]["max"] and not r["matches"]["flash"]],
            "flash_only_paired_ids": [r["id"] for r in paired if r["matches"]["flash"] and not r["matches"]["max"]],
            "max_gained_vs_baseline_ids": [r["id"] for r in compared if r["matches"]["max"] and not r["matches"]["baseline"]],
            "max_lost_vs_baseline_ids": [r["id"] for r in compared if r["matches"]["baseline"] and not r["matches"]["max"]]}


def compare(root, data, scope):
    manifest, questions, base = load_round(root, data)
    selected = select(scope, questions, manifest)
    selected_ids = [id_key(q.id) for q in selected]
    old = answers(base, questions)
    flash, fa, fr = completed_run(root, "flash", scope, questions, selected_ids, base, old)
    max_report, ma, mr = completed_run(root, "max", scope, questions, selected_ids, base, old)
    for key in ("prompt_sha256_by_type", "repair_prompt_sha256", "recovery_prompt_sha256",
                "recovery_attempts", "recovery_first"):
        if flash[key] != max_report[key]:
            raise ValueError(f"两组的 {key} 不一致，不能作为模型对照")
    ignored = {"model", "workers"}
    if ({k: v for k, v in flash["config"].items() if k not in ignored}
            != {k: v for k, v in max_report["config"].items() if k not in ignored}):
        raise ValueError("两组渲染、推理或服务配置不同，不能作为模型对照")

    labels_path = root / "review60/labels.astra6.reviewed.json"
    labels = {row["id"]: row for row in read_labels(labels_path, manifest)["labels"]}
    splits = {q["id"]: q["split"] for q in manifest["questions"]}
    rows = []
    for question in selected:
        key = id_key(question.id)
        values = {"baseline": old[key], "flash": fa[key], "max": ma[key]}
        normalized = {name: canonical(value, question, comparison="values") for name, value in values.items()}
        label = labels.get(key)
        matches = None
        if label and label["status"] in {"model_generated", "confirmed"}:
            reference = [label["answer"], *label.get("accepted_answers", [])]
            expected = [canonical(answer, question, comparison="values") for answer in reference]
            matches = {name: value in expected for name, value in normalized.items()}
        rows.append({"id": key, "split": splits[key], "type": question.question_type,
                     "family": FAMILIES.get(question.question, "other"),
                     "file_name": question.file_name, "question": question.question,
                     "answers": values, "flash_status": fr[key]["status"], "max_status": mr[key]["status"],
                     "reference": label, "matches": matches,
                     "model_answers_differ": normalized["flash"] != normalized["max"],
                     "max_differs_from_baseline": normalized["max"] != normalized["baseline"]})
    cost = {}
    for variant, report in (("flash", flash), ("max", max_report)):
        cost[variant] = {"statuses": report["statuses"], "seconds": report["seconds"],
                         "cached_questions": report["cached_questions"], "requests": report["api_requests_this_run"],
                         "tokens_this_run": report["usage_this_run"]}
    summary = {"metric": "reference_agreement_not_accuracy", "platform_scoring": False, "scope": scope,
               "baseline_sha256": file_hash(base), "labels_sha256": file_hash(labels_path),
               "overall": agreement(rows), "by_type": {kind: agreement([r for r in rows if r["type"] == kind])
                                                          for kind in TYPES},
               "by_split": {split: agreement([r for r in rows if r["split"] == split])
                            for split in ("dev", "holdout")}, "run_cost": cost,
               "by_family": {family: agreement([r for r in rows if r["family"] == family])
                             for family in sorted({r["family"] for r in rows})},
               "review_ids": [r["id"] for r in rows if r["model_answers_differ"] or r["max_differs_from_baseline"]]}
    destination = root / "review60/reports" / f"model_v5_{scope}-paired.json"
    atomic_json(destination, {**summary, "results": rows})
    return {**summary, "report": str(destination)}


def compare_main(root, data, argv):
    parser = argparse.ArgumentParser(prog="round5-compare", allow_abbrev=False)
    parser.add_argument("--scope", choices=SAMPLE_SCOPES, default="sample")
    args = parser.parse_args(argv)
    print(json.dumps(compare(root, data, args.scope), ensure_ascii=False, indent=2))
    return 0


def source_review(root, files, questions, base, baseline):
    folder = root / "runs/candidate_71_60_evidence31"
    path = folder / "submission.xlsx"
    manifest = json.loads((folder / "review_manifest.json").read_text(encoding="utf-8"))
    verification = json.loads((folder / "verification.json").read_text(encoding="utf-8"))
    workbook_hash = file_hash(path)
    if file_hash(base) != manifest["baseline_sha256"] or workbook_hash != verification["sha256"]:
        raise ValueError("原图复核版本的工作簿或 71.60 底稿与记录不一致")
    reviewed = answers(path, questions)
    changes = {item["id"]: item for item in manifest["changes"]}
    changed_ids = {key for key, value in reviewed.items() if value != baseline[key]}
    if len(manifest["changes"]) != len(changes) or changed_ids != set(changes) or len(changes) != 31:
        raise ValueError("原图复核记录与工作簿中的 31 道修改不一致")
    by_id = {id_key(q.id): q for q in questions}
    for key, item in changes.items():
        question = by_id[key]
        if ((item["before"], item["after"]) != (baseline[key], reviewed[key])
                or item["file_name"] != question.file_name or item["question"] != question.question
                or item["source_sha256"] != file_hash(source_path(files, question.file_name))):
            raise ValueError(f"原图复核题 {key} 的来源或答案与记录不一致")
    return path, workbook_hash, changes


def audit_run(run, base, baseline, candidate):
    path = run / "run_report.json"
    if not path.is_file():
        raise ValueError(f"缺少完整运行报告 {path}，请等百炼运行结束")
    report = json.loads(path.read_text(encoding="utf-8"))
    results = {id_key(row["id"]): row for row in report["results"]}
    if ((report.get("merge_from") or {}).get("sha256") != file_hash(base)
            or len(results) != len(report["results"]) or set(results) != set(report["selected_ids"])
            or not set(results) <= candidate.keys()):
        raise ValueError("运行的底稿或选题记录与对应的工作簿不一致")
    if (any(row["submitted_answer"] != candidate[key] for key, row in results.items())
            or any(candidate[key] != baseline[key] for key in candidate.keys() - results.keys())):
        raise ValueError("工作簿答案与运行报告不一致，请核对运行是否已结束")
    return results


def audit_main_candidate(root, data, argv):
    parser = argparse.ArgumentParser(prog="round5-audit", allow_abbrev=False)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--run", type=Path, help="第五轮运行目录，核对结束报告")
    inputs.add_argument("--submission", type=Path, help="已有完整提交表，独立比较")
    parser.add_argument("--output", type=Path, help="可选，另存应用 31 道原图复核答案后的候选")
    args = parser.parse_args(argv)
    _, questions, base = load_round(root, data)
    baseline = answers(base, questions)
    reviewed_path, reviewed_sha, changes = source_review(root, data / "files", questions, base, baseline)
    candidate_path = (args.run / "submission.xlsx" if args.run else args.submission).resolve()
    candidate_sha = file_hash(candidate_path)
    candidate = answers(candidate_path, questions)
    results = audit_run(args.run, base, baseline, candidate) if args.run else {}
    if file_hash(candidate_path) != candidate_sha:
        raise ValueError("核对期间提交文件发生变化，请等运行结束")

    counts, by_type, rows = Counter(), {kind: Counter() for kind in TYPES}, []
    for question in questions:
        key = id_key(question.id)
        if key not in changes:
            continue
        proof = changes[key]
        current = canonical(candidate[key], question, comparison="values")
        if current == canonical(proof["after"], question, comparison="values"):
            status = "matches_source_review"
        elif not current:
            status = "blank"
        elif current == canonical(proof["before"], question, comparison="values"):
            status = "matches_71_60"
        else:
            status = "other_answer"
        counts[status] += 1
        by_type[question.question_type][status] += 1
        rows.append({"id": key, "question_type": question.question_type, "status": status,
                     "answer": candidate[key], "source_answer": proof["after"], "source_file": proof["file_name"],
                     "source_evidence": proof["evidence"], "generation_status": results.get(key, {}).get("status")})

    summary = {"metric": "agreement_on_31_source_reviewed_corrections", "platform_score": None,
               "candidate": str(candidate_path), "candidate_sha256": candidate_sha, "source_review_sha256": reviewed_sha,
               "reviewed_questions": len(rows), "counts": dict(counts), "by_type": {k: dict(v) for k, v in by_type.items()},
               "different_ids": [row["id"] for row in rows if row["status"] != "matches_source_review"]}
    if args.output:
        output = args.output.resolve()
        ensure_writable_run_directory(output.parent)
        if output.suffix.lower() != ".xlsx" or output in {base, candidate_path, reviewed_path} or output.exists():
            raise ValueError("请为合并候选指定一个新 .xlsx 文件名")
        merged = dict(candidate)
        for row in rows:
            if row["status"] != "matches_source_review":
                merged[row["id"]] = row["source_answer"]
        write_submission(output, questions, merged)
        checked = answers(output, questions)
        if checked != merged:
            raise ValueError("逐项核对合并文件时发现答案不一致")
        summary["merged_submission"] = {"path": str(output), "sha256": file_hash(output),
                                         "restored_questions": len(summary["different_ids"]),
                                         "unchanged_questions": len(questions) - len(summary["different_ids"])}
    destination = root / "runs/offline" / f"source_review_audit_{candidate_sha[:12]}.json"
    atomic_json(destination, {**summary, "results": rows})
    print(json.dumps({**summary, "report": str(destination)}, ensure_ascii=False, indent=2))
    return 0
