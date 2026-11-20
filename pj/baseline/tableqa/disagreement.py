"""Locate conflicting saved answers without treating repeated model votes as labels."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import unicodedata

from .documents import file_hash, source_path
from .pipeline import atomic_json
from .review import canonical
from .round5 import answers, load_round, source_review
from .round6 import retry_inputs
from .visual_fields import FAMILIES
from .xlsxio import id_key


RUNS = ("baseline_70_40", "pdf_native_v1", "review60_control_dev", "review60_crop_dev",
        "review60_thinking_dev", "candidate_74_10_batch_replay")
CONTENT_PROOFS = ("reviewed_replay_content.json", "reviewed_replay_field_audit.json",
                  "reviewed_image_grid_content.json", "reviewed_disagreement_content.json")
LANGUAGES = {alias: language for language, aliases in (
    ("english", ("英语", "英文", "english")), ("chinese", ("中文", "汉语", "chinese")),
    ("bilingual", ("中英双语", "中文/英文", "中文和英文", "英文和中文", "chineseandenglish")),
    ("lithuanian", ("立陶宛语", "lithuanian")), ("portuguese", ("葡萄牙语", "portuguese")),
) for alias in aliases}


def comparison_key(value, question):
    if question.answer_format == "string":
        value = " ".join(unicodedata.normalize("NFKC", value).split())
        if FAMILIES.get(question.question) == "language":
            label = "".join(value.casefold().split())
            return LANGUAGES.get(label, value)
    return canonical(value, question, comparison="values")


def archived_answers(root, questions):
    by_question, seen = defaultdict(list), set()
    for name in RUNS:
        folder = root / "runs" / name
        report = json.loads((folder / "run_report.json").read_text(encoding="utf-8"))
        workbook = folder / "submission.xlsx"
        values = answers(workbook, questions)
        if report.get("sha256") and report["sha256"] != file_hash(workbook):
            raise ValueError(f"历史运行 {name} 的工作簿指纹不一致")
        rows = report["results"]
        counts = Counter(row["status"] for row in rows)
        if dict(counts) != report["statuses"] or len({id_key(row["id"]) for row in rows}) != len(rows):
            raise ValueError(f"历史运行 {name} 的题号或题目状态计数不一致")
        for row in rows:
            value = row.get("answer")
            if row["status"] != "ok" or not value:
                continue
            key = id_key(row["id"])
            if values[key] != value:
                raise ValueError(f"历史运行 {name} 第 {key} 题和工作簿不一致")
            identity = key, row.get("fingerprint") or row.get("response") or name, value
            if identity not in seen:
                seen.add(identity)
                by_question[key].append({"run": name, "answer": value})
    return by_question


def verified_answers(root, data, questions, base, candidate_sha):
    files = data / "files"
    _, _, reviewed = source_review(root, files, questions, base, answers(base, questions))
    verified = {key: evidence["after"] for key, evidence in reviewed.items()}
    by_id = {id_key(q.id): q for q in questions}
    for name in CONTENT_PROOFS:
        path = root / "configs" / name
        if not path.is_file():
            continue
        for key, evidence in json.loads(path.read_text(encoding="utf-8")).items():
            q = by_id[key]
            if (evidence["question"] != q.question or evidence["file"] != q.file_name
                    or evidence["source_sha256"] != file_hash(source_path(files, q.file_name))):
                raise ValueError(f"题 {key} 的原图复核证据和源文件不一致")
            verified[key] = evidence["answer"]
    audit_path = root / "runs/offline/year_cell_audit.json"
    if audit_path.is_file():
        report = json.loads(audit_path.read_text(encoding="utf-8"))
        if report.get("submission_sha256") == candidate_sha:
            for row in report["results"]:
                if (row["status"] == "agrees" and row.get("source_kind") == "pdf_native"
                        and row["source_sha256"] == file_hash(source_path(files, row["file"]))):
                    verified.setdefault(row["id"], row["submitted"])
    return verified


def collect_disagreements(root, data, submission, *, verify_sources=True):
    _, questions, base = load_round(root, data)
    digest = file_hash(submission)
    candidate = answers(submission, questions)
    archived = archived_answers(root, questions)
    verified = verified_answers(root, data, questions, base, digest) if verify_sources else {}
    _, _, unresolved = retry_inputs(root, data)
    reserved = {id_key(q.id) for q in unresolved}
    observations = []
    eligible_count = 0
    for q in questions:
        key = id_key(q.id)
        past = archived.get(key, [])
        if q.question_type == "structure" or key in reserved or len(past) < 2 or not candidate[key]:
            continue
        eligible_count += 1
        literal = canonical(candidate[key], q, comparison="values")
        distinct = [item for item in past if canonical(item["answer"], q, comparison="values") != literal]
        if not distinct:
            continue
        current = comparison_key(candidate[key], q)
        alternatives = {comparison_key(item["answer"], q) for item in distinct} - {current}
        proof = verified.get(key)
        if proof is not None:
            status = "source_review_agrees" if comparison_key(proof, q) == current else "source_review_disagrees"
        elif not alternatives:
            status = "representation_only"
        else:
            status = "needs_source_review"
        observations.append({"id": key, "file": q.file_name, "question": q.question, "type": q.question_type,
                             "answer_format": q.answer_format, "submission_answer": candidate[key],
                             "answers_from_archives": past, "different_values": len(alternatives), "status": status})
    priority = {"source_review_disagrees": 0, "needs_source_review": 1, "source_review_agrees": 2, "representation_only": 3}
    observations.sort(key=lambda row: (priority[row["status"]], -row["different_values"], int(row["id"])))
    summary = {"submission_sha256": digest, "runs": list(RUNS), "eligible_questions": eligible_count,
               "questions_with_differences": len(observations),
               "counts": dict(Counter(row["status"] for row in observations)), "api_requests": 0}
    if file_hash(submission) != digest:
        raise ValueError("比较期间底稿发生变化，请等原运行结束")
    return questions, candidate, {**summary, "results": observations}


def main(root, data, argv):
    parser = argparse.ArgumentParser(prog="disagreement-audit", allow_abbrev=False)
    parser.add_argument("--submission", type=Path, default=root / "runs/candidate_74_10_image_grid/submission.xlsx")
    args = parser.parse_args(argv)
    _, _, report = collect_disagreements(root, data, args.submission)
    path = root / "runs/offline/disagreement_audit.json"
    report["report"] = str(path)
    atomic_json(path, report)
    print(json.dumps({k: v for k, v in report.items() if k != "results"}, ensure_ascii=False, indent=2))
    return 0
