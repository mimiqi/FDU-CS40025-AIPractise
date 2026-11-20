"""Suggest a cell only when both literal axes and one value can be located."""

from collections import defaultdict
from dataclasses import dataclass, replace
import hashlib
import re

from .allowance import allowance_hint, allowance_query
from .answer_scope import ROW_ORDER, ordered_fields, requested_slots
from .image_ocr import EXPLICIT_FIELD, QUOTED_FIELD, anchor_words
from .schema import compact_json
from .year_cells import amount


GUIDANCE = """cell_lookup 根据题干、表头和行标签定位到的一个候选单元格。
先用原图核对表名、多级表头、行标签、单位、数值和精度。
OCR 片段或原生文字可能有漏识别、位置误差；同名字段也可能属于另一张表。
source_text 保留表内的括号、百分号等符号；使用前核对负号和单位。
确认后按题目要求作答，不能把定位信息写入 answer。
"""
LOOKUP_HASH = hashlib.sha256(("literal-axis-intersection-v4" + GUIDANCE).encode()).hexdigest()
ARRAY_GUIDANCE = ("下方为数组题的原表定位线索。fields 的 index 从 0 开始，对应题干指定位置或模型列顺序。"
                  "left_to_right 是候选原表行从左到右的读数，依原图核对列名及题干顺序。"
                  "保留单元格中可见的百分号等符号，空值仍占原位置。\n")
ARRAY_HASH = hashlib.sha256(ARRAY_GUIDANCE.encode()).hexdigest()
DIRECT_VALUE = re.compile(r"^(.+?)对应的值是什么[。？?]?$")
EXPLICIT_AXES = re.compile(r"^(.+?)\s+(?:行(?:的)?|在)\s*(.+?)$")
TEXT_AXES = re.compile(r"^(.+?)\s+(?:使用的|汇总行(?:的)?|行(?:的)?|的|在)\s*(.+?)$")
DATE_COLUMN = re.compile(r"(From|To)\s+日期", re.IGNORECASE)
BALANCE_AXES = re.compile(r"^(.+?)\s*(期末余额|期初余额|年末余额|年初余额)$")
VALUE_SUFFIX = re.compile(r"\s*(?:列的?(?:数值|值)?|的(?:数值|值))\s*$")
CONNECTORS = {"的", "中", "在", "行", "列"}
MODEL_ROW = re.compile(r"(.+?)(?:\s*行)?(?:\s*的)?\s*[0-9一二两三四五六七八九十]+(列分数|个模型分数|个模型的值)")
MODEL_ROW_SPELLINGS = {"simpleqaverifiedpass1": {"simpleqaverifeidpass1"}}


@dataclass(frozen=True)
class Box:
    x0: float
    y0: float
    x1: float
    y1: float
    text: str

    @property
    def center(self):
        return (self.x0 + self.x1) / 2


def key(text):
    return "".join(anchor_words(text))


def orientations(question):
    if question.question_type != "extract" or question.answer_format not in {"number", "string"}:
        return set()
    target = (QUOTED_FIELD.fullmatch(question.question) or EXPLICIT_FIELD.fullmatch(question.question)
              or DIRECT_VALUE.fullmatch(question.question))
    if target is None:
        return set()
    if question.answer_format == "string":
        match = TEXT_AXES.fullmatch(target[1])
        if match:
            label = VALUE_SUFFIX.sub("", match[2])
            if date := DATE_COLUMN.fullmatch(label):
                label = date[1]
            row, column = key(match[1]), key(label)
            return {(row, column)} if row and column else set()
        return set()
    explicit = EXPLICIT_AXES.fullmatch(target[1])
    if explicit:
        row, column = key(explicit[1]), key(VALUE_SUFFIX.sub("", explicit[2]))
        return {(row, column)} if row and column else set()
    if balance := BALANCE_AXES.fullmatch(target[1].strip()):
        return {(key(balance[1].removesuffix("的")), key(balance[2]))}
    options = set()
    for label in (target[1], re.sub(r"[的中]", " ", target[1])):
        words = [word for word in anchor_words(label) if word not in CONNECTORS]
        for i in range(1, len(words)):
            left, right = "".join(words[:i]), "".join(words[i:])
            if min(len(left), len(right)) >= 2:
                options.update(((left, right), (right, left)))
    return options


