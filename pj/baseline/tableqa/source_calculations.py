"""Recompute arithmetic from verifiable source positions."""

import argparse
from collections import Counter
from dataclasses import replace
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import re

import pymupdf as fitz

from .cell_lookup import key, lookup
from .documents import Document, document_info, file_hash, source_path
from .image_ocr import read_image_ocr
from .pdf_bands import extract_bands
from .schema import AnswerError, apply_calculations
from .xlsxio import id_key
from .year_cells import amount, image_rows, pdf_rows


OPERATIONS = {"差值": "-", "之和": "+", "合计": "+", "平均值": "+", "乘积": "*"}
QUESTION = re.compile(r"请计算\s+(.+?)\s*(差值|之和|合计|平均值|乘积)(?:[，,]保留([0-9一二三四五六七八九])位小数)?[。？?]?")
CONNECTOR = re.compile(r"(?:\s+[与和]\s*|\s*[与和]\s+)")
ROW_AND_COLUMN = re.compile(r"(.+?)(?:\s*的\s*|\s+(?:汇总)?行\s+)(.+)")


def calculation_plan(question):
    match = QUESTION.fullmatch(question.question)
    if question.question_type != "thinking" or question.answer_format != "number" or match is None:
        return None
    body, operation, places = match.groups()
    terms = CONNECTOR.split(body.strip().removesuffix("的").rstrip())
    if len(terms) != 2:
        return None
    first, second = (term.strip() for term in terms)
    left, right = ROW_AND_COLUMN.fullmatch(first), ROW_AND_COLUMN.fullmatch(second)
    if left and right:
        axes = [left.groups(), right.groups()]
    elif left:
        for group in ("写作质量 ", "指令遵循 "):
            if left[2].startswith(group) and second in {"DS win", "Gem win"}:
                second = group + second
                break
        axes = [left.groups(), (left[1], second)]
    elif right:
        axes = [(first, right[2]), right.groups()]
    else:
        return None
    decimals = ("零一二三四五六七八九".index(places) if places and not places.isdecimal()
                else int(places) if places else None)
    return operation, axes, decimals


def band_operands(axes, spec, source):
    aliases = {key(k): key(v) for k, v in spec.get("rows", {}).items()}
    columns = {key(k): (k, v) for k, v in spec["columns"].items()}
    resolved = []
    positions = set()
    for row, col in axes:
        if key(col) not in columns:
            return None
        printed_col, (start, end) = columns[key(col)]
        label = aliases.get(key(row), key(row))
        matches = [(i, line, text) for i, line in enumerate(source["lines"])
                   for _, right, text in line if right <= spec["row_label_end"] and key(text) == label]
        if len(matches) != 1:
            return None
        row_index, line, printed_row = matches[0]
        values = [(x0, x1, raw) for x0, x1, raw in line if start <= x0 < x1 <= end]
        if len(values) != 1:
            return None
        x0, x1, raw = values[0]
        position = (row_index, x0, x1)
        if position in positions:
            return None
        positions.add(position)
        footnote = spec.get("footnote_suffix", {}).get(printed_col)
        value = amount(raw.removesuffix(footnote) if footnote else raw)
        if value is None:
            return None
        resolved.append({"page": spec["page"], "source": source.get("kind", "pdf_bands"), "region_bbox": spec["bbox"],
                         "row": printed_row, "column": printed_col, "band_line": row_index,
                         "x_range": [x0, x1], "source_text": raw, "amount": value})
        if "y" in source:
            resolved[-1]["row_y"] = source["y"][row_index]
        if "row_windows" in source:
            resolved[-1]["row_y_range"] = source["row_windows"][row_index]
    return resolved


def pdf_operands(axes, profiles, bands):
    sources = {(page["page"], tuple(band["bbox"])): band for page in (bands or {}).get("pages", [])
               for band in page["bands"]}
    matches = [cells for spec in profiles if (band := sources.get((spec["page"], tuple(spec["bbox"]))))
               and (cells := band_operands(axes, spec, band))]
    return matches[0] if len(matches) == 1 else None


