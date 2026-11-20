"""Recover candidate answers with reproducible source positions and operands."""

from collections import defaultdict

from .allowance import allowance_query
from .answer_scope import requested_slots, validate_slots
from .cell_lookup import array_lookup, lookup, orientations
from .disagreement import comparison_key
from .documents import Document, document_info, file_hash, source_path
from .image_ocr import read_image_ocr
from .pdf_bands import extract_bands
from .pdf_grid import extract_grids
from .schema import AnswerError, compact_json, validate_answer_format
from .source_calculations import calculation_rows
from .xlsxio import id_key
from .year_cells import amount, parse_query, resolve, source_cells


def array_candidate(question, hint):
    fields = hint.get("fields")
    count = requested_slots(question)
    if not fields or not count or [cell["index"] for cell in fields] != list(range(count)):
        return None
    pages = {cell.get("page", hint.get("page")) for cell in fields}
    if len(pages) != 1 or None in pages:
        return None
    regions = {tuple(cell.get("region_bbox", hint.get("region_bbox", ()))) for cell in fields}
    boxes = [tuple(cell.get("cell_bbox", ())) for cell in fields]
    if len(regions) != 1 or not all(boxes) or len(set(boxes)) != count:
        return None
    values = [amount(cell["source_text"]) or cell.get("value", cell["source_text"]) for cell in fields]
    return compact_json(values), pages.pop()


def read_candidates(questions, files, ocr_dir):
    documents = {}
    year_cells = {}
    for question in questions:
        named = orientations(question)
        array = requested_slots(question) or allowance_query(question)
        period = parse_query(question)
        if not (named or array or period):
            continue
        source = source_path(files, question.file_name)
        if source not in documents:
            digest = file_hash(source)
            grids = extract_grids(source)
            bands = extract_bands(source) if grids is None else None
            ocr = read_image_ocr(ocr_dir, digest, document_info(source)["pages"])
            documents[source] = Document(digest, (), pdf_grids=grids, pdf_bands=bands, image_ocr=ocr)
        document = documents[source]
        if named and (cell := lookup(question, document)):
            yield question, cell["value"], cell["page"], "row_column_intersection", cell, document.sha256
        if array and (hint := array_lookup(question, document)) and (candidate := array_candidate(question, hint)):
            value, page = candidate
            yield question, value, page, "ordered_cell_slots", hint, document.sha256
        if period:
            if source not in year_cells:
                year_cells[source] = source_cells(source, document.sha256, ocr_dir)
            result = resolve(period, year_cells[source])
            if not result:
                continue
            value, operands = result
            if value is None or any(section and not cell["section"] for (_, _, section), cell in zip(period[1], operands)):
                continue
            value = value.removesuffix("%") if question.answer_format == "number" else value
            yield (question, value, operands[0]["page"], "period_cells",
                   {"operation": period[0], "operands": operands}, document.sha256)
    for source, document in documents.items():
        if file_hash(source) != document.sha256:
            raise ValueError(f"取证时源文件发生变化：{source.name}")


def derive(questions, files, ocr_dir, profiles):
    found = defaultdict(list)
    by_id = {id_key(q.id): q for q in questions}

    def record(question, answer, page, kind, trace, digest):
        try:
            validate_answer_format(answer, question.question_type, question.answer_format)
            validate_slots(question, answer)
        except AnswerError:
            return
        key = id_key(question.id)
        found[key].append({"answer": answer, "page": page, "source_sha256": digest,
                           "evidence": kind, "trace": trace})

    for candidate in read_candidates(questions, files, ocr_dir):
        record(*candidate)
    for question, evidence in calculation_rows(questions, files, ocr_dir, profiles):
        operands = evidence["operands"]
        # The general OCR path only ensures a common page. Use the reviewed
        # region or rule band for arithmetic that could cross adjacent tables.
        if any("region_bbox" not in operand for operand in operands):
            continue
        locations = {(operand["page"], tuple(operand["region_bbox"])) for operand in operands}
        if len(locations) == 1:
            record(question, evidence["source_value"], operands[0]["page"], "same_table_calculation",
                   evidence, evidence["source_sha256"])
    accepted, conflicts = {}, {}
    for key, candidates in found.items():
        values = {comparison_key(row["answer"], by_id[key]) for row in candidates}
        if len(values) == 1:
            accepted[key] = candidates[0] | {"corroborating_traces": candidates[1:]}
        else:
            conflicts[key] = candidates
    return accepted, conflicts
