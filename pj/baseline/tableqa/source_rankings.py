"""Verify rankings within reviewed table regions, including ties and partial OCR."""

import argparse
from collections import Counter
from decimal import Decimal
import json
from pathlib import Path

import pymupdf as fitz

from .disagreement import comparison_key
from .documents import document_info, file_hash, source_path
from .image_ocr import ocr_summary, read_image_ocr
from .pipeline import atomic_json
from .round5 import answers, load_round
from .schema import compact_json, json_loads
from .xlsxio import id_key
from .year_cells import amount, image_rows, pdf_rows


def lane(fields, bounds):
    return [cell for cell in fields if bounds[0] <= cell[0] < cell[1] <= bounds[1]]


def operands(rows, spec):
    top, bottom = spec["y"]
    label_span, metric_span = spec.get("label"), spec["metric"]
    label_filter = spec.get("labels")
    output_span = spec.get("related")
    column_labels = spec.get("column_labels")
    if column_labels is not None and (
            not spec.get("across_row") or not isinstance(column_labels, list) or
            len(column_labels) != spec["expected_count"] or
            not all(isinstance(label, str) and label.strip() for label in column_labels) or
            len(set(column_labels)) != len(column_labels)):
        raise ValueError("横向排序的列名必须与已核对的各列一一对应")
    selected = []
    for y, fields in rows:
        if not top <= y <= bottom:
            continue
        metrics = lane(fields, metric_span)
        if not metrics:
            continue
        labels = lane(fields, label_span) if label_span else []
        if label_filter and (len(labels) != 1 or labels[0][2] not in label_filter):
            continue
        if label_span and len(labels) != 1:
            return None
        if not spec.get("across_row") and len(metrics) != 1:
            return None
        if column_labels is not None and len(metrics) != len(column_labels):
            return None
        related = lane(fields, output_span) if output_span else []
        if output_span and (len(related) != 1 or amount(related[0][2]) is None):
            return None
        for index, cell in enumerate(sorted(metrics)):
            if (raw := amount(cell[2])) is None:
                return None
            name = labels[0][2] if labels else None
            if column_labels is not None:
                name = column_labels[index]
            selected.append({"label": spec.get("aliases", {}).get(name, name),
                             "y": y, "metric_cell": cell, "amount": raw,
                             **({"related_cell": related[0]} if related else {})})
    if len(selected) != spec["expected_count"] or len({c["amount"].endswith("%") for c in selected}) != 1:
        return None
    if label_span and not spec.get("across_row") and len({c["label"] for c in selected}) != len(selected):
        return None
    return selected


def rank(cells, spec, answer_format):
    values = [Decimal(cell["amount"].removesuffix("%")) for cell in cells]
    operation = spec["operation"]
    if operation == "below":
        indexes = [i for i, value in enumerate(values) if value < Decimal(spec["threshold"])]
    elif operation == "range":
        low, high = min(values), max(values)
        indexes = [i for i, value in enumerate(values) if value in (low, high)]
        return format(high - low, "f"), indexes
    elif operation in {"min", "max"}:
        extremum = min(values) if operation == "min" else max(values)
        indexes = [i for i, value in enumerate(values) if value == extremum]
        if spec["return"] == "metric":
            return format(extremum, "f"), indexes
    else:
        raise ValueError(f"不支持的原表排序规则：{operation}")
    if spec["return"] == "related" and len(indexes) == 1:
        return amount(cells[indexes[0]]["related_cell"][2]).removesuffix("%"), indexes
    if spec["return"] == "label":
        labels = [cells[i]["label"] for i in indexes]
        if answer_format == "json_array":
            return compact_json(labels), indexes
        if len(labels) == 1:
            return labels[0], indexes
    return None, indexes


def page_rows(path, page_number, digest, image_ocr_dir):
    if path.suffix.lower() == ".pdf":
        with fitz.open(path) as pdf:
            return pdf_rows(pdf[page_number - 1]), {"kind": "pdf_native"}
    evidence = read_image_ocr(image_ocr_dir, digest, document_info(path)["pages"])
    if evidence:
        page = next((page for page in evidence["pages"] if page["page"] == page_number), None)
        if page:
            return image_rows(page), {"kind": "image_ocr", "ocr_sha256": ocr_summary(evidence)["sha256"]}
    return [], {"kind": "image_ocr"}


def review_rankings(questions, files, submitted, profiles, image_ocr_dir):
    pages = {}
    for q in questions:
        key = id_key(q.id)
        if (spec := profiles.get(key)) is None:
            continue
        if (spec["file"] != q.file_name or spec["question"] != q.question
                or q.question_type != "thinking" or spec["answer_format"] != q.answer_format):
            raise ValueError(f"第 {key} 题的原表排序配置与题干不一致")
        source = source_path(files, q.file_name)
        digest = spec["source_sha256"]
        page_key = source, spec["page"], digest
        if page_key not in pages:
            if file_hash(source) != digest:
                raise ValueError(f"第 {key} 题的原表指纹与排序配置不一致")
            pages[page_key] = page_rows(source, spec["page"], digest, image_ocr_dir)
            if file_hash(source) != digest:
                raise ValueError(f"第 {key} 题的原表在复核期间发生变化")
        rows, origin = pages[page_key]
        info = {"id": key, "file": q.file_name, "question": q.question, "submitted": submitted[key],
                "source_sha256": digest, "page": spec["page"], "operation": spec["operation"], **origin}
        found = operands(rows, spec)
        if not found:
            yield {**info, "status": "incomplete_source"}
            continue
        value, indexes = rank(found, spec, q.answer_format)
        if value is None:
            status = "multiple_results" if len(indexes) > 1 else "no_result"
        else:
            status = "agrees" if comparison_key(value, q) == comparison_key(submitted[key], q) else "review_needed"
        yield {**info, "status": status, "source_answer": value, "matched_indexes": indexes, "operands": found}


def main(root, data, argv):
    parser = argparse.ArgumentParser(prog="ranking-source-audit", allow_abbrev=False)
    parser.add_argument("--submission", required=True, type=Path)
    args = parser.parse_args(argv)
    _, questions, _ = load_round(root, data)
    layout = root / "configs/ranking_regions.json"
    layout_sha = file_hash(layout)
    profiles = json_loads(layout.read_text(encoding="utf-8"))
    digest = file_hash(args.submission)
    submitted = answers(args.submission, questions)
    results = list(review_rankings(questions, data / "files", submitted, profiles, root / "runs/offline/image_ocr"))
    if {row["id"] for row in results} != profiles.keys():
        raise ValueError("排序配置包含未知题号")
    if file_hash(args.submission) != digest or file_hash(layout) != layout_sha:
        raise ValueError("原表排序复核期间工作簿或配置发生变化")
    output = root / "runs/offline" / f"ranking_source_audit_{digest[:12]}.json"
    summary = {"checked_questions": len(results), "counts": dict(Counter(row["status"] for row in results)),
               "review_ids": [r["id"] for r in results if r["status"] != "agrees"], "submission_sha256": digest,
               "layout_sha256": layout_sha, "api_requests": 0, "report": str(output)}
    atomic_json(output, {**summary, "results": results})
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0
