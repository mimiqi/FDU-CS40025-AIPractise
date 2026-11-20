"""Read visible numbers from a ruled PDF whose embedded text is unusable."""

import argparse
from decimal import Decimal
import json
from pathlib import Path
import re
import sys
import unicodedata

import pymupdf as fitz
from PIL import Image, ImageOps

from .documents import file_hash, source_path
from .pdf_grid import extract_grids


SCALE = 3.2
MIN_CONFIDENCE = .90
NUMBER = r"\d+(?:\.\d+)?"
RANGE = re.compile(rf"({NUMBER})\s*[~–—-]\s*({NUMBER})")


def amount_interval(text):
    if text is None:
        return None
    normalized = unicodedata.normalize("NFKC", text).strip()
    normalized = re.sub(r"(?<=\.\d{3})\s+(?=\d\b)", "", normalized)
    if bounds := RANGE.fullmatch(normalized):
        low, high = map(Decimal, bounds.groups())
        return (low, high) if low <= high else None
    if scalar := re.fullmatch(rf"(≤|<=)?\s*({NUMBER})", normalized):
        value = Decimal(scalar[2])
        return (Decimal(0) if scalar[1] else value, value)
    return None


def read_cell(crop, recognize, to_bgr):
    gray = crop.convert("L")
    mask = gray.point(lambda px: 255 if px < 185 else 0)
    w, h = mask.size
    pixels = mask.load()
    border = [x for x in range(w) if sum(bool(pixels[x, y]) for y in range(h)) >= .60 * h]
    left = max((x + 1 for x in border if x < .20 * w), default=0)
    right = min((x for x in border if x >= .80 * w), default=w)
    gray = gray.crop((left, 0, right, h))
    ink = mask.crop((left, 0, right, h)).getbbox()
    if ink is None:
        return {"text": "", "method": "blank"}
    x0, y0, x1, y1 = ink
    if y1 - y0 <= 2 and 6 <= x1 - x0 <= gray.width * .45 and abs((x0 + x1) / 2 - gray.width / 2) <= gray.width * .20:
        return {"text": "—", "method": "horizontal_dash"}
    visible = ImageOps.expand(gray.crop(ink), 2, fill=255)
    visible = visible.resize((visible.width * 3, visible.height * 3), Image.Resampling.LANCZOS).convert("RGB")
    hits, _ = recognize(to_bgr(visible), use_det=False, use_cls=False, use_rec=True)
    if not hits or len(hits) != 1:
        return {"text": None, "method": "unresolved"}
    text, score = hits[0]
    return {"text": text.strip() if score >= MIN_CONFIDENCE else None,
            "raw_text": text, "confidence": round(float(score), 4), "method": "cell_ocr"}


def extract_cells(path, config, recognize, to_bgr):
    grids = extract_grids(path, include_cell_edges=True)
    candidates = [(page, table) for page in (grids or {}).get("pages", []) if page["page"] == config["page"]
                  for table in page["tables"] if table["bbox"] == config["bbox"]
                  and (table["row_count"], table["col_count"]) == (config["row_count"], config["col_count"])]
    if len(candidates) != 1:
        raise ValueError("未定位到唯一的原表矢量网格")
    geometry, table = candidates[0]
    xs, ys = table["upright_x_edges"], table["upright_y_edges"]
    merged = {(r, c) for top, left, height, width in table["merges"]
              for r in range(top, top + height) for c in range(left, left + width)}
    first, stop = config["data_rows"]
    if not 0 <= first < stop <= table["row_count"]:
        raise ValueError("数据行范围超出表格")
    with fitz.open(path) as pdf:
        page = pdf[config["page"] - 1]
        page.set_rotation((page.rotation + geometry["rotate_clockwise"]) % 360)
        pix = page.get_pixmap(matrix=fitz.Matrix(SCALE, SCALE), colorspace=fitz.csRGB, alpha=False)
        rgb = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    rows = []
    for row in range(first, stop):
        fields = {}
        for label, col in config["columns"].items():
            if not 0 <= col < table["col_count"] or (row, col) in merged:
                raise ValueError(f"配置单元格越界或落在合并范围：{row},{col}")
            bounds = [xs[col], ys[row], xs[col + 1], ys[row + 1]]
            left, top, right, bottom = (round(x * SCALE) for x in bounds)
            if right - left <= 8 or bottom - top <= 8:
                raise ValueError("单元格过窄，无法去除边框后识别")
            crop = rgb.crop((left + 4, top + 4, right - 4, bottom - 4))
            fields[label] = {"column": col, "upright_bbox_points": bounds, **read_cell(crop, recognize, to_bgr)}
        rows.append({"row": row, "cells": fields})
    return rows, geometry["rotate_clockwise"]


def threshold_counts(grades, values, threshold):
    possible, definite = [], []
    for grade, text in zip(grades, values):
        if text == "—":
            continue
        span = amount_interval(text)
        if span is None:
            return None
        low, high = span
        if high > threshold:
            possible.append(grade)
        if low > threshold:
            definite.append(grade)
    return {"threshold": str(threshold), "lower_bound_above": definite, "upper_bound_above": possible}


def threshold_check(interpretations):
    if interpretations is None:
        return {"value": None, "interpretations": None}
    lower = len(interpretations["lower_bound_above"])
    upper = len(interpretations["upper_bound_above"])
    return {"value": str(lower) if lower == upper else None,
            "possible_counts": [str(n) for n in range(lower, upper + 1)], "interpretations": interpretations}


