#!/usr/bin/env python3
"""CLI for the Tianchi table-QA baseline using Alibaba Cloud Qwen APIs."""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import fields
import json
import os
from pathlib import Path
import shutil
import sys

from tableqa.cloud import QwenClient
from tableqa.documents import document_info, source_path
from tableqa.pipeline import Config, run
from tableqa.schema import json_loads
from tableqa.xlsxio import read_questions, validate_submission


def positive(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("必须大于 0")
    return number


def nonnegative(value):
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("必须不小于 0")
    return number


def main(argv=None):
    parser = argparse.ArgumentParser(description="天池 532510 Qwen3.8-Flash baseline", allow_abbrev=False)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("inspect", "run", "validate"):
        command = sub.add_parser(name, allow_abbrev=False)
        command.add_argument("--tests", type=Path, default=Path("data/tests.xlsx"), help="题目 Excel")
        command.add_argument("--sheet", help="题目所在工作表；默认第一个工作表")
        command.add_argument("--dataset-fixes", type=Path, default=Path("configs/downloaded_data_fixes.json"),
                             help="独立的文件名/题型修正配置，不改写原题目表")
        if name in ("inspect", "run"):
            command.add_argument("--files", type=Path, default=Path("data/files"), help="files 目录")
        if name == "validate":
            command.add_argument("--submission", type=Path, default=Path("submission.xlsx"))
    command = sub.choices["run"]
    command.add_argument("--output-dir", type=Path, default=Path("runs/qwen3_8_flash"))
    command.add_argument("--base-url", default=os.getenv("DASHSCOPE_BASE_URL", ""),
                         help="百炼 compatible-mode/v1 地址，或环境变量 DASHSCOPE_BASE_URL")
    command.add_argument("--model", choices=("qwen3.8-flash", "qwen4-max"), default="qwen3.8-flash",
                         help="百炼多模态千问模型，默认保持原 baseline")
    command.add_argument("--workers", type=positive, default=2)
    command.add_argument("--batch-size", type=positive, default=1,
                         help="同一文档每次最多回答多少道内容题；结构题继续逐题运行")
    command.add_argument("--retry-single", action="store_true", help="复用分组成功答案，逐题走原流程处理其余题")
    command.add_argument("--dpi", type=positive, default=180)
    command.add_argument("--max-side", type=positive, default=2400)
    command.add_argument("--max-pixels", type=positive, default=5760000)
    command.add_argument("--max-pages", type=positive, default=24)
    command.add_argument("--max-tokens", type=positive, default=16384)
    command.add_argument("--repair-attempts", type=nonnegative, default=1)
    command.add_argument("--recovery-attempts", type=nonnegative, default=1,
                         help="格式修复或弃答后，改用纯文本/占用网格模式的额外请求数，最多3次")
    command.add_argument("--recovery-first", action="store_true",
                         help="复用非空成功答案，对未答题直接使用纯文本/占用网格恢复模式")
    command.add_argument("--api-retries", type=nonnegative, default=3)
    command.add_argument("--timeout", type=positive, default=180)
    command.add_argument("--max-requests", type=positive, default=2000,
                         help="本次进程实际 HTTP 调用上限，含错误重试与格式修复")
    command.add_argument("--limit", type=positive, help="只处理前 N 题，其他题仍保留空答案行")
    command.add_argument("--question-type", choices=["structure", "extract", "thinking"],
                         help="只重跑该题型；须配合 --merge-from")
    command.add_argument("--ids", help="只重跑逗号分隔的题号，与题型筛选取交集；须配合 --merge-from")
    command.add_argument("--merge-from", type=Path, help="完整基准答案；未选题和重跑失败题保留原答案")
    command.add_argument("--pdf-text", action="store_true", help="提取/推理题同时输入PDF原生文字坐标和页面图像")
    command.add_argument("--pdf-grid", action="store_true", help="提供经边框一致性校验的PDF网格和可读单元格作为证据")
    command.add_argument("--pdf-bands", action="store_true", help="附上 PDF 横线框内的对齐文字")
    command.add_argument("--image-ocr-dir", type=Path, help="对内容题读取预生成的分页面 OCR 坐标证据")
    command.add_argument("--focused-ocr", action="store_true", help="逐题保留原图及与题干匹配的 OCR 片段")
    command.add_argument("--image-grid-report", type=Path, help="逐题读取 image-grid-audit 的源图边线记录")
    command.add_argument("--verify-year-cells", action="store_true", help="PDF 年份单元格与底稿一致时，沿用原答案")
    command.add_argument("--verify-schedule-layout", type=Path, help="按原图日程布局核对并沿用与底稿一致的答案")
    command.add_argument("--verify-main-tables", action="store_true", help="沿用与经原图确认的主表范围一致的列数和表头")
    command.add_argument("--verify-content-review", type=Path, help="沿用与原表内容复核记录一致的底稿答案")
    command.add_argument("--field-prompts", action="store_true", help="对语言、列数、左右表头及标题题追加专项读表提示")
    command.add_argument("--crop", action="store_true", help="先定位表格，再附加原始文件高清裁剪和转正视图")
    command.add_argument("--crop-dpi", type=positive, default=300)
    command.add_argument("--crop-max-side", type=positive, default=3200)
    command.add_argument("--crop-cache", type=Path, help="复用相同输入的表格定位，不复用不同模式的答案")
    command.add_argument("--enable-thinking", action="store_true", help="开启模型思考模式，与crop独立")
    command.add_argument("--thinking-budget", type=positive, default=4096)
    command.add_argument("--cache-from", type=Path, help="复用另一实验中指纹相同的非空成功答案；不改变合并基准")
    command.add_argument("--structure-strategy", choices=["baseline", "planned", "planned_v2"], default="baseline",
                         help="planned: 第一轮结构流程；planned_v2: 清单计数、固定尺寸、局部网格纠错")
    command.add_argument("--dry-run", action="store_true", help="仅检查筛选与合并计划，不调用API、不写输出")
    command.add_argument("--refresh", action="store_true", help="忽略已成功的答案缓存")
    args = parser.parse_args(argv)
    try:
        fixes = json_loads(args.dataset_fixes.read_text(encoding="utf-8")) if args.dataset_fixes else None
        questions = read_questions(args.tests, args.sheet, fixes)
        if args.command == "inspect":
            docs = []
            for name in dict.fromkeys(q.file_name for q in questions):
                path = source_path(args.files, name)
                docs.append({"file_name": name, **document_info(path)})
            result = {"question_count": len(questions), "types": dict(Counter(q.question_type for q in questions)),
                      "documents": docs, "api_calls": 0}
        elif args.command == "validate":
            result = validate_submission(questions, args.submission)
        else:
            if args.tests.resolve() == (args.output_dir / "submission.xlsx").resolve():
                raise ValueError("输出文件不能覆盖题目 Excel")
            if args.recovery_attempts > 3:
                raise ValueError("recovery-attempts 上限3")
            if args.workers > 32 or args.repair_attempts > 5 or args.max_pixels > 16777216:
                raise ValueError("workers 上限32，repair-attempts 上限5，max-pixels 上限16777216")
            if args.crop_dpi > 600 or args.crop_max_side > 4096 or args.thinking_budget > 32768:
                raise ValueError("crop-dpi上限600，crop-max-side上限4096，thinking-budget上限32768")
            config = Config(**{field.name: getattr(args, field.name) for field in fields(Config)})
            client = None if args.dry_run else QwenClient(
                os.getenv("DASHSCOPE_API_KEY", ""), args.base_url, args.model,
                timeout=args.timeout, retries=args.api_retries, max_requests=args.max_requests,
                enable_thinking=args.enable_thinking, thinking_budget=args.thinking_budget)
            report = run(questions, args.files, args.output_dir, config, client,
                         limit=args.limit, refresh=args.refresh, recovery_attempts=args.recovery_attempts,
                         recovery_first=args.recovery_first, question_type=args.question_type,
                         ids=args.ids, merge_from=args.merge_from, dry_run=args.dry_run,
                         cache_from=args.cache_from, crop_cache=args.crop_cache, retry_single=args.retry_single,
                         image_ocr_dir=args.image_ocr_dir, image_grid_report=args.image_grid_report,
                         verify_year_cells=args.verify_year_cells, schedule_layout=args.verify_schedule_layout,
                         verify_main_tables=args.verify_main_tables, content_review=args.verify_content_review)
            if args.dry_run:
                print(json.dumps(report, ensure_ascii=False, indent=2))
                return 0
            result = {k: report[k] for k in ("total_questions", "selected_questions", "statuses",
                                            "cached_questions",
                                            "api_requests_this_run", "usage_this_run", "submission_check",
                                            "merge_check")}
            result["output"] = str((args.output_dir / "submission.xlsx").resolve())
            if "source_verified_ids" in report:
                result.update({name: report[name] for name in ("source_verified_ids", "model_questions")})
            if args.batch_size > 1:
                result.update({key: report[key] for key in ("batch_plan", "unresolved_ids", "answers_with_source_pointer")})
            if (report["selected_questions"] == report["total_questions"]
                    and report["submission_check"]["nonempty"] == report["total_questions"]
                    and not report["statuses"].get("failed")):
                generated = args.output_dir / "submission.xlsx"
                published = Path("submission.xlsx")
                if generated.resolve() != published.resolve():
                    shutil.copy2(generated, published)
                result["submission"] = str(published.resolve())
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 2 if report["statuses"].get("failed") else 0
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, OSError, RuntimeError) as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
