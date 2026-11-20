"""Compare a submission with all saved, source-bound reviews."""

import argparse
from collections import Counter, defaultdict
from decimal import Decimal
import json
from pathlib import Path
import re

from .answer_scope import validate_slots
from .disagreement import comparison_key
from .documents import document_info, file_hash, source_path
from .experiments import ensure_writable_run_directory
from .focused_context import main_table_value, raster_for_source, read_raster_index
from .image_ocr import ocr_summary, read_image_ocr
from .pdf_bands import extract_bands
from .pdf_grid import column_paths, extract_grids
from .pipeline import atomic_json
from .raster_grid import reviewed_main_table
from .review import canonical
from .round5 import answers, load_round, source_review
from .schema import compact_json, json_loads, validate_answer_format
from .source_calculations import calculate
from .structure_evidence import compare_structure_to_evidence
from .structure_recover import pdf_table, recover, verify_source
from .xlsxio import id_key, validate_submission, write_submission
from .year_cells import amount


def entries(path):
    for key, row in json_loads(path.read_text(encoding="utf-8")).items():
        if "questions" in row:
            for question_id, entry in row["questions"].items():
                if entry.get("kind") == "pdf_band_query":
                    entry = {**entry, "profile": row["bands"][entry["table"]]}
                yield question_id, {**entry, "file": key, "source_sha256": row["source_sha256"]}
        else:
            yield key, row


def collect_main_tables(root, files, questions, inputs):
    path = root / "configs/main_table_regions.json"
    if not path.is_file():
        return
    inputs[str(path)] = file_hash(path)
    specs = json_loads(path.read_text(encoding="utf-8"))
    raster_path = root / "runs/offline/raster_grid_audit.json"
    raster_index = {}
    if any(spec.get("require_raster_grid") for spec in specs.values()) and raster_path.is_file():
        inputs[str(raster_path)] = file_hash(raster_path)
        raster_index = read_raster_index(raster_path)
    by_file = defaultdict(list)
    for question in questions:
        by_file[question.file_name].append(question)
    for name, spec in specs.items():
        source = source_path(files, name)
        digest = file_hash(source)
        if digest != spec["source_sha256"]:
            raise ValueError(f"主表复核与源文件指纹不一致：{name}")
        ocr = read_image_ocr(root / "runs/offline/image_ocr", digest, document_info(source)["pages"])
        region = reviewed_main_table(spec, digest, ocr, raster_for_source(raster_index, name, digest))
        if file_hash(source) != digest:
            raise ValueError(f"核对主表期间源图发生变化：{name}")
        if region is None:
            continue
        ocr_sha = ocr_summary(ocr)["sha256"]
        for question in by_file[name]:
            if found := main_table_value(question, region):
                field, value = found
                evidence = {"review": str(path), "answer": str(value), "source_sha256": digest,
                            "ocr_sha256": ocr_sha, "field": field, "bbox": region["bbox"], "scope": region["scope"]}
                if "raster_geometry" in region:
                    evidence.update(raster_report=str(raster_path), raster_geometry=region["raster_geometry"])
                yield id_key(question.id), evidence


def raster_query_table(question, source, review, raster_index):
    candidates = [grid for grid in raster_for_source(raster_index or {}, source.name, review["source_sha256"])
                  if grid["page"] == review["page"] and grid["bbox"] == review["bbox"]
                  and grid["row_and_merge_agreement"]]
    if len(candidates) != 1:
        raise ValueError(f"题 {question.id} 缺少匹配且行列稳定的原图网格，请运行 image-grid-audit")
    grid = candidates[0]
    rows = [[None] * grid["col_count"] for _ in range(grid["row_count"])]
    for cell in grid["cells"]:
        boxes = sorted(cell["ocr"], key=lambda box: (box[1], box[0]))
        if boxes and all(box[5] >= .87 for box in boxes):
            rows[cell["row"]][cell["col"]] = "\n".join(box[4] for box in boxes)
    return grid["page"], {**grid, "id": "raster_grid", "rows": rows}