def aligned(a0, a1, b0, b1, minimum):
    overlap = min(a1, b1) - max(a0, b0)
    return overlap > 0 and overlap >= minimum * min(a1 - a0, b1 - b0)


def grouped_headers(label, index):
    for split in range(2, len(label) - 1):
        for parent in index.get(label[:split], ()):
            for leaf in index.get(label[split:], ()):
                height = max(parent.y1 - parent.y0, leaf.y1 - leaf.y0)
                y_gap = (leaf.y0 + leaf.y1 - parent.y0 - parent.y1) / 2
                if (.5 * height <= y_gap <= 2.25 * height
                        and aligned(parent.x0, parent.x1, leaf.x0, leaf.x1, .55)):
                    yield Box(leaf.x0, parent.y0, leaf.x1, leaf.y1, f"{parent.text} {leaf.text}")


def cell_value(text, answer_format):
    if answer_format == "string":
        return text.strip() or None
    value = amount(text)
    return value.removesuffix("%") if value is not None else None


def numbered_rows(row_key, index):
    match = re.fullmatch(r"(\D.+?)([0-9]+)", row_key)
    if not match:
        return []
    rows = []
    for label in index.get(match[1], ()):
        for number in index.get(match[2], ()):
            max_gap = max(label.y1 - label.y0, number.y1 - number.y0)
            if (0 <= number.x0 - label.x1 <= max_gap
                    and aligned(label.y0, label.y1, number.y0, number.y1, .70)):
                rows.append(Box(label.x0, max(label.y0, number.y0), number.x1,
                                min(label.y1, number.y1), f"{label.text} {number.text}"))
    return rows


def intersect(options, boxes, extra_headers=(), *, answer_format="number"):
    index = defaultdict(list)
    for box in boxes:
        index[key(box.text)].append(box)
    headers = defaultdict(list, index)
    for box in extra_headers:
        headers[key(box.text)] = [*headers[key(box.text)], box]
    matches = {}
    for row_key, header_key in sorted(options):
        rows = index.get(row_key, [])
        if not rows and answer_format == "string":
            rows = numbered_rows(row_key, index)
        if len(rows) != 1 or row_key.isdecimal():
            continue
        row = rows[0]
        headings = [*headers[header_key], *grouped_headers(header_key, index)]
        possible = [column for column in headings
                    if column.y1 < row.y0 and column.center > row.x1]
        if not possible:
            continue
        latest = max(column.y1 for column in possible)
        for column in [item for item in possible if item.y1 == latest]:
            for box in boxes:
                if (box.center > row.x1 and aligned(box.y0, box.y1, row.y0, row.y1, .45)
                        and aligned(box.x0, box.x1, column.x0, column.x1, .5)
                        and (value := cell_value(box.text, answer_format)) is not None):
                    matches[box] = {"value": value, "source_text": box.text, "row": row.text,
                                    "column": column.text, "cell_bbox": [box.x0, box.y0, box.x1, box.y1]}
    return matches.values()


def wrapped_labels(lines):
    """Join readable header fragments with identical left edges on adjacent baselines."""
    first_numeric_row = next((i for i, boxes in enumerate(lines)
                              if sum(amount(box.text) is not None for box in boxes) >= 2), len(lines))
    header_lines = lines[:first_numeric_row]
    for i, line in enumerate(header_lines):
        for start in line:
            label, right = start.text, start.x1
            if not any(c.isalpha() for c in label):
                continue
            for following in header_lines[i + 1:i + 4]:
                options = [item for item in following if abs(item.x0 - start.x0) <= 2]
                if len(options) != 1 or amount(options[0].text) is not None:
                    break
                item = options[0]
                label += " " + item.text
                right = max(right, item.x1)
                yield Box(start.x0, start.y0, right, item.y1, label)


