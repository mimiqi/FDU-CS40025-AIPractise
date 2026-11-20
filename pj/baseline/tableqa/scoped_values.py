"""Read a numeric answer from only the selected original table."""

from dataclasses import replace
from decimal import Decimal
import re

from .cell_lookup import Box, intersect, key, lookup
from .band_groups import grouped_value
from .documents import Document, file_hash, source_path
from .focused_context import main_table_for_source, main_table_value
from .pdf_bands import extract_bands
from .table_regions import CAPTION
from .xlsxio import id_key


VALUE_SUFFIX = re.compile(r"\s*的(?:分数|数值|值)[。?？]?$")
TWO_VERSIONS = re.compile(r"^请计算\s+((?:Table|表)\s*\d+)\s*中两种版本\s*(.+?)\s*的差值[。?？]?$", re.I)


def named_probe(question, request):
    header = CAPTION.match(request)
    if header and not header[4]:
        request = request[header.end():].lstrip(" :：").removeprefix("中").strip()
    request = VALUE_SUFFIX.sub("", request).rstrip("。?？")
    return replace(question, question=f'请提取“{request}”对应的值。')


def version_difference(question, band, request):
    match = TWO_VERSIONS.fullmatch(request)
    lines = band["lines"]
    if not match or len(lines) != 3:
        return None
    # Require one header line and two named versions with one reading in its column.
    axes = {(key(row[0][2]), key(match[2])) for row in lines[1:] if row and row[0][0] < 200}
    if len(axes) != 2:
        return None
    cells = [Box(left, 2 * i, right, 2 * i + 1, text)
             for i, row in enumerate(lines) for left, right, text in row]
    operands = sorted(intersect(axes, cells, answer_format=question.answer_format),
                      key=lambda hit: hit["cell_bbox"][1])
    if len(operands) != 2 or len({hit["row"] for hit in operands}) != 2:
        return None
    values = [Decimal(hit["value"]) for hit in operands]
    if values[0] < values[1]:
        return None  # The question gives no order; signed and absolute could differ.
    return str(values[0] - values[1]), {"expression": f"{values[0]} - {values[1]}", "operands": operands}


def pdf_candidate(question, plan, bands):
    region = plan["regions"][0]
    if region["origin"] != "pdf_rule_band":
        return None
    page = next((item for item in (bands or {}).get("pages", []) if item["page"] == region["page"]), None)
    if page is None:
        return None
    matches = [band for band in page["bands"] if band["bbox"] == region["bbox"]]
    if len(matches) != 1:
        return None
    band = matches[0]
    request = plan["query"]["request"]
    if grouped := grouped_value(question, band, request):
        return grouped
    if question.answer_format != "number":
        return None
    if question.question_type == "thinking":
        return version_difference(question, band, request)
    if question.question_type == "extract":
        scoped = Document(plan["source_sha256"], (), pdf_bands={"pages": [page | {"bands": [band]}]})
        probe = named_probe(question, request)
        cell = lookup(probe, scoped)
        if cell is not None:
            return cell["value"], cell
    return None


def derive(questions, plans, files, raster_index):
    bands_by_file = {}
    proposals = {}
    for question in questions:
        key = id_key(question.id)
        plan = plans.get(key)
        if not plan or len(plan["regions"]) != 1 or question.question_type == "structure":
            continue
        region = plan["regions"][0]
        if (plan["status"] == "raster_title" and plan["query"]["kind"] == "column_count"
                and question.answer_format == "number"):
            method, answer = "captioned_raster_column_count", region["column_count"]
            trace = {"caption": region["title_ocr"]}
        elif plan["status"] == "reviewed_region":
            target = main_table_for_source(raster_index, question.file_name, plan["source_sha256"])
            if (found := main_table_value(question, target)) is None:
                continue
            method, answer = found
            trace = target
        elif plan["status"] in {"anchored", "ordered_region"} and region["origin"] == "pdf_rule_band":
            name = question.file_name
            if name not in bands_by_file:
                source = source_path(files, name)
                if file_hash(source) != plan["source_sha256"]:
                    raise ValueError(f"取值期间源文件发生变化：{name}")
                bands_by_file[name] = extract_bands(source, minimum_numeric_rows=2, minimum_numeric_columns=2)
            candidate = pdf_candidate(question, plan, bands_by_file[name])
            if candidate is None:
                continue
            answer, trace = candidate
            method = "source_band_read" if question.question_type == "extract" else "source_band_calculation"
        else:
            continue
        proposals[key] = {"answer": str(answer), "page": region["page"], "source_sha256": plan["source_sha256"],
                          "evidence": method, "trace": trace, "scope": region}
    return proposals