def check_status(check, submitted):
    before = unicodedata.normalize("NFKC", submitted).strip()
    if (value := check["value"]) is not None:
        return "agrees" if unicodedata.normalize("NFKC", value) == before else "differs"
    if (possibilities := check.get("possible_counts")) and before not in possibilities:
        return "outside_possible_counts"
    return "review_interpretation" if check.get("interpretations") or check.get("rule") else "source_incomplete"


def describe_checks(rows, config):
    values = {label: [r["cells"][label]["text"] for r in rows] for label in config["columns"]}
    grades = [match[1] if text and (match := re.fullmatch(r'(TB\d{1,2})[*"′]?', text)) else None
              for text in values["grade"]]
    first = config["first_grade"]
    if grades != [f"TB{i}" for i in range(first, first + len(rows))]:
        return {}, "牌号未按原表顺序完整识别"
    al = values["Al"]
    fe, impurity_fe = (values[k][grades.index("TB6")] for k in ("main_Fe", "impurity_Fe"))
    zr = threshold_counts(grades, values["Zr"], Decimal("1.5"))
    mo = threshold_counts(grades, values["Mo"], Decimal("0.5"))
    checks = {"700": {"value": str(len(grades)), "grades": grades},
              "701": {"value": fe if amount_interval(fe) else None, "impurity_Fe": impurity_fe},
              "703": threshold_check(zr),
              "704": {"value": " ".join(al) if all(v == "—" or amount_interval(v) for v in al) else None},
              "705": threshold_check(mo)}
    caps, element_limits = {}, {}
    labels = ("impurity_Fe", "impurity_C", "impurity_N", "impurity_H", "impurity_O", "other_impurities_total")
    for i, grade in enumerate(grades):
        limits = {label: amount_interval(values[label][i]) for label in labels if values[label][i] != "—"}
        if limits and all(limits.values()):
            caps[grade] = sum(interval[1] for interval in limits.values())
            element_limits.update({(grade, label): interval[1] for label, interval in limits.items()
                                   if label != "other_impurities_total"})
    if len(caps) == len(grades):
        maximum = max(caps.values())
        checks["702"] = {"value": None, "rule": "按各杂质限值及其他杂质总和相加，结果是限值之和",
                         "max_limit_sum_grades": [g for g, cap in caps.items() if cap == maximum],
                         "limit_sums": {g: str(cap) for g, cap in caps.items()}}
        if element_limits:
            largest = max(element_limits.values())
            checks["702"]["largest_single_element_limits"] = [
                {"grade": g, "column": label, "upper_limit": str(cap)}
                for (g, label), cap in element_limits.items() if cap == largest]
    return checks, None


def main(root, data, argv):
    from .pipeline import atomic_json
    from .round5 import answers, load_round

    parser = argparse.ArgumentParser(prog="material-cell-audit", allow_abbrev=False)
    parser.add_argument("--submission", type=Path, required=True)
    parser.add_argument("--package-dir", type=Path, default=root / "runs/offline/ocr_probe_packages")
    args = parser.parse_args(argv)
    if args.package_dir.is_dir():
        sys.path.insert(0, str(args.package_dir.resolve()))
    try:
        import numpy as np
        from rapidocr_onnxruntime import RapidOCR
    except ImportError as exc:
        raise ValueError("需要 image-ocr-prepare 使用的本地 RapidOCR 环境") from exc
    config_path = root / "configs/material_grid_ocr.json"
    config = json.loads(config_path.read_bytes())
    _, questions, _ = load_round(root, data)
    source = source_path(data / "files", config["file"])
    digest = file_hash(source)
    submission_digest = file_hash(args.submission)
    submitted = answers(args.submission, questions)
    if digest != config["source_sha256"]:
        raise ValueError("材料表的源 PDF 与配置指纹不一致")
    recognize = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1)
    rows, rotation = extract_cells(source, config, recognize, lambda image: np.asarray(image)[:, :, ::-1].copy())
    checks, error = describe_checks(rows, config)
    for key, check in checks.items():
        q = next(q for q in questions if str(q.id) == key)
        if q.file_name != config["file"]:
            raise ValueError(f"材料表题 {key} 与源 PDF 不一致")
        before = submitted[key]
        status = check_status(check, before)
        check.update(question=q.question, submitted=before, status=status)
    if file_hash(source) != digest or file_hash(args.submission) != submission_digest:
        raise ValueError("材料表核对期间源文件发生变化")
    output = root / "runs/offline" / f"material_cell_audit_{submission_digest[:12]}.json"
    summary = {"source_sha256": digest, "submission_sha256": submission_digest, "page": config["page"],
               "rotate_clockwise": rotation, "data_rows": len(rows), "cropped_cells": sum(len(r["cells"]) for r in rows),
               "unresolved_cells": sum(c["text"] is None for r in rows for c in r["cells"].values()),
               "checks": checks, "error": error, "api_requests": 0, "output": str(output)}
    if error is None and summary["unresolved_cells"] == 0:
        cache = root / "runs/offline/image_ocr/pdf_cells" / f"{digest}.json"
        columns = config["columns"]
        atomic_json(cache, {"source_sha256": digest, "page": config["page"], "bbox": config["bbox"],
                            "row_count": config["row_count"], "col_count": config["col_count"],
                            "columns": list(columns.items()), "rows": [{"row": line["row"], "text": [
                                line["cells"][name]["text"] for name in columns]} for line in rows]})
        summary["cell_ocr_cache"] = str(cache)
    atomic_json(output, {**summary, "layout_sha256": file_hash(config_path), "rows": rows})
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 2 if error else 0