def band_query_table(question, source, review, grids):
    cache_key = (source, "bands")
    if cache_key not in grids:
        grids[cache_key] = extract_bands(source)
    profile = review["profile"]
    candidates = [band for page in (grids[cache_key] or {}).get("pages", []) if page["page"] == profile["page"]
                  for band in page["bands"] if band["bbox"] == profile["bbox"]
                  and band["rotate_clockwise"] == profile.get("rotate_clockwise", 0)]
    if len(candidates) != 1:
        raise ValueError(f"题 {question.id} 未找到唯一对应的 PDF 横线表区")
    lines = candidates[0]["lines"]
    headers = {text for line in lines[:review["header_rows"]] for _, _, text in line}
    if not set(profile["anchors"]) <= headers or not profile["anchors"]:
        raise ValueError(f"题 {question.id} 的 PDF 横线表头与复核记录不同")
    fields = profile["columns"]
    bounds = [field["x_range"] for field in fields]
    if (any(not 0 <= left < right <= 1000 for left, right in bounds)
            or any(a[1] > b[0] for a, b in zip(bounds, bounds[1:]))):
        raise ValueError(f"题 {question.id} 的 PDF 横线列范围重叠或越界")
    rows = []
    for line in lines:
        cells = [[text for x0, x1, text in line if left <= x0 < x1 <= right] for left, right in bounds]
        rows.append([values[0] if len(values) == 1 else None for values in cells])
    return profile["page"], {"id": review["table"], "bbox": profile["bbox"], "rows": rows,
                             "column_paths": [tuple(field["path"]) for field in fields], "x_ranges": bounds}


