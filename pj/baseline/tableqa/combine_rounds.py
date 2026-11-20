"""Apply audited round-six and round-seven changes to the source-reviewed workbook."""

import argparse
from collections import Counter
import hashlib
import json

from .disagreement import collect_disagreements
from .documents import file_hash
from .experiments import ensure_writable_run_directory
from .pipeline import atomic_json
from .round5 import answers, audit_run
from .round6 import retry_inputs, reviewed_inputs
from .round7 import (DEFAULT_BASE, LATEST_REVIEWED, apply_source_resolutions, corroborate,
                     primary_directory, proposal_questions, read_source_resolutions)
from .xlsxio import id_key, validate_submission, write_submission


def read_pipeline(run, questions, selected, base, before):
    workbook = run / "submission.xlsx"
    submitted = answers(workbook, questions)
    results = audit_run(run, base, before, submitted)
    if results.keys() != {id_key(q.id) for q in selected}:
        raise ValueError(f"该目录的题号与正式运行范围不一致：{run}")
    for key, row in results.items():
        expected = row["answer"] if row["status"] == "ok" and row["answer"] else before[key]
        if submitted[key] != expected:
            raise ValueError(f"第 {key} 题的成功答案或回退记录与工作簿不一致：{run}")
    return submitted, results


def read_round7(root, data, run, questions, selected, base, before):
    report = json.loads((run / "run_report.json").read_text(encoding="utf-8"))
    selected_ids = [id_key(q.id) for q in selected]
    workbook = run / "submission.xlsx"
    if (report.get("base_sha256") != file_hash(base) or report.get("selected_ids") != selected_ids
            or report.get("sha256") != file_hash(workbook)):
        raise ValueError("第七轮正式运行的底稿、题号或工作簿与记录不一致")
    resolutions = report.get("source_resolutions", {})
    if not isinstance(resolutions, dict) or not resolutions.keys() <= set(selected_ids):
        raise ValueError("第七轮原表复核题号超出正式运行范围")
    reviewed = [q for q in selected if id_key(q.id) in resolutions]
    if resolutions and read_source_resolutions(root, data, reviewed) != resolutions:
        raise ValueError("第七轮运行中的原表复核记录与源文件不一致")
    pending = [q for q in selected if id_key(q.id) not in resolutions]
    primary = {}
    if pending:
        _, primary = read_pipeline(primary_directory(run, pending, resolutions), questions, pending, base, before)
    proposals = proposal_questions(pending, before, primary)
    verification = {}
    if proposals:
        selection_hash = hashlib.sha256(",".join(id_key(q.id) for q in proposals).encode()).hexdigest()[:12]
        verifier = run / f"verification_{selection_hash}"
        if (verifier / "run_report.json").is_file():
            _, verification = read_pipeline(verifier, questions, proposals, base, before)
    merged, decisions = corroborate(proposals, before, primary, verification)
    decisions = [*apply_source_resolutions(merged, before, resolutions), *decisions]
    if report.get("decisions") != decisions or answers(workbook, questions) != merged:
        raise ValueError("第七轮提交表无法从两次正式运行的记录重建，请等运行结束")
    statuses = Counter(row["status"] for row in primary.values())
    if resolutions:
        statuses["ok"] += len(resolutions)
    return merged, {"primary_statuses": dict(statuses),
                    "verification_statuses": dict(Counter(row["status"] for row in verification.values())),
                    "merge_decisions": dict(Counter(row["decision"] for row in decisions))}


def apply_changes(latest, stages):
    merged, changes, retained = dict(latest), [], []
    for stage, before, after in stages:
        for key, value in after.items():
            if value == before[key] or value == latest[key]:
                continue
            if latest[key] != before[key]:
                retained.append({"id": key, "round": stage, "retained_answer": latest[key], "proposed_answer": value})
                continue
            if merged[key] != latest[key]:
                raise ValueError(f"两轮都尝试修改第 {key} 题")
            merged[key] = value
            changes.append({"id": key, "round": stage, "before": latest[key], "after": value})
    return merged, changes, retained


def main(root, data, argv):
    parser = argparse.ArgumentParser(prog="combine-rounds", allow_abbrev=False)
    parser.add_argument("--dry-run", action="store_true", help="只检查正式运行和预览合并结果")
    args = parser.parse_args(argv)

    questions, replay, unresolved = retry_inputs(root, data)
    base6, selected6 = reviewed_inputs(root, questions, replay, unresolved)
    base7 = root / DEFAULT_BASE
    _, before7, report7 = collect_disagreements(root, data, base7)
    ids7 = {row["id"] for row in report7["results"] if row["status"] == "needs_source_review"}
    selected7 = [q for q in questions if id_key(q.id) in ids7]
    if ids7.intersection(id_key(q.id) for q in selected6):
        raise ValueError("第六轮和第七轮的正式选题重叠")

    latest = root / LATEST_REVIEWED
    latest_sha = file_hash(latest)
    if json.loads(latest.with_name("run_report.json").read_text(encoding="utf-8"))["sha256"] != latest_sha:
        raise ValueError("最新原表核对版的工作簿与记录不一致")
    latest_values = answers(latest, questions)
    run6 = root / f"runs/round6_retry{len(selected6)}_reviewed"
    run7 = root / f"runs/round7_disagreements{len(selected7)}"
    planned = [("round6", run6, selected6), ("round7", run7, selected7)]
    missing = [str(folder / "run_report.json") for _, folder, _ in planned if not (folder / "run_report.json").is_file()]
    output = root / "runs/combined_reviewed/submission.xlsx"
    summary = {"ready": not missing, "latest_reviewed": str(latest), "latest_reviewed_sha256": latest_sha,
               "missing_reports": missing, "api_requests": 0, "platform_score": None, "output": str(output)}
    if missing:
        summary["planned_questions"] = {name: len(selected) for name, _, selected in planned}
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0 if args.dry_run else 2

    inputs = [latest, base6, base7, *(folder / name for _, folder, _ in planned
                                    for name in ("submission.xlsx", "run_report.json"))]
    hashes = {p: file_hash(p) for p in inputs}
    if hashes[base7] != report7["submission_sha256"] or hashes[latest] != latest_sha:
        raise ValueError("合并底稿发生变化，请等正式运行结束")
    before6 = answers(base6, questions)
    after6, results6 = read_pipeline(run6, questions, selected6, base6, before6)
    after7, details7 = read_round7(root, data, run7, questions, selected7, base7, before7)
    stages = [("round6", before6, after6), ("round7", before7, after7)]
    merged, changes, retained = apply_changes(latest_values, stages)
    if any(file_hash(path) != digest for path, digest in hashes.items()):
        raise ValueError("合并期间输入发生变化，请等正式运行结束")
    summary.update(changed_questions=len(changes), preserved_questions=len(questions) - len(changes),
                   round6_statuses=dict(Counter(row["status"] for row in results6.values())),
                   round7=details7, retained_newer_answers=len(retained),
                   changes_by_round=dict(Counter(row["round"] for row in changes)))
    if not args.dry_run:
        ensure_writable_run_directory(output.parent)
        if not output.is_file() or answers(output, questions) != merged:
            write_submission(output, questions, merged)
        if answers(output, questions) != merged:
            raise ValueError("合并输出与逐题核对结果不一致")
        summary.update(sha256=file_hash(output), submission_check=validate_submission(questions, output))
        atomic_json(output.with_name("run_report.json"), {**summary, "inputs": {str(p): h for p, h in hashes.items()},
                                                          "changes": changes, "retained": retained})
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0
