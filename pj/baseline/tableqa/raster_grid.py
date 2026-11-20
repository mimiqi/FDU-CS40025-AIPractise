"""Trace ruled image tables and audit answers with geometry and cached OCR."""

import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
from decimal import Decimal
import json
from pathlib import Path
import re
import sys
import unicodedata

from PIL import Image, ImageSequence
import pymupdf as fitz

from .cell_lookup import Box, intersect, orientations
from .documents import file_hash, source_path, visible_rgb
from .focused_context import main_table_value, midpoint
from .image_ocr import read_image_ocr
from .pdf_grid import lattice
from .pipeline import atomic_json
from .round5 import answers, load_round
from .schema import json_loads
from .visual_fields import FAMILIES
from .xlsxio import id_key


def trace_strokes(mask, cv2):
    height, width = mask.shape
    max_thickness = max(3, min(width, height) // 70)
    strokes = []
    for vertical, extent in ((False, width), (True, height)):
        length = max(13, extent // 26)
        gap = (1, 3) if vertical else (3, 1)
        shape = (1, length) if vertical else (length, 1)
        binary = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, gap))
        lines = cv2.morphologyEx(binary, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, shape))
        _, _, boxes, _ = cv2.connectedComponentsWithStats(lines, 8)
        for x, y, w, h, _ in boxes[1:].tolist():
            along, thickness = (h, w) if vertical else (w, h)
            if along < max(length, 7 * thickness) or thickness > max_thickness:
                continue
            if vertical:
                middle = x + (w - 1) / 2
                strokes.append(((middle, y), (middle, y + h - 1)))
            else:
                middle = y + (h - 1) / 2
                strokes.append(((x, middle), (x + w - 1, middle)))
    return strokes


def table_geometry(table, width, height):
    rows, cols = table.row_count, table.col_count
    grid = lattice(rows, cols, table.cells)
    if grid is None:
        return None
    left, top, right, bottom = table.bbox
    if (right - left) * (bottom - top) < .08 * width * height:
        return None
    axes = [[round(1000 * x / extent) for x in sorted({round(box[i], 2) for box in table.cells
                                                     if box is not None for i in indices})]
            for extent, indices in ((width, (0, 2)), (height, (1, 3)))]
    # Closely spaced parallel traces can be two sides of a thick or shaded border.
    if any(b - a < 7 for a, b in zip(axes[0], axes[0][1:])):
        return None
    return {"bbox": [axes[0][0], axes[1][0], axes[0][-1], axes[1][-1]],
            "row_count": rows, "col_count": cols, "x_edges": axes[0], "y_edges": axes[1], "merges": grid[1]}


def find_grids(mask, ocr, cv2):
    height, width = mask.shape
    strokes = trace_strokes(mask, cv2)
    if not 4 <= len(strokes) <= 600 or not ocr:
        return []
    snap = max(2, min(8, round(min(height, width) * .007)))
    with fitz.open() as document:
        page = document.new_page(width=width, height=height)
        shape = page.new_shape()
        for start, end in strokes:
            shape.draw_line(start, end)
        shape.finish(width=.3)
        shape.commit()
        # The vector finder drops tables without text. Mark OCR locations with a single glyph.
        # The marks are used only for presence, and detected text is assigned from the OCR cache.
        for x0, y0, x1, y1, _, _ in ocr:
            page.insert_text(((x0 + x1) * width / 2000, (y0 + y1) * height / 2000), "x", fontsize=2)
        tables = page.find_tables(strategy="lines_strict", snap_tolerance=snap, join_tolerance=snap,
                                  intersection_tolerance=1.3 * snap).tables
        return [grid for item in tables if (grid := table_geometry(item, width, height)) is not None]


def same_columns(first, second):
    return (first["col_count"] == second["col_count"]
            and all(abs(a - b) <= 12 for a, b in zip(first["x_edges"], second["x_edges"]))
            and all(abs(first["bbox"][i] - second["bbox"][i]) <= 20 for i in (1, 3)))


def same_rows(first, second):
    return (first["row_count"] == second["row_count"] and first["merges"] == second["merges"]
            and all(abs(a - b) <= 12 for a, b in zip(first["y_edges"], second["y_edges"]))
            and all(b - a >= 7 for a, b in zip(first["y_edges"], first["y_edges"][1:])))


def locate_text(grid, ocr):
    xs, ys = grid["x_edges"], grid["y_edges"]
    occupied = {}
    for r, c, height, width in grid["merges"]:
        for dy in range(height):
            for dx in range(width):
                occupied[r + dy, c + dx] = (r, c, height, width)
    assigned = defaultdict(list)
    for x0, y0, x1, y1, text, confidence in ocr:
        c = bisect_right(xs, (x0 + x1) / 2) - 1
        r = bisect_right(ys, (y0 + y1) / 2) - 1
        if not (0 <= r < grid["row_count"] and 0 <= c < grid["col_count"]):
            continue
        r, c, height, width = occupied.get((r, c), (r, c, 1, 1))
        overlap = (min(x1, xs[c + width]) - max(x0, xs[c])) * (min(y1, ys[r + height]) - max(y0, ys[r]))
        if overlap >= .90 * (x1 - x0) * (y1 - y0):
            assigned[r, c, height, width].append([x0, y0, x1, y1, text, confidence])
    return [{"row": r, "col": c, "rowspan": h, "colspan": w, "ocr": pieces}
            for (r, c, h, w), pieces in sorted(assigned.items())]


