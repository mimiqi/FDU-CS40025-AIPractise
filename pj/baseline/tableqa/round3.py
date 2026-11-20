"""The frozen 198-question PDF experiment and a representative small subset."""

import argparse
from collections import Counter
import hashlib
import json

from .documents import source_path
from .xlsxio import id_key, read_questions


def file_sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_selection(root, data):
    frozen = root / "runs/baseline_71_30"
    manifest = json.loads((frozen / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("kind") != "baseline_snapshot" or manifest.get("score") != 71.3:
        raise ValueError("第三轮需要已冻结的 71.30 分版本")
    for name in ("submission.xlsx", "run_report.json"):
        if file_sha(frozen / name) != manifest.get("files_sha256", {}).get(name):
            raise ValueError(f"71.30 分冻结文件 {name} 校验失败")
    selection = manifest["round3"]
    tests, fixes_path = data / "tests.xlsx", root / "configs/downloaded_data_fixes.json"
    if (file_sha(tests) != selection["tests_sha256"] or file_sha(fixes_path) != selection["fixes_sha256"]):
        raise ValueError("题单或数据修正配置发生变化，请勿混用已冻结的198题实验")
    questions = read_questions(tests, fixes=json.loads(fixes_path.read_text(encoding="utf-8")))
    documents = selection["documents"]
    for name, info in documents.items():
        if not name.lower().endswith(".pdf") or file_sha(source_path(data / "files", name)) != info["sha256"]:
            raise ValueError(f"第三轮 PDF 输入校验失败：{name}")
    selected = [q for q in questions if q.file_name in documents and q.question_type in {"extract", "thinking"}]
    if (len(documents) != 21 or len(selected) != 198
            or [id_key(q.id) for q in selected] != selection["selected_ids"]
            or dict(Counter(q.question_type for q in selected)) != {"extract": 122, "thinking": 76}):
        raise ValueError("第三轮范围不再是预期的21份PDF、198题，请核对冻结清单")
    return selected


def sample_questions(selected, count=6):
    if not 1 <= count <= len(selected):
        raise ValueError(f"试跑题数必须在1到{len(selected)}之间")
    buckets = {}
    for q in selected:
        buckets.setdefault((q.question_type, q.answer_format), []).append(q)
    chosen, seen_ids, seen_files = [], set(), set()
    while len(chosen) < count:
        for bucket in buckets.values():
            available = [q for q in bucket if id_key(q.id) not in seen_ids]
            if not available:
                continue
            q = next((q for q in available if q.file_name not in seen_files), available[0])
            chosen.append(q)
            seen_ids.add(id_key(q.id))
            seen_files.add(q.file_name)
            if len(chosen) == count:
                break
    # Sampling diversifies the cases but the submission and run keep question-list order.
    return [q for q in selected if id_key(q.id) in seen_ids]


def arguments(root, data, extra, *, smoke=False):
    protected = {"--ids", "--question-type", "--merge-from", "--tests", "--files", "--sheet",
                 "--dataset-fixes", "--pdf-text", "--structure-strategy", "--cache-from"}
    if not smoke:
        protected.add("--limit")
    if any(item.split("=", 1)[0] in protected for item in extra):
        raise ValueError("round3 固定198题及71.30分基准；少量试跑用 round3-smoke --limit N，其他实验用 run")
    selection = load_selection(root, data)
    if smoke:
        parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
        parser.add_argument("--limit", type=int, default=6)
        options, extra = parser.parse_known_args(extra)
        selection = sample_questions(selection, options.limit)
    folder = "pdf_native_v1_smoke" if smoke else "pdf_native_v1"
    args = ["--output-dir", str(root / "runs" / folder),
            "--merge-from", str(root / "runs/baseline_71_30/submission.xlsx"),
            "--ids", ",".join(id_key(q.id) for q in selection), "--pdf-text",
            "--workers", "1" if smoke else "2", "--max-requests", "40" if smoke else "800",
            "--api-retries", "1", "--repair-attempts", "1", "--recovery-attempts", "1"]
    if not smoke:
        args += ["--cache-from", str(root / "runs/pdf_native_v1_smoke")]
    return args + extra
