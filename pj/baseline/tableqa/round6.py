"""Retry unresolved content questions without disturbing successful replay answers."""

import argparse
from collections import defaultdict
import json

from .documents import file_hash
from .round5 import MODELS, answers, load_round, positive
from .xlsxio import id_key


def retry_inputs(root, data):
    _, questions, _ = load_round(root, data)
    folder = root / "runs/candidate_74_10_batch_replay"
    base = folder / "submission.xlsx"
    report = json.loads((folder / "run_report.json").read_text(encoding="utf-8"))
    scored = root / "runs/baseline_74_10/submission.xlsx"
    original = answers(scored, questions)
    replay = answers(base, questions)
    by_id = {id_key(item["id"]): item for item in report["results"]}
    content_ids = {id_key(q.id) for q in questions if q.question_type != "structure"}
    unresolved = {key for key, value in by_id.items() if value["status"] != "ok"}
    if (report["mode"] != "offline_batch_replay" or report["baseline_sha256"] != file_hash(scored)
            or report["sha256"] != file_hash(base) or len(by_id) != len(report["results"])
            or by_id.keys() != content_ids or unresolved != set(report["unresolved_ids"])
            or any(item["submitted_answer"] != replay[key] for key, item in by_id.items())
            or any(original[key] != replay[key] for key in (original.keys() - content_ids) | unresolved)):
        raise ValueError("回放文件、题号或未成功答案与记录不一致")
    selected = [q for q in questions if id_key(q.id) in unresolved]
    if not selected:
        raise ValueError("回放没有待补跑内容题")
    return questions, base, selected


def reviewed_inputs(root, questions, replay, unresolved):
    candidate = root / "runs/candidate_74_10_image_grid/submission.xlsx"
    report = json.loads(candidate.with_name("run_report.json").read_text(encoding="utf-8"))
    if report["sha256"] != file_hash(candidate):
        raise ValueError("最新原图复核版与生成记录不一致")
    before, after = answers(replay, questions), answers(candidate, questions)
    return candidate, [q for q in unresolved if after[id_key(q.id)] == before[id_key(q.id)]]


def document_sample(questions, limit):
    by_file = defaultdict(list)
    for question in questions:
        by_file[question.file_name].append(question)
    selected = []
    for offset in range(max(map(len, by_file.values()), default=0)):
        for group in by_file.values():
            if offset < len(group):
                selected.append(group[offset])
                if len(selected) == limit:
                    return selected
    return selected


def arguments(root, data, argv):
    parser = argparse.ArgumentParser(prog="round6", allow_abbrev=False)
    parser.add_argument("--limit", type=positive, help="先试前 N 道待补题")
    parser.add_argument("--workers", type=positive, default=2)
    parser.add_argument("--max-requests", type=positive)
    parser.add_argument("--reviewed", action="store_true", help="从最新原图复核版出发，跳过已有原表修正的题")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    questions, base, unresolved = retry_inputs(root, data)
    if args.reviewed:
        base, unresolved = reviewed_inputs(root, questions, base, unresolved)
    if not unresolved:
        raise ValueError("原图复核版已覆盖全部待补题")
    selected = unresolved
    if args.limit:
        selected = document_sample(unresolved, args.limit) if args.reviewed else unresolved[:args.limit]
    count = len(selected)
    suffix = "_reviewed" if args.reviewed else ""
    folder = root / f"runs/round6_retry{len(unresolved)}{suffix}"
    sample = count < len(unresolved)
    destination = folder.with_name(f"{folder.name}_sample{count}") if sample else folder
    ceiling = args.max_requests or count + max(10, count // 4)
    command = ["--ids", ",".join(id_key(q.id) for q in selected),
               "--merge-from", str(base), "--output-dir", str(destination),
               "--model", MODELS["max"], "--workers", str(args.workers),
               "--max-requests", str(ceiling), "--timeout", "240", "--api-retries", "1",
               "--pdf-grid", "--pdf-bands", "--field-prompts", "--focused-ocr",
               "--image-ocr-dir", str(root / "runs/offline/image_ocr")]
    if args.reviewed:
        command += ["--image-grid-report", str(root / "runs/offline/raster_grid_audit.json"), "--verify-year-cells",
                    "--verify-schedule-layout", str(root / "configs/schedule_grid.json"), "--verify-main-tables",
                    "--verify-content-review", str(root / "configs/reviewed_round6_content.json")]
    if not sample:
        caches = [path for path in folder.parent.glob(f"{folder.name}_sample*")
                  if path.name.removeprefix(f"{folder.name}_sample").isdigit()
                  and (path / "run_report.json").is_file()]
        if caches:
            largest = max(caches, key=lambda path: int(path.name.removeprefix(f"{folder.name}_sample")))
            command += ["--cache-from", str(largest)]
    if args.dry_run:
        command.append("--dry-run")
    return command
