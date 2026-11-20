"""Verify dated financial cells and arithmetic against their original rows."""

import argparse
from collections import Counter
from decimal import Decimal
import json
from pathlib import Path
import re
import unicodedata

import pymupdf as fitz

from .documents import document_info, file_hash, source_path
from .image_ocr import EXPLICIT_FIELD, QUOTED_FIELD, read_image_ocr
from .pdf_bands import positioned_lines, text_segments
from .schema import decimal_expression
from .xlsxio import id_key


YEAR = r"(?:19|20)\d{2}[AE]?"
PERIOD = rf"(?:{YEAR}-\d{{2}}|{YEAR})(?![\w-])"
DIRECT = re.compile(rf"^(?:(?P<section>.+?)\s*中\s*)?(?P<year>{PERIOD})\s*(?P<label>.+)$", re.I)
NUMERIC = re.compile(r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?$")
CASH_ROW_ALIASES = {
    "cashandcashequivalentsbeginningofperiod": {"beginningcashandcashequivalents", "期初现金"},
    "cashandcashequivalentsendofperiod": {"endingcashandcashequivalents", "期末现金"},
    "cashpaidforincometaxesnetofrefunds": {"cashpaidforincometaxes"},
}


def name_key(text):
    text = unicodedata.normalize("NFKC", text).casefold().strip()
    text = re.sub(r"\((?:百万元|亿元|万元|元)\)$", "", text)
    return "".join(c for c in text if c.isalnum() or c == "%")


def amount(text):
    text = unicodedata.normalize("NFKC", text).strip().replace("−", "-")
    negative = text.startswith("(") and text.endswith(")")
    value = text[1:-1] if negative else text
    if not NUMERIC.fullmatch(value) or (negative and value[0] in "+-"):
        return None
    return ("-" if negative else "") + value.replace(",", "")


def parse_query(question):
    target = QUOTED_FIELD.fullmatch(question.question) or EXPLICIT_FIELD.fullmatch(question.question)
    if target and question.answer_format in {"number", "string"}:
        field = DIRECT.fullmatch(target[1].strip())
        if field:
            return "read", [(field["year"].upper(), field["label"].strip(), field["section"])]
    if question.answer_format == "string" and question.question_type == "thinking":
        rank = re.fullmatch(rf"请(?:根据表格)?找出\s*({YEAR})\s*[-–—]\s*({YEAR})\s*[中年]\s*(.+?)\s*(最高|最低)的年份[。？?]?",
                            question.question, re.I)
        if rank and 0 < int(rank[2][:4]) - int(rank[1][:4]) <= 9:
            first, last, label, direction = rank.groups()
            periods = [first.upper(), *map(str, range(int(first[:4]) + 1, int(last[:4]))), last.upper()]
            return ("argmin_year" if direction == "最低" else "argmax_year"), [(y, label, None) for y in periods]
    if question.answer_format != "number" or not question.question.startswith("请计算 "):
        return None
    body = question.question.removeprefix("请计算 ").strip().rstrip("。？?")
    growth = re.fullmatch(rf"({YEAR})\s*到\s*({YEAR})\s*(.+?)(?:增加了多少(?:百万元|亿元)?|增量)", body)
    if growth:
        first, last, label = growth.groups()
        return "subtract", [(last, label, None), (first, label, None)]
    span = re.fullmatch(rf"({YEAR})\s*[-–—]\s*({YEAR})\s*(?:[一二三四五六七八九十]年|年)?\s*(.+?)\s*合计", body)
    if span:
        first, last, label = span.groups()
        start, end = int(first[:4]), int(last[:4])
        if 0 < end - start <= 9:
            years = [first, *map(str, range(start + 1, end)), last]
            return "sum", [(year, label, None) for year in years]
    listed = re.fullmatch(rf"({YEAR}(?:[、，,]\s*{YEAR})+)\s*[一二三四五六七八九十]+年\s*(.+?)\s*合计", body)
    if listed:
        years = re.split(r"[、，,]\s*", listed[1])
        if len(years) == len(set(years)):
            return "sum", [(year, listed[2], None) for year in years]
    subtract = re.fullmatch(rf"({YEAR})\s*(.+?)\s*(?:减去?|与)\s*(?:({YEAR})\s*)?(.+?)(?:\s*的差值)?", body)
    if subtract:
        first, left, second, right = subtract.groups()
        if "与" not in body or body.endswith("的差值"):
            return "subtract", [(first, left, None), (second or first, right, None)]
    return None


def pdf_rows(page):
    flags = fitz.TEXTFLAGS_RAWDICT & ~fitz.TEXT_PRESERVE_IMAGES
    lines = [line for block in page.get_text("rawdict", flags=flags)["blocks"]
             for line in block.get("lines", []) if line["dir"][0] > .99]
    return [(round(y / page.rect.height * 1000, 1), text_segments(chars, page.rect))
            for y, chars in positioned_lines(lines, fitz.Identity)]


def image_rows(page):
    columns = sorted(((y0 + y1) / 2, x0, x1, text) for x0, y0, x1, y1, text, confidence in page["boxes"]
                     if confidence >= .90)
    rows = []
    for y, x0, x1, text in columns:
        if not rows or y - rows[-1][0] > 6:
            rows.append((y, []))
        rows[-1][1].append([x0, x1, text])
    return [(y, sorted(fields)) for y, fields in rows]


def year_headers(fields):
    grouped = []
    run = []
    for field in [*fields, [1000, 1000, ""]]:
        if re.fullmatch(PERIOD, field[2], re.I):
            run.append(field)
            continue
        numbers = [int(item[2][:4]) for item in run]
        steps = {b - a for a, b in zip(numbers, numbers[1:])}
        if len(numbers) >= 2 and steps in ({1}, {-1}):
            grouped.append(run)
        run = []
    return grouped


def overlaps_left_table(group, header_fields):
    centers = [(left + right) / 2 for left, right, _ in group]
    spacing = min(right - left for left, right in zip(centers, centers[1:]))
    values = [(left + right) / 2 for left, right, text in header_fields
              if amount(text) is not None or text.strip() in {"-", "–", "—"}]
    return spacing >= 22 and all(sum(abs(center - x) < .45 * spacing for x in values) == 1
                                 for center in centers)


def cells_under_years(rows, page):
    headers = [(i, y, group, fields) for i, (y, fields) in enumerate(rows) for group in year_headers(fields)]
    for i, y, group, header_fields in headers:
        centers = [(left + right) / 2 for left, right, _ in group]
        gaps = [b - a for a, b in zip(centers, centers[1:])]
        if min(gaps) < 22 or max(gaps) > 1.55 * min(gaps):
            continue
        label_end = centers[0] - .46 * gaps[0]
        preceding_right_headers = {j for j, _, other, _ in headers
                                   if j < i and abs(other[0][0] - group[0][0]) <= 25}
        previous_group = max(((other[-1][0] + other[-1][1]) / 2 for j, _, other, _ in headers
                              if other[-1][1] < group[0][0]
                              and (j == i or (j in preceding_right_headers
                                              and overlaps_left_table(other, header_fields)))), default=-100)
        label_start = max(0, previous_group + .42 * gaps[0])
        section = " ".join(text for x0, x1, text in header_fields if label_start <= x0 and x1 <= label_end)
        stop = min([j for j, _, other, _ in headers if j > i and abs(other[0][0] - group[0][0]) <= 25],
                   default=len(rows))
        bounds = [label_end, *[(a + b) / 2 for a, b in zip(centers, centers[1:])], centers[-1] + .62 * gaps[-1]]
        for row_y, fields in rows[i + 1:stop]:
            label = " ".join(text for x0, x1, text in fields if label_start <= x0 and x1 <= label_end and text != "$")
            if not label or not any(c.isalpha() for c in label):
                continue
            values = [[] for _ in centers]
            for x0, x1, text in fields:
                center = (x0 + x1) / 2
                value = amount(text)
                if value is None and text.strip() not in {"-", "–", "—"}:
                    continue
                for j, (left, right) in enumerate(zip(bounds, bounds[1:])):
                    if left <= center < right:
                        values[j].append((value, [x0, x1], text))
            if any(len(value) != 1 for value in values):
                continue
            for (_, _, year), [(value, x, source_text)] in zip(group, values):
                yield {"page": page, "header_y": y, "row_y": row_y, "section": section, "row": label,
                       "period": year.upper(), "source_text": source_text, "value": value, "x_range": x}


def row_matches(cell, label):
    source = cell["row"]
    row, requested = name_key(source), name_key(label)
    if row == requested or requested in CASH_ROW_ALIASES.get(row, ()):
        return True
    if requested == "pe" and row == "市盈率pe":
        return True
    acronym = re.fullmatch(r"([A-Za-z]+(?:\s+[A-Za-z]+)+)\s*\(([A-Z]{2,})\)", source.strip())
    if acronym and acronym[2] == "".join(word[0].upper() for word in acronym[1].split()):
        if requested in (name_key(acronym[1]), name_key(acronym[2])):
            return True
    suffix = row.removeprefix("netcashprovidedbyusedin")
    value = cell["value"]
    if value is None or value.endswith("%") or suffix == row:
        return False
    if suffix not in {"operatingactivities", "investingactivities", "financingactivities"}:
        return False
    if requested == "netcashprovidedby" + suffix:
        return Decimal(value) >= 0
    if requested == "netcashusedin" + suffix:
        return Decimal(value) <= 0
    return False


def resolve(plan, cells):
    operation, fields = plan
    operands = []
    for year, label, section in fields:
        matches = [cell for cell in cells if (cell["period"] == year or (year.isdecimal() and cell["period"].rstrip("AE") == year))
                   and row_matches(cell, label)
                   and (not section or name_key(section) in name_key(cell["section"]) or not cell["section"])]
        if len(matches) != 1:
            return None
        operands.append(matches[0])
    if operation == "read":
        return operands[0]["value"], operands
    # A multi-year operation must use one table and compatible units.
    if len({(cell["page"], cell["header_y"], cell["section"]) for cell in operands}) != 1:
        return None
    if any(cell["value"] is None or cell["value"].endswith("%") for cell in operands):
        return None
    if operation in {"argmin_year", "argmax_year"}:
        values = [Decimal(cell["value"]) for cell in operands]
        target = min(values) if operation == "argmin_year" else max(values)
        return (operands[values.index(target)]["period"], operands) if values.count(target) == 1 else None
    separator = "+" if operation == "sum" else "-"
    expression = separator.join(f"({cell['value']})" for cell in operands)
    return format(decimal_expression(expression), "f"), operands


def source_cells(source, digest, ocr_dir):
    if source.suffix.lower() == ".pdf":
        with fitz.open(source) as pdf:
            return [cell for p in pdf if p.rotation == 0 for cell in cells_under_years(pdf_rows(p), p.number + 1)]
    ocr = read_image_ocr(ocr_dir, digest, document_info(source)["pages"])
    return [cell for page in (ocr or {}).get("pages", []) for cell in cells_under_years(image_rows(page), page["page"])]


def checked_value(question, value, submitted):
    if value is None:
        return None, "source_dash"
    if question.answer_format == "number":
        value = value.removesuffix("%")
        agrees = bool(submitted) and Decimal(submitted) == Decimal(value)
    else:
        agrees = submitted == value
    return value, "agrees" if agrees else "differs"


def verified_baseline_rows(answers_by_id, questions, files):
    """Keep matching baseline values after a fresh read of their native PDF cells."""
    documents, verified = {}, {}
    for question in questions:
        key = id_key(question.id)
        submitted = answers_by_id.get(key)
        plan = parse_query(question)
        name = question.file_name
        if not submitted or plan is None or Path(name).suffix.lower() != ".pdf":
            continue
        if name not in documents:
            try:
                source = source_path(files, name)
                digest = file_hash(source)
                cells = source_cells(source, digest, None)
                documents[name] = digest, cells if file_hash(source) == digest else []
            except (ValueError, OSError, RuntimeError):
                documents[name] = None, []
        digest, cells = documents[name]
        outcome = resolve(plan, cells)
        if outcome is not None:
            raw, operands = outcome
            if any(section and not cell["section"] for (_, _, section), cell in zip(plan[1], operands)):
                continue
            value, status = checked_value(question, raw, submitted)
            if status == "agrees":
                verified[key] = {"source_sha256": digest, "operands": operands,
                                 "operation": plan[0], "source_value": value}
    return verified


def main(root, data, argv):
    from .pipeline import atomic_json
    from .round5 import answers, load_round

    parser = argparse.ArgumentParser(prog="year-cell-audit", allow_abbrev=False)
    parser.add_argument("--submission", type=Path, default=root / "runs/candidate_74_10_year_reviewed/submission.xlsx")
    args = parser.parse_args(argv)
    _, questions, _ = load_round(root, data)
    submitted = answers(args.submission, questions)
    documents, results, coverage = {}, [], Counter()
    for question in questions:
        plan = parse_query(question)
        if plan is None:
            continue
        if question.file_name not in documents:
            source = source_path(data / "files", question.file_name)
            digest = file_hash(source)
            documents[question.file_name] = digest, source_cells(source, digest, root / "runs/offline/image_ocr")
        digest, cells = documents[question.file_name]
        coverage[plan[0]] += 1
        outcome = resolve(plan, cells)
        if outcome is None:
            continue
        key = id_key(question.id)
        raw, operands = outcome
        answer = submitted[key]
        value, comparison = checked_value(question, raw, answer)
        results.append({"id": key, "file": question.file_name, "question": question.question,
                        "source_sha256": digest, "source_kind": "pdf_native" if question.file_name.endswith(".pdf") else "ocr",
                        "operation": plan[0], "source_value": value,
                        "submitted": answer, "status": comparison, "operands": operands})
    path = root / "runs/offline/year_cell_audit.json"
    summary = {"api_requests": 0, "submission_sha256": file_hash(args.submission), "query_types": dict(coverage),
               "resolved_questions": len(results), "counts": dict(Counter(item["status"] for item in results)),
               "differences": [item["id"] for item in results if item["status"] != "agrees"], "report": str(path)}
    atomic_json(path, {**summary, "results": results})
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0
