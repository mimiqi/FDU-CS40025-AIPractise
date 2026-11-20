"""Check answer extent when a question explicitly describes its output scope."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re

from .documents import file_hash, source_path
from .schema import AnswerError, json_loads
from .structure import chinese_number, requested_positions, validate_scope
from .xlsxio import id_key


FIELDS = re.compile(r"^请按表中顺序列出以下字段的答案[：:]\s*(.+?)[。？?]?$")
ROW_ORDER = re.compile(r'^提取[“"]([^”"]+)[”"]一行的全部数据[，,]\s*并按照[“"]([^”"]+)[”"]的顺序返回[。？?]?$')
MODELS = re.compile(r"([0-9一二两三四五六七八九十]+)(?:列分数|个模型分数|个模型的值)[。？?]?$")


def ordered_fields(question):
    if question.answer_format != "json_array":
        return ()
    fields = FIELDS.fullmatch(question.question)
    if fields:
        return tuple(field.strip() for field in fields[1].split("、"))
    row = ROW_ORDER.fullmatch(question.question)
    label_list = row[2] if row else ""
    return tuple(field.strip() for field in label_list.split("、")) if label_list else ()


def requested_slots(question):
    if question.answer_format != "json_array":
        return None
    fields = ordered_fields(question)
    if fields:
        return len(fields)
    models = MODELS.search(question.question)
    return chinese_number(models[1]) if models else None


def validate_slots(question, answer):
    expected = requested_slots(question)
    if expected is None or not answer:
        return
    values = json_loads(answer)
    if not isinstance(values, list) or len(values) != expected:
        raise AnswerError(f"题目明确要求 {expected} 项，answer 必须是等长 JSON 数组，空单元格的位置填空字符串")


def structure_scope(question, answer, evidence=None):
    value = json_loads(answer)
    if not value["cells"]:
        return {"kind": "structure", "status": "no_cells"}
    header = "表头" in question.question
    plan = {"row_count": value["row_count"], "col_count": value["col_count"],
            "header_rows": max(cell["row"] for cell in value["cells"]) + 1}
    kind = "submitted_header_prefix" if header else "explicit_structure_range"
    outside_table = ()
    if evidence:
        plan = {"row_count": evidence["row_count"], "col_count": evidence["col_count"],
                "header_rows": evidence["top_rows"]}
        outside_table = tuple(map(tuple, evidence["outside_table"]))
        kind = "source_outline"
    try:
        if requested_positions(question, plan) is None:
            return {"kind": kind, "status": "scope_not_expressed"}
        validate_scope(value, question, plan, outside_table=outside_table)
    except AnswerError as exc:
        return {"kind": kind, "status": "scope_gap", "details": str(exc)}
    return {"kind": kind, "status": "covered"}


def main(root, data, argv):
    from .pipeline import atomic_json
    from .round5 import answers, load_round
    from .structure_recover import recover

    parser = argparse.ArgumentParser(prog="answer-scope-audit", allow_abbrev=False)
    parser.add_argument("--submission", type=Path, default=root / "runs/candidate_74_10_disagreement_reviewed/submission.xlsx")
    parser.add_argument("--structure-review", type=Path,
                        help="按已核对的原表轮廓校验明确标注在表格外的位置")
    args = parser.parse_args(argv)
    _, questions, _ = load_round(root, data)
    digest = file_hash(args.submission)
    submitted = answers(args.submission, questions)
    outlines = {}
    proof_digest = None
    if args.structure_review:
        payload = args.structure_review.read_bytes()
        proof_digest = hashlib.sha256(payload).hexdigest()
        by_id = {id_key(q.id): q for q in questions}
        for key, evidence in json.loads(payload).items():
            if not evidence.get("outside_table"):
                continue
            if key not in by_id or evidence["kind"] != "reviewed_grid":
                raise ValueError(f"题 {key} 的表格轮廓复核记录无效")
            question = by_id[key]
            recover(question, source_path(data / "files", question.file_name), evidence, {})
            outlines[key] = evidence
    checks = []
    for question in questions:
        key = id_key(question.id)
        answer = submitted[key]
        if question.question_type == "structure":
            scope = structure_scope(question, answer, outlines.get(key)) if answer else {"kind": "structure", "status": "blank"}
        elif (expected := requested_slots(question)) is not None:
            count = len(json_loads(answer)) if answer else 0
            scope = {"kind": "explicit_array_slots", "expected": expected, "observed": count,
                     "status": "blank" if not answer else "covered" if count == expected else "slot_count_mismatch"}
        else:
            continue
        checks.append({"id": key, "file": question.file_name, "question": question.question, **scope})
    if file_hash(args.submission) != digest:
        raise ValueError("核对期间工作簿发生变化")
    suffix = f"_{proof_digest[:12]}" if proof_digest else ""
    path = root / "runs/offline" / f"answer_scope_audit_{digest[:12]}{suffix}.json"
    summary = {"submission_sha256": digest, "questions_checked": len(checks),
               "by_check": dict(Counter(row["kind"] for row in checks)),
               "statuses": dict(Counter(row["status"] for row in checks)),
               "flagged_ids": [row["id"] for row in checks if row["status"] in {"scope_gap", "slot_count_mismatch", "no_cells"}],
               "api_requests": 0, "report": str(path)}
    if proof_digest:
        summary["structure_review_sha256"] = proof_digest
    atomic_json(path, {**summary, "checks": checks})
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0
