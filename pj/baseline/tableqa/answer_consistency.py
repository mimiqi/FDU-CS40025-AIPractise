"""Check relationships between answers using the same underlying table values."""

import argparse
from collections import Counter, defaultdict
from decimal import Decimal
import json
from pathlib import Path
import re

from .documents import file_hash, source_path
from .pipeline import atomic_json
from .review import canonical
from .round5 import answers
from .schema import AnswerError, validate_answer_format
from .xlsxio import id_key, read_questions


REFERENCE = re.compile(r"([0-9]+)(?:\[([0-9]+)\])?")


def numeric_value(reference, questions, submitted):
    match = REFERENCE.fullmatch(reference)
    if not match or match[1] not in questions:
        raise ValueError(f"无法识别题目引用：{reference}")
    key, index = match.groups()
    fmt = questions[key].answer_format
    if (index is None and fmt != "number") or (index is not None and fmt != "json_array"):
        raise ValueError(f"题 {reference} 的答案格式与数值引用不一致")
    value = submitted[key]
    if not value:
        return None
    if index is not None:
        values = json.loads(value, parse_int=Decimal, parse_float=Decimal)
        index = int(index)
        if index >= len(values):
            return None
        value = str(values[index]).strip()
    if not value:
        return None
    try:
        validate_answer_format(value, "extract", "number")
    except AnswerError:
        return None
    return Decimal(value)


def check_answers(questions, submitted, hashes, relations):
    by_id = {id_key(question.id): question for question in questions}
    duplicates = defaultdict(list)
    for key, question in by_id.items():
        identity = (hashes[question.file_name], question.question, question.table_hint,
                    question.question_type, question.answer_format)
        duplicates[identity].append(key)

    equalities = [dict(ids=ids, evidence="题干、题型、答案格式、表格提示和原文件一致。", kind="duplicate")
                  for ids in duplicates.values() if len(ids) > 1]
    equalities.extend({**item, "kind": "equivalent"} for item in relations["equivalent"])
    results = []
    for item in equalities:
        keys = item["ids"]
        if len(keys) < 2 or len(set(keys)) != len(keys) or not set(keys) <= by_id.keys():
            raise ValueError(f"等值检查的题号不完整：{keys}")
        if len({by_id[key].answer_format for key in keys}) != 1:
            raise ValueError(f"等值检查的答案格式不一致：{keys}")
        values = {key: submitted[key] for key in keys}
        comparable = [canonical(values[key], by_id[key], comparison="values") for key in keys if values[key]]
        status = ("conflict" if len(set(comparable)) > 1 else
                  "missing_value" if len(comparable) != len(keys) else "consistent")
        results.append({**item, "status": status, "observed": values})

    for item in relations["arithmetic"]:
        target, terms = item["target"], item["terms"]
        if not terms or any(type(weight) is not int or weight == 0 for weight in terms.values()):
            raise ValueError(f"题 {target} 的算式需要非零整数系数")
        observed = numeric_value(target, by_id, submitted)
        operands = {ref: numeric_value(ref, by_id, submitted) for ref in terms}
        expected = None if None in operands.values() else sum(operands[ref] * weight for ref, weight in terms.items())
        status = ("missing_value" if observed is None or expected is None else
                  "consistent" if observed == expected else "conflict")
        results.append({**item, "kind": "arithmetic", "status": status,
                        "observed": None if observed is None else str(observed),
                        "expected": None if expected is None else str(expected),
                        "operands": {ref: None if value is None else str(value) for ref, value in operands.items()}})
    return results


def main(root, data, argv):
    parser = argparse.ArgumentParser(prog="answer-consistency-audit", allow_abbrev=False)
    parser.add_argument("--submission", type=Path, required=True)
    args = parser.parse_args(argv)
    rules_path = root / "configs/answer_consistency.json"
    rules_digest = file_hash(rules_path)
    rules = json.loads(rules_path.read_text(encoding="utf-8"))
    question_file = data / "tests.xlsx"
    fixes_file = root / "configs/downloaded_data_fixes.json"
    if (file_hash(question_file) != rules["questions_sha256"] or
            file_hash(fixes_file) != rules["dataset_fixes_sha256"]):
        raise ValueError("题单或数据修正已变化，需要重新确认答案之间的关系")
    questions = read_questions(question_file, fixes=json.loads(fixes_file.read_text(encoding="utf-8")))
    hashes = {name: file_hash(source_path(data / "files", name))
              for name in dict.fromkeys(question.file_name for question in questions)}
    if any(hashes.get(name) != digest for name, digest in rules["sources"].items()):
        raise ValueError("关系检查所用原表已变化，需要重新核对相关题目")
    digest = file_hash(args.submission)
    submitted = answers(args.submission, questions)
    results = check_answers(questions, submitted, hashes, rules)
    if file_hash(args.submission) != digest or file_hash(rules_path) != rules_digest:
        raise ValueError("核对期间工作簿或关系配置发生变化")
    path = root / "runs/offline" / f"answer_consistency_audit_{digest[:12]}_{rules_digest[:12]}.json"
    summary = {"submission_sha256": digest, "rules_sha256": rules_digest, "checks": len(results),
               "counts": dict(Counter(row["status"] for row in results)),
               "conflicts": [row.get("ids", [row.get("target")]) for row in results if row["status"] == "conflict"],
               "official_scoring_equivalence": False, "api_requests": 0, "report": str(path)}
    atomic_json(path, {**summary, "results": results})
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0
