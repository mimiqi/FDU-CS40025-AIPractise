"""Freeze a document-disjoint pilot and compare source-backed answers once."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import re

from .answer_scope import validate_slots
from .disagreement import collect_disagreements, comparison_key
from .documents import file_hash, source_path
from .pipeline import atomic_json
from .schema import validate_answer_format
from .xlsxio import id_key, read_questions, validate_submission, write_submission


BASE = "runs/baseline_81_70/submission.xlsx"
BASE_SHA = "738b80e8e7f4d0bab7dc6b7a4893975ca304355d51782bbd296ee4cd83656c69"
DIRECTORY = "runs/offline/stage_81_70"
SIZES = {"dev": 30, "holdout_risk": 40, "holdout_control": 20}
SCOPE = re.compile(r"跨页|续表|第[一二三四五六七八九十\d]+[张页部分]|合并|主表|表头|子表|上表|下表")
ARITHMETIC = re.compile(r"计算|差值|之和|合计|平均|比例|倍数|总和|乘积")


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def digest_order(value):
    return hashlib.sha256(f"stage-81.70-v1|{value}".encode()).hexdigest()


def baseline(root):
    path = root / BASE
    if file_hash(path) != BASE_SHA:
        raise ValueError("81.70 分冻结底稿指纹不一致")
    return path


def risk_flags(question, disagreements):
    flags = []
    if id_key(question.id) in disagreements:
        flags.append("historical_value_conflict")
    if SCOPE.search(question.question):
        flags.append("table_or_header_scope")
    if question.question_type == "thinking" and ARITHMETIC.search(question.question):
        flags.append("operands")
    return flags


def sampled_questions(pool, count, doc_limit):
    documents = defaultdict(list)
    for question in pool:
        documents[question.file_name].append(question)
    for group in documents.values():
        group.sort(key=lambda q: digest_order(id_key(q.id)))
    selected = []
    names = sorted(documents, key=digest_order)
    for i in range(doc_limit):
        for name in names:
            if i < len(documents[name]):
                selected.append(documents[name][i])
                if len(selected) == count:
                    return selected
    raise ValueError(f"样本不足，选到 {len(selected)}，需要 {count}")


def prepare(root, data, directory):
    if (directory / "selection.json").exists():
        raise ValueError("抽样已锁定，请使用现有 selection.json")
    # Sampling uses differences among archived answers. Source-review records
    # only affect the audit status and may be kept out of a public checkout.
    questions, _, comparison = collect_disagreements(root, data, baseline(root), verify_sources=False)
    historical = {row["id"] for row in comparison["results"] if row["different_values"]}
    excluded = set()
    for name in ("review60/manifest.json", "runs/offline/blind_review36_81_70/questions.json"):
        excluded.update(id_key(row["id"]) for row in load_json(root / name)["questions"])
    # The scored eight-question scope trial already received aggregate feedback.
    excluded.update(load_json(root / "configs/scope_trial_81_70.json"))
    content = [q for q in questions if q.question_type != "structure"]
    risk = {id_key(q.id): risk_flags(q, historical) for q in content}
    eligible = [q for q in content if id_key(q.id) not in excluded]
    docs = sorted({q.file_name for q in eligible}, key=digest_order)
    dev_docs = {name for i, name in enumerate(docs) if i % 3 == 0}
    groups = {
        "dev": [q for q in eligible if q.file_name in dev_docs and risk[id_key(q.id)]],
        "holdout_risk": [q for q in eligible if q.file_name not in dev_docs and risk[id_key(q.id)]],
        "holdout_control": [q for q in eligible if q.file_name not in dev_docs and not risk[id_key(q.id)]],
    }
    selected = {name: sampled_questions(groups[name], count, doc_limit=5) for name, count in SIZES.items()}
    fingerprints = {}
    rows = []
    for name, subset in selected.items():
        blind = []
        for q in sorted(subset, key=lambda item: (item.file_name, int(item.id))):
            if q.file_name not in fingerprints:
                fingerprints[q.file_name] = file_hash(source_path(data / "files", q.file_name))
            row = asdict(q) | {"id": id_key(q.id), "source_sha256": fingerprints[q.file_name]}
            blind.append(row)
            rows.append(row | {"split": name, "risk": risk[row["id"]]})
        atomic_json(directory / f"{name}.questions.json", blind)
    atomic_json(directory / "selection.json", {
        "baseline_sha256": BASE_SHA, "tests_sha256": file_hash(data / "tests.xlsx"),
        "screened": len(content), "excluded_previous_review_ids": sorted(excluded, key=int),
        "risk_counts": dict(Counter(flag for flags in risk.values() for flag in flags)),
        "questions": rows,
    })
    return {name: {"questions": len(group), "documents": len({q.file_name for q in group})}
            for name, group in selected.items()}


def inputs(root, data, directory):
    path = baseline(root)
    selection_path = directory / "selection.json"
    selection = load_json(selection_path)
    if selection["baseline_sha256"] != BASE_SHA or selection["tests_sha256"] != file_hash(data / "tests.xlsx"):
        raise ValueError("锁定样本的底稿或题单指纹不一致")
    fixes = load_json(root / "configs/downloaded_data_fixes.json")
    questions = read_questions(data / "tests.xlsx", fixes=fixes)
    by_id = {id_key(q.id): q for q in questions}
    seen = set()
    seen_docs = {}
    for row in selection["questions"]:
        key = row["id"]
        q = by_id[key]
        if key in seen or any(row[field] != val for field, val in asdict(q).items() if field != "id"):
            raise ValueError(f"第 {key} 题重复或与锁定题单不一致")
        seen.add(key)
        side = "dev" if row["split"] == "dev" else "holdout"
        if seen_docs.setdefault(row["source_sha256"], side) != side:
            raise ValueError(f"第 {key} 题与另一组共用源文档")
        if file_hash(source_path(data / "files", q.file_name)) != row["source_sha256"]:
            raise ValueError(f"第 {key} 题的源文件指纹不一致")
    if Counter(row["split"] for row in selection["questions"]) != SIZES:
        raise ValueError("锁定样本数量与阶段验收约定不一致")
    return path, questions, selection


def validated_entries(entries, rows, questions, *, allow_ambiguous):
    if not isinstance(entries, dict) or entries.keys() - rows.keys():
        raise ValueError("证据必须按已选题号索引")
    for key, entry in entries.items():
        if not entry.get("evidence", "").strip() or entry.get("source_sha256") != rows[key]["source_sha256"]:
            raise ValueError(f"第 {key} 题缺少证据或源文件指纹不一致")
        if allow_ambiguous and entry.get("status") in {"ambiguous", "excluded"}:
            continue
        if type(entry.get("page")) is not int or entry["page"] < 1:
            raise ValueError(f"第 {key} 题缺少原表页码")
        question = questions[key]
        answer = entry["answer"]
        validate_answer_format(answer, question.question_type, question.answer_format)
        validate_slots(question, answer)
    return entries


def score_group(rows, questions, before, proposals, references):
    result = []
    for row in rows:
        key = row["id"]
        new = proposals.get(key, {}).get("answer", before[key])
        reference = references.get(key)
        outcome = "unreviewed"
        if reference:
            outcome = reference.get("status", "resolved")
            if outcome not in {"ambiguous", "excluded"}:
                q = questions[key]
                target = comparison_key(reference["answer"], q)
                old_ok = comparison_key(before[key], q) == target
                new_ok = comparison_key(new, q) == target
                outcome = {(False, True): "win", (True, False): "loss",
                           (True, True): "both_match", (False, False): "both_miss"}[(old_ok, new_ok)]
        result.append({"id": key, "file": row["file_name"], "type": row["question_type"],
                       "result": outcome, "before": before[key], "after": new, "reference": reference,
                       "proposal": proposals.get(key)})
    counts = Counter(row["result"] for row in result)
    sources = {row["id"]: row.get("source_sha256", row["file_name"]) for row in rows}
    return {"scored": len(result) - counts["unreviewed"] - counts["ambiguous"] - counts["excluded"],
            "wins": counts["win"], "losses": counts["loss"], "net": counts["win"] - counts["loss"],
            "win_documents": len({sources[row["id"]] for row in result if row["result"] == "win"}),
            "counts": dict(counts), "results": result}


def derive(root, data, directory):
    from .source_proposals import derive as derive_candidates

    if (directory / "holdout.comparison.json").exists():
        raise ValueError("保留组已经揭盲，不能覆盖本轮候选")
    _, questions, selection = inputs(root, data, directory)
    content = [q for q in questions if q.question_type != "structure"]
    candidates, conflicts = derive_candidates(content, data / "files", root / "runs/offline/image_ocr",
                                              root / "configs/calculation_bands.json")
    for name in ("dev", "holdout"):
        selected = {row["id"] for row in selection["questions"] if row["split"].startswith(name)}
        path = directory / f"{name}.proposals.json"
        atomic_json(path, {key: row for key, row in candidates.items() if key in selected})
    atomic_json(directory / "offline.proposals.json", {
        "screened": len(content), "api_requests": 0, "candidates": candidates, "conflicts": conflicts,
    })
    return {"screened": len(content), "source_backed": len(candidates), "conflicts": len(conflicts),
            "api_requests": 0, "methods": dict(Counter(row["evidence"] for row in candidates.values()))}


def compare(root, data, directory, split):
    from .round5 import answers

    path, questions, selection = inputs(root, data, directory)
    group = ("dev",) if split == "dev" else ("holdout_risk", "holdout_control")
    rows = {row["id"]: row for row in selection["questions"] if row["split"] in group}
    by_id = {id_key(q.id): q for q in questions}
    prefix = directory / split
    proposals_path = prefix.with_suffix(".proposals.json")
    labels_path = prefix.with_suffix(".labels.json")
    report_path = prefix.with_suffix(".comparison.json")
    fingerprints = {"baseline_sha256": BASE_SHA, "selection_sha256": file_hash(directory / "selection.json"),
                    "proposals_sha256": file_hash(proposals_path), "labels_sha256": file_hash(labels_path)}
    if split == "holdout" and report_path.is_file():
        previous = load_json(report_path)
        if any(previous[key] != digest for key, digest in fingerprints.items()):
            raise ValueError("保留组已揭盲，候选、标注或选题发生变化")
    proposals = validated_entries(load_json(proposals_path), rows, by_id, allow_ambiguous=False)
    labels = validated_entries(load_json(labels_path), rows, by_id, allow_ambiguous=True)
    if split == "holdout" and set(labels) != set(rows):
        raise ValueError("保留组每题都需有参考答案或注明无法裁定的原因")
    before = answers(path, questions)
    reports = {name: score_group([row for row in rows.values() if row["split"] == name],
                                 by_id, before, proposals, labels) for name in group}
    passed = split == "holdout" and holdout_passed(reports)
    report = {**fingerprints, "groups": reports, "passed": passed}
    atomic_json(report_path, report)
    return {**report, "groups": {key: {k: v for k, v in r.items() if k != "results"}
                                for key, r in reports.items()}}


def holdout_passed(reports):
    risk, control = (reports[name] for name in ("holdout_risk", "holdout_control"))
    return (risk["scored"] >= 32 and control["scored"] >= 16 and risk["net"] >= 6
            and risk["win_documents"] >= 3 and risk["losses"] <= 2 and control["losses"] == 0)


def export(root, data, directory):
    """Publish a whole workbook only after the frozen holdout passes."""
    from .round5 import answers

    path, questions, _ = inputs(root, data, directory)
    report = load_json(directory / "holdout.comparison.json")
    if (not report["passed"] or not holdout_passed(report["groups"]) or report["baseline_sha256"] != BASE_SHA
            or report["selection_sha256"] != file_hash(directory / "selection.json")
            or report["proposals_sha256"] != file_hash(directory / "holdout.proposals.json")
            or report["labels_sha256"] != file_hash(directory / "holdout.labels.json")):
        raise ValueError("保留组验收未通过，或对照输入已改变")
    by_id = {id_key(q.id): q for q in questions if q.question_type != "structure"}
    approved_path = directory / "approved.json"
    approved = load_json(approved_path)
    evaluations = {row["id"]: row for group in report["groups"].values() for row in group["results"]}
    for key, entry in approved.items():
        if key in evaluations:
            item = evaluations[key]
            if item["result"] != "win" or entry["answer"] != item["after"]:
                raise ValueError(f"第 {key} 题未采用独立验证过的保留组改动")
    rows = {key: {"source_sha256": file_hash(source_path(data / "files", by_id[key].file_name))}
            for key in approved}
    approved = validated_entries(approved, rows, by_id, allow_ambiguous=False)
    before = answers(path, questions)
    changed = {key: row for key, row in approved.items()
               if comparison_key(row["answer"], by_id[key]) != comparison_key(before[key], by_id[key])}
    if not changed:
        raise ValueError("没有可合并的实质答案改动")
    merged = before | {key: row["answer"] for key, row in changed.items()}
    draft = directory / "submission.validating.xlsx"
    workbook = directory / "submission.xlsx"
    write_submission(draft, questions, merged)
    validation = validate_submission(questions, draft)
    written = answers(draft, questions)
    if written != merged or file_hash(path) != BASE_SHA:
        raise ValueError("回读发现预期之外的答案改动或底稿发生变化")
    draft.replace(workbook)
    result = {"output": str(workbook), "sha256": file_hash(workbook), "baseline_sha256": BASE_SHA,
              "holdout_report_sha256": file_hash(directory / "holdout.comparison.json"),
              "approved_sha256": file_hash(approved_path), "validation": validation,
              "preserved": len(questions) - len(changed),
              "changes": {key: row | {"before": before[key]} for key, row in changed.items()}}
    atomic_json(directory / "handoff.json", result)
    return {key: val for key, val in result.items() if key != "changes"} | {"changed_ids": list(changed)}


def main(root, data, argv):
    parser = argparse.ArgumentParser(prog="stage-review", allow_abbrev=False)
    parser.add_argument("step", choices=["prepare", "derive", "compare-dev", "compare-holdout", "export"])
    args = parser.parse_args(argv)
    directory = root / DIRECTORY
    if args.step == "prepare":
        result = prepare(root, data, directory)
    elif args.step == "derive":
        result = derive(root, data, directory)
    elif args.step.startswith("compare"):
        result = compare(root, data, directory, args.step.removeprefix("compare-"))
    else:
        result = export(root, data, directory)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0