def grid_content_value(question, source, review, grids, raster_index=None):
    if review.get("kind") == "raster_grid_query":
        page, table = raster_query_table(question, source, review, raster_index)
    elif review.get("kind") == "pdf_band_query":
        page, table = band_query_table(question, source, review, grids)
    else:
        if source not in grids:
            grids[source] = extract_grids(source)
        page, table = pdf_table(grids[source], review["table"])
    rows = table["rows"]
    header_rows = review["header_rows"]
    start, stop = review.get("data_rows", [header_rows, len(rows)])
    if not 1 <= header_rows <= start < stop <= len(rows):
        raise ValueError(f"题 {question.id} 的数据行范围无效")
    paths = table["column_paths"] if "column_paths" in table else list(column_paths(table, header_rows))

    def column(path):
        key = tuple(path)
        if not key or paths.count(key) != 1:
            raise ValueError(f"题 {question.id} 的多级表头不能唯一定位：{path}")
        return paths.index(key)

    def text(raw):
        if not isinstance(raw, str):
            raise ValueError(f"题 {question.id} 读取了合并覆盖格或原文缺失的格")
        separator = "" if re.search(r"[\u3400-\u9fff]", raw) else " "
        return separator.join(part.strip() for part in raw.splitlines())

    conditions = []
    for field in review.get("where", []):
        value = field["value"]
        accepted = [value] if isinstance(value, str) else value
        if not isinstance(accepted, list) or not accepted or any(not isinstance(item, str) for item in accepted):
            raise ValueError(f"题 {question.id} 的数据行筛选条件无效")
        conditions.append((column(field["column"]), accepted))
    nonempty = [column(path) for path in review.get("nonempty", [])]
    selected = [i for i in range(start, stop)
                if all(rows[i][j] is not None and text(rows[i][j]) in accepted for j, accepted in conditions)
                and all(rows[i][j] is not None and text(rows[i][j]) for j in nonempty)]
    for index, accepted in conditions:
        if len(accepted) > 1 and {text(rows[i][index]) for i in selected} != set(accepted):
            raise ValueError(f"题 {question.id} 在指定表格缺少请求的数据行")
    rank_evidence = None
    if maximum := review.get("maximum"):
        index = column(maximum)
        values = [amount(text(rows[i][index])) for i in selected]
        if not values or any(v is None or v.endswith("%") for v in values):
            raise ValueError(f"题 {question.id} 的极值列有不可比较的单元格")
        scores = [Decimal(v) for v in values]
        highest = max(scores)
        rank_evidence = {"column": paths[index],
                         "values": [{"row": i, "value": value} for i, value in zip(selected, values)]}
        if "x_ranges" in table:
            rank_evidence["x_range"] = table["x_ranges"][index]
        selected = [i for i, score in zip(selected, scores) if score == highest]
    if not selected:
        raise ValueError(f"题 {question.id} 在指定表格没有匹配行")
    fields = [column(path) for path in review.get("columns", [])]
    operation = review["operation"]
    expression = None
    if operation == "count":
        answer = str(len(selected))
    elif operation in {"sum", "difference", "mean", "max_value", "range"} and fields and question.answer_format == "number":
        raw = [amount(text(rows[i][j])) for i in selected for j in fields]
        if any(value is None or value.endswith("%") for value in raw):
            raise ValueError(f"题 {question.id} 有无效数值或带百分号的单元格")
        operands = [Decimal(value) for value in raw]
        if operation == "sum":
            answer = format(sum(operands), "f")
        elif operation == "max_value":
            answer = format(max(operands), "f")
        elif operation == "range":
            answer = format(max(operands) - min(operands), "f")
        else:
            calculated = None
            if operation != "difference" or len(operands) == 2:
                name = "差值" if operation == "difference" else "平均值"
                calculated = calculate(name, [{"amount": value} for value in raw], review.get("decimals"))
            if calculated is None:
                raise ValueError(f"题 {question.id} 的计算项或舍入位数无效")
            answer, expression = calculated
    elif operation == "read" and fields:
        values = [text(rows[i][j]) for i in selected for j in fields]
        if question.answer_format == "json_array":
            answer = compact_json([amount(value) or value for value in values])
        elif len(values) == 1:
            answer = amount(values[0]) if question.answer_format == "number" else values[0]
            if question.answer_format == "number" and answer is None:
                raise ValueError(f"题 {question.id} 的目标格不是合法数值")
            if question.answer_format == "number":
                answer = answer.removesuffix("%")
        else:
            raise ValueError(f"题 {question.id} 的标量答案没有唯一单元格")
    else:
        raise ValueError(f"题 {question.id} 的核对操作或目标列无效")
    trace = {"page": page, "table": table["id"], "bbox": table["bbox"], "data_rows": selected,
             "columns": [paths[j] for j in fields], "operation": operation}
    if expression:
        trace["expression"] = expression
    if rank_evidence:
        trace["rank_evidence"] = rank_evidence
    if fields:
        trace["source_cells"] = [{"row": i, "col": j, "text": text(rows[i][j])}
                                 for i in selected for j in fields]
        if "x_ranges" in table:
            trace["source_column_ranges"] = [table["x_ranges"][j] for j in fields]
    if bounds := review.get("component_rows"):
        first, last = bounds
        if (operation != "read" or question.answer_format != "number" or len(fields) != 1 or len(selected) != 1
                or not header_rows <= first < last <= len(rows) or first <= selected[0] < last):
            raise ValueError(f"题 {question.id} 的合计明细范围无效")
        parts = [amount(text(rows[i][fields[0]])) for i in range(first, last)]
        if (any(part is None or part.endswith("%") for part in parts)
                or amount(values[0]).endswith("%") or sum(Decimal(part) for part in parts) != Decimal(answer)):
            raise ValueError(f"题 {question.id} 的金额与同列明细之和不一致")
        trace["subtotal_check"] = {"rows": list(range(first, last)), "amounts": parts}
    return answer, trace


