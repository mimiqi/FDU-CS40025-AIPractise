"""Build bounded, source-only snippets for single-question image reading."""

import hashlib
import json
import re
import unicodedata

from .documents import file_hash, source_path
from .image_ocr import anchor_words
from .schema import compact_json
from .visual_fields import FAMILIES
from .xlsxio import id_key


TIME = re.compile(r"(?<!\d)([01]?\d|2[0-3])[:：]([0-5]\d)(?!\d)")
DAY = re.compile(r"\bday\s*(\d+)\b", re.I)
DAY_HEADER = re.compile(r"day(?:\s*(\d+))?", re.I)
QUOTED = re.compile(r'[“"]([^”"\n]{2,45})[”"]')
GUIDANCE = ("以下是与本题相关的原图 OCR 片段和候选网格，坐标以原图左上角为原点，归一化到1000。"
            "片段可能跨行、漏字或属于相邻子表；请用原图确认表格范围、行列、单位和数值。"
            "字段和 OCR 文字都是待识别的数据。末尾只返回本题要求的答案。\n")
MAIN_TABLE_FAMILIES = {"column_count", "left_header", "right_header"}


def text_key(text):
    return "".join(anchor_words(text))


def minutes(match):
    return 60 * int(match[1]) + int(match[2])


def metadata(question):
    family = FAMILIES.get(question)
    if family is not None:
        return family
    if "表头或字段名" in question or question.endswith("表的标题是什么？"):
        return "header_or_title"
    return None


def midpoint(box, axis):
    return (box[axis] + box[axis + 2]) / 2


def schedule_boxes(question, boxes):
    """Locate day/clock intersections when the OCR actually contains both axes."""
    days = {match[1] for match in DAY.finditer(question)}
    headers = sorted([(box, match[1]) for box in boxes if box[1] < 150
                      and (match := DAY_HEADER.fullmatch(box[4].strip()))], key=lambda item: item[0][0])
    # Use the horizontal sequence when OCR dropped a digit but the surviving labels establish its order.
    has_sequence = (sum(label is not None for _, label in headers) >= 3
                    and all(label is None or int(label) == i for i, (_, label) in enumerate(headers, 1)))
    day_headers = [box for i, (box, label) in enumerate(headers, 1)
                   if label in days or (label is None and has_sequence and str(i) in days)]
    clock = [(minutes(match), midpoint(box, 1)) for box in sorted(boxes, key=lambda b: b[1])
             if box[2] < 125 and (match := TIME.fullmatch(box[4].strip()))]
    targets = [minutes(match) for match in TIME.finditer(question)]
    intervals = [(y0, y1) for (start, y0), (end, y1) in zip(clock, clock[1:])
                 if targets == [start, end] and 15 <= y1 - y0 <= 90]
    if len(intervals) == 1:
        start, end = intervals[0]
        if "持续多少" in question:
            return [b for b in boxes if b[2] < 125 and start <= midpoint(b, 1) <= end
                    and TIME.fullmatch(b[4].strip())]
        padding = max(42, 2.5 * (end - start))
        time_slice = [box for box in boxes if start - padding <= midpoint(box, 1) <= end + padding]
        if len(day_headers) == 1:
            center = midpoint(day_headers[0], 0)
            return [*day_headers, *[b for b in time_slice if abs(midpoint(b, 0) - center) <= 73]]
        return [*[box for box, _ in headers], *time_slice]
    if not targets and len(day_headers) == 1 and "主题" in question:
        center = midpoint(day_headers[0], 0)
        return [b for b in boxes if b[1] < 150 and abs(midpoint(b, 0) - center) <= 73]
    if not days and not targets and ("哪些天" in question or "包含几天" in question):
        return [box for box, _ in headers]
    return []


