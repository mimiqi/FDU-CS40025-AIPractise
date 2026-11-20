"""Reconstruct reviewed tables from source geometry and preserve all other answers."""

import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path

from PIL import Image

from .documents import file_hash, source_path
from .experiments import ensure_writable_run_directory
from .pdf_grid import extract_grids
from .pipeline import atomic_json
from .review import canonical
from .round5 import answers, load_round
from .schema import compact_json, validate_structure
from .structure_evidence import compare_structure_to_evidence
from .xlsxio import id_key, validate_submission, write_submission


def dark_border(image, coordinate, a, b, vertical):
    for offset in (-1, 0, 1):
        axis = coordinate + offset
        pixels = (image.getpixel((axis, sample) if vertical else (sample, axis)) for sample in range(a + 3, b - 3))
        if sum(max(pixel) < 90 for pixel in pixels) >= .8 * (b - a - 6):
            return True
    return False


def raster_spans(image, xs, ys):
    if not (0 <= xs[0] < xs[-1] < image.width and 0 <= ys[0] < ys[-1] < image.height
            and all(b - a > 6 for edges in (xs, ys) for a, b in zip(edges, edges[1:]))):
        raise ValueError("图片单元格边界无效")
    row_edges, col_edges = list(zip(ys, ys[1:])), list(zip(xs, xs[1:]))
    colors, neighbors = {}, defaultdict(set)
    for r, (top, bottom) in enumerate(row_edges):
        for c, (left, right) in enumerate(col_edges):
            inner = image.crop((left + 3, top + 3, right - 3, bottom - 3))
            counts = inner.getcolors(inner.width * inner.height)
            colors[r, c] = max(counts, key=lambda item: item[0])[1]
    for (r, c), color in colors.items():
        for offset, vertical in (((0, 1), True), ((1, 0), False)):
            adjacent = r + offset[0], c + offset[1]
            if colors.get(adjacent) != color:
                continue
            edge, a, b = (xs[c + 1], *row_edges[r]) if vertical else (ys[r + 1], *col_edges[c])
            if not dark_border(image, edge, a, b, vertical):
                neighbors[r, c].add(adjacent)
                neighbors[adjacent].add((r, c))
    pending = set(colors)
    spans = []
    while pending:
        origin = min(pending)
        stack, covered = [origin], set()
        while stack:
            cell = stack.pop()
            if cell in pending:
                pending.remove(cell)
                covered.add(cell)
                stack.extend(neighbors[cell])
        rows, cols = zip(*covered)
        height, width = max(rows) - min(rows) + 1, max(cols) - min(cols) + 1
        if height * width != len(covered):
            raise ValueError("图片边线推导出非矩形单元格")
        spans.append((*origin, height, width))
    return spans


def build_pdf_answer(table, rows, cols, labels=None):
    height, width = table["row_count"], table["col_count"]
    spans = {(r, c): (h, w) for r, c, h, w in table["merges"]}
    covered = {(r + dy, c + dx) for (r, c), (h, w) in spans.items()
               for dy in range(h) for dx in range(w) if dy or dx}
    outside_table = set()
    for position in table.get("outside_table", []):
        if (not isinstance(position, list) or len(position) != 2 or
                any(type(value) is not int for value in position)):
            raise ValueError("表格外的位置必须用行号和列号表示")
        r, c = position
        if (not 0 <= r < height or not 0 <= c < width or (r, c) in spans or
                (r, c) in covered or (r, c) in outside_table):
            raise ValueError("表格外的位置超出逻辑网格、重复或与真实合并格重叠")
        outside_table.add((r, c))
    anchors = {(r, c) for r in range(height) for c in range(width)
               if (r < rows or c < cols) and (r, c) not in covered and (r, c) not in outside_table}
    if labels is None:
        labels = {(r, c): table["rows"][r][c] for r, c in anchors}
    elif labels.keys() != anchors:
        raise ValueError("核对过的单元格文本与原表所选范围内的真实格不一致")
    if not all(isinstance(text, str) for text in labels.values()):
        raise ValueError("源文档单元格文本与边框不一致")
    return validate_structure({"row_count": height, "col_count": width, "cells": [
        {"row": r, "col": c, "rowspan": spans.get((r, c), (1, 1))[0],
         "colspan": spans.get((r, c), (1, 1))[1], "text": labels[r, c]}
        for r, c in sorted(anchors)]})


def verify_source(question, source, evidence):
    if (question.file_name != evidence["file"] or question.question != evidence["question"]
            or ("table_hint" in evidence and question.table_hint != evidence["table_hint"])
            or file_hash(source) != evidence["source_sha256"]):
        raise ValueError(f"题 {question.id} 的题干、表格提示或源文件与复核记录不一致")


