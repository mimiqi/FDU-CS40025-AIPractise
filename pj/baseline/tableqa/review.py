"""Blind human review set, reproducible sampling, and local paired evaluation.

Human labels are evaluation-only: never imported by prompts or the run pipeline.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import asdict
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import statistics

import pymupdf as fitz
from PIL import Image, ImageOps

from .documents import file_hash, prepare_document, source_path
from .pipeline import atomic_json
from .schema import compact_json, validate_answer_format, validate_structure
from .xlsxio import id_key, read_questions, read_rows, validate_submission


SEED = "fdu-table-review60-v1"
QUOTAS = {"dev": {"extract": 24, "thinking": 12, "structure": 4},
          "holdout": {"extract": 12, "thinking": 6, "structure": 2}}


def rank(text):
    return hashlib.sha256((SEED + "|" + text).encode()).hexdigest()


def load_inputs(root, data):
    frozen = root / "runs/baseline_71_30"
    marker = json.loads((frozen / "manifest.json").read_text(encoding="utf-8"))
    if marker.get("kind") != "baseline_snapshot" or marker.get("score") != 71.3:
        raise ValueError("需要已冻结的71.30分基准")
    for name in ("submission.xlsx", "run_report.json"):
        if file_hash(frozen / name) != marker["files_sha256"][name]:
            raise ValueError(f"71.30分快照被改写：{name}")
    fixes = root / "configs/downloaded_data_fixes.json"
    frozen_inputs=marker.get("round3",{})
    if (file_hash(data/"tests.xlsx")!=frozen_inputs.get("tests_sha256")
            or file_hash(fixes)!=frozen_inputs.get("fixes_sha256")):
        raise ValueError("题单或数据修正配置与71.30冻结版本不一致")
    questions = read_questions(data / "tests.xlsx", fixes=json.loads(fixes.read_text(encoding="utf-8")))
    validate_submission(questions, frozen / "submission.xlsx")
    identity = {"tests_sha256": file_hash(data / "tests.xlsx"), "fixes_sha256": file_hash(fixes),
                "baseline_sha256": file_hash(frozen / "submission.xlsx")}
    return questions, identity


def describe_document(path):
    tags, signatures = [], []
    if path.suffix.lower() == ".pdf":
        tags.append("PDF")
        with fitz.open(path) as pdf:
            if len(pdf) > 1:
                tags.append("多页")
            for page in pdf:
                lines = [line for block in page.get_text("dict")["blocks"] if block["type"] == 0
                         for line in block["lines"]]
                if any(abs(line["dir"][1]) > .5 for line in lines):
                    tags.append("旋转文字")
                sizes = [s["size"] for line in lines for s in line["spans"] if s["text"].strip()]
                if sizes and statistics.median(sizes) < 7:
                    tags.append("小字")
                # Identical source pages stay in one split, even across different PDFs.
                pix = page.get_pixmap(matrix=fitz.Matrix(.5, .5), alpha=False)
                signatures.append(hashlib.sha256(pix.samples + str((pix.width,pix.height)).encode()).hexdigest())
            pages = len(pdf)
    else:
        tags.append("图片")
        with Image.open(path) as image:
            im = ImageOps.exif_transpose(image).convert("RGB")
            if min(im.size) < 600:
                tags.append("窄图")
            if max(im.size) > 2400:
                tags.append("大图")
            signatures.append(hashlib.sha256(im.tobytes()+str(im.size).encode()).hexdigest())
            pages = getattr(image, "n_frames", 1)
    return {"sha256": file_hash(path), "tags": sorted(set(tags)), "pages": pages,
            "page_signatures": signatures}


def sample(questions, documents):
    parent = {name: name for name in documents}
    def find(name):
        while parent[name] != name:
            name = parent[name]
        return name
    signature_owner = {}
    for name, info in documents.items():
        for sig in info["page_signatures"]:
            if sig in signature_owner:
                a, b = find(name), find(signature_owner[sig])
                parent[max(a,b)] = min(a,b)
            else:
                signature_owner[sig] = name
    splits = {name: "holdout" if int(rank(find(name))[:8],16) % 3 == 0 else "dev" for name in documents}
    rows = []
    for split, quotas in QUOTAS.items():
        chosen, docs_used, tags_used, formats_used = [], Counter(), Counter(), Counter()
        for kind in ("structure", "thinking", "extract"):
            candidates = [q for q in questions if splits[q.file_name] == split and q.question_type == kind]
            for _ in range(quotas[kind]):
                if not candidates:
                    raise ValueError("人工核验采样数量不足")
                def score(q):
                    tags = documents[q.file_name]["tags"]
                    media = "PDF" if "PDF" in tags else "图片"
                    # Metadata-only sampling; no model response or score is consulted.
                    return (6/(1+docs_used[q.file_name]) + 3/(1+formats_used[(kind,q.answer_format)])
                            + sum(2/(1+tags_used[t]) for t in tags)
                            + (3 if media == "图片" else 2)/(1+tags_used[media]))
                q = min(candidates, key=lambda q:(-score(q), rank(id_key(q.id))))
                candidates.remove(q)
                chosen.append(q)
                docs_used[q.file_name] += 1
                tags_used.update(documents[q.file_name]["tags"])
                formats_used[(kind,q.answer_format)] += 1
        rows += [{**asdict(q), "id": id_key(q.id), "split": split,
                  "tags": documents[q.file_name]["tags"]} for q in chosen]
    order = {id_key(q.id): i for i,q in enumerate(questions)}
    return sorted(rows,key=lambda q:order[q["id"]])


def load_manifest(root, data):
    questions, identity = load_inputs(root,data)
    path = root / "review60/manifest.json"
    if not path.is_file():
        raise ValueError("请先运行 review-prepare 创建60题核验集")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    core = {k:v for k,v in manifest.items() if k != "selection_sha256"}
    if hashlib.sha256(compact_json(core).encode()).hexdigest() != manifest.get("selection_sha256"):
        raise ValueError("核验集清单校验失败，请勿修改manifest.json")
    if manifest.get("inputs") != identity or manifest.get("seed") != SEED:
        raise ValueError("核验集的数据或71.30分基准发生变化")
    byid = {id_key(q.id): q for q in questions}
    selected = manifest["questions"]
    if {q["file_name"] for q in selected} != set(manifest["documents"]):
        raise ValueError("核验集文档清单与题目范围不一致")
    ids = [q["id"] for q in selected]
    if len(ids) != 60 or len(set(ids)) != 60:
        raise ValueError("核验集必须包含60个唯一题号")
    doc_splits = {}
    for row in selected:
        if row["id"] not in byid or any(row[k] != v for k,v in asdict(byid[row["id"]]).items() if k != "id"):
            raise ValueError("核验集题目与原题单不一致")
        old = doc_splits.setdefault(row["file_name"],row["split"])
        if old != row["split"]:
            raise ValueError("同一文档跨越dev/holdout")
    for split, quota in QUOTAS.items():
        if dict(Counter(q["question_type"] for q in selected if q["split"] == split)) != quota:
            raise ValueError("核验集题型配额不一致")
    for name, info in manifest["documents"].items():
        if file_hash(source_path(data/"files",name)) != info["sha256"]:
            raise ValueError(f"核验集原始文档发生变化：{name}")
    return manifest, questions


def read_labels(path, manifest):
    """Keep machine suggestions distinguishable from explicit human confirmation."""
    value=json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(value,dict) or value.get("selection_sha256")!=manifest["selection_sha256"]:
        raise ValueError("参考标签属于不同核验集")
    entries=value.get("labels")
    known={q["id"] for q in manifest["questions"]}
    if (not isinstance(entries,list) or any(not isinstance(r,dict) or not isinstance(r.get("id"),str) for r in entries)
            or len({r.get("id") for r in entries})!=len(entries)
            or any(r["id"] not in known for r in entries)):
        raise ValueError("参考标签含未知或重复题号")
    for row in entries:
        if row.get("status") not in {"pending","confirmed","ambiguous","model_generated"} or not isinstance(row.get("answer"),str):
            raise ValueError("标注状态或答案类型不合法")
        if row["status"]=="model_generated" and not isinstance(row.get("generator"),str):
            raise ValueError("模型标签缺少生成模型来源")
        aliases = row.get("accepted_answers", [])
        if not isinstance(aliases, list) or not all(isinstance(x, str) for x in aliases):
            raise ValueError("accepted_answers 必须为经过原图核验的答案字符串列表")
    return value


def prepare(root, data, *, model_labels=None):
    questions, identity = load_inputs(root,data)
    folder = root/"review60"
    folder.mkdir(parents=True,exist_ok=True)
    if (folder/"manifest.json").exists():
        manifest, _ = load_manifest(root,data)
    else:
        documents = {name:describe_document(source_path(data/"files",name)) for name in sorted({q.file_name for q in questions})}
        selected = sample(questions,documents)
        used = {q["file_name"] for q in selected}
        core = {"kind":"human_review_set", "seed":SEED, "inputs":identity,
                "sampling":"Metadata only; document groups with identical pages share a split; no prediction labels.",
                "documents":{n:v for n,v in documents.items() if n in used}, "questions":selected}
        manifest = {**core,"selection_sha256":hashlib.sha256(compact_json(core).encode()).hexdigest()}
        atomic_json(folder/"manifest.json",manifest)
    browser_questions = []
    for q in manifest["questions"]:
        source = source_path(data/"files",q["file_name"])
        doc = prepare_document(source,folder/"pages")
        browser_questions.append({**q, "source":source.as_uri(),
                                  "images":[p.relative_to(folder).as_posix() for p in doc.images]})
    payload = {"selection_sha256":manifest["selection_sha256"],"questions":browser_questions}
    filename="review.html"
    if model_labels is not None:
        initial=read_labels(model_labels,manifest)
        if (len(initial["labels"])!=60 or
                any(r["status"] not in {"model_generated","ambiguous"} for r in initial["labels"])):
            raise ValueError("模型预填页面需要完整60题机器参考标签，不得伪装为人工确认")
        payload.update(initial_labels=initial,reference_sha256=file_hash(Path(model_labels)))
        filename="review.model.html"
    template = (root/"review_template.html").read_text(encoding="utf-8")
    # Avoid script termination by content in a question or filename.
    embedded = json.dumps(payload,ensure_ascii=False).replace("<","\\u003c").replace("\u2028","\\u2028")
    (folder/filename).write_text(template.replace("__REVIEW_DATA__",embedded),encoding="utf-8")
    return {"questions":60,"splits":{"dev":40,"holdout":20},
            "types":dict(Counter(q["question_type"] for q in manifest["questions"])),
            "documents":len(manifest["documents"]),"human_labels_created":0,"api_calls":0,
            "reference_kind":"model_generated" if model_labels is not None else "blank_human_review",
            "review_page":str((folder/filename).resolve())}


def canonical(text, question, *, comparison="literal"):
    if comparison not in {"literal", "values"}:
        raise ValueError("未知比较方式")
    text = text.strip()
    validate_answer_format(text,question.question_type,question.answer_format)
    if not text:
        return ""
    if question.answer_format == "number":
        return str(Decimal(text).normalize())
    if question.answer_format in ("json", "json_array") or question.question_type == "structure":
        value = json.loads(text)
        if question.question_type == "structure":
            value = validate_structure(value)
            value["cells"] = sorted(value["cells"],key=lambda c:(c["row"],c["col"]))
        elif comparison == "values" and question.answer_format == "json_array":
            # Representation-only diagnostic. Preserve order, duplicates, blanks,
            # booleans and identifiers with leading zeros. Never alter a submission.
            import re
            def node(x):
                if isinstance(x, list):
                    return ("array", tuple(node(y) for y in x))
                if isinstance(x, dict):
                    return ("object", tuple(sorted((k,node(v)) for k,v in x.items())))
                if type(x) is bool or x is None:
                    return (type(x).__name__, x)
                if isinstance(x,Decimal):
                    return ("number", x)
                if type(x) in (int,float):
                    return ("number", Decimal(str(x)))
                if isinstance(x,str):
                    number=x.strip().replace("−","-")
                    if re.fullmatch(r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?",number):
                        return ("number", Decimal(number))
                    return ("string",x)
                raise ValueError("不支持的 JSON 值")
            # Parse decimals directly, avoiding float rounding of long decimals.
            value=json.loads(text,parse_float=Decimal,parse_int=Decimal)
            return node(value)
        return compact_json(value)
    return text


def evaluate(root, data, labels_path, run_dir, *, reference=None, split="dev", allow_model_labels=False,
             comparison="literal"):
    manifest, questions = load_manifest(root,data)
    labels = read_labels(labels_path,manifest)
    entries = labels["labels"]
    selected = {q["id"]:q for q in manifest["questions"]}
    machine_mode=allow_model_labels and any(r["status"]=="model_generated" for r in entries)
    before_key="before_matches" if machine_mode else "before_correct"
    after_key="after_matches" if machine_mode else "after_correct"
    byid = {id_key(q.id):q for q in questions}
    run_dir = Path(run_dir)
    required=[run_dir/"run_report.json",run_dir/"submission.xlsx"]
    if reference is not None:
        required.append(Path(reference))
    missing=[str(path.resolve()) for path in required if not path.is_file()]
    if missing:
        raise ValueError("review-score 只比较已完成的结果，不会生成模型答案。缺少文件："
                         + "；".join(missing)
                         + "。请先完成对应的 round4 实验；若正在运行，请等运行结束。"
                         "自定义输出目录需同步修改 --run 和 --reference。")
    report = json.loads((run_dir/"run_report.json").read_text(encoding="utf-8"))
    run_ids = set(report["selected_ids"])
    if not run_ids <= selected.keys():
        raise ValueError("该运行不是60题核验集的子集")
    if report.get("merge_from",{}).get("sha256") != manifest["inputs"]["baseline_sha256"]:
        raise ValueError("运行使用的合并基准不是冻结的71.30分版本")
    baseline = Path(reference) if reference else root/"runs/baseline_71_30/submission.xlsx"
    reference_ids=None
    if reference and file_hash(baseline)!=manifest["inputs"]["baseline_sha256"]:
        reference_report=baseline.parent/"run_report.json"
        if not reference_report.is_file():
            raise ValueError("自定义对照必须来自带run_report.json的实验目录，或使用71.30快照")
        reference_ids=set(json.loads(reference_report.read_text(encoding="utf-8"))["selected_ids"])
    for path in (baseline,run_dir/"submission.xlsx"):
        validate_submission(questions,path)
    before = {id_key(r["id"]):str(r["answer"] or "") for r in read_rows(baseline,{"id","answer"})}
    after = {id_key(r["id"]):str(r["answer"] or "") for r in read_rows(run_dir/"submission.xlsx",{"id","answer"})}
    results = []
    run_results={id_key(r["id"]):r for r in report["results"]}
    for row in entries:
        key = row["id"]
        eligible=row["status"]=="confirmed" or (allow_model_labels and row["status"]=="model_generated")
        if not eligible or key not in run_ids or (split != "all" and selected[key]["split"] != split):
            continue
        q = byid[key]
        if reference_ids is not None and key not in reference_ids:
            raise ValueError(f"对照实验没有运行题号{key}，请使用相同范围的对照结果")
        try:
            accepted = [row["answer"]] + (row.get("accepted_answers",[]) if comparison=="values" else [])
            gold = [canonical(x,q,comparison=comparison) for x in accepted]
        except (ValueError,InvalidOperation) as exc:
            raise ValueError(f"参考答案格式有误，id={key}：{exc}") from exc
        results.append({"id":key,"split":selected[key]["split"],"question_type":q.question_type,
                        "before":before[key],"after":after[key],"reference_answer":row["answer"],
                        "model_status":run_results[key]["status"],"answer_source":run_results[key]["answer_source"],
                        "label_status":row["status"],"label_generator":row.get("generator"),
                        "accepted_answers":accepted,
                        before_key:canonical(before[key],q,comparison=comparison) in gold,
                        after_key:canonical(after[key],q,comparison=comparison) in gold})
    def stats(rows):
        value={"evaluated":len(rows),before_key:sum(r[before_key] for r in rows),
               after_key:sum(r[after_key] for r in rows),
               ("newly_matching_ids" if machine_mode else "gained_ids"):[r["id"] for r in rows if r[after_key] and not r[before_key]],
               ("no_longer_matching_ids" if machine_mode else "regressed_ids"):[r["id"] for r in rows if r[before_key] and not r[after_key]]}
        if machine_mode:
            value.update(before_agreement_pct=round(100*value[before_key]/len(rows),2) if rows else None,
                         after_agreement_pct=round(100*value[after_key]/len(rows),2) if rows else None)
        return value
    result = {"local_evaluation_only":True,"official_scoring_equivalence":False,
              "metric":"reference_agreement_not_accuracy" if machine_mode else "human_reference_correctness",
              "model_labels_used":sum(r["label_status"]=="model_generated" for r in results),
              "human_confirmed_labels_used":sum(r["label_status"]=="confirmed" for r in results),
              "allow_model_labels":allow_model_labels,"labels_file_sha256":file_hash(Path(labels_path)),
              "comparison":"trim outer whitespace; numeric Decimal; canonical JSON; structure cells sorted; array order preserved",
              "comparison_mode":comparison,
              "labels_revision":labels.get("revision"),
              "split":split,"reference":str(baseline.resolve()),**stats(results),
              "evaluated_with_baseline_fallback":sum(r["answer_source"] in {"baseline_fallback","blank"} for r in results),
              "by_type":{t:stats([r for r in results if r["question_type"]==t]) for t in ("extract","thinking","structure")},
              "unlabeled_or_excluded":sum(selected[k]["split"]==split or split=="all" for k in run_ids)-len(results),
              "api_requests":report["api_requests_this_run"],"usage":report["usage_this_run"],"results":results}
    suffix="-model-reference" if machine_mode else ""
    if comparison=="values":
        result["comparison"] += "; JSON array numeric strings equal numbers; explicit reviewed aliases; no fuzzy matching"
        suffix += "-values-" + file_hash(Path(labels_path))[:10]
    destination=root/"review60/reports"/f"{run_dir.name}-{split}{suffix}.json"
    atomic_json(destination,result)
    return {**{k:v for k,v in result.items() if k != "results"},"report":str(destination.resolve())}


def main(root,data,action,argv):
    parser=argparse.ArgumentParser(allow_abbrev=False)
    if action=="review-prepare":
        parser.add_argument("--model-labels",type=Path,help="生成独立的模型预填核验页面，保留空白人工核验页面")
        args=parser.parse_args(argv)
        result=prepare(root,data,model_labels=args.model_labels)
    else:
        parser.add_argument("--labels",type=Path,required=True)
        parser.add_argument("--run",type=Path,required=True)
        parser.add_argument("--reference",type=Path)
        parser.add_argument("--split",choices=["dev","holdout","all"],default="dev")
        parser.add_argument("--allow-model-labels",action="store_true",help="使用模型参考标签比较一致率，不作为人工正确率")
        parser.add_argument("--comparison",choices=["literal","values"],default="literal",
                            help="values仅作诊断：数组数值格式等价及显式核验别名；不改提交答案")
        args=parser.parse_args(argv)
        result=evaluate(root,data,args.labels,args.run,reference=args.reference,split=args.split,
                        allow_model_labels=args.allow_model_labels,comparison=args.comparison)
    print(json.dumps(result,ensure_ascii=False,indent=2))
    return 0