def native_regions(path, specs):
    if not specs:
        return {}
    with fitz.open(path) as pdf:
        pages = {page: pdf_rows(pdf[page - 1]) for page in {spec["page"] for spec in specs.values()}}
    return positioned_regions(pages, specs, "pdf_native_region")


def positioned_regions(pages, specs, kind):
    regions = {}
    for name, spec in specs.items():
        left, top, right, bottom = spec["bbox"]
        rows = [(y, [cell for cell in line if left <= cell[0] < cell[1] <= right])
                for y, line in pages.get(spec["page"], ()) if top <= y <= bottom]
        region = {"kind": kind}
        if windows := spec.get("row_windows"):
            region.update(lines=join_wrapped_rows(rows, windows, spec["row_label_end"]), row_windows=windows)
        else:
            region.update(lines=[line for _, line in rows], y=[y for y, _ in rows])
        regions[name] = region
    return regions


def join_wrapped_rows(rows, windows, label_end):
    """Read one logical row from each disjoint, reviewed band of baselines."""
    previous_end = -1
    result = []
    for top, bottom in windows:
        if not previous_end < top <= bottom:
            raise ValueError("原表换行行区间须按从上到下排列且不得重叠")
        previous_end = bottom
        cells = [cell for y, line in rows if top <= y <= bottom for cell in line]
        labels = [cell for cell in cells if cell[1] <= label_end]
        values = [cell for cell in cells if cell[0] >= label_end]
        if labels:
            values.insert(0, [min(cell[0] for cell in labels), max(cell[1] for cell in labels),
                              " ".join(cell[2] for cell in labels)])
        result.append(values)
    return result


def configured_plan(question, spec):
    plan = spec.get("plans", {}).get(id_key(question.id))
    if (plan is None or question.question_type != "thinking" or question.answer_format != "number"
            or plan["question"] != question.question):
        return None
    return plan


def image_operands(question, axes, document):
    operands = []
    for row, col in axes:
        probe = replace(question, question=f"请从 原表中提取：{row} 行 {col}。", question_type="extract")
        if not (cell := lookup(probe, document)) or (value := amount(cell["source_text"])) is None:
            return None
        operands.append({**cell, "amount": value})
    left, right = operands
    if any(left[k] != right[k] for k in ("page", "source")) or left["cell_bbox"] == right["cell_bbox"]:
        return None
    return operands


def calculate(operation, operands, decimals):
    formatted = [cell["amount"] for cell in operands]
    units = {text.endswith("%") for text in formatted}
    if len(formatted) < 2 or len(units) != 1 or (operation in {"乘积", "比例"} and True in units):
        return None
    terms = [f"({text.removesuffix('%')})" for text in formatted]
    if operation in {"差值", "比例"}:
        if len(terms) % 2:
            return None
        half = len(terms) // 2
        left, right = "+".join(terms[:half]), "+".join(terms[half:])
        if half > 1:
            left, right = f"({left})", f"({right})"
        expression = f"{left}/{right}*100" if operation == "比例" else f"{left}-{right}"
    else:
        expression = OPERATIONS[operation].join(terms)
    if operation == "平均值":
        expression = f"({expression})/{len(terms)}"
    try:
        value = apply_calculations("", [{"index": None, "expression": expression, "decimals": decimals, "suffix": ""}])
    except AnswerError:
        return None
    return value, expression


