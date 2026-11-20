"""Resolve row groups and repeated metric names inside a numbered PDF table."""

from __future__ import annotations

from decimal import Decimal
import re
import unicodedata

from .schema import compact_json
from .source_rankings import rank
from .structure import chinese_number
from .table_regions import CAPTION
from .year_cells import amount


LABEL_NOTE = re.compile(r"\s*\([\u3400-\u9fff]+\)$")
SUBTOTAL = re.compile(r"^(.+?)\s*(?:的\s*)?Subtotal(?:\s*行)?$", re.I)
GROUP_RANK = re.compile(r"^请找出\s*(.+?)\s*已列子类中\s*(.+?)\s*(最高|最低)的子类$", re.I)
ROW_RANK = re.compile(r"^请找出\s*(.+?)\s+([0-9一二三四五六七八九十]+)个模型中的(最高|最低)分$", re.I)
ARITHMETIC = re.compile(r"^请计算\s*(.+?)\s*(差值|之和|合计)$")
SUBTOTAL_METRIC = re.compile(r"^(.+?Subtotal\s*(?:行)?)\s*(?:中\s*|\s+)(.+)$", re.I)


def symbol_key(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    return "".join(char for char in text if char.isalnum() or char in "%#")


def names(text):
    return {symbol_key(text), symbol_key(LABEL_NOTE.sub("", text.strip()))} - {""}


def group_layout(lines):
    """Reconstruct the repeated leaf headings and the rows above each subtotal."""
    heading = None
    for index, row in enumerate(lines[:5]):
        labels = {symbol_key(cell[2]) for cell in row}
        if ({"category", "subcategory", "#"} <= labels or {"difficulty", "category", "#"} <= labels):
            heading = (index, row, row[1][0], row[2:])
            break
        if ("subcategory文体" in labels and "#" in labels) or {"dev", "test", "testcomplex"} <= labels or {"all", "seq", "alld"} <= labels:
            cols = [cell for cell in row if not symbol_key(cell[2]).startswith("subcategory")]
            heading = (index, row, None, cols)
            break
    if heading is None:
        return None
    index, _, label_start, columns = heading
    if len(columns) < 3 or any(right >= following[0] for (_, right, _), following in zip(columns, columns[1:])):
        return None

    parents = lines[index - 1] if index else []
    if not (sum(symbol_key(raw) in {"beforeperturb", "afterperturb",
                                   "instructionfollowing指令遵循", "writingquality写作质量"}
                for _, _, raw in parents) == 2 and len(parents) == 2):
        parents = []
    aliases = []
    for left, right, raw in columns:
        options = names(raw)
        if parents and raw != "#":
            centers = [abs((a + b) - (left + right)) for a, b, _ in parents]
            if abs(centers[0] - centers[1]) > 30:
                parent = parents[0 if centers[0] < centers[1] else 1][2]
                parent_keys = names(parent)
                parent_keys |= {symbol_key(p) for p in re.findall(r"[\u3400-\u9fff]+", parent)}
                parent_keys |= {p.removesuffix("perturb") for p in parent_keys}
                options |= {p + leaf for p in parent_keys for leaf in names(raw)}
                if symbol_key(raw) in {"ds", "gem", "tie"}:
                    options |= {p + symbol_key(raw) + "win" for p in parent_keys}
        aliases.append(options)

    records, sections, fragments, members = [], {}, [], []
    first_metric = columns[0][0] - 60
    for line_no, parts in enumerate(lines[index + 1:], index + 1):
        fields = [cell for cell in parts if cell[1] >= first_metric and
                  (amount(cell[2]) is not None or cell[2].strip() in {"—", "–", "-"})]
        if label_start is not None:
            fragments.extend(raw for _, x1, raw in parts if x1 < label_start)
        if not fields:
            continue
        texts = [raw for x0, x1, raw in parts if x1 < first_metric
                 and (label_start is None or x0 >= label_start - 2 or "total" in names(raw))]
        if len(texts) != 1:
            # An incomplete data row prevents a comprehensive group ranking.
            members.append(None)
            continue
        values = {}
        for cell in fields:
            distances = [abs(right - cell[1]) for _, right, _ in columns]
            positions = sorted(range(len(distances)), key=distances.__getitem__)
            best, second = positions[:2]
            if distances[best] > 39 or distances[best] + 5 >= distances[second] or best in values:
                values = {}
                break
            values[best] = cell
        entry = {"label": texts[0], "line": line_no, "values": values}
        records.append(entry)
        if "subtotal" in names(texts[0]):
            if group_keys := names(" ".join(fragments)):
                for group in group_keys:
                    sections.setdefault(group, []).append((entry, tuple(members)))
            fragments, members = [], []
        else:
            members.append(entry)
    return records, sections, aliases


def strip_table(text):
    if match := CAPTION.match(text):
        if not match[4]:
            text = text[match.end():].strip().removeprefix("中").strip()
    return text


def row_and_section(rows, sections, request):
    request = request.strip().removesuffix("行").strip()
    if match := SUBTOTAL.fullmatch(request):
        heading = match[1].rstrip().removesuffix("的").strip()
        groups = sections.get(symbol_key(heading), [])
        return groups[0][0] if len(groups) == 1 else None
    if "中" in request:
        group, label = request.split("中", 1)
        groups = sections.get(symbol_key(group), [])
        if len(groups) != 1:
            return None
        rows = [row for row in groups[0][1] if row is not None]
        request = label
    hits = [row for row in rows if symbol_key(request) in names(row["label"])]
    return hits[0] if len(hits) == 1 else None


def read_metric(row, aliases, name):
    match = [i for i, keys in enumerate(aliases) if symbol_key(name) in keys]
    if len(match) != 1 or (cell := row["values"].get(match[0])) is None or amount(cell[2]) is None:
        return None
    return {"row": row["label"], "line": row["line"], "column": name.strip(), "raw_cell": cell}


def arithmetic_request(text):
    match = ARITHMETIC.fullmatch(text)
    if match is None:
        return None
    request = strip_table(match[1]).removesuffix("的").strip()
    if request.count("的") and "Subtotal 中" not in request:
        label, fields = request.rsplit("的", 1)
    elif subtotal := SUBTOTAL_METRIC.fullmatch(request):
        label, fields = subtotal.groups()
    elif head := re.fullmatch(r"(.+?\s*行)\s*(.+)", request):
        label, fields = head.groups()
    else:
        return None
    terms = re.split(r"\s*(?:与|和)\s*", fields.strip())
    first_group = re.match(r"^(指令遵循|写作质量)\s+", terms[0])
    if first_group and len(terms) == 2 and re.fullmatch(r"(?:DS|Gem|Tie)(?: win|%)?", terms[1], re.I):
        terms[1] = f"{first_group[1]} {terms[1]}"
    return label, terms, "-" if match[2] == "差值" else "+"


def grouped_value(question, band, request):
    request = request.strip().rstrip("。?？")
    if question.question_type == "thinking" and question.answer_format == "number":
        if match := ROW_RANK.fullmatch(request):
            label, count, operation = match.groups()
            hits = [(i, row) for i, row in enumerate(band["lines"])
                    if row and symbol_key(label) in names(row[0][2])]
            if len(hits) != 1:
                return None
            line_no, row = hits[0]
            metrics = [amount(cell[2]) for cell in row[1:]]
            if len(metrics) != chinese_number(count) or not all(metrics) or len({m.endswith("%") for m in metrics}) != 1:
                return None
            op = "max" if operation == "最高" else "min"
            value, indexes = rank([{"amount": metric} for metric in metrics], {"operation": op, "return": "metric"}, "number")
            return value, {"row": row[0][2], "line": line_no, "cells": row[1:], "matched_indexes": indexes}

    layout = group_layout(band["lines"])
    if layout is None:
        return None
    rows, sections, aliases = layout
    if question.question_type == "thinking":
        if match := GROUP_RANK.fullmatch(request):
            group, metric, direction = match.groups()
            groups = sections.get(symbol_key(group), [])
            if len(groups) != 1 or not groups[0][1] or any(row is None for row in groups[0][1]):
                return None
            members = groups[0][1]
            operands = [read_metric(row, aliases, metric) for row in members]
            if not all(operands):
                return None
            ranked = [{"label": op["row"], "amount": amount(op["raw_cell"][2])} for op in operands]
            operation = "max" if direction == "最高" else "min"
            answer, indexes = rank(ranked, {"operation": operation, "return": "label"}, question.answer_format)
            return (answer, {"group": group, "operands": operands, "matched_indexes": indexes}) if answer else None
        if not (formula := arithmetic_request(request)) or question.answer_format != "number":
            return None
        label, fields, op = formula
    else:
        text = strip_table(request)
        if "的" not in text or question.answer_format not in {"number", "json_array", "string"}:
            return None
        label, metrics = text.rsplit("的", 1)
        if group := re.fullmatch(r"(.+?)\s*在\s*(Before Perturb|After Perturb)\s*", label, re.I):
            label, parent = group.groups()
            metrics = f"{parent} {metrics}"
        fields = re.split(r"\s*[、/]\s*", metrics.strip())
        group_match = re.fullmatch(r"(指令遵循|写作质量)\s+(.+)", fields[0])
        if group_match and len(fields) > 1:
            fields = [fields[0], *(f"{group_match[1]} {field}" for field in fields[1:])]
        op = None
    row = row_and_section(rows, sections, label)
    if row is None:
        return None
    operands = [read_metric(row, aliases, field) for field in fields]
    if not all(operands) or len({tuple(item["raw_cell"]) for item in operands}) != len(operands):
        return None
    values = [amount(item["raw_cell"][2]) for item in operands]
    if op and len(values) == 2 and len({value.endswith("%") for value in values}) == 1:
        left, right = (Decimal(raw.removesuffix("%")) for raw in values)
        result = left - right if op == "-" else left + right
        return format(result, "f"), {"operands": operands, "expression": f"{left} {op} {right}"}
    if op:
        return None
    if question.answer_format == "json_array" and len(values) > 1:
        return compact_json(values), {"operands": operands}
    if question.answer_format == "number" and len(values) == 1:
        return values[0].removesuffix("%"), {"operands": operands}
    if question.answer_format == "string" and len(values) == 1 and values[0].endswith("%"):
        return values[0], {"operands": operands}
    return None
