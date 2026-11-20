"""Select an experiment and preserve the remaining submitted answers verbatim."""

from __future__ import annotations

from collections import Counter
import hashlib
import json
from pathlib import Path

from .xlsxio import id_key, read_rows, validate_submission


def select_questions(questions, *, question_type=None, ids=None, limit=None):
    requested = None if ids is None else {part.strip() for part in ids.split(",")}
    known = {id_key(q.id) for q in questions}
    if requested is not None and ("" in requested or requested - known):
        raise ValueError(f"--ids 含空题号或不存在的题号: {sorted(requested - known)}")
    selected = [q for q in questions
                if (question_type is None or q.question_type == question_type)
                and (requested is None or id_key(q.id) in requested)]
    if limit is not None:
        selected = selected[:limit]
    if not selected:
        raise ValueError("筛选后没有题目，请核对 --question-type、--ids 和 --limit")
    return selected


def ensure_writable_run_directory(output_dir):
    output_dir = Path(output_dir).resolve()
    # A saved baseline and its source copy must never become a run destination.
    for parent in (output_dir, *output_dir.parents):
        marker = parent / "manifest.json"
        if marker.is_file():
            try:
                protected = json.loads(marker.read_text(encoding="utf-8")).get("kind") == "baseline_snapshot"
            except (ValueError, AttributeError):
                protected = False
            if protected:
                raise ValueError("输出目录位于已冻结的 baseline 中，请使用新的 runs 子目录")
    return output_dir


def prepare_experiment(questions, output_dir, *, question_type=None, ids=None,
                       limit=None, merge_from=None):
    output_dir = ensure_writable_run_directory(output_dir)
    selected = select_questions(questions, question_type=question_type, ids=ids, limit=limit)
    if (question_type is not None or ids is not None) and merge_from is None:
        raise ValueError("局部重跑必须指定 --merge-from，保留未选题的原答案")
    answers, base = {}, None
    if merge_from is not None:
        source = Path(merge_from).resolve()
        if source == output_dir / "submission.xlsx":
            raise ValueError("输出不能覆盖 --merge-from，请使用新的输出目录")
        checked = validate_submission(questions, source)
        answers = {id_key(row["id"]): "" if row["answer"] is None else str(row["answer"])
                   for row in read_rows(source, {"id", "answer"})}
        base = {"path": str(source), "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                "submission_check": checked}
        source_manifest = source.parent / "manifest.json"
        if source_manifest.is_file():
            saved = json.loads(source_manifest.read_text(encoding="utf-8"))
            if saved.get("kind") == "baseline_snapshot":
                if saved.get("files_sha256", {}).get(source.name) != base["sha256"]:
                    raise ValueError("冻结基准的文件校验值不一致，请勿使用被改写的 baseline")
                base["reported_score"] = saved.get("score")
    identity = {"selected_ids": [id_key(q.id) for q in selected],
                "base_sha256": base["sha256"] if base else None}
    marker = output_dir / "experiment.json"
    if marker.is_file() and json.loads(marker.read_text(encoding="utf-8")) != identity:
        raise ValueError("该输出目录属于不同题目或基准的实验，请指定新的 --output-dir")
    preview = {"total_questions": len(questions), "selected_questions": len(selected),
               "preserved_questions": len(questions) - len(selected),
               "selected_types": dict(Counter(q.question_type for q in selected)),
               "selected_ids": identity["selected_ids"], "merge_from": base}
    return selected, answers, identity, preview


def merge_result(answers, result, baseline_answers):
    """Never replace an existing nonempty answer with a failure or abstention."""
    key = id_key(result["id"])
    previous = baseline_answers.get(key, "")
    if result["status"] == "ok" and result.get("answer"):
        submitted, source = result["answer"], "cache" if result.get("cached") else "new"
    else:
        submitted, source = previous, "baseline_fallback" if previous else "blank"
    answers[key] = submitted
    result.update(submitted_answer=submitted, answer_source=source, changed=submitted != previous)


def merge_summary(questions, selected, answers, baseline_answers, results):
    selected_ids = {id_key(q.id) for q in selected}
    untouched = [id_key(q.id) for q in questions if id_key(q.id) not in selected_ids]
    unchanged = all(answers.get(key, "") == baseline_answers.get(key, "") for key in untouched)
    if not unchanged:
        raise ValueError("合并校验失败：未选中的题目答案发生变化")
    return {"unselected_unchanged": unchanged, "preserved_questions": len(untouched),
            "updated_questions": sum(x["answer_source"] in {"new", "cache"} for x in results),
            "changed_questions": sum(x["changed"] for x in results),
            "baseline_fallback_questions": sum(x["answer_source"] == "baseline_fallback" for x in results),
            "blank_ids": [id_key(q.id) for q in questions if not answers.get(id_key(q.id), "")]}