def layouts(document):
    for page in (document.image_ocr or {}).get("pages", []):
        yield {"source": "image_ocr", "page": page["page"], "coordinates": "page_normalized"}, [
            Box(*x) for *x, score in page["boxes"] if score >= .87], []
    for page in (document.pdf_bands or {}).get("pages", []):
        for region in page["bands"]:
            lines = [[Box(left, 2*i, right, 2*i+1, text) for left, right, text in line]
                     for i, line in enumerate(region["lines"])]
            yield {"source": "pdf_bands", "page": page["page"], "region_bbox": region["bbox"],
                   "rotate_clockwise": region["rotate_clockwise"], "coordinates": "band_x_and_line_order"}, [
                       box for line in lines for box in line], list(wrapped_labels(lines))
    for page in (document.pdf_grids or {}).get("pages", []):
        for table in page["tables"]:
            boxes = []
            spans = {(r, c): (h, w) for r, c, h, w in table["merges"]}
            for r, row in enumerate(table.get("rows", [])):
                for c, text in enumerate(row):
                    if text and text.strip():
                        height, width = spans.get((r, c), (1, 1))
                        boxes.append(Box(c, 2*r, c+width, 2*(r+height)-1, text.strip()))
            yield {"source": "pdf_grid", "page": page["page"], "region_bbox": table["bbox"],
                   "rotate_clockwise": page["rotate_clockwise"], "coordinates": "grid_column_and_row_order"}, boxes, []


def lookup(question, document):
    options = orientations(question)
    if not options:
        return None
    matches = [{**where, **item} for where, boxes, headers in layouts(document)
               for item in intersect(options, boxes, headers, answer_format=question.answer_format)]
    for page in (document.image_ocr or {}).get("pages", []):
        if page.get("axes"):
            matches.extend(lookup_axes(options, page, answer_format=question.answer_format))
    return matches[0] if len(matches) == 1 else None


def lookup_axes(options, page, *, answer_format="number"):
    axes = page["axes"]
    rows = [Box(*coords) for *coords, score in axes["row_labels"] if score >= .87]
    columns = [Box(*coords) for *coords, score in axes["column_labels_below"] if score >= .87]
    values = [Box(*coords) for *coords, score in page["boxes"] if score >= .87]
    for row_key, column_key in options:
        row_matches = [row for row in rows if key(row.text) == row_key]
        column_matches = [column for column in columns if key(column.text) == column_key]
        if len(row_matches) != 1 or len(column_matches) != 1:
            continue
        row, column = row_matches[0], column_matches[0]
        for box in values:
            if (box.x0 >= row.x1 and box.y1 <= column.y0
                    and aligned(box.y0, box.y1, row.y0, row.y1, .50)
                    and aligned(box.x0, box.x1, column.x0, column.x1, .50)
                    and (value := cell_value(box.text, answer_format)) is not None):
                yield {"source": "image_ocr_axes", "page": page["page"], "coordinates": "page_normalized",
                       "value": value, "source_text": box.text, "row": row.text,
                       "column": column.text, "cell_bbox": [box.x0, box.y0, box.x1, box.y1]}


