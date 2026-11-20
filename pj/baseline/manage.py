"""Local entry point with a protected baseline and a structure-only experiment."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parent
DATA = ROOT.parent / "multimodal_table_recognition"
ENV_KEYS = {"DASHSCOPE_API_KEY", "DASHSCOPE_BASE_URL"}


def load_env(path: Path, environ=None) -> None:
    """Read only two literal values; never execute shell code or print secrets."""
    environ = os.environ if environ is None else environ
    if not path.is_file():
        return
    for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        key, separator, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if not separator or key not in ENV_KEYS:
            raise ValueError(f".env 第 {number} 行不是支持的配置项")
        if value.startswith(("'", '"')):
            if len(value) < 2 or value[-1] != value[0]:
                raise ValueError(f".env 第 {number} 行的引号未闭合")
            value = value[1:-1]
        if value and not environ.get(key):
            environ[key] = value


def upstream_args(action: str, extra: list[str]) -> list[str]:
    if action in {"round1", "round2", "round3", "round3-smoke", "round4"} and any(
            item.split("=", 1)[0] in {"--model", "--pdf-grid", "--pdf-bands", "--field-prompts", "--batch-size",
                                       "--retry-single", "--image-ocr-dir", "--focused-ocr", "--image-grid-report",
                                       "--verify-year-cells", "--verify-schedule-layout", "--verify-main-tables",
                                       "--verify-content-review"}
            for item in extra):
        raise ValueError("历史对照轮次固定模型及证据设置；新模型和 PDF 网格请使用 round5 或 run")
    command = "run" if action in {"smoke", "round1", "round2", "round3", "round3-smoke", "round4", "round5", "round6"} else action
    args = [command, "--tests", str(DATA / "tests.xlsx"),
            "--dataset-fixes", str(ROOT / "configs/downloaded_data_fixes.json")]
    if command in {"inspect", "run"}:
        args += ["--files", str(DATA / "files")]
    if action == "run":
        args += ["--output-dir", str(ROOT / "runs/full")]
    if action == "validate":
        args += ["--submission", str(ROOT / "runs/full/submission.xlsx")]
    if action == "round1":
        args += ["--output-dir", str(ROOT / "runs/structure_v1"),
                 "--merge-from", str(ROOT / "runs/baseline_70_40/submission.xlsx"),
                 "--question-type", "structure", "--structure-strategy", "planned",
                 "--workers", "2", "--max-requests", "200", "--api-retries", "1"]
    if action == "round2":
        # Lock the scored baseline and the failed set. Other experiments use run.
        protected = {"--ids", "--limit", "--merge-from", "--question-type", "--structure-strategy",
                     "--tests", "--files", "--dataset-fixes", "--sheet"}
        if any(item.split("=", 1)[0] in protected for item in extra):
            raise ValueError("round2 固定使用 71.10 分基准和其中失败的13题；其他选择请使用 run")
        snapshot = ROOT / "runs/baseline_71_10"
        manifest = json.loads((snapshot / "manifest.json").read_text(encoding="utf-8"))
        report_path = snapshot / "run_report.json"
        if (manifest.get("kind") != "baseline_snapshot" or manifest.get("score") != 71.1
                or hashlib.sha256(report_path.read_bytes()).hexdigest()
                != manifest.get("files_sha256", {}).get("run_report.json")):
            raise ValueError("71.10 分冻结报告校验失败，不能据此选择失败题")
        report = json.loads(report_path.read_text(encoding="utf-8"))
        failed = [r for r in report["results"] if r["status"] == "failed"]
        ids = [str(r["id"]) for r in failed]
        if len(ids) != 13 or len(set(ids)) != 13 or any(r["question_type"] != "structure" for r in failed):
            raise ValueError("冻结报告中的失败题不是预期的13道结构题")
        args += ["--output-dir", str(ROOT / "runs/structure_v2_failed13"),
                 "--merge-from", str(snapshot / "submission.xlsx"), "--ids", ",".join(ids),
                 "--question-type", "structure", "--structure-strategy", "planned_v2",
                 "--workers", "2", "--max-requests", "200", "--api-retries", "1",
                 "--repair-attempts", "1", "--recovery-attempts", "3"]
    if action in {"round3", "round3-smoke"}:
        from tableqa.round3 import arguments
        return args + arguments(ROOT, DATA, extra, smoke=action == "round3-smoke")
    if action == "round4":
        from tableqa.round4 import arguments
        return args + arguments(ROOT, DATA, extra)
    if action == "round5":
        from tableqa.round5 import arguments
        return args + arguments(ROOT, DATA, extra)
    if action == "round6":
        from tableqa.round6 import arguments
        return args + arguments(ROOT, DATA, extra)
    args += extra
    if action == "smoke":
        # Smoke always remains bounded, even if conflicting flags were passed.
        args += ["--output-dir", str(ROOT / "runs/smoke"), "--limit", "3",
                 "--workers", "1", "--max-requests", "10", "--timeout", "60",
                 "--api-retries", "0", "--repair-attempts", "1",
                 "--recovery-attempts", "1"]
    return args


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="本地表格识别 baseline")
    parser.add_argument("action", choices=["inspect", "offline", "smoke", "run", "round1", "round2",
                                          "round3", "round3-smoke", "round4", "round5", "round5-compare", "round5-audit", "round5-replay", "round6", "round7", "combine-rounds", "pdf-grid-audit", "pdf-row-audit",
                                          "review-prepare", "review-score", "stage-review", "scope-review", "structure-check", "structure-source-recover", "image-ocr-prepare", "image-grid-audit", "year-cell-audit", "cell-source-audit", "literal-source-audit", "schedule-source-audit", "calculation-source-audit", "material-cell-audit", "disagreement-audit", "answer-scope-audit", "answer-consistency-audit", "source-review-audit", "ranking-source-audit", "submission-format-trial", "validate", "test"])
    args, extra = parser.parse_known_args(argv)
    os.chdir(ROOT)
    if args.action in {"offline", "test"} and extra:
        parser.error("offline/test 不接受额外参数")
    try:
        if args.action == "scope-review":
            from tableqa.scope_review import main as scope_review_main
            return scope_review_main(ROOT, DATA, extra)
        if args.action == "stage-review":
            from tableqa.stage_review import main as stage_review_main
            return stage_review_main(ROOT, DATA, extra)
        if args.action == "combine-rounds":
            from tableqa.combine_rounds import main as combine_main
            return combine_main(ROOT, DATA, extra)
        if args.action == "answer-scope-audit":
            from tableqa.answer_scope import main as answer_scope_audit
            return answer_scope_audit(ROOT, DATA, extra)
        if args.action == "answer-consistency-audit":
            from tableqa.answer_consistency import main as answer_consistency_audit
            return answer_consistency_audit(ROOT, DATA, extra)
        if args.action == "source-review-audit":
            from tableqa.source_review_audit import main as source_review_audit
            return source_review_audit(ROOT, DATA, extra)
        if args.action == "submission-format-trial":
            from tableqa.submission_format import main as submission_format_trial
            return submission_format_trial(ROOT, DATA, extra)
        if args.action == "ranking-source-audit":
            from tableqa.source_rankings import main as ranking_source_audit
            return ranking_source_audit(ROOT, DATA, extra)
        if args.action == "disagreement-audit":
            from tableqa.disagreement import main as disagreement_audit
            return disagreement_audit(ROOT, DATA, extra)
        if args.action == "year-cell-audit":
            from tableqa.year_cells import main as year_cell_audit
            return year_cell_audit(ROOT, DATA, extra)
        if args.action == "cell-source-audit":
            from tableqa.cell_lookup import audit_main
            return audit_main(ROOT, DATA, extra)
        if args.action == "literal-source-audit":
            from tableqa.literal_source import main as literal_source_audit
            return literal_source_audit(ROOT, DATA, extra)
        if args.action == "schedule-source-audit":
            from tableqa.schedule import main as schedule_source_audit
            return schedule_source_audit(ROOT, DATA, extra)
        if args.action == "calculation-source-audit":
            from tableqa.source_calculations import main as calculation_source_audit
            return calculation_source_audit(ROOT, DATA, extra)
        if args.action == "material-cell-audit":
            from tableqa.material_cells import main as material_cell_audit
            return material_cell_audit(ROOT, DATA, extra)
        if args.action == "image-grid-audit":
            from tableqa.raster_grid import main as image_grid_audit
            return image_grid_audit(ROOT, DATA, extra)
        if args.action == "image-ocr-prepare":
            from tableqa.image_ocr import prepare_main as image_ocr_prepare
            return image_ocr_prepare(ROOT, DATA, extra)
        if args.action == "pdf-row-audit":
            from tableqa.pdf_row_audit import main as row_audit_main
            return row_audit_main(ROOT, DATA, extra)
        if args.action == "pdf-grid-audit":
            from tableqa.round5 import audit_main
            return audit_main(ROOT, DATA, extra)
        if args.action == "round5-compare":
            from tableqa.round5 import compare_main
            return compare_main(ROOT, DATA, extra)
        if args.action == "round5-audit":
            from tableqa.round5 import audit_main_candidate
            return audit_main_candidate(ROOT, DATA, extra)
        if args.action == "round5-replay":
            from tableqa.round5_replay import main as replay_main
            return replay_main(ROOT, DATA, extra)
        if args.action == "structure-check":
            from tableqa.structure_evidence import main as structure_check_main
            return structure_check_main(ROOT, DATA, extra)
        if args.action == "structure-source-recover":
            from tableqa.structure_recover import main as structure_recover_main
            return structure_recover_main(ROOT, DATA, extra)
        if args.action in {"review-prepare", "review-score"}:
            from tableqa.review import main as review_main
            return review_main(ROOT, DATA, args.action, extra)
        if args.action == "offline":
            from offline_check import main as offline_main
            return offline_main()
        if args.action == "test":
            import unittest
            suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"))
            return 0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1
        upstream = None if args.action == "round7" else upstream_args(args.action, extra)
        online_actions = {"smoke", "run", "round1", "round2", "round3", "round3-smoke", "round4", "round5", "round6", "round7"}
        if args.action in online_actions and "--dry-run" not in extra:
            load_env(ROOT / ".env")
            missing = sorted(key for key in ENV_KEYS if not os.environ.get(key, "").strip())
            if missing:
                print("尚未配置 " + "、".join(missing) + "。请在本机 pj/baseline/.env 填写；"
                      "离线检查可运行 .\\run.ps1 offline。未调用 API。", file=sys.stderr)
                return 2
        if args.action == "round7":
            from tableqa.round7 import main as round7_main
            return round7_main(ROOT, DATA, extra)
        import baseline
        return baseline.main(upstream)
    except (ValueError, OSError) as exc:
        print(f"运行失败：{exc}", file=sys.stderr)
        return 2
    except ModuleNotFoundError as exc:
        print(f"缺少依赖 {exc.name}。请先用 .venv 中的 Python 安装 requirements.txt。", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
