"""Source-only table-location experiment against the frozen 81.70 workbook."""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict
import json
import os
from shutil import copy2
from uuid import uuid4

from .cloud import CloudError, QwenClient, StopRun
from .document_batch import plan_jobs
from .documents import document_info, file_hash, prepare_document, source_path
from .focused_context import read_raster_index
from .pipeline import atomic_json
from .scope_solver import solve_group
from .stage_review import BASE_SHA, DIRECTORY as PREVIOUS_STAGE, SIZES, baseline, compare, digest_order, export
from .stage_review import inputs, load_json, sampled_questions
from .table_regions import catalog, plan_scope, query_scope
from .xlsxio import id_key, read_questions


DIRECTORY = "runs/offline/scope_stage_81_70"
REQUEST_LIMIT = 150
STAGE_LIMIT = {"dev": 60, "holdout": 90}


def risk_flags(query):
    result = []
    if query["caption"] or query["caption_comparison_or_range"] or query["pages"] or query["side"]:
        result.append("named_table_or_page")
    if query["kind"] in {"left_header", "right_header", "column_count", "title"}:
        result.append("table_metadata")
    if query["includes"] or query["excludes"] or query["kind"] == "count":
        result.append("inclusion_or_count")
    return result


def previous_ids(root):
    paths = [root / PREVIOUS_STAGE / "selection.json", root / "review60/manifest.json",
             root / "runs/offline/blind_review36_81_70/questions.json"]
    ids = {id_key(row["id"]) for path in paths for row in load_json(path)["questions"]}
    return ids | set(load_json(root / "configs/scope_trial_81_70.json"))


def prepare(root, data, directory, *, refresh_layout=False):
    baseline(root)
    selection_path = directory / "selection.json"
    previous = load_json(selection_path) if selection_path.exists() else None
    if previous and not refresh_layout:
        raise ValueError("取表试验样本已锁定")
    if refresh_layout and ((directory / "holdout.comparison.json").exists()
                           or any((directory / "cloud").glob("*.result.json"))):
        raise ValueError("保留组已揭盲或有百炼作答，不能修改本批次源表定位")
    tests = data / "tests.xlsx"
    fixes = load_json(root / "configs/downloaded_data_fixes.json")
    questions = [q for q in read_questions(tests, fixes=fixes) if q.question_type != "structure"]
    risk = {id_key(q.id): risk_flags(query_scope(q)) for q in questions}
    excluded = previous_ids(root)
    eligible = [q for q in questions if id_key(q.id) not in excluded]
    docs = sorted({q.file_name for q in eligible if risk[id_key(q.id)]},
                  key=lambda name: digest_order("scope-stage|" + name))
    dev_docs = {name for i, name in enumerate(docs) if i % 3 == 0}
    groups = {"dev": [q for q in eligible if q.file_name in dev_docs and risk[id_key(q.id)]],
              "holdout_risk": [q for q in eligible if q.file_name not in dev_docs and risk[id_key(q.id)]],
              "holdout_control": [q for q in eligible if q.file_name not in dev_docs and not risk[id_key(q.id)]]}
    selected = {name: sampled_questions(group, SIZES[name], doc_limit=5) for name, group in groups.items()}
    selected_by_id = {id_key(q.id): name for name, group in selected.items() for q in group}
    raster_index = read_raster_index(root / "runs/offline/raster_grid_audit.json")
    documents, plans, locked = {}, {}, []
    blind = {name: [] for name in groups}
    for q in questions:
        key = id_key(q.id)
        if not risk[key] and key not in selected_by_id:
            continue
        source = source_path(data / "files", q.file_name)
        if source not in documents:
            digest = file_hash(source)
            inventory = catalog(source, digest, raster_index, ocr_dir=root / "runs/offline/image_ocr")
            if file_hash(source) != digest:
                raise ValueError(f"定位期间源文件发生变化：{source.name}")
            documents[source] = (digest, inventory, document_info(source)["pages"])
        digest, inventory, pages = documents[source]
        plans[key] = {"file": q.file_name, "source_sha256": digest, **plan_scope(q, inventory, pages)}
        if split := selected_by_id.get(key):
            row = asdict(q) | {"id": key, "source_sha256": digest}
            blind[split].append(row)
            locked.append(row | {"split": split, "risk": risk[key]})
    counts = {name: dict(Counter(plans[id_key(q.id)]["status"] for q in group))
              for name, group in selected.items()}
    if previous and previous["questions"] != locked:
        raise ValueError("刷新表区时选题发生变化，请保留本批次并另建试验")
    if previous:
        revision = directory / "revisions" / file_hash(selection_path)[:12]
        revision.mkdir(parents=True, exist_ok=True)
        for name in ("selection.json", "scopes.json", "table_inventory.json", "offline.proposals.json",
                     "offline.summary.json", "dev.proposals.json", "holdout.proposals.json", "dev.comparison.json"):
            source = directory / name
            if source.is_file() and not (revision / name).exists():
                copy2(source, revision / name)
    for name, rows in blind.items():
        atomic_json(directory / f"{name}.questions.json", rows)
    atomic_json(directory / "table_inventory.json", {
        str(source.name): {"source_sha256": digest, "page_count": pages, **inventory}
        for source, (digest, inventory, pages) in documents.items()
    })
    atomic_json(directory / "scopes.json", plans)
    atomic_json(selection_path, {"baseline_sha256": BASE_SHA, "tests_sha256": file_hash(tests),
                                 "screened": len(questions), "excluded_previous_review_ids": sorted(excluded, key=int),
                                 "scopes_sha256": file_hash(directory / "scopes.json"), "questions": locked})
    return {"screened": len(questions), "scope_questions": sum(bool(flags) for flags in risk.values()),
            "sources_indexed": len(documents), "by_status": dict(Counter(plan["status"] for plan in plans.values())),
            "selected": {name: {"questions": len(group), "documents": len({q.file_name for q in group}),
                                "scopes": counts[name]} for name, group in selected.items()},
            "selection_sha256": file_hash(selection_path)}