def model_array_hint(question, document):
    if question.answer_format != "json_array" or (target := EXPLICIT_FIELD.fullmatch(question.question)) is None:
        return None
    match = MODEL_ROW.fullmatch(target[1].strip())
    if match is None or (count := requested_slots(question)) is None or count < 2:
        return None
    label = key(match[1])
    labels = {label, *MODEL_ROW_SPELLINGS.get(label, ())}
    candidates = []
    for page in (document.pdf_bands or {}).get("pages", []):
        for band in page["bands"]:
            headings = [(i, x1) for i, line in enumerate(band["lines"]) for _, x1, text in line
                        if key(text) == "benchmarkmetric"]
            if len(headings) != 1:
                continue
            header_index, label_end = headings[0]
            header = band["lines"][header_index]
            shots_end = max((right for _, right, text in header if key(text) == "shots"), default=0)
            matches = [(i, line, x1, row) for i, line in enumerate(band["lines"]) if i > header_index
                       for x0, x1, row in line if x0 < label_end and key(row) in labels]
            if len(matches) > 1:
                return None
            if not matches:
                continue
            index, line, row_end, row = matches[0]
            cells = [(x0, x1, text) for x0, x1, text in line if x0 >= max(row_end, shots_end)]
            if (len(cells) != count or any(a[1] > b[0] for a, b in zip(cells, cells[1:]))
                    or (match[2].endswith("分数") and any(amount(raw) is None for _, _, raw in cells))):
                continue
            candidates.append({"source": "pdf_bands", "page": page["page"], "region_bbox": band["bbox"],
                               "rotate_clockwise": band["rotate_clockwise"], "row": row,
                               "fields": [{"index": n, "source_text": raw, "value": amount(raw) or raw.strip(),
                                           "cell_bbox": [x0, 2 * index, x1, 2 * index + 1]}
                                          for n, (x0, x1, raw) in enumerate(cells)]})
    return candidates[0] if len(candidates) == 1 else None


def array_lookup(question, document):
    if hint := allowance_hint(question, document.pdf_grids):
        return hint
    if hint := model_array_hint(question, document):
        return hint
    fields = ordered_fields(question)
    if not fields:
        return None
    ordered_row = ROW_ORDER.fullmatch(question.question)
    if ordered_row:
        titles = {key(ordered_row[1]), key(re.sub(r"\btwice times\b", "two times", ordered_row[1], flags=re.I))}
        matched_rows = [(where, boxes, box) for where, boxes, _ in layouts(document)
                        for box in boxes if key(box.text) in titles]
        if len(matched_rows) != 1:
            return None
        where, boxes, row = matched_rows[0]
        values = sorted((box for box in boxes if box.x0 >= row.x1
                         and aligned(box.y0, box.y1, row.y0, row.y1, .60)), key=lambda box: box.x0)
        if (len(values) != len(fields) or any(amount(box.text) is None for box in values)
                or any(left.x1 > right.x0 for left, right in zip(values, values[1:]))):
            return None
        return {**where, "row": row.text, "left_to_right": [
            {"source_text": box.text, "cell_bbox": [box.x0, box.y0, box.x1, box.y1]} for box in values]}

    results = []
    for index, field in enumerate(fields):
        probe = replace(question, question_type="extract", answer_format="number", question=f'请提取“{field}”对应的值。')
        if hint := lookup(probe, document):
            results.append({"index": index, "field": field, **hint})
    return {"fields": results} if results else None


def lookup_content(question, document):
    hint = lookup(question, document)
    if hint:
        return [{"type": "text", "text": GUIDANCE + "候选交叉格：\n" + compact_json(hint)}]
    fields = array_lookup(question, document)
    return [{"type": "text", "text": ARRAY_GUIDANCE + compact_json(fields)}] if fields else []


def compare_array_slots(question, submitted, hint):
    from .disagreement import comparison_key

    cells = hint.get("fields")
    if cells is None:
        return {"status": "unbound_order", "slots": []}
    values = comparison_key(submitted, question)[1] if submitted.strip() else ()
    slots = []
    for cell in cells:
        index = cell["index"]
        raw = cell["source_text"]
        expected = amount(raw) or cell.get("value", raw)
        if index >= len(values):
            status = "missing_slot"
        else:
            expected_key = comparison_key(compact_json([expected]), question)[1][0]
            status = "agrees" if values[index] == expected_key else "differs"
        slots.append({"index": index, "source_value": expected, "status": status})
    count = requested_slots(question) or len(cells)
    complete = len(slots) == count
    if any(slot["status"] != "agrees" for slot in slots) or (complete and len(values) != count):
        status = "needs_source_review"
    else:
        status = "agrees" if complete else "partial_agreement"
    result = {"status": status, "slots": slots}
    if complete:
        result["candidate"] = compact_json([slot["source_value"] for slot in slots])
    return result


