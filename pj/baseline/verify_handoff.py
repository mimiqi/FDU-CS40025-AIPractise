"""Validate the inputs and saved workbooks for the PJ handoff without API calls."""

import json
from pathlib import Path

from tableqa.documents import file_hash
from tableqa.xlsxio import read_questions, validate_submission


BASELINE = Path(__file__).resolve().parent
PROJECT = BASELINE.parent


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def verify_hashes(root, entries):
    for relative, expected in entries.items():
        path = root / relative
        if not path.is_file() or file_hash(path) != expected:
            raise ValueError(f"文件缺失或 SHA-256 不符：{path.relative_to(PROJECT)}")


def main():
    inventory = read_json(PROJECT / "handoff_manifest.json")
    verify_hashes(PROJECT, inventory["inputs_sha256"])
    data = PROJECT / "multimodal_table_recognition"
    questions = read_questions(data / "tests.xlsx", fixes=read_json(BASELINE / "configs/downloaded_data_fixes.json"))
    if len(questions) != inventory["questions"]:
        raise ValueError("题单题数与交接清单不一致")
    checked = []
    for entry in inventory["workbooks"]:
        folder = BASELINE / "runs" / entry["directory"]
        workbook = folder / "submission.xlsx"
        verify_hashes(folder, entry["files_sha256"])
        if entry.get("frozen"):
            snapshot = read_json(folder / "manifest.json")
            if snapshot["score"] != entry["platform_score"]:
                raise ValueError(f"记录分数不一致：{entry['directory']}")
            verify_hashes(folder, snapshot["files_sha256"])
        elif "run_report.json" in entry["files_sha256"]:
            report = read_json(folder / "run_report.json")
            if "platform_score" in report and report["platform_score"] != entry["platform_score"]:
                raise ValueError(f"运行报告分数不一致：{entry['directory']}")
        validate_submission(questions, workbook)
        checked.append({"directory": entry["directory"], "platform_score": entry["platform_score"]})
    print(json.dumps({"questions": len(questions), "checked_inputs": len(inventory["inputs_sha256"]),
                      "checked_workbooks": checked, "api_requests": 0}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
