"""Rebuild a reviewed candidate from archived Qwen outputs and source geometry."""

import argparse
import json
from pathlib import Path

from tableqa.documents import file_hash, source_path
from tableqa.pdf_grid import extract_grids
from tableqa.pipeline import atomic_json
from tableqa.raster_evidence import red_rectangles
from tableqa.round5 import answers, load_round
from tableqa.schema import compact_json, validate_answer_format, validate_structure
from tableqa.xlsxio import id_key, read_rows, validate_submission


ROOT = Path(__file__).resolve().parent
DATA = ROOT.parent / "multimodal_table_recognition"
OUTPUT = ROOT / "runs/candidate_71_60_evidence8"

# Decisions from source review. Answer strings are fetched from the saved runs.
REVIEWED_QWEN = {
    "231": ("review60_control_dev", "左侧项目列，加住宅和小商业各3列，共7列。"),
    "296": ("review60_control_dev", "第二条从 predložiť PDS 开始，原文介词为 za；基准取了第一条。"),
    "604": ("pdf_native_v1", "第1页转正后 Cathedral Peak 3 的年均降雨量是1504；1134属于 Lambrechtbos A。"),
    "606": ("pdf_native_v1", "第1页年均降雨量列，Cathedral Peak 2 为1436，Cathedral Peak 3 为1504，合计2940。"),
    "694": ("pdf_native_v1", "第1页表2的TB2名义化学成分中有8Cr，不能省8。"),
    "704": ("pdf_native_v1", "转正后第1页表2续的Al列有13个值；原答案插入了TB14行Si列的≤0.03。"),
}


def qwen_record(folder, key):
    path = ROOT / "runs" / folder / "run_report.json"
    report = json.loads(path.read_text(encoding="utf-8"))
    record, = [row for row in report["results"] if id_key(row["id"]) == key]
    if (record["status"] != "ok" or not record["submitted_answer"]
            or not record.get("model_returned", "").startswith("qwen")):
        raise ValueError(f"{folder} 中缺少题号 {key} 的千问成功结果")
    return record["submitted_answer"], {"run": folder, "model": record["model_returned"],
                                       "run_report_sha256": file_hash(path)}


def header_layout(table, head_rows):
    positions = {(r, c) for r in range(head_rows) for c in range(table["col_count"])}
    merges = []
    for r, c, rs, cs in table["merges"]:
        if r >= head_rows:
            continue
        if r + rs > head_rows:
            return None
        merges.append((r, c, rs, cs))
        positions -= {(y, x) for y in range(r, r + rs) for x in range(c, c + cs)}
    return {*merges, *((r, c, 1, 1) for r, c in positions)}


def restore_grid_size(path, answer):
    structure = validate_structure(json.loads(answer))
    cells = structure["cells"]
    top = max(cell["row"] + cell["rowspan"] for cell in cells)
    observed = {(c["row"], c["col"], c["rowspan"], c["colspan"]) for c in cells}
    grid = extract_grids(path)
    matches = [(page["page"], table) for page in (grid or {"pages": []})["pages"] for table in page["tables"]
               if table["col_count"] == structure["col_count"] and table["row_count"] > top
               and header_layout(table, top) == observed]
    if len(matches) != 1:
        raise ValueError("候选表头无法与唯一独立 PDF 网格匹配，保留基准")
    page, match = matches[0]
    structure["row_count"] = match["row_count"]
    validate_structure(structure)
    return compact_json(structure), {"page": page, "grid": match["id"], "matched_header_cells": len(observed),
                                    "row_count": match["row_count"], "col_count": match["col_count"]}


def prepare():
    _, questions, base = load_round(ROOT, DATA)
    by_id = {id_key(q.id): q for q in questions}
    current = answers(base, questions)
    updates = {}
    for key, (folder, evidence) in REVIEWED_QWEN.items():
        value, record = qwen_record(folder, key)
        updates[key] = (value, {"method": "source_reviewed_archived_qwen", "evidence": evidence, **record})
    key = "699"
    raw, record = qwen_record("review60_thinking_dev", key)
    revised, geometry = restore_grid_size(source_path(DATA / "files", by_id[key].file_name), raw)
    updates[key] = (revised, {"method": "archived_qwen_plus_vector_geometry", **record, **geometry,
                              "evidence": "只改千问答案的整表行数。完整边框包括TB17之后的表内脚注。"})
    for question in questions:
        if "红色的方块一共有多少个" in question.question and Path(question.file_name).suffix.lower() == ".png":
            boxes = red_rectangles(source_path(DATA / "files", question.file_name))
            updates[id_key(question.id)] = (str(len(boxes)), {"method": "pixel_component_count", "boxes": boxes,
                                                            "evidence": "黑线将红色矩形分开，每个连通区域计一次。"})
    changes = []
    for key, (value, detail) in sorted(updates.items(), key=lambda row: int(row[0])):
        q = by_id[key]
        if not value or value == current[key]:
            raise ValueError(f"缺少题号 {key} 的实际变化")
        validate_answer_format(value, q.question_type, q.answer_format)
        changes.append({"id": key, "file_name": q.file_name, "question": q.question,
                        "source_sha256": file_hash(source_path(DATA / "files", q.file_name)),
                        "before": current[key], "after": value, **detail})
        current[key] = value
    output = {"baseline_sha256": file_hash(base), "selected_ids": [r["id"] for r in changes],
              "changed_questions": len(changes), "unchanged_questions": len(questions) - len(changes),
              "changes": changes, "model_api_requests_this_run": 0, "platform_score": None}
    atomic_json(OUTPUT / "candidate_rows.json", {"rows": [["id", "answer"], *[
        [q.id, current[id_key(q.id)]] for q in questions]]})
    atomic_json(OUTPUT / "review_manifest.json", output)
    return output


def verify():
    _, questions, base = load_round(ROOT, DATA)
    baseline = answers(base, questions)
    submission = OUTPUT / "submission.xlsx"
    manifest = json.loads((OUTPUT / "review_manifest.json").read_text(encoding="utf-8"))
    if manifest["baseline_sha256"] != file_hash(base):
        raise ValueError("候选不是从当前冻结基准生成")
    checked = validate_submission(questions, submission)
    rows = read_rows(submission, {"id", "answer"})
    if [(r["id"], type(r["id"])) for r in rows] != [(q.id, type(q.id)) for q in questions]:
        raise ValueError("导出工作簿改变了题号或顺序")
    observed = {id_key(row["id"]): row["answer"] or "" for row in rows}
    changed = {key: value for key, value in observed.items() if baseline[key] != value}
    expected = {row["id"]: row["after"] for row in manifest["changes"]}
    if changed != expected:
        raise ValueError("工作簿与核对后的变化清单不一致")
    proof = {"submission_check": checked, "changed_ids": list(changed), "changed_count": len(changed),
             "unchanged_count": len(questions) - len(changed), "baseline_sha256": file_hash(base),
             "sha256": file_hash(submission), "platform_score": None}
    atomic_json(OUTPUT / "verification.json", proof)
    return proof


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("prepare", "verify"))
    args = parser.parse_args()
    result = prepare() if args.action == "prepare" else verify()
    print(json.dumps({k: v for k, v in result.items() if k != "changes"}, ensure_ascii=False, indent=2))