def solve(root, data, directory, split, *, limit_jobs=None):
    from manage import load_env

    if (directory / "holdout.comparison.json").exists():
        raise ValueError("保留组已揭盲，需用新批次试验")
    _, questions, selection = inputs(root, data, directory)
    plans_path = directory / "scopes.json"
    if selection["scopes_sha256"] != file_hash(plans_path):
        raise ValueError("初始表区定位记录的指纹不一致")
    plans = load_json(plans_path)
    ids = {row["id"] for row in selection["questions"] if row["split"].startswith(split)}
    groups = plan_jobs([q for q in questions if id_key(q.id) in ids], 6)
    store = directory / "cloud"
    store.mkdir(exist_ok=True)
    # A reservation precedes each call pair, including calls interrupted mid-flight.
    # The workspace lock prevents separate processes from spending the same budget.
    lock = store / ".active"
    with lock.open("x", encoding="ascii") as stream:
        print(os.getpid(), file=stream)
    try:
        load_env(root / ".env")
        client = QwenClient(os.getenv("DASHSCOPE_API_KEY", ""), os.getenv("DASHSCOPE_BASE_URL", ""),
                            "qwen4-max", timeout=100, retries=0, max_requests=STAGE_LIMIT[split])
        reservations = [load_json(path) for path in store.glob("reservation-*.json")]
        remaining = min(REQUEST_LIMIT - sum(row["requests"] for row in reservations),
                        STAGE_LIMIT[split] - sum(row["requests"] for row in reservations if row["split"] == split))
        offline_path = directory / "offline.proposals.json"
        proposals = {key: row for key, row in load_json(offline_path).items() if key in ids} if offline_path.exists() else {}
        statuses = {}
        attempted = 0
        blocked = None
        for _, group in groups:
            keys = [id_key(q.id) for q in group]
            name = f"{split}-{'-'.join(keys)}"
            record = store / f"{name}.result.json"
            if record.exists():
                result = load_json(record)
            elif remaining < 2 or blocked or (limit_jobs is not None and attempted >= limit_jobs):
                continue
            else:
                source = source_path(data / "files", group[0].file_name)
                document = prepare_document(source, store / "pages", dpi=160, max_side=1800)
                if any(document.sha256 != plans[key]["source_sha256"] for key in keys):
                    raise ValueError(f"运行期间源文件发生变化：{source.name}")
                attempt = uuid4().hex
                reservation = store / f"reservation-{attempt}.json"
                atomic_json(reservation, {"split": split, "questions": keys, "requests": 2})
                remaining -= 2
                attempted += 1
                start = client.request_count

                def save(mode, response):
                    atomic_json(store / f"{name}.{attempt}.{mode}.json", response)

                try:
                    entries, errors = solve_group(group, [plans[key] for key in keys], document,
                                                   client, store / "crops" / name, save)
                    outcomes = {key: ("proposed" if slot in entries else errors.get(slot, "unresolved"))
                                for slot, key in zip((f"q{i:02}" for i in range(1, len(keys) + 1)), keys)}
                except (CloudError, ValueError, OSError) as exc:
                    if isinstance(exc, StopRun) or (isinstance(exc, CloudError) and not client.usage["total_tokens"]):
                        blocked = str(exc)
                    entries = {}
                    outcomes = dict.fromkeys(keys, str(exc))
                spent = client.request_count - start
                remaining += 2 - spent
                atomic_json(reservation, {"split": split, "questions": keys, "requests": spent})
                numbered = {keys[int(slot[1:]) - 1]: entry for slot, entry in entries.items()}
                result = {"proposals": numbered, "statuses": outcomes}
                if not blocked:
                    atomic_json(record, result)
            for key, proposal in result["proposals"].items():
                proposals.setdefault(key, proposal)
            statuses.update(result["statuses"])
        atomic_json(directory / f"{split}.proposals.json", proposals)
        result = {"questions": len(ids), "recorded": len(statuses), "source_scoped_answers": len(proposals),
                  "statuses": dict(Counter(statuses.values())), "api_requests_this_run": client.request_count,
                  "usage_this_run": client.usage, "blocker": blocked}
        atomic_json(store / f"{split}.summary.json", result)
        return result
    finally:
        lock.unlink()