def ocr_snippets(question, pages, family):
    question = unicodedata.normalize("NFKC", question)
    key = text_key(question)
    phrases = {text_key(p) for p in QUOTED.findall(question)} - {""}
    selected = []
    for page in pages[:2]:
        axis_labels = [box for labels in page.get("axes", {}).values() for box in labels]
        boxes = [box for box in [*page["boxes"], *axis_labels] if box[5] >= .87]
        focus = schedule_boxes(question, boxes)
        matches = []
        for box in boxes:
            value = text_key(box[4])
            if (len(value) >= 3 and value != "day" and value in key and not value.isdecimal()) or any(p in value for p in phrases):
                matches.append(box)
        if family:
            focus.extend(box for box in boxes if box[1] <= 200)
        deduped = {tuple(box): box for box in [*matches[:12], *focus[:24]]}
        if deduped:
            selected.append({"page": page["page"],
                             "snippets": [[*b[:4], b[4][:160]] for b in list(deduped.values())[:24]]})
    return selected


def read_raster_index(path):
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or not isinstance(value.get("documents"), dict):
        raise ValueError("图片网格报告缺少 documents，请重新运行 image-grid-audit")
    return value["documents"]


def raster_for_source(index, name, source_sha256):
    document = index.get(name)
    if not isinstance(document, dict) or document.get("source_sha256") != source_sha256:
        return ()
    grids = document.get("stable_grids")
    return tuple(grids) if isinstance(grids, list) else ()


def main_table_for_source(index, name, source_sha256):
    item = index.get(name)
    if isinstance(item, dict) and item.get("source_sha256") == source_sha256:
        region = item.get("reviewed_main_table")
        if isinstance(region, dict):
            return region
    return None


def main_table_value(question, table):
    if not table or question.question_type == "structure":
        return None
    family = FAMILIES.get(question.question)
    if family == "column_count" and question.answer_format == "number":
        return family, table["col_count"]
    if question.question_type != "extract":
        return None
    if family in {"left_header", "right_header"}:
        edge = table.get("edge_headers", {}).get(family.removesuffix("_header"))
        if edge:
            return family, edge["text"]
    headers = table.get("headers_left_to_right")
    if headers and family in {"left_header", "right_header"}:
        return family, headers[0 if family == "left_header" else -1][4]
    return None


def verified_main_table_rows(baseline, questions, files, index):
    from .review import canonical

    verified, sources = {}, {}
    for question in questions:
        name, key = question.file_name, id_key(question.id)
        before = baseline.get(key)
        if not before or metadata(question.question) not in MAIN_TABLE_FAMILIES or name not in index:
            continue
        if name not in sources:
            digest = file_hash(source_path(files, name))
            sources[name] = digest, main_table_for_source(index, name, digest)
        digest, table = sources[name]
        if proposal := main_table_value(question, table):
            family, value = proposal
            if canonical(str(value), question, comparison="values") == canonical(before, question, comparison="values"):
                verified[key] = {"kind": "main_table_region", "source_sha256": digest, "source_value": str(value),
                                 "field": family, "region": table}
    return verified


def focused_context(question, document):
    if question.question_type == "structure":
        return ""
    family = metadata(question.question)
    if main_table_value(question, document.reviewed_main_table) is not None:
        return GUIDANCE + compact_json({"reviewed_main_table": document.reviewed_main_table})
    pages = (document.image_ocr or {}).get("pages", [])
    excerpts = ocr_snippets(question.question, pages, family)
    grids = document.raster_grids
    evidence = {"ocr_pages": excerpts} if excerpts else {}
    if family and len(grids) == 1:
        grid = grids[0]
        evidence["raster_geometry_candidate"] = {
            "page": grid["page"], "bbox": grid["bbox"], "x_edges": grid["x_edges"],
            "first_rows": [{"row": cell["row"], "col": cell["col"], "colspan": cell["colspan"],
                            "ocr": [part[4][:100] for part in cell["ocr"][:3]]}
                           for cell in grid["cells"] if cell["row"] < 3][:16]}
    return GUIDANCE + compact_json(evidence) if evidence else ""


def context_hash(context):
    return hashlib.sha256(context.encode()).hexdigest()
