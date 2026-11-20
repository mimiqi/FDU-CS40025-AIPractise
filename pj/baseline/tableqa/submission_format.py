"""Create value-preserving submissions for testing one serialization change at a time."""

import argparse
from decimal import Decimal
import json
from pathlib import Path
import re

from .documents import file_hash
from .experiments import ensure_writable_run_directory
from .pipeline import atomic_json
from .review import canonical
from .round5 import load_round
from .schema import compact_json
from .xlsxio import id_key, read_rows, validate_submission, write_submission


DEFAULT_BASE = Path("runs/baseline_81_70/submission.xlsx")
PLAIN_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?")
IDENTIFIER_QUESTION = re.compile(r"编号|编码|代码|证件|证号|身份证|账号|学号|电话|手机|邮编")


def array_number_json(text):
    values = json.loads(text, parse_int=Decimal, parse_float=Decimal)
    converted = 0

    def encode(item):
        nonlocal converted
        if isinstance(item, list):
            return "[" + ",".join(encode(child) for child in item) + "]"
        if isinstance(item, Decimal):
            return str(item)
        if isinstance(item, str) and PLAIN_NUMBER.fullmatch(item):
            converted += 1
            return item
        return compact_json(item)

    candidate = encode(values)
    return (candidate if converted else text), converted


def excel_number(text):
    if not PLAIN_NUMBER.fullmatch(text):
        return None
    value = Decimal(text)
    digits = "".join(map(str, value.as_tuple().digits)).rstrip("0")
    if len(digits) > 15:
        return None
    if value and not Decimal("1e-307") <= abs(value) < Decimal("1e15"):
        return None
    return value if Decimal(str(float(value))) == value else None


def plan(questions, original, mode):
    planned = dict(original)
    changes = []
    for question in questions:
        key = id_key(question.id)
        before = original[key]
        if not isinstance(before, str) or not before or IDENTIFIER_QUESTION.search(question.question):
            continue
        if mode == "json-numbers" and question.answer_format == "json_array":
            value, count = array_number_json(before)
            if count:
                if canonical(before, question, comparison="values") != canonical(value, question, comparison="values"):
                    raise ValueError(f"题 {key} 的 JSON 数组出现内容差异")
                planned[key] = value
                changes.append({"id": key, "before": before, "after": value, "converted_elements": count})
        elif mode == "excel-numbers" and question.answer_format == "number":
            value = excel_number(before)
            if value is not None:
                planned[key] = value
                changes.append({"id": key, "before": before, "after": str(value), "excel_cell_type": "number"})
    return planned, changes


def workbook_answers(path):
    return {id_key(row["id"]): row["answer"] for row in read_rows(path, {"id", "answer"})}


def verify_export(output, planned):
    actual = workbook_answers(output)
    if actual.keys() != planned.keys():
        raise ValueError("导出后题号发生变化")
    for key, expected in planned.items():
        item = actual[key]
        if isinstance(expected, Decimal):
            equal = type(item) in (int, float) and Decimal(str(item)) == expected
        elif expected is None or expected == "":
            equal = item in (None, "")
        else:
            equal = type(item) is type(expected) and item == expected
        if not equal:
            raise ValueError(f"导出后题 {key} 的答案或单元格类型和预期不同")


def main(root, data, argv):
    parser = argparse.ArgumentParser(prog="submission-format-trial", allow_abbrev=False)
    parser.add_argument("--mode", choices=["json-numbers", "excel-numbers"], required=True)
    parser.add_argument("--base", type=Path, default=root / DEFAULT_BASE)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    _, questions, _ = load_round(root, data)
    base = args.base.resolve()
    base_sha = file_hash(base)
    pinned = base == (root / DEFAULT_BASE).resolve()
    if pinned:
        snapshot = json.loads(base.with_name("manifest.json").read_text(encoding="utf-8"))
        if base_sha != snapshot["files_sha256"]["submission.xlsx"]:
            raise ValueError("81.70 分基准工作簿指纹不一致")
    validate_submission(questions, base)
    original = workbook_answers(base)
    planned, changes = plan(questions, original, args.mode)
    name = args.mode.replace("-", "_")
    folder = f"candidate_81_70_{name}" if pinned else f"submission_{name}_{base_sha[:12]}"
    output = ensure_writable_run_directory(args.output or root / "runs" / folder) / "submission.xlsx"
    if output == base:
        raise ValueError("输出不能覆盖底稿")
    if file_hash(base) != base_sha:
        raise ValueError("试验期间底稿发生变化")
    report = {"mode": args.mode, "base": str(base), "base_sha256": base_sha,
              "changed_questions": len(changes), "unaltered_questions": len(questions) - len(changes),
              "output": str(output), "api_requests": 0, "platform_score": None}
    if args.mode == "json-numbers":
        report["converted_elements"] = sum(change["converted_elements"] for change in changes)
    if not args.dry_run:
        if not output.exists():
            values = {key: Decimal(str(value)) if type(value) is float else "" if value is None else value
                      for key, value in planned.items()}
            write_submission(output, questions, values)
        verify_export(output, planned)
        if file_hash(base) != base_sha:
            raise ValueError("导出期间底稿发生变化")
        report.update(sha256=file_hash(output), submission_check=validate_submission(questions, output))
        atomic_json(output.with_name("run_report.json"), {**report, "changes": changes})
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0