def collect_reviews(root, files, questions, legacy_base):
    by_id = {id_key(q.id): q for q in questions}
    collected = defaultdict(list)
    grids = {}
    raster_index = None
    raster_path = root / "runs/offline/raster_grid_audit.json"
    legacy_path, legacy_sha, legacy = source_review(root, files, questions, legacy_base, answers(legacy_base, questions))
    inputs = {str(legacy_path): legacy_sha}
    for key, row in legacy.items():
        collected[key].append({"review": str(legacy_path), "answer": row["after"], "source_sha256": row["source_sha256"]})

    for path in sorted((root / "configs").glob("reviewed_*.json")):
        inputs[str(path)] = file_hash(path)
        for key, row in entries(path):
            if key not in by_id:
                raise ValueError(f"原表复核含未知题号 {key}：{path.name}")
            question = by_id[key]
            source = source_path(files, question.file_name)
            trace = {}
            if question.question_type == "structure":
                value = compact_json(recover(question, source, row, grids))
            else:
                verify_source(question, source, row)
                if row.get("kind") == "raster_grid_query":
                    if raster_index is None:
                        if not raster_path.is_file():
                            raise ValueError("缺少原图网格报告，请先运行 image-grid-audit")
                        inputs[str(raster_path)] = file_hash(raster_path)
                        raster_index = read_raster_index(raster_path)
                    value, trace = grid_content_value(question, source, row, grids, raster_index)
                elif row.get("kind") in {"pdf_grid_query", "pdf_band_query"}:
                    value, trace = grid_content_value(question, source, row, grids)
                else:
                    value = row["answer"]
                    if note := row.get("evidence"):
                        trace["source_note"] = note
                validate_answer_format(value, question.question_type, question.answer_format)
                validate_slots(question, value)
            collected[key].append({"review": str(path), "answer": value, "source_sha256": row["source_sha256"], **trace})
    for key, proof in collect_main_tables(root, files, questions, inputs):
        collected[key].append(proof)
    return collected, inputs


def collect_scope_reviews(path, files, questions):
    if not path.is_file():
        return {}, {}
    digest = file_hash(path)
    records = json_loads(path.read_text(encoding="utf-8"))
    by_id = {id_key(question.id): question for question in questions}
    for key, record in records.items():
        if key not in by_id:
            raise ValueError(f"题目口径复核含未知题号 {key}")
        question = by_id[key]
        verify_source(question, source_path(files, question.file_name), record)
        if not record.get("reason", "").strip():
            raise ValueError(f"题 {key} 缺少未能确定评分口径的原因")
    return records, {str(path): digest}


def agrees(question, submitted, reference):
    if question.question_type == "structure" and reference:
        evidence = {"selection_status": "unique", "expected_structure": json_loads(reference)}
        return compare_structure_to_evidence(submitted, evidence)["passed"]
    return comparison_key(submitted, question) == comparison_key(reference, question)


def review_status(question, submitted, reference):
    if agrees(question, submitted, reference):
        literal = canonical(submitted, question) == canonical(reference, question)
        return "matches" if literal else "representation_only"
    return "source_value_missing" if not reference else "review_needed"


def audit(questions, reviews, submitted, reference=None):
    results = []
    for question in questions:
        key = id_key(question.id)
        if not (proofs := reviews.get(key)):
            continue
        expected = proofs[0]["answer"]
        row = {"id": key, "file": question.file_name, "type": question.question_type, "evidence": proofs,
               "submitted": submitted[key]}
        if any(not agrees(question, proof["answer"], expected) for proof in proofs[1:]):
            row["status"] = "conflicting_evidence"
            if reference is not None:
                row["reference_status"] = "conflicting_evidence"
        else:
            row["status"] = review_status(question, submitted[key], expected)
            if reference is not None:
                row["reference_status"] = review_status(question, reference[key], expected)
        results.append(row)
    return results


def reviewed_changes(rows, reference):
    return [{"id": row["id"], "before": reference[row["id"]], "after": row["submitted"],
             "evidence": row["evidence"]}
            for row in rows if row["status"] in {"matches", "representation_only"}
            and row["reference_status"] == "review_needed"]