def pdf_table(document, table_id):
    matches = [(page["page"], table) for page in (document or {}).get("pages", []) for table in page["tables"]
               if table["id"] == table_id]
    if len(matches) != 1:
        raise ValueError(f"PDF 边框没有找到唯一已核对表：{table_id}")
    return matches[0]


def join_pdf_continuation(parts, header_rows):
    if len(parts) < 2 or any(right != left + 1 for (left, _), (right, _) in zip(parts, parts[1:])):
        raise ValueError("PDF 续表须按连续页码排列")
    first = parts[0][1]
    width = first["col_count"]
    header_spans = sorted(tuple(merge) for merge in first["merges"] if merge[0] < header_rows)
    if header_rows < 1:
        raise ValueError("PDF 续表必须有可核对的重复表头")
    row_count, merges, rows = 0, [], []
    has_text = all(table.get("rows") for _, table in parts)
    for i, (_, table) in enumerate(parts):
        spans = sorted(tuple(merge) for merge in table["merges"] if merge[0] < header_rows)
        if (table["col_count"] != width or table["row_count"] <= header_rows or spans != header_spans
                or any(r + height > header_rows for r, _, height, _ in spans)):
            raise ValueError("PDF 续表列数、重复表头或合并范围不一致")
        if has_text and table["rows"][:header_rows] != first["rows"][:header_rows]:
            raise ValueError("PDF 续表的重复表头文字不一致")
        first_row = header_rows if i else 0
        offset = row_count - first_row
        merges.extend([r + offset, c, height, colspan] for r, c, height, colspan in table["merges"]
                      if r >= first_row)
        if has_text:
            rows.extend(table["rows"][first_row:])
        row_count += table["row_count"] - first_row
    return {"row_count": row_count, "col_count": width, "merges": merges, **({"rows": rows} if has_text else {})}


def recover(question, source, evidence, grids):
    if question.question_type != "structure":
        raise ValueError(f"题 {question.id} 不属于结构题")
    verify_source(question, source, evidence)
    labels = {(r, c): text for r, c, text in evidence["labels"]} if "labels" in evidence else None
    if evidence["kind"] == "reviewed_grid":
        return build_pdf_answer(evidence, evidence["top_rows"], evidence["left_cols"], labels)
    if evidence["kind"] == "raster":
        xs, ys = evidence["x_edges"], evidence["y_edges"]
        with Image.open(source) as img:
            spans = raster_spans(img.convert("RGB"), xs, ys)
        if not labels.keys() <= {(r, c) for r, c, _, _ in spans}:
            raise ValueError("图片文字落在合并格覆盖位置")
        return validate_structure({"row_count": len(ys) - 1, "col_count": len(xs) - 1, "cells": [
            {"row": r, "col": c, "rowspan": h, "colspan": w, "text": labels.get((r, c), "")}
            for r, c, h, w in spans]})
    if source not in grids:
        grids[source] = extract_grids(source)
    if evidence["kind"] == "pdf_continuation":
        parts = [pdf_table(grids[source], table_id) for table_id in evidence["tables"]]
        table = join_pdf_continuation(parts, evidence["top_rows"])
    else:
        _, table = pdf_table(grids[source], evidence["table"])
    if labels is None and "rows" not in table:
        raise ValueError(f"题 {question.id} 的 PDF 网格缺少可核对的单元格文本")
    return build_pdf_answer(table, evidence["top_rows"], evidence["left_cols"], labels)


