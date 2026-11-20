"""Recover valid answers from the scored batch run without making API requests."""

import argparse
from collections import Counter
import json

from .document_batch import parse_response, plan_jobs
from .documents import document_info, file_hash, source_path
from .experiments import ensure_writable_run_directory, merge_result, merge_summary
from .pipeline import atomic_json
from .round5 import answers, audit_run, load_round
from .schema import AnswerError
from .xlsxio import id_key, validate_submission, write_submission


def run_replay(root, data):
    _, questions, parent = load_round(root, data)
    snapshot = root / "runs/baseline_74_10"
    manifest = json.loads((snapshot / "manifest.json").read_text(encoding="utf-8"))
    expected_hashes = manifest["files_sha256"]
    if (manifest["kind"] != "baseline_snapshot" or manifest["score"] != 74.1
            or manifest["parent_baseline_sha256"] != file_hash(parent)):
        raise ValueError("74.10 分快照与历史底稿不一致")
    traces = sorted((snapshot / "responses").glob("batch-*.json"))
    for path in [snapshot / "submission.xlsx", snapshot / "run_report.json", *traces]:
        if file_hash(path) != expected_hashes.get(path.relative_to(snapshot).as_posix()):
            raise ValueError(f"冻结文件 {path.name} 的校验值不一致")
    base = snapshot / "submission.xlsx"
    original = answers(base, questions)
    old_results = audit_run(snapshot, parent, answers(parent, questions), original)
    report = json.loads((snapshot / "run_report.json").read_text(encoding="utf-8"))
    selected = [q for q in questions if id_key(q.id) in old_results]
    groups = {}
    for batched, group in plan_jobs(selected, report["config"]["batch_size"]):
        if not batched:
            raise ValueError("原始运行包含未归档的单题请求")
        mapping = {f"q{i:02}": q for i, q in enumerate(group, 1)}
        groups[frozenset((key, id_key(q.id)) for key, q in mapping.items())] = mapping
    if len(traces) != len(groups):
        raise ValueError("保存的分组响应数与选题计划不一致")

    merged, records = dict(original), []
    recovered, changed, unresolved = [], [], []
    for trace in traces:
        payload = json.loads(trace.read_text(encoding="utf-8"))
        request = frozenset(payload["requested_keys"].items())
        if request not in groups:
            raise ValueError(f"响应 {trace.name} 的题号映射重复或与原分组不一致")
        requested = groups.pop(request)
        filename = next(iter(requested.values())).file_name
        pages = document_info(source_path(data / "files", filename))["pages"]
        try:
            decoded, unexpected = parse_response(payload["response"], requested, pages, enforce_slots=False)
        except AnswerError as exc:
            decoded = {key: {"answer": "", "status": "failed", "error": str(exc)} for key in requested}
            unexpected = 0
        for key, question in requested.items():
            question_id = id_key(question.id)
            before = old_results[question_id]["status"]
            result = {**decoded[key], "id": question.id, "previous_status": before,
                      "response": trace.name, "question_type": question.question_type,
                      "unexpected_response_items": unexpected}
            if before == "ok" and (result["status"] != "ok" or result["answer"] != original[question_id]):
                raise ValueError(f"题 {question_id} 原先成功的答案与回放不同")
            merge_result(merged, result, original)
            if before != "ok" and result["status"] == "ok":
                recovered.append(question_id)
                if result["changed"]:
                    changed.append(question_id)
            if result["status"] != "ok":
                unresolved.append(question_id)
            records.append(result)

    order = {id_key(q.id): i for i, q in enumerate(questions)}
    records.sort(key=lambda item: order[id_key(item["id"])])
    output = ensure_writable_run_directory(root / "runs/candidate_74_10_batch_replay")
    workbook = output / "submission.xlsx"
    if workbook.exists():
        if answers(workbook, questions) != merged:
            raise ValueError("现有回放候选与本次结果不同，请保留该文件后再运行")
    else:
        write_submission(workbook, questions, merged)
    if answers(workbook, questions) != merged or file_hash(base) != expected_hashes["submission.xlsx"]:
        raise ValueError("回放导出或冻结底稿的校验失败")
    summary = {"mode": "offline_batch_replay", "baseline_score": manifest["score"],
               "baseline_sha256": file_hash(base), "sha256": file_hash(workbook), "platform_score": None,
               "api_requests_this_run": 0, "saved_responses": len(traces), "selected_questions": len(selected),
               "previous_statuses": dict(Counter(item["previous_status"] for item in records)),
               "statuses": dict(Counter(item["status"] for item in records)),
               "recovered_questions": len(recovered), "recovered_ids": sorted(recovered, key=order.get),
               "changed_ids": sorted(changed, key=order.get), "unresolved_ids": sorted(unresolved, key=order.get),
               "submission_check": validate_submission(questions, workbook),
               "merge_check": merge_summary(questions, selected, merged, original, records),
               "output": str(workbook)}
    atomic_json(output / "run_report.json", {**summary, "results": records})
    return {k: v for k, v in summary.items() if k not in {"recovered_ids", "changed_ids"}}


def main(root, data, argv):
    argparse.ArgumentParser(prog="round5-replay", allow_abbrev=False).parse_args(argv)
    print(json.dumps(run_replay(root, data), ensure_ascii=False, indent=2))
    return 0