def derive(root, data, directory):
    from .disagreement import comparison_key
    from .round5 import answers
    from .schedule import source_rows as schedule_rows
    from .scoped_values import derive as derive_values

    if (directory / "holdout.comparison.json").exists():
        raise ValueError("保留组已揭盲，需用新批次试验")
    path, questions, selection = inputs(root, data, directory)
    plans_path = directory / "scopes.json"
    if file_hash(plans_path) != selection["scopes_sha256"]:
        raise ValueError("初始表区定位记录的指纹不一致")
    index = read_raster_index(root / "runs/offline/raster_grid_audit.json")
    plans = load_json(plans_path)
    proposals = derive_values(questions, plans, data / "files", index)
    # Schedule questions bind to the source-hashed day and clock grid. Formal
    # task-card counts require the visual card boundaries and are handled separately.
    schedule_questions = [q for q in questions if (plan := plans.get(id_key(q.id)))
                          and (plan["query"]["kind"] in {"count", "column_count", "right_header"})
                          and not plan["query"]["excludes"]]
    for question, evidence in schedule_rows(schedule_questions, data / "files", root / "runs/offline/image_ocr",
                                             root / "configs/schedule_grid.json"):
        key = id_key(question.id)
        proposals.setdefault(key, {"answer": evidence["source_value"], "page": 1,
                                   "source_sha256": evidence["source_sha256"], "evidence": "schedule_day_and_time_grid",
                                   "trace": evidence, "scope": plans[key]["query"]})
    atomic_json(directory / "offline.proposals.json", proposals)
    before = answers(path, questions)
    by_id = {id_key(q.id): q for q in questions}
    changes = {key for key, row in proposals.items()
               if comparison_key(row["answer"], by_id[key]) != comparison_key(before[key], by_id[key])}
    counts = {}
    for split in ("dev", "holdout"):
        ids = {row["id"] for row in selection["questions"] if row["split"].startswith(split)}
        target = directory / f"{split}.proposals.json"
        existing = {key: row for path in (directory / "cloud").glob(f"{split}-*.result.json")
                    for key, row in load_json(path)["proposals"].items()}
        subset = {key: row for key, row in proposals.items() if key in ids}
        atomic_json(target, existing | subset)
        counts[split] = {"proposals": len(subset), "different": len(ids & changes)}
    report = {"proposed": len(proposals), "different": len(changes),
              "methods": dict(Counter(row["evidence"] for row in proposals.values())),
              "selected": counts, "api_requests": 0}
    atomic_json(directory / "offline.summary.json", report)
    return report


def main(root, data, argv):
    parser = argparse.ArgumentParser(prog="scope-review", allow_abbrev=False)
    parser.add_argument("step", choices=["prepare", "derive", "solve-dev", "solve-holdout", "compare-dev", "compare-holdout", "export"])
    parser.add_argument("--limit-jobs", type=int, help="本次最多执行几个尚未运行的同文档分组")
    parser.add_argument("--refresh-layout", action="store_true", help="在百炼作答和保留组揭盲前更新取表记录，保持抽样不变")
    args = parser.parse_args(argv)
    if args.limit_jobs is not None and (args.limit_jobs < 1 or not args.step.startswith("solve-")):
        parser.error("--limit-jobs 仅用于 solve，并须为正整数")
    if args.refresh_layout and args.step != "prepare":
        parser.error("--refresh-layout 仅用于 prepare")
    directory = root / DIRECTORY
    if args.step == "prepare":
        result = prepare(root, data, directory, refresh_layout=args.refresh_layout)
    elif args.step == "derive":
        result = derive(root, data, directory)
    elif args.step.startswith("solve"):
        result = solve(root, data, directory, args.step.removeprefix("solve-"), limit_jobs=args.limit_jobs)
    elif args.step.startswith("compare"):
        result = compare(root, data, directory, args.step.removeprefix("compare-"))
    else:
        result = export(root, data, directory)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0