def audit_main(root, data, argv):
    import argparse
    from collections import Counter
    import json
    from pathlib import Path

    from .disagreement import archived_answers, comparison_key
    from .documents import Document, document_info, file_hash, source_path
    from .image_ocr import read_image_ocr
    from .pdf_bands import extract_bands
    from .pdf_grid import extract_grids
    from .pipeline import atomic_json
    from .round5 import answers, load_round
    from .xlsxio import id_key

    parser = argparse.ArgumentParser(prog="cell-source-audit", allow_abbrev=False)
    parser.add_argument("--submission", type=Path, required=True)
    args = parser.parse_args(argv)
    _, questions, _ = load_round(root, data)
    digest = file_hash(args.submission)
    submitted = answers(args.submission, questions)
    history = archived_answers(root, questions)
    documents, evidence_counts, answers_by_format, results, array_results, eligible = {}, Counter(), Counter(), [], [], 0
    for question in questions:
        named_cell = bool(orientations(question))
        if not named_cell and not (requested_slots(question) or allowance_query(question)):
            continue
        eligible += named_cell
        name = question.file_name
        if name not in documents:
            path = source_path(data / "files", name)
            source_sha = file_hash(path)
            ocr = read_image_ocr(root / "runs/offline/image_ocr", source_sha, document_info(path)["pages"])
            grids = extract_grids(path)
            bands = extract_bands(path) if grids is None else None
            if file_hash(path) != source_sha:
                raise ValueError(f"核对期间源文件发生变化：{name}")
            documents[name] = Document(source_sha, (), pdf_grids=grids, pdf_bands=bands, image_ocr=ocr)
        document = documents[name]
        key = id_key(question.id)
        if not named_cell:
            if array_hint := array_lookup(question, document):
                row = {"id": key, "file": name, "source_sha256": document.sha256,
                       "question": question.question, "submitted": submitted[key], "hint": array_hint}
                row.update(compare_array_slots(question, submitted[key], array_hint))
                array_results.append(row)
            continue
        hint = lookup(question, document)
        if hint is None:
            continue
        current = comparison_key(submitted[key], question)
        archived = [comparison_key(row["answer"], question) for row in history[key]]
        evidence_counts[hint["source"]] += 1
        answers_by_format[question.answer_format] += 1
        results.append({"id": key, "file": name, "source_sha256": document.sha256,
                        "question": question.question, "submitted": submitted[key], "hint": hint,
                        "status": "agrees" if comparison_key(hint["value"], question) == current else "needs_source_review",
                        "archive_answers": len(archived), "archive_matches_submission": archived.count(current)})
    if file_hash(args.submission) != digest:
        raise ValueError("核对期间提交表发生变化")
    report = root / f"runs/offline/cell_source_audit_{digest[:12]}.json"
    summary = {"submission_sha256": digest, "eligible_questions": eligible, "resolved_questions": len(results),
               "evidence_counts": dict(evidence_counts), "resolved_by_answer_format": dict(answers_by_format),
               "counts": dict(Counter(row["status"] for row in results)),
               "review_ids": [r["id"] for r in results if r["status"] == "needs_source_review"],
               "arrays_with_evidence": len(array_results),
               "array_counts": dict(Counter(row["status"] for row in array_results)),
               "array_review_ids": [r["id"] for r in array_results if r.get("status") == "needs_source_review"],
               "array_slots_with_evidence": sum(len(r["hint"].get("fields", r["hint"].get("left_to_right", [])))
                                                for r in array_results),
               "api_requests": 0, "report": str(report)}
    atomic_json(report, {**summary, "results": results, "array_results": array_results})
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0
