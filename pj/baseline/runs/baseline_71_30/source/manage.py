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
    command = "run" if action in {"smoke", "round1", "round2"} else action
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
    parser.add_argument("action", choices=["inspect", "offline", "smoke", "run", "round1", "round2", "validate", "test"])
    args, extra = parser.parse_known_args(argv)
    os.chdir(ROOT)
    if args.action in {"offline", "test"} and extra:
        parser.error("offline/test 不接受额外参数")
    try:
        if args.action == "offline":
            from offline_check import main as offline_main
            return offline_main()
        if args.action == "test":
            import unittest
            suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"))
            return 0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1
        upstream = upstream_args(args.action, extra)
        if args.action in {"smoke", "run", "round1", "round2"} and "--dry-run" not in extra:
            load_env(ROOT / ".env")
            missing = sorted(key for key in ENV_KEYS if not os.environ.get(key, "").strip())
            if missing:
                print("尚未配置 " + "、".join(missing) + "。请在本机 pj/baseline/.env 填写；"
                      "离线检查可运行 .\\run.ps1 offline。未调用 API。", file=sys.stderr)
                return 2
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