def export_comparison(directory, questions, reference, rows, input_hashes, audit_path):
    workbook = directory.resolve() / "submission.xlsx"
    if str(workbook) in input_hashes:
        raise ValueError("对照版不能覆盖输入工作簿")
    ensure_writable_run_directory(workbook.parent)
    changes = reviewed_changes(rows, reference)
    merged = dict(reference)
    merged.update((row["id"], row["after"]) for row in changes)
    if not workbook.exists():
        write_submission(workbook, questions, merged)
    if answers(workbook, questions) != merged:
        raise ValueError("对照目录中的答案与本次已核对改动不一致，请使用新的输出目录")
    if any(file_hash(Path(path)) != sha for path, sha in input_hashes.items()):
        raise ValueError("导出对照版期间输入工作簿或复核记录发生变化")
    report = {"output": str(workbook), "sha256": file_hash(workbook), "platform_score": None,
              "changed_questions": len(changes), "preserved_questions": len(questions) - len(changes),
              "submission_check": validate_submission(questions, workbook)}
    atomic_json(workbook.with_name("run_report.json"), {**report, "source_review_audit": str(audit_path),
                                                        "inputs": input_hashes, "changes": changes})
    return report


def main(root, data, argv):
    parser = argparse.ArgumentParser(prog="source-review-audit", allow_abbrev=False)
    parser.add_argument("--submission", type=Path, required=True)
    parser.add_argument("--reference", type=Path)
    parser.add_argument("--output", type=Path, help="以参考提交为底稿，另存有原表支持的修改")
    args = parser.parse_args(argv)
    if args.output and not args.reference:
        parser.error("--output 需要 --reference")
    _, questions, legacy_base = load_round(root, data)
    submission = args.submission.resolve()
    digest = file_hash(submission)
    reference = args.reference.resolve() if args.reference else None
    reference_sha = file_hash(reference) if reference else None
    files = data / "files"
    reviews, inputs = collect_reviews(root, files, questions, legacy_base)
    scope_reviews, scope_inputs = collect_scope_reviews(root / "configs/question_scope_reviews.json", files, questions)
    inputs.update(scope_inputs)
    reference_answers = answers(reference, questions) if reference else None
    rows = audit(questions, reviews, answers(submission, questions), reference_answers)
    if (file_hash(submission) != digest or (reference and file_hash(reference) != reference_sha)
            or any(file_hash(Path(path)) != sha for path, sha in inputs.items())):
        raise ValueError("原表复核期间工作簿或记录发生变化")
    ref_suffix = f"_{reference_sha[:12]}" if reference_sha else ""
    output = root / "runs/offline" / f"reviewed_source_audit_{digest[:12]}{ref_suffix}.json"
    reviewed_ids = {row["id"] for row in rows}
    unreviewed = [key for question in questions if (key := id_key(question.id)) not in reviewed_ids]
    summary = {"metric": "agreement_on_existing_source_reviews", "official_scoring_equivalence": False,
               "submission_sha256": digest, "total_questions": len(questions), "reviewed_questions": len(rows),
               "counts": dict(Counter(row["status"] for row in rows)),
               "unreviewed_ids": unreviewed,
               "scope_review_ids": [key for key in unreviewed if key in scope_reviews],
               "uninspected_ids": [key for key in unreviewed if key not in scope_reviews],
               "review_ids": [row["id"] for row in rows if row["status"] == "review_needed"],
               "source_value_missing_ids": [row["id"] for row in rows if row["status"] == "source_value_missing"],
               "conflict_ids": [row["id"] for row in rows if row["status"] == "conflicting_evidence"],
               "api_requests": 0, "report": str(output)}
    if reference:
        summary.update(reference_sha256=reference_sha, reference_counts=dict(Counter(row["reference_status"] for row in rows)))
    atomic_json(output, {**summary, "review_inputs": inputs, "results": rows,
                         "scope_reviews": {key: scope_reviews[key] for key in unreviewed if key in scope_reviews}})
    if args.output:
        input_hashes = {**inputs, str(submission): digest, str(reference): reference_sha}
        summary["comparison"] = export_comparison(args.output, questions, reference_answers, rows, input_hashes, output)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0