def stable_grids(frame, ocr, cv2, np):
    gray = visible_rgb(frame).convert("L")
    gray.thumbnail((1500, 1500), Image.Resampling.LANCZOS)
    gray = np.array(gray)
    text = [box for box in ocr if box[5] >= .87]
    if min(gray.shape) < 31 or len(text) < 4:
        return []
    adaptive = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 31, 8)
    dark = cv2.threshold(gray, 185, 255, cv2.THRESH_BINARY_INV)[1]
    first, second = find_grids(adaptive, text, cv2), find_grids(dark, text, cv2)
    candidates = []
    for grid in first:
        matches = [other for other in second if same_columns(grid, other)]
        if len(matches) != 1:
            continue
        cells = locate_text(grid, text)
        if min(len({cell[axis] for cell in cells}) for axis in ("row", "col")) >= 2:
            candidates.append({**grid, "row_and_merge_agreement": same_rows(grid, matches[0]), "cells": cells})
    return candidates


def proposed_answer(question, grid):
    if FAMILIES.get(question.question) == "column_count":
        return "column_count", grid["col_count"]
    if not grid["row_and_merge_agreement"]:
        return None
    if question.question_type == "structure":
        return "structure_dimensions", [grid["row_count"], grid["col_count"]]
    axes = orientations(question) if question.answer_format == "number" else ()
    if axes:
        boxes, headings = [], []
        for cell in grid["cells"]:
            row, col = cell["row"], cell["col"]
            bounds = (col, 2 * row, col + cell["colspan"], 2 * (row + cell["rowspan"]) - 1)
            pieces = [part[4] for part in sorted(cell["ocr"], key=lambda part: (part[1], part[0]))]
            label = " ".join(pieces)
            boxes.append(Box(*bounds, label))
            short_label = re.sub(r"\s*\([A-Z](?:\s*=.+)?\)$", "", label)
            aliases = {*pieces, short_label} - {label, ""}
            headings.extend(Box(*bounds, heading) for heading in sorted(aliases))
        values = list(intersect(axes, boxes, headings))
        if len(values) == 1:
            result = values[0]
            x0, y0, x1, y1 = result["cell_bbox"]
            result["cell_bbox"] = [grid["x_edges"][x0], grid["y_edges"][y0 // 2],
                                   grid["x_edges"][x1], grid["y_edges"][(y1 + 1) // 2]]
            return "numeric_intersection", result
    return None


def reviewed_main_table(spec, source_hash, ocr, grids=()):
    if not spec or spec["source_sha256"] != source_hash or ocr is None:
        return None
    page = next((page for page in ocr["pages"] if page["page"] == spec["page"]), None)
    if page is None:
        return None
    left, top, right, bottom = spec["bbox"]
    if not (0 <= left < right <= 1000 and 0 <= top < bottom <= 1000):
        raise ValueError("主表区域超出原图")
    region = {"page": spec["page"], "bbox": spec["bbox"], "col_count": spec["col_count"], "scope": spec["scope"]}
    if edges := spec.get("column_edges"):
        if (edges[0] != left or edges[-1] != right or len(edges) != spec["col_count"] + 1
                or any(a >= b for a, b in zip(edges, edges[1:]))):
            raise ValueError("主表局部列边界无效")
        boxes = [box for box in page["boxes"] if box[5] >= .90 and top <= midpoint(box, 1) <= bottom]
        columns = [{"x_range": [a, b], "ocr": [box for box in boxes if a <= box[0] < box[2] <= b]}
                   for a, b in zip(edges, edges[1:])]
        if spec.get("require_raster_grid"):
            expected = {"col_count": spec["col_count"], "bbox": spec["bbox"], "x_edges": edges}
            candidates = [grid for grid in grids if grid["page"] == spec["page"] and same_columns(grid, expected)]
            if len(candidates) != 1:
                return None
            region["raster_geometry"] = {k: candidates[0][k] for k in ("bbox", "x_edges", "y_edges")}
        elif not all(c["ocr"] for c in columns):
            return None
        region["column_evidence"] = columns
        for side, header in spec.get("edge_headers", {}).items():
            x0, y0, x1, y1 = header["bbox"]
            if side not in {"left", "right"} or not (left <= x0 < x1 <= right and top <= y0 < y1 <= bottom):
                raise ValueError("边缘表头超出已核对的主表区域")
            hits = [box for box in boxes if x0 <= box[0] < box[2] <= x1 and y0 <= box[1] < box[3] <= y1]
            hits.sort(key=lambda box: (midpoint(box, 1), box[0]))
            observed = unicodedata.normalize("NFKC", "".join(box[4] for box in hits))
            expected = unicodedata.normalize("NFKC", header["text"])
            if hits and "".join(observed.split()) == "".join(expected.split()):
                parts = {"ocr": hits[0]} if len(hits) == 1 else {"ocr_parts": hits}
                region.setdefault("edge_headers", {})[side] = {"text": header["text"], **parts}
        return region

    (left_top, left_bottom), (right_top, right_bottom) = spec["header_y_at_edges"]
    if not (top <= left_top < left_bottom <= bottom and top <= right_top < right_bottom <= bottom):
        raise ValueError("主表区域或倾斜表头范围超出原图")
    headers = []
    for box in page["boxes"]:
        x, y = midpoint(box, 0), midpoint(box, 1)
        if not left <= x <= right or box[5] < .90:
            continue
        fraction = (x - left) / (right - left)
        y0 = left_top + (right_top - left_top) * fraction
        y1 = left_bottom + (right_bottom - left_bottom) * fraction
        if y0 <= y <= y1:
            headers.append(box)
    headers.sort(key=lambda box: box[0])
    if len(headers) != spec["col_count"] or any(a[2] > b[0] for a, b in zip(headers, headers[1:])):
        return None
    return {**region, "headers_left_to_right": headers}


def agrees(kind, candidate, submitted):
    if not submitted:
        return False
    if kind == "structure_dimensions":
        structure = json_loads(submitted)
        return candidate == [structure["row_count"], structure["col_count"]]
    if kind in {"left_header", "right_header"}:
        return submitted.strip() == candidate.strip()
    expected = candidate if kind == "column_count" else candidate["value"]
    return Decimal(submitted) == Decimal(expected)


def main(root, data, argv):
    parser = argparse.ArgumentParser(prog="image-grid-audit", allow_abbrev=False)
    parser.add_argument("--submission", type=Path, default=root / "runs/candidate_74_10_replay_field_audit/submission.xlsx")
    parser.add_argument("--package-dir", type=Path, default=root / "runs/offline/ocr_probe_packages")
    args = parser.parse_args(argv)
    if args.package_dir.is_dir():
        sys.path.insert(0, str(args.package_dir.resolve()))
    try:
        import cv2
        import numpy as np
    except ImportError as exc:
        raise ValueError("需要本地 image-ocr-prepare 使用的 OpenCV 和 NumPy") from exc
    fitz.no_recommend_layout()
    _, questions, _ = load_round(root, data)
    submitted = answers(args.submission, questions)
    region_path = root / "configs/main_table_regions.json"
    regions = json.loads(region_path.read_bytes()) if region_path.is_file() else {}
    by_document = defaultdict(list)
    for q in questions:
        if Path(q.file_name).suffix.lower() != ".pdf":
            by_document[q.file_name].append(q)
    docs, checks = {}, []
    for name, selected in by_document.items():
        source = source_path(data / "files", name)
        source_hash = file_hash(source)
        with Image.open(source) as image:
            ocr = read_image_ocr(root / "runs/offline/image_ocr", source_hash, getattr(image, "n_frames", 1))
            pages = [] if ocr is None else [
                {"page": index, **grid} for index, (frame, evidence) in enumerate(zip(ImageSequence.Iterator(image), ocr["pages"]), 1)
                for grid in stable_grids(frame, evidence["boxes"], cv2, np)]
        docs[name] = {"source_sha256": source_hash, "ocr_available": ocr is not None, "stable_grids": pages}
        main_table = reviewed_main_table(regions.get(name), source_hash, ocr, pages)
        if file_hash(source) != source_hash:
            raise ValueError(f"网格核对期间源图发生变化：{name}")
        if main_table:
            docs[name]["reviewed_main_table"] = main_table
        for question in selected:
            proposal = main_table_value(question, main_table)
            if proposal is None and len(pages) == 1:
                proposal = proposed_answer(question, pages[0])
            if proposal is not None:
                kind, candidate = proposal
                key = id_key(question.id)
                checks.append({"id": key, "file": name, "question": question.question, "kind": kind,
                               "candidate": candidate, "submitted": submitted[key],
                               "geometry_agreement": agrees(kind, candidate, submitted[key])})
    path = root / "runs/offline/raster_grid_audit.json"
    mismatches = [item["id"] for item in checks if not item["geometry_agreement"]]
    report = {"submission_sha256": file_hash(args.submission), "api_requests": 0,
              "documents_scanned": len(docs), "documents_with_stable_grids": sum(bool(x["stable_grids"]) for x in docs.values()),
              "documents_with_reviewed_main_table": sum("reviewed_main_table" in x for x in docs.values()),
              "checks": dict(Counter(x["kind"] for x in checks)), "mismatch_ids": mismatches,
              "report": str(path)}
    atomic_json(path, {**report, "documents": docs, "comparisons": checks})
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0
