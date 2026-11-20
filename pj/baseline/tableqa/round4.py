"""Controlled 60-question experiments; frozen 71.30 base and independent switches."""
import argparse

from .review import load_manifest, rank
from .xlsxio import id_key


def arguments(root, data, extra):
    parser=argparse.ArgumentParser(add_help=False,allow_abbrev=False)
    parser.add_argument("--variant",choices=["control","crop","thinking","crop-thinking"],default="crop")
    parser.add_argument("--split",choices=["dev","holdout","all"],default="dev")
    parser.add_argument("--limit",type=int)
    options,remaining=parser.parse_known_args(extra)
    protected={"--ids","--question-type","--merge-from","--tests","--files","--dataset-fixes","--sheet",
               "--pdf-text","--crop","--enable-thinking","--structure-strategy","--cache-from","--crop-cache"}
    if any(x.split("=",1)[0] in protected for x in remaining):
        raise ValueError("round4固定60题核验集和71.30基准；请用variant/split/limit选择对照实验")
    manifest,questions=load_manifest(root,data)
    selected_ids={q["id"] for q in manifest["questions"] if options.split=="all" or q["split"]==options.split}
    selected=[q for q in questions if id_key(q.id) in selected_ids]
    if options.limit is not None:
        if not 1 <= options.limit <= len(selected):
            raise ValueError(f"limit必须在1到{len(selected)}之间")
        rows={q["id"]:q for q in manifest["questions"]}
        chosen, covered = [], set()
        for i in range(options.limit):
            # Smoke exercises all 3 solvers and prioritizes rotated / multi-page cases.
            required = ("structure","thinking","extract")[i] if i < min(3,options.limit) else None
            candidates=[q for q in selected if q not in chosen and (required is None or q.question_type==required)]
            if not candidates:
                candidates=[q for q in selected if q not in chosen]
            def tags(q):
                return set(rows[id_key(q.id)]["tags"]+[q.question_type+":"+q.answer_format])
            def score(q):
                return sum((4 if t=="旋转文字" else 2 if t=="多页" else 1) for t in tags(q)-covered)
            q=min(candidates,key=lambda q:(-score(q),rank(id_key(q.id))))
            chosen.append(q)
            covered.update(tags(q))
        selected=[q for q in selected if q in chosen]
    prefix=f"review60_{options.variant}_{options.split}"
    folder=prefix+(f"_n{options.limit}" if options.limit is not None else "")
    args=["--output-dir",str(root/"runs"/folder),"--merge-from",str(root/"runs/baseline_71_30/submission.xlsx"),
          "--ids",",".join(id_key(q.id) for q in selected),"--structure-strategy","planned_v2",
          "--workers","2","--max-requests","300","--api-retries","1","--repair-attempts","1",
          "--recovery-attempts","1","--timeout","240","--crop-cache",str(root/"review60/crop_cache")]
    if "crop" in options.variant:
        args.append("--crop")
    if "thinking" in options.variant:
        args.append("--enable-thinking")
    if options.limit is None:
        cached=root/"runs"/(prefix+"_n6")
        if options.split=="all":
            dev=root/"runs"/f"review60_{options.variant}_dev"
            cached=dev if (dev/"run_report.json").is_file() else root/"runs"/f"review60_{options.variant}_dev_n6"
        args += ["--cache-from",str(cached)]
    return args+remaining