def main(root, data, argv):
    parser = argparse.ArgumentParser(prog="structure-source-recover", allow_abbrev=False)
    parser.add_argument("--base", type=Path, default=root / "runs/candidate_74_10_batch_replay/submission.xlsx")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--output", type=Path)
    mode.add_argument("--check-only", action="store_true", help="生成原表核对报告与拟修订题号")
    parser.add_argument("--structure-review", type=Path, action="append", default=[],
                        help="加载一份原表结构复核记录，可以重复指定")
    parser.add_argument("--include-content-review", action="store_true", help="合并首批已核实的内容题修正")
    parser.add_argument("--content-review", type=Path, help="合并另一个原表复核记录")
    args = parser.parse_args(argv)
    if (args.content_review or args.structure_review) and not (args.output or args.check_only):
        parser.error("指定附加复核记录时需要 --output 或 --check-only")
    _, questions, _ = load_round(root, data)
    original = answers(args.base, questions)
    baseline_hash = file_hash(args.base)
    proof = root / "configs/reviewed_structure_sources.json"
    reviewed = json.loads(proof.read_text(encoding="utf-8"))
    for path in args.structure_review:
        extra_structures = json.loads(path.read_text(encoding="utf-8"))
        if extra_structures.keys() & reviewed.keys():
            raise ValueError("结构题复核记录存在重复题号")
        reviewed.update(extra_structures)
    content_proofs = []
    if args.include_content_review:
        content_proofs.append(root / "configs/reviewed_replay_content.json")
    if args.content_review:
        content_proofs.append(args.content_review)
    content = {}
    for path in content_proofs:
        extra = json.loads(path.read_text(encoding="utf-8"))
        if extra.keys() & content.keys():
            raise ValueError("内容题复核记录存在重复题号")
        content.update(extra)
    if reviewed.keys() & content.keys():
        raise ValueError("结构与内容复核记录存在重复题号")
    merged, changed, grids = dict(original), [], {}
    comparisons = []
    for question in questions:
        key = id_key(question.id)
        if key in content:
            evidence = content[key]
            source = source_path(data / "files", question.file_name)
            verify_source(question, source, evidence)
            if question.question_type == "structure":
                raise ValueError(f"题 {key} 不属于内容题")
            expected = evidence["answer"]
            before = canonical(original[key], question, comparison="values")
            if before != canonical(expected, question, comparison="values"):
                if ("before" in evidence and
                        before != canonical(evidence["before"], question, comparison="values")):
                    raise ValueError(f"题 {key} 的底稿答案与复核记录中的原答案不符")
                merged[key] = expected
                changed.append(key)
            comparisons.append({"id": key, "source": question.file_name, "source_sha256": evidence["source_sha256"],
                                "before": original[key], "after": merged[key], "evidence": evidence["evidence"]})
        elif key not in reviewed:
            continue
        else:
            evidence = reviewed[key]
            source = source_path(data / "files", question.file_name)
            expected = recover(question, source, evidence, grids)
            verdict = compare_structure_to_evidence(original[key],
                                                    {"selection_status": "unique", "expected_structure": expected})
            if not verdict["passed"]:
                merged[key] = compact_json(expected)
                changed.append(key)
            comparisons.append({"id": key, "source": question.file_name, "source_sha256": evidence["source_sha256"],
                                "source_geometry": [expected["row_count"], expected["col_count"]],
                                "cells_in_scope": len(expected["cells"]), "comparison": verdict})
    if {x["id"] for x in comparisons} != reviewed.keys() | content.keys():
        raise ValueError("源材料证据包含未知题号")
    if args.check_only:
        if file_hash(args.base) != baseline_hash:
            raise ValueError("核对期间底稿发生变化")
        proofs = {str(path.resolve()): file_hash(path) for path in [proof, *args.structure_review, *content_proofs]}
        proof_set_sha = hashlib.sha256(compact_json(sorted(proofs.items())).encode()).hexdigest()
        output = root / "runs/offline" / f"structure_source_audit_{baseline_hash[:12]}_{proof_set_sha[:12]}.json"
        structure_ids = [id_key(q.id) for q in questions if q.question_type == "structure"]
        summary = {"base_sha256": baseline_hash, "api_requests": 0, "platform_score": None,
                   "total_structure_questions": len(structure_ids), "reviewed_structure_questions": len(reviewed),
                   "unreviewed_structure_ids": [key for key in structure_ids if key not in reviewed],
                   "changed_ids": changed, "preserved_questions": len(questions) - len(changed),
                   "report": str(output)}
        atomic_json(output, {**summary, "proofs": proofs,
                             "proposed_answers": {key: merged[key] for key in changed}, "comparisons": comparisons})
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0
    name = "candidate_74_10_replay_reviewed" if args.include_content_review else "candidate_74_10_replay_structure"
    folder = ensure_writable_run_directory(args.output or root / "runs" / name)
    output = folder / "submission.xlsx"
    if output.resolve() == args.base.resolve():
        raise ValueError("输出不能覆盖底稿")
    if not output.exists():
        write_submission(output, questions, merged)
    if answers(output, questions) != merged or file_hash(args.base) != baseline_hash:
        raise ValueError("已有结果与当前合并不一致，请使用新的输出目录")
    report = {"base_sha256": baseline_hash, "sha256": file_hash(output), "api_requests": 0, "platform_score": None,
              "checked_ids": [x["id"] for x in comparisons], "changed_ids": changed,
              "preserved_questions": len(questions) - len(changed), "output": str(output),
              "submission_check": validate_submission(questions, output)}
    if len(content_proofs) == 1:
        report["content_evidence_sha256"] = file_hash(content_proofs[0])
    elif content_proofs:
        report["content_evidence"] = [{"path": str(path.resolve()), "sha256": file_hash(path)}
                                      for path in content_proofs]
    if len(args.structure_review) == 1:
        report["additional_structure_evidence_sha256"] = file_hash(args.structure_review[0])
    elif args.structure_review:
        report["additional_structure_evidence"] = {str(path.resolve()): file_hash(path)
                                                   for path in args.structure_review}
    atomic_json(folder / "run_report.json", {**report, "comparisons": comparisons, "evidence_sha256": file_hash(proof)})
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0