def calculation_rows(questions, files, image_ocr_dir, layout_path):
    encoded = layout_path.read_bytes()
    layout = json.loads(encoded)
    layout_sha = hashlib.sha256(encoded).hexdigest()
    documents = {}
    for question in questions:
        name = question.file_name
        spec = layout.get(name, {})
        is_pdf = Path(name).suffix.lower() == ".pdf"
        recipe = configured_plan(question, spec)
        plan = (recipe["operation"], recipe["axes"], recipe.get("decimals")) if recipe else calculation_plan(question)
        if plan is None or (is_pdf and not spec) or (not is_pdf and image_ocr_dir is None):
            continue
        if name not in documents:
            path = source_path(files, name)
            digest = file_hash(path)
            document = None
            regions = {}
            if is_pdf and spec["source_sha256"] == digest:
                document = Document(digest, (), pdf_bands=extract_bands(path) if spec.get("bands") else None)
                regions = native_regions(path, spec.get("native_regions", {}))
            elif not is_pdf and spec.get("source_sha256", digest) == digest:
                ocr = read_image_ocr(image_ocr_dir, digest, document_info(path)["pages"])
                if ocr:
                    document = Document(digest, (), image_ocr=ocr)
                    if image_specs := spec.get("image_regions"):
                        pages = {page["page"]: image_rows(page) for page in ocr["pages"]}
                        regions = positioned_regions(pages, image_specs, "image_ocr_region")
            if file_hash(path) != digest:
                raise ValueError(f"核对操作数期间源文件发生变化：{name}")
            documents[name] = document, regions
        document, regions = documents[name]
        if document is None:
            continue
        operation, axes, decimals = plan
        if recipe:
            region = recipe["region"]
            spec_key = "native_regions" if is_pdf else "image_regions"
            region_spec = spec[spec_key][region]
            operands = band_operands(axes, region_spec, regions[region])
        elif is_pdf:
            operands = pdf_operands(axes, spec.get("bands", []), document.pdf_bands)
        else:
            operands = image_operands(question, axes, document)
        if operands and (calculated := calculate(operation, operands, decimals)):
            value, expression = calculated
            evidence = {"kind": "original_operands", "source_sha256": document.sha256, "layout_sha256": layout_sha,
                        "operation": operation, "operands": operands, "expression": expression, "source_value": value}
            if check := (recipe or {}).get("check_total"):
                total = band_operands([check], region_spec, regions[region])
                if not total or Decimal(total[0]["amount"]) != Decimal(value):
                    continue
                evidence["printed_total"] = total[0]
            yield question, evidence


def verified_calculation_rows(baseline, questions, files, layout_path):
    # Only native PDF operands can skip a model request. Image OCR is useful for auditing.
    return {key: evidence for q, evidence in calculation_rows(questions, files, None, layout_path)
            if (before := baseline.get(key := id_key(q.id))) and Decimal(before) == Decimal(evidence["source_value"])}


def main(root, data, argv):
    from .pipeline import atomic_json
    from .round5 import answers, load_round

    parser = argparse.ArgumentParser(prog="calculation-source-audit", allow_abbrev=False)
    parser.add_argument("--submission", type=Path, required=True)
    args = parser.parse_args(argv)
    _, questions, _ = load_round(root, data)
    digest = file_hash(args.submission)
    submitted = answers(args.submission, questions)
    results = []
    for question, evidence in calculation_rows(questions, data / "files", root / "runs/offline/image_ocr",
                                               root / "configs/calculation_bands.json"):
        key = id_key(question.id)
        original = submitted[key]
        agrees = bool(original) and Decimal(original) == Decimal(evidence["source_value"])
        results.append({"id": key, "file": question.file_name, "question": question.question,
                        "submitted": original, "agrees": agrees, **evidence})
    if file_hash(args.submission) != digest:
        raise ValueError("计算复核期间提交文件发生变化")
    output = root / "runs/offline" / f"calculation_source_audit_{digest[:12]}.json"
    summary = {"resolved_questions": len(results), "counts": dict(Counter(r["operands"][0]["source"] for r in results)),
               "review_ids": [r["id"] for r in results if not r["agrees"]], "submission_sha256": digest,
               "api_requests": 0, "output": str(output)}
    atomic_json(output, {**summary, "results": results})
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0
