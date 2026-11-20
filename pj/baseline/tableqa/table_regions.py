"""Locate source table regions before extracting a value or counting rows."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import re
import unicodedata

import pymupdf as fitz

from .documents import document_info
from .focused_context import main_table_for_source, raster_for_source, text_key
from .image_ocr import read_image_ocr
from .pdf_bands import extract_bands
from .pdf_grid import extract_grids, original_bbox
from .structure import chinese_number
from .visual_fields import FAMILIES


CAPTION = re.compile(r"(?:\b(Table|Figure|Fig\.?)\s+|([表图])\s*)"
                     r"(\d+|[IVXLCDM]+)(?![A-Za-z0-9])(?:\s*[-–—至到]\s*(\d+))?"
                     r"(?:\s*\((续|continued)\))?", re.I)
PAGE = re.compile(r"第\s*([0-9一二三四五六七八九十]+)\s*页")
ORDINAL = re.compile(r"第\s*([0-9一二三四五六七八九十]+)\s*(?:张表|个表格)")
SIDE = re.compile(r"(?:第\s*[0-9一二三四五六七八九十]+\s*页)?([左右])侧(?:竖排)?(?:表|图)")
SUBSECTION = re.compile(r"\b(?:Subtotal|TOTAL|summary)\b|其中|小计|汇总|合计|(?:Before|After)\s+(?:Perturb|ALL)", re.I)
COUNT = re.compile(r"多少(?:个|项|行|列|张)|几(?:个|项|行|列|张)|列数|数量|一共|统计")
EXCLUDE = re.compile(r"(?:不含|不包括|不计入|排除)([^。；;]+)")


def normalized(text):
    return unicodedata.normalize("NFKC", text)


def caption_id(match):
    label = match[1] or match[2]
    return ("table" if label.casefold() in {"table", "表"} else "figure") + ":" + match[3].upper()


def query_scope(question):
    """Treat quoted document context and the requested field as separate constraints."""
    text = normalized(question.question)
    wrapper = re.match(r"^请从\s*.+?[“\"]([^”\"]+)[”\"]中提取\s*:\s*(.+)$", text)
    locator, request = wrapper.groups() if wrapper else ("", text)
    requested = list(CAPTION.finditer(request))
    context = [*CAPTION.finditer(locator), *CAPTION.finditer(normalized(question.table_hint))]
    selectors = requested or context
    ids = sorted({caption_id(match) for match in selectors if not match[4]})
    # Multiple explicit table references may ask for a comparison or a whole page.
    ambiguous = len(ids) > 1 or (bool(selectors) and any(match[4] for match in selectors))
    pages = sorted({chinese_number(match[1]) for match in PAGE.finditer(request)})
    ordinals = {chinese_number(match[1]) for match in ORDINAL.finditer(request + " " + locator)}
    sides = {match[1] for match in SIDE.finditer(request)}
    family = FAMILIES.get(question.question)
    return {
        "request": request, "kind": family or ("count" if COUNT.search(request) else "read"),
        "caption": ids[0] if len(ids) == 1 and not ambiguous else None,
        "continued": bool(selectors) and all(match[5] for match in selectors),
        "caption_comparison_or_range": ambiguous,
        "pages": pages, "side": next(iter(sides)) if len(sides) == 1 else None,
        "ordinal": next(iter(ordinals)) if len(ordinals) == 1 else None,
        "includes": list(dict.fromkeys(match[0] for match in SUBSECTION.finditer(request))),
        "excludes": [value.strip(" .") for value in EXCLUDE.findall(request)],
    }


def box_area(box):
    return (box[2] - box[0]) * (box[3] - box[1])


def coverage(inner, outer):
    width = max(0, min(inner[2], outer[2]) - max(inner[0], outer[0]))
    height = max(0, min(inner[3], outer[3]) - max(inner[1], outer[1]))
    return width * height / box_area(inner) if box_area(inner) else 0


def upright_box(box, turn):
    left, top, right, bottom = box
    return {0: box, 90: [1000 - bottom, left, 1000 - top, right],
            180: [1000 - right, 1000 - bottom, 1000 - left, 1000 - top],
            270: [top, 1000 - right, bottom, 1000 - left]}[turn]


def pdf_captions(path):
    captions = []
    embedded = defaultdict(list)
    with fitz.open(path) as pdf:
        for page in pdf:
            matrix = page.rotation_matrix
            for block in page.get_text("dict", flags=fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES)["blocks"]:
                for line in block.get("lines", []):
                    text = normalized("".join(span["text"] for span in line["spans"]).strip())
                    match = CAPTION.match(text)
                    # A caption label can share a baseline with prose in a separate column.
                    if match and not match[4] and (box := original_bbox(line["bbox"], matrix, page.rect)):
                        captions.append({"id": caption_id(match), "text": text, "continued": bool(match[5]),
                                         "page": page.number + 1, "bbox": box})
            for item in page.get_image_info():
                bbox = original_bbox(item["bbox"], matrix, page.rect)
                if bbox and 15_000 <= box_area(bbox) < 850_000:
                    embedded[page.number + 1].append(bbox)
    return captions, embedded


def caption_gap(region, caption):
    if region["page"] != caption["page"]:
        return None
    rotation = region.get("rotate_clockwise", 0)
    left, top, right, bottom = upright_box(region["bbox"], rotation)
    x0, y0, x1, y1 = upright_box(caption["bbox"], rotation)
    overlap = min(right, x1) - max(left, x0)
    if overlap < min(right - left, x1 - x0) * .35:
        return None
    if -8 <= top - y1 <= 115:
        return max(0, top - y1)
    # Some papers place the caption beneath the table.
    if -5 <= y0 - bottom <= 40:
        return max(0, y0 - bottom) + 30
    return None


def catalog(path, digest, raster_index, *, ocr_dir=None):
    """Keep bbox coordinates in the original rendered page, including sideways tables."""
    regions = []

    def add(page, box, origin, angle=0, columns=None):
        if not box_area(box):
            return
        if any(item["page"] == page
               and min(coverage(box, item["bbox"]), coverage(item["bbox"], box)) >= .83 for item in regions):
            return
        regions.append({"page": page, "bbox": box, "origin": origin, "rotate_clockwise": angle,
                        "column_count": columns})

    captions = []
    if path.suffix.casefold() == ".pdf":
        captions, embedded = pdf_captions(path)
        for page in (extract_grids(path) or {}).get("pages", []):
            for table in page["tables"]:
                add(page["page"], table["bbox"], "pdf_grid", page["rotate_clockwise"], table["col_count"])
        for page in (extract_bands(path, minimum_numeric_rows=2, minimum_numeric_columns=2) or {}).get("pages", []):
            for band in page["bands"]:
                add(page["page"], band["bbox"], "pdf_rule_band", band["rotate_clockwise"])
        for page, boxes in embedded.items():
            for box in boxes:
                if any(cap["page"] == page and cap["id"].startswith("figure:")
                       and caption_gap({"page": page, "bbox": box}, cap) is not None for cap in captions):
                    add(page, box, "captioned_pdf_figure")
    else:
        main = main_table_for_source(raster_index, path.name, digest)
        if main is not None:
            add(main["page"], main["bbox"], "reviewed_raster_region", columns=main["col_count"])
        for grid in raster_for_source(raster_index, path.name, digest):
            add(grid["page"], grid["bbox"], "raster_grid", columns=grid["col_count"])
        if regions and ocr_dir is not None:
            ocr = read_image_ocr(ocr_dir, digest, document_info(path)["pages"])
            for region in regions:
                left, top, right, _ = region["bbox"]
                region["above"] = [
                    box for page in (ocr or {}).get("pages", []) if page["page"] == region["page"]
                    for box in page["boxes"] if box[5] >= .86 and left - 20 <= box[0]
                    and box[2] <= right + 20 and -2 <= top - box[3] <= 70
                ]
    regions.sort(key=lambda row: (row["page"], row["bbox"][1], row["bbox"][0]))
    for index, region in enumerate(regions, 1):
        region["id"] = f"r{index}"
        nearby = sorted((gap, n) for n, cap in enumerate(captions)
                        if (gap := caption_gap(region, cap)) is not None)
        # Leave tied captions unresolved. Retain labels as data for the model scout.
        region["caption"] = captions[nearby[0][1]] if nearby and (len(nearby) == 1 or nearby[1][0] - nearby[0][0] > 7) else None
    return {"regions": regions, "captions": captions}


def raster_title_match(regions, hint):
    wanted = text_key(hint)
    if len(wanted) < 5:
        return None
    found = []
    for region in regions:
        if region["origin"] != "raster_grid":
            continue
        matches = [box for box in region.get("above", []) if text_key(box[4]).endswith(wanted)
                   and len(text_key(box[4])) - len(wanted) <= 4]
        if len(matches) == 1:
            found.append(region | {"title_ocr": matches[0]})
    return found[0] if len(found) == 1 else None


def plan_scope(question, inventory, page_count):
    query = query_scope(question)
    pages = query["pages"]
    result = {"query": query, "regions": [], "page_count": page_count}
    if any(page is None or not 1 <= page <= page_count for page in pages):
        return result | {"status": "invalid_requested_page"}
    available = [region for region in inventory["regions"] if not pages or region["page"] in pages]
    if query["side"]:
        # Page-side requests describe the visible, unrotated page.
        left = query["side"] == "左"
        available = [region for region in available
                     if (region["bbox"][0] + region["bbox"][2] < 1000 if left
                         else region["bbox"][0] + region["bbox"][2] > 1000)]
        # A band can span both tables. For an explicit left/right selector prefer
        # separate bounded grids over the broader band on the same page.
        if grids := [r for r in available if r["origin"] in {"pdf_grid", "raster_grid"}]:
            available = grids
    if query["caption"]:
        label_matches = [c for c in inventory["captions"] if c["id"] == query["caption"]
                         and (not pages or c["page"] in pages)
                         and (not query["continued"] or c["continued"])]
        anchors = [r for r in available if r["caption"] in label_matches]
        if len(anchors) == 1:
            return result | {"status": "anchored", "regions": anchors}
        if (query["side"] and len(pages) == 1 and len(available) == 1
                and (available[0]["caption"] is None or available[0]["caption"] in label_matches)):
            return result | {"status": "side_and_page", "regions": available}
        if label_matches:
            return result | {"status": "caption_only", "captions": label_matches, "regions": anchors}
        return result | {"status": "caption_not_located", "regions": available}
    if query["side"] and len(pages) == 1 and len(available) == 1:
        return result | {"status": "side_and_page", "regions": available}
    if query["caption_comparison_or_range"] or len(pages) > 1:
        return result | {"status": "multiple_scopes", "regions": available}
    if query["ordinal"] and question.file_name.lower().endswith(".pdf"):
        # Triangulate an ordered reference only where non-overlapping PDF regions
        # give one reading order. A broad band spanning several grids is ambiguous.
        if (query["ordinal"] <= len(available)
                and all(a["page"] != b["page"] or max(coverage(a["bbox"], b["bbox"]), coverage(b["bbox"], a["bbox"])) < .15
                        for i, a in enumerate(available) for b in available[i + 1:])):
            return result | {"status": "ordered_region", "regions": [available[query["ordinal"] - 1]]}
    if target := raster_title_match(available, question.table_hint):
        return result | {"status": "raster_title", "regions": [target]}
    # A reviewed main region is an explicit lead for generic metadata questions.
    # A sole detected grid alone does not establish that other tables are absent.
    if query["kind"] in {"left_header", "right_header", "column_count", "title"}:
        reviewed = [r for r in available if r["origin"] == "reviewed_raster_region"]
        if len(reviewed) == 1:
            return result | {"status": "reviewed_region", "regions": reviewed}
    return result | {"status": "needs_scope_review", "regions": available}
