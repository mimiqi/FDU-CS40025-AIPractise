from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
import hashlib
import json
import os
import time
import uuid

from .cloud import CloudError, StopRun
from .answer_scope import validate_slots
from .cell_lookup import ARRAY_HASH, LOOKUP_HASH, array_lookup, lookup_content
from .documents import Document, image_content, prepare_document, source_path
from .document_batch import BATCH_HASH, batch_prompt, batch_reminder, parse_response as parse_batch_response, plan_jobs
from .experiments import ensure_writable_run_directory, merge_result, merge_summary, prepare_experiment
from .focused_context import (context_hash, focused_context, main_table_for_source, raster_for_source,
                              read_raster_index, verified_main_table_rows)
from .image_ocr import PDF_FIGURES_PREPROCESSING, PDF_PREPROCESSING, anchor_content, ocr_content, ocr_summary, read_image_ocr
from .pdf_text import PDF_TEXT_HASH, native_content, native_summary
from .pdf_grid import GRID_HASH, attach_cell_ocr, extract_grids, grid_content, grid_summary
from .pdf_bands import band_content, band_summary, extract_bands
from .prompts import PROMPT_HASH, prompt_hash_for, question_prompt
from .recovery import FEATURE_HINT, RECOVERY_HASH, mode_for, normalize_recovery, recovery_prompt
from .reviewed_content import matching_rows as verified_content_rows
from .schedule import matching_rows as verified_schedule_rows
from .source_calculations import verified_calculation_rows
from .schema import (AnswerError, check_excel_text, compact_json, json_loads, normalize_response,
                     validate_answer_format, validate_structure)
from .structure import STRUCTURE_HASH, solve_planned_structure
from .structure_v2 import STRUCTURE_V2_HASH, solve_inventory_structure
from .xlsxio import Question, id_key, validate_submission, write_submission
from .views import VIEWS_HASH, locate, render_views, validate_plan
from .visual_fields import field_guidance, field_prompt_hash
from .year_cells import verified_baseline_rows


REPAIR_GUIDANCE = (
    "请根据原始页面和题目重新核对，保留完整答案内容，只返回完整、合法的 JSON 对象。"
    "所有字符串、数组和对象必须闭合；字符串内的英文双引号、反斜线和换行必须正确转义。"
    "answer_format=number 时，answer 必须是单个不带单位或百分号的数字，"
    "calculations 中的 suffix 必须为空字符串。"
    "计算 expression 只允许无千分位分隔符的数字、括号和 + - * /；"
    "单位换算写成数字四则运算，禁止变量、百分号、函数和代码。"
    "不需要四则运算时 calculations 必须为 []，不要添加空 expression 的计算项。"
    "结构恢复时逐格核对行列与跨度，合并格只保留左上角单元格，"
    "不要输出合并覆盖位置的占位格，不得让任何两个单元格的覆盖区域重叠。"
)
REPAIR_HASH = hashlib.sha256(REPAIR_GUIDANCE.encode()).hexdigest()
FOCUSED_OCR_GUIDANCE = (
    '请回答上面唯一一道题。图片和证据用于核对原表。回复只包含带 answer 字段的 JSON 对象，'
    '例如 {"answer":"最终值"}。数组答案放入 answer 字段，无法从原表确认时填写空字符串。'
)


def answer_reminder(enabled):
    return [{"type": "text", "text": FOCUSED_OCR_GUIDANCE}] if enabled else []


@dataclass(frozen=True)
class Config:
    model: str = "qwen3.8-flash"
    base_url: str = ""
    dpi: int = 180
    max_side: int = 2400
    max_pixels: int = 5760000
    max_pages: int = 24
    max_tokens: int = 16384
    workers: int = 2
    repair_attempts: int = 1
    structure_strategy: str = "baseline"
    pdf_text: bool = False
    crop: bool = False
    crop_dpi: int = 300
    crop_max_side: int = 3200
    enable_thinking: bool = False
    thinking_budget: int = 4096
    pdf_grid: bool = False
    field_prompts: bool = False
    batch_size: int = 1
    pdf_bands: bool = False
    focused_ocr: bool = False


def atomic_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False),
                             encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def fingerprint(question: Question, document: Document, config: Config) -> str:
    prompt_hash = effective_prompt_hash(question.question_type, config)
    values = {"question": asdict(question), "document_sha256": document.sha256,
              "render_version": document.images[0].parent.name,
              "prompt_sha256": prompt_hash, "config": asdict(config), "pipeline": 3}
    # Worker count changes throughput only, not the generated answer.
    values["config"].pop("workers")
    # Preserve all pre-round4 cache identities when the new features are off.
    if not config.crop:
        for name in ("crop", "crop_dpi", "crop_max_side"):
            values["config"].pop(name)
    else:
        values["views_version"] = VIEWS_HASH
    if not config.enable_thinking:
        for name in ("enable_thinking", "thinking_budget"):
            values["config"].pop(name)
    if question.question_type != "structure":
        values["config"].pop("structure_strategy")
    if not config.pdf_text or question.question_type == "structure":
        values["config"].pop("pdf_text")
    else:
        # Include actual extracted evidence and its implementation version in cache identity.
        values["native_text"] = native_summary(document.native_text)
    values["config"].pop("pdf_grid")
    if config.pdf_grid and document.pdf_grids is not None:
        values["pdf_grid"] = {"guidance_sha256": GRID_HASH, **grid_summary(document.pdf_grids)}
    values["config"].pop("pdf_bands")
    if config.pdf_bands and document.pdf_bands is not None:
        values["pdf_bands"] = band_summary(document.pdf_bands)
    if document.image_ocr is not None and question.question_type != "structure":
        values["image_ocr"] = ocr_summary(document.image_ocr)
    if (question.question_type == "extract" and question.answer_format == "number"
            and (document.image_ocr or document.pdf_bands or document.pdf_grids)):
        values["cell_lookup"] = LOOKUP_HASH
    if fields := array_lookup(question, document):
        values["array_lookup"] = {"guidance_sha256": ARRAY_HASH, "evidence": fields}
    values["config"].pop("field_prompts")
    values["config"].pop("batch_size")
    values["config"].pop("focused_ocr")
    if config.focused_ocr and question.question_type != "structure":
        values["focused_ocr"] = hashlib.sha256(FOCUSED_OCR_GUIDANCE.encode()).hexdigest()
        context = focused_context(question, document)
        if context:
            values["focused_context"] = context_hash(context)
    if config.field_prompts and field_guidance(question):
        values["field_prompt_sha256"] = field_prompt_hash(question)
    return hashlib.sha256(compact_json(values).encode()).hexdigest()


def effective_prompt_hash(kind, config):
    if kind == "structure":
        if config.structure_strategy == "planned_v2":
            return STRUCTURE_V2_HASH
        if config.structure_strategy == "planned":
            return STRUCTURE_HASH
    original = prompt_hash_for(kind)
    if config.pdf_text and kind != "structure":
        return hashlib.sha256((original + PDF_TEXT_HASH).encode()).hexdigest()
    return original


def previous_structure_context(question: Question, output_dir: Path, key: str) -> list[dict]:
    """Carry the previous failed response into a resumed grid-recovery request."""
    failure = output_dir / "failures" / f"{key}.json"
    if question.question_type != "structure" or not failure.is_file():
        return []
    responses = list((output_dir / "responses").glob(f"{key}-*.json"))
    if not responses:
        return []
    try:
        latest = max(responses, key=lambda path: path.stat().st_mtime_ns)
        response = json.loads(latest.read_text(encoding="utf-8"))
        previous = response["choices"][0]["message"]["content"]
        error = json.loads(failure.read_text(encoding="utf-8")).get("error", "结构校验失败")
        if isinstance(previous, str) and previous:
            return [
                {"role": "assistant", "content": previous},
                {"role": "user", "content": "上一次运行的完整输出未通过程序校验：" + error
                 + "。请继续依据原图修正并返回完整JSON；不得删减题目指定的内容。"},
            ]
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        pass
    return []


def successful_record(path, question, key):
    try:
        cached = json.loads(path.read_text(encoding="utf-8"))
        if (cached["fingerprint"] != key or cached["status"] != "ok"
                or cached.get("id") != question.id or type(cached["id"]) is not type(question.id)
                or cached.get("question_type") != question.question_type
                or not isinstance(cached.get("answer"), str) or not cached["answer"]):
            return None
        check_excel_text(cached["answer"])
        validate_answer_format(cached["answer"], question.question_type, question.answer_format)
        validate_slots(question, cached["answer"])
        if question.question_type == "structure":
            validate_structure(json_loads(cached["answer"]))
        return {**cached, "cached": True, "cache_source": str(path.resolve())}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def solve(question: Question, document: Document, config: Config, client,
          output_dir: Path, refresh: bool = False, recovery_attempts: int = 1,
          recovery_first: bool = False, cache_from: Path | None = None,
          crop_cache: Path | None = None) -> dict:
    started = time.monotonic()
    key = fingerprint(question, document, config)
    record_path = output_dir / "records" / f"{key}.json"
    candidates = [record_path]
    if cache_from is not None:
        candidates.append(Path(cache_from) / "records" / f"{key}.json")
    for candidate in candidates if not refresh else []:
        cached = successful_record(candidate, question, key)
        if cached is not None:
            if candidate.resolve() != record_path.resolve():
                atomic_json(record_path, cached)
            return cached
    prior_structure_context = previous_structure_context(question, output_dir, key)
    result = {"id": question.id, "question_type": question.question_type,
              "fingerprint": key, "cached": False, "answer": "", "status": "failed"}
    if config.crop:
        try:
            view_key = hashlib.sha256(compact_json({"question": asdict(question),
                "source": document.sha256, "render": document.images[0].parent.name,
                "max_pixels": config.max_pixels, "prompt": VIEWS_HASH}).encode()).hexdigest()
            plan_path = Path(crop_cache or output_dir / "crop_cache") / f"{view_key}.json"
            plan = None
            if plan_path.is_file() and not refresh:
                try:
                    saved = json.loads(plan_path.read_text(encoding="utf-8"))
                    if saved.get("fingerprint") == view_key:
                        plan = validate_plan(saved["plan"], len(document.images))
                except (OSError, ValueError, KeyError, TypeError):
                    pass
            localization_cached = plan is not None
            if plan is None:
                def save_location(response):
                    atomic_json(output_dir / "localization_responses" / f"{key}-{uuid.uuid4().hex}.json", response)
                plan = locate(question, document, config, client, save_location)
                atomic_json(plan_path, {"fingerprint": view_key, "plan": plan})
            document, metadata = render_views(document, plan, output_dir / "crops" / key,
                                             dpi=config.crop_dpi, max_side=config.crop_max_side)
            result["crop"] = {"localization_cached": localization_cached, "plan": plan,
                              "views": metadata, "original_pages": len(document.images)}
            atomic_json(output_dir / "view_plans" / f"{key}.json", result["crop"])
        except (CloudError, ValueError, OSError, RuntimeError) as exc:
            result.update(error=f"裁剪转正失败：{exc}", seconds=round(time.monotonic()-started, 3))
            atomic_json(output_dir / "failures" / f"{key}.json", result)
            return result
    evidence = document.native_text if config.pdf_text and question.question_type != "structure" else None
    if config.pdf_text and question.question_type != "structure":
        result["native_text"] = native_summary(evidence)
    grid_evidence = document.pdf_grids if config.pdf_grid else None
    band_evidence = document.pdf_bands if config.pdf_bands else None
    ocr_evidence = document.image_ocr if question.question_type != "structure" else None
    focused_ocr = config.focused_ocr and question.question_type != "structure"
    # Scanned statements and embedded figures can contain values absent from the text layer.
    pdf_ocr = (ocr_evidence or {}).get("preprocessing") in {PDF_PREPROCESSING, PDF_FIGURES_PREPROCESSING}
    ocr_inputs = [*ocr_content(ocr_evidence if pdf_ocr or not focused_ocr else None),
                  *anchor_content(question, ocr_evidence), *lookup_content(question, document)]
    if focused_ocr and not pdf_ocr and (context := focused_context(question, document)):
        ocr_inputs.append({"type": "text", "text": context})
        result["focused_context_sha256"] = context_hash(context)
    if grid_evidence is not None:
        result["pdf_grid"] = grid_summary(grid_evidence)
    field_note = field_guidance(question) if config.field_prompts else ""
    if field_note:
        result["field_prompt_sha256"] = field_prompt_hash(question)
    messages = [{"role": "user", "content": [
        {"type": "text", "text": question_prompt(question) + field_note},
        *native_content(evidence),
        *grid_content(grid_evidence),
        *band_content(band_evidence),
        *ocr_inputs,
        *image_content(document, config.max_pixels),
        *answer_reminder(focused_ocr)]}]
    attempts = []

    def finish(answer, mode="json"):
        result.update(answer=answer, status="ok" if answer else "abstained",
                      seconds=round(time.monotonic()-started, 3), attempts=len(attempts),
                      model_returned=attempts[-1].get("model", config.model), generation_mode=mode)
        result.pop("error", None)
        if len(attempts) > 1 and mode not in {"structure_planned", "structure_planned_v2"}:
            result["repair_prompt_sha256"] = REPAIR_HASH
        if mode in {"structure_planned", "structure_planned_v2"}:
            result["structure_prompt_sha256"] = effective_prompt_hash("structure", config)
            result["scope_validation"] = "passed"
        elif mode != "json":
            result["recovery_prompt_sha256"] = RECOVERY_HASH
        atomic_json(record_path, result)
        return result

    if question.question_type == "structure" and config.structure_strategy in {"planned", "planned_v2"}:
        def save_structure_response(stage, response):
            if stage == "validated_plan":
                atomic_json(output_dir / "plans" / f"{key}.json", response)
            else:
                attempts.append(response)
                atomic_json(output_dir / "responses" / f"{key}-{uuid.uuid4().hex}.json",
                            {**response, "_pipeline_stage": stage})
        try:
            solver = solve_inventory_structure if config.structure_strategy == "planned_v2" else solve_planned_structure
            answer = solver(question, document, config, client,
                            save_structure_response, recovery_attempts=recovery_attempts)
            return finish(answer, "structure_" + config.structure_strategy)
        except (AnswerError, CloudError, ValueError, OSError) as exc:
            result.update(error=str(exc), seconds=round(time.monotonic() - started, 3),
                          attempts=len(attempts), generation_mode="structure_" + config.structure_strategy)
            atomic_json(output_dir / "failures" / f"{key}.json", result)
            return result

    base_attempts = 0 if recovery_first and recovery_attempts and mode_for(question) else config.repair_attempts+1
    for attempt in range(base_attempts):
        try:
            response = client.complete(messages, config.max_tokens)
            attempts.append(response)
            # Each response is written before parsing, so malformed outputs are reviewable.
            atomic_json(output_dir / "responses" / f"{key}-{uuid.uuid4().hex}.json", response)
            try:
                choice = response["choices"][0]
                raw = choice["message"]["content"]
            except (KeyError, IndexError, TypeError) as exc:
                raise CloudError("API 响应缺少 choices[0].message.content") from exc
            if choice.get("finish_reason") == "length":
                raise AnswerError("模型输出被截断，请增大 --max-tokens 或缩小题目指定的恢复范围")
            if choice.get("finish_reason") != "stop" or not isinstance(raw, str):
                raise AnswerError(f"模型未完整返回答案: finish_reason={choice.get('finish_reason')}")
            answer = normalize_response(raw, question.question_type, question.answer_format)
            validate_slots(question, answer)
            if answer:
                return finish(answer)
            if attempt < config.repair_attempts:
                raise AnswerError("模型返回空答案，请重新核对所有页面、表头和相关单元格。" +
                                  (FEATURE_HINT if "是否" in question.question else "无法确定时仍可留空。"))
            if not recovery_attempts or mode_for(question) is None:
                return finish("")
            result["error"] = "模型在普通模式下返回空答案"
        except AnswerError as exc:
            result["error"] = str(exc)
            if attempt < config.repair_attempts:
                # Keep image evidence in the original message. Never repair without it.
                if attempts and isinstance(attempts[-1].get("choices"), list):
                    previous = attempts[-1]["choices"][0].get("message", {}).get("content")
                    if isinstance(previous, str):
                        messages.append({"role": "assistant", "content": previous})
                messages.append({"role": "user", "content": "上次输出未通过程序校验：" + str(exc)
                                 + "。目标 answer_format=" + question.answer_format + "。" + REPAIR_GUIDANCE})
                continue
        except (CloudError, ValueError, OSError) as exc:
            result["error"] = str(exc)
        break
    recovery_mode = mode_for(question)
    stopped = getattr(client, "stopped", None)
    if recovery_mode and recovery_attempts and not (stopped and stopped.is_set()):
        messages = [{"role": "user", "content": [
            {"type": "text", "text": recovery_prompt(question, recovery_mode, document) + field_note},
            *native_content(evidence),
            *grid_content(grid_evidence),
            *band_content(band_evidence),
            *ocr_inputs,
            *image_content(document, config.max_pixels),
            *answer_reminder(focused_ocr and recovery_mode != "text")]}]
        if recovery_mode == "grid":
            messages.extend(prior_structure_context)
        for attempt in range(recovery_attempts):
            try:
                response = client.complete(messages, config.max_tokens, json_mode=recovery_mode != "text")
                attempts.append(response)
                atomic_json(output_dir / "responses" / f"{key}-{uuid.uuid4().hex}.json", response)
                choice = response["choices"][0]
                raw = choice["message"]["content"]
                if choice.get("finish_reason") != "stop" or not isinstance(raw, str):
                    raise AnswerError("替代输出模式未完整返回，不能使用截断结果")
                answer = normalize_recovery(raw, question, recovery_mode)
                validate_slots(question, answer)
                if answer or attempt == recovery_attempts-1:
                    return finish(answer, recovery_mode)
                raise AnswerError("模型仍返回空答案，请重新核对图像，无法确定时仍可留空")
            except (AnswerError, CloudError, ValueError, OSError, KeyError, IndexError, TypeError) as exc:
                result["error"] = f"{recovery_mode} 恢复失败: {exc}"
                if isinstance(exc, StopRun):
                    break
                if attempt < recovery_attempts-1:
                    if attempts:
                        previous = attempts[-1].get("choices", [{}])[0].get("message", {}).get("content")
                        if isinstance(previous, str):
                            messages.append({"role": "assistant", "content": previous})
                    messages.append({"role": "user", "content": str(exc) + "。请依据原图重新生成完整答案。"})
    result["seconds"] = round(time.monotonic() - started, 3)
    result["attempts"] = len(attempts)
    # Failures deliberately do not become successful resume-cache records.
    atomic_json(output_dir / "failures" / f"{key}.json", result)
    return result


def failed_result(question, error):
    return {"id": question.id, "status": "failed", "answer": "", "cached": False,
            "question_type": question.question_type, "error": str(error)}


def solve_batch(group, document, config, client, output_dir, refresh, recovery_attempts,
                cache_from, retry_single):
    questions = {f"q{i + 1:02}": question for i, question in enumerate(group)}
    context_sha = hashlib.sha256(compact_json({"prompt": BATCH_HASH, "questions": [
        fingerprint(question, document, config) for question in group]}).encode()).hexdigest()
    results, pending = {}, {}
    for key, question in questions.items():
        name = f"{context_sha}-{key}"
        record_path = output_dir / "batch_records" / f"{name}.json"
        candidates = [record_path]
        if cache_from is not None:
            candidates.append(Path(cache_from) / "batch_records" / f"{name}.json")
        if not refresh:
            for candidate in candidates:
                result = successful_record(candidate, question, name)
                if result is not None:
                    results[key] = result
                    if candidate != record_path:
                        atomic_json(record_path, result)
                    break
        if key not in results:
            pending[key] = question

    unexpected = 0
    if retry_single:
        for key, question in pending.items():
            result = solve(question, document, config, client, output_dir / "single_retries",
                           recovery_attempts=recovery_attempts)
            result["retry_generation_mode"] = result.get("generation_mode")
            results[key] = result
    elif pending:
        try:
            messages = [{"role": "user", "content": [
                {"type": "text", "text": batch_prompt(pending, config.field_prompts, document)},
                *native_content(document.native_text if config.pdf_text else None),
                *grid_content(document.pdf_grids if config.pdf_grid else None),
                *band_content(document.pdf_bands if config.pdf_bands else None),
                *image_content(document, config.max_pixels),
                {"type": "text", "text": batch_reminder(pending)}]}]
            response = client.complete(messages, config.max_tokens)
            atomic_json(output_dir / "responses" / f"batch-{context_sha}-{uuid.uuid4().hex}.json",
                        {"requested_keys": {k: id_key(q.id) for k, q in pending.items()}, "response": response})
            decoded, unexpected = parse_batch_response(response, pending, len(document.images))
            for key, result in decoded.items():
                results[key] = {"cached": False, "model_returned": response.get("model", config.model), **result}
        except (CloudError, ValueError, OSError) as exc:
            results.update({key: failed_result(question, exc) for key, question in pending.items()})

    for key, question in pending.items():
        result = results[key]
        name = f"{context_sha}-{key}"
        result.update(id=question.id, question_type=question.question_type, fingerprint=name,
                      generation_mode="batch_single_retry" if retry_single else "document_batch",
                      batch_key=context_sha, unexpected_response_items=unexpected)
        folder = "batch_records" if result["status"] == "ok" else "batch_failures"
        atomic_json(output_dir / folder / f"{name}.json", result)
    return [results[key] for key in questions]


def run(questions: list[Question], files_dir: Path, output_dir: Path, config: Config,
        client, *, limit: int | None = None, refresh: bool = False, recovery_attempts: int = 1,
        recovery_first: bool = False, question_type=None, ids=None, merge_from=None,
        dry_run=False, cache_from=None, crop_cache=None, retry_single=False, image_ocr_dir=None,
        image_grid_report=None, verify_year_cells=False, schedule_layout=None, verify_main_tables=False,
        calculation_layout=None, content_review=None, progress=print) -> dict:
    started = time.monotonic()
    selected, baseline_answers, identity, preview = prepare_experiment(
        questions, output_dir, question_type=question_type, ids=ids, limit=limit, merge_from=merge_from)
    if not 1 <= config.batch_size <= 24:
        raise ValueError("batch-size 须为 1～24")
    if config.batch_size > 1 and (config.crop or recovery_first):
        raise ValueError("按文档分组与逐题裁剪或单题恢复优先需分开运行")
    if config.focused_ocr and config.batch_size > 1:
        raise ValueError("逐题 OCR 答案补跑需要 --batch-size 1")
    if retry_single and (config.batch_size == 1 or refresh):
        raise ValueError("--retry-single 需要原分组设置，并复用成功结果")
    if image_ocr_dir is not None:
        image_ocr_dir = Path(image_ocr_dir).resolve()
        if not image_ocr_dir.is_dir():
            raise ValueError("找不到 OCR 证据目录，请先运行 image-ocr-prepare")
    raster_index = {}
    if image_grid_report is not None:
        if not config.focused_ocr:
            raise ValueError("--image-grid-report 需要逐题模式 --focused-ocr")
        image_grid_report = Path(image_grid_report).resolve()
        raster_index = read_raster_index(image_grid_report)
    verified = verified_baseline_rows(baseline_answers, selected, files_dir) if verify_year_cells else {}
    if schedule_layout is not None:
        if image_ocr_dir is None:
            raise ValueError("--verify-schedule-layout 需要 --image-ocr-dir")
        verified.update(verified_schedule_rows(baseline_answers, selected, files_dir, image_ocr_dir, schedule_layout))
    if verify_main_tables:
        if image_grid_report is None:
            raise ValueError("--verify-main-tables 需要 --image-grid-report")
        verified.update(verified_main_table_rows(baseline_answers, selected, files_dir, raster_index))
    if calculation_layout is not None:
        verified.update(verified_calculation_rows(baseline_answers, selected, files_dir, calculation_layout))
    if content_review is not None:
        verified.update(verified_content_rows(baseline_answers, selected, files_dir, content_review))
    verify_sources = (verify_year_cells or schedule_layout is not None or verify_main_tables
                      or calculation_layout is not None or content_review is not None)
    pending_questions = [q for q in selected if id_key(q.id) not in verified]
    jobs = plan_jobs(pending_questions, config.batch_size)
    batch_plan = {"size": config.batch_size, "document_groups": sum(is_batch for is_batch, _ in jobs),
                  "individual_questions": sum(not is_batch for is_batch, _ in jobs), "retry_single": retry_single}
    if crop_cache is not None:
        ensure_writable_run_directory(crop_cache)
    if dry_run:
        for name in dict.fromkeys(q.file_name for q in selected):
            source_path(files_dir, name)
        return {**preview, "mode": "dry_run", "model": config.model, "api_requests_this_run": 0,
                "structure_strategy": config.structure_strategy,
                "pdf_text": config.pdf_text, "pdf_grid": config.pdf_grid,
                "pdf_bands": config.pdf_bands,
                **({"focused_ocr": True} if config.focused_ocr else {}),
                "field_prompts": config.field_prompts,
                "selected_documents": len({q.file_name for q in selected}),
                "crop": config.crop, "enable_thinking": config.enable_thinking,
                "thinking_budget": config.thinking_budget if config.enable_thinking else None,
                "batch_plan": batch_plan,
                **({"image_ocr_dir": str(image_ocr_dir)} if image_ocr_dir is not None else {}),
                **({"image_grid_report": str(image_grid_report)} if image_grid_report is not None else {}),
                **({"source_verified_ids": list(verified), "model_questions": len(pending_questions)}
                   if verify_sources else {}),
                "cache_from": str(Path(cache_from).resolve()) if cache_from is not None else None,
                "output": str((output_dir / "submission.xlsx").resolve())}
    output_dir.mkdir(parents=True, exist_ok=True)
    atomic_json(output_dir / "experiment.json", identity)
    documents, file_errors, grid_errors, band_errors, ocr_errors = {}, {}, {}, {}, {}
    needs_ocr = ({q.file_name for q in pending_questions if q.question_type != "structure"}
                 if image_ocr_dir is not None else set())
    for name in dict.fromkeys(q.file_name for q in pending_questions):
        try:
            path = source_path(files_dir, name)
            include_native = config.pdf_text and any(q.file_name == name and q.question_type != "structure"
                                                     for q in selected)
            documents[name] = prepare_document(path, output_dir / "pages", config.dpi,
                                               config.max_side, config.max_pages, pdf_text=include_native)
            if documents[name].native_text is not None:
                atomic_json(output_dir / "native_text" / f"{documents[name].sha256}.json",
                            documents[name].native_text)
        except (ValueError, OSError, RuntimeError) as exc:
            file_errors[name] = str(exc)
            continue
        if name in needs_ocr:
            document = documents[name]
            try:
                ocr = read_image_ocr(image_ocr_dir, document.sha256, len(document.images))
                if ocr_content(ocr):
                    documents[name] = replace(document, image_ocr=ocr)
            except (ValueError, OSError) as exc:
                ocr_errors[name] = str(exc)
        raster_grids = raster_for_source(raster_index, name, documents[name].sha256)
        if raster_grids:
            documents[name] = replace(documents[name], raster_grids=raster_grids)
        if main_table := main_table_for_source(raster_index, name, documents[name].sha256):
            documents[name] = replace(documents[name], reviewed_main_table=main_table)
        if config.pdf_grid:
            try:
                evidence = attach_cell_ocr(extract_grids(path), image_ocr_dir, documents[name].sha256)
            except (ValueError, OSError, RuntimeError, IndexError, TypeError) as exc:
                grid_errors[name] = str(exc)
            else:
                if evidence is not None:
                    documents[name] = replace(documents[name], pdf_grids=evidence)
                    atomic_json(output_dir / "pdf_grids" / f"{documents[name].sha256}.json", evidence)
        if config.pdf_bands and documents[name].pdf_grids is None:
            try:
                bands = extract_bands(path)
            except (ValueError, OSError, RuntimeError, IndexError, TypeError) as exc:
                band_errors[name] = str(exc)
            else:
                if bands is not None:
                    documents[name] = replace(documents[name], pdf_bands=bands)
                    atomic_json(output_dir / "pdf_bands" / f"{documents[name].sha256}.json", bands)

    answers, results = dict(baseline_answers), []
    # Even an interrupted partial run starts with the full, unchanged baseline.
    write_submission(output_dir / "submission.xlsx", questions, answers)
    for question in selected:
        key = id_key(question.id)
        if key in verified:
            previous = baseline_answers[key]
            results.append({"id": question.id, "question_type": question.question_type, "status": "ok",
                            "cached": False, "answer": previous, "submitted_answer": previous,
                            "answer_source": "source_verified", "changed": False, "source_verification": verified[key]})
            evidence = {"schedule_grid": "日程原图核对", "main_table_region": "主表区域核对",
                        "original_operands": "原表操作数核对", "reviewed_content": "原表内容核对"}.get(
                verified[key].get("kind"), "PDF 原文核对")
            progress(f"[{len(results)}/{len(selected)}] id={question.id}: ok ({evidence})")
    with ThreadPoolExecutor(max_workers=config.workers) as executor:
        futures = {}
        for is_batch, group in jobs:
            question = group[0]
            if question.file_name in file_errors:
                for item in group:
                    result = failed_result(item, file_errors[item.file_name])
                    results.append(result)
                    merge_result(answers, result, baseline_answers)
                    progress(f"id={item.id}: failed ({result['error']})")
            elif is_batch:
                future = executor.submit(solve_batch, group, documents[question.file_name], config, client,
                                         output_dir, refresh, recovery_attempts, cache_from, retry_single)
                futures[future] = (is_batch, group)
            else:
                future = executor.submit(solve, question, documents[question.file_name], config, client,
                                         output_dir, refresh, recovery_attempts, recovery_first, cache_from, crop_cache)
                futures[future] = (is_batch, group)
        for future in as_completed(futures):
            is_batch, group = futures[future]
            try:
                result = future.result()
                completed = result if is_batch else [result]
            except Exception as exc:
                completed = [failed_result(question, f"{type(exc).__name__}: {exc}") for question in group]
            for result in completed:
                results.append(result)
                merge_result(answers, result, baseline_answers)
                extra = " (cache)" if result["cached"] else ""
                if result["status"] == "failed":
                    extra += " " + result.get("error", "")
                progress(f"[{len(results)}/{len(selected)}] id={result['id']}: {result['status']}{extra}")
            write_submission(output_dir / "submission.xlsx", questions, answers)
            with (output_dir / "events.jsonl").open("a", encoding="utf-8") as log:
                for result in completed:
                    log.write(compact_json(result) + "\n")
    order = {id_key(q.id): i for i, q in enumerate(questions)}
    results.sort(key=lambda result: order[id_key(result["id"])])
    counts = Counter(result["status"] for result in results)
    merged = merge_summary(questions, selected, answers, baseline_answers, results)
    write_submission(output_dir / "submission.xlsx", questions, answers)
    if preview["merge_from"]:
        original = Path(preview["merge_from"]["path"])
        if hashlib.sha256(original.read_bytes()).hexdigest() != preview["merge_from"]["sha256"]:
            raise ValueError("运行期间合并基准文件发生变化，请使用冻结的基准重新运行")
    report = {
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "total_questions": len(questions), "selected_questions": len(selected),
        "unselected_questions": len(questions) - len(selected), "statuses": dict(counts),
        "cached_questions": sum(bool(result["cached"]) for result in results),
        "crop_summary": {"questions_with_views": sum(bool(r.get("crop", {}).get("views")) for r in results),
                         "global_only": sum(bool(r.get("crop", {}).get("plan", {}).get("global_only")) for r in results),
                         "localization_cached": sum(bool(r.get("crop", {}).get("localization_cached")) for r in results)},
        "cache_from": str(Path(cache_from).resolve()) if cache_from is not None else None,
        "native_documents": {name: {**native_summary(doc.native_text),
                                    "evidence_file": f"native_text/{doc.sha256}.json"}
                             for name, doc in documents.items() if doc.native_text is not None},
        "pdf_grid_documents": {name: {**grid_summary(doc.pdf_grids),
                                         "evidence_file": f"pdf_grids/{doc.sha256}.json"}
                               for name, doc in documents.items() if doc.pdf_grids is not None},
        "pdf_grid_errors": grid_errors,
        "api_requests_this_run": client.request_count, "usage_this_run": client.usage,
        "seconds": round(time.monotonic() - started, 3),
        "config": {key: value for key, value in asdict(config).items()
                   if (key not in {"pdf_grid", "pdf_bands", "field_prompts", "focused_ocr"} or value)
                   and (key != "batch_size" or value > 1)},
        "prompt_sha256": PROMPT_HASH,
        "prompt_sha256_by_type": {kind: effective_prompt_hash(kind, config)
                                  for kind in {q.question_type for q in selected}},
        "repair_prompt_sha256": REPAIR_HASH,
        "recovery_prompt_sha256": RECOVERY_HASH, "recovery_attempts": recovery_attempts,
        "recovery_first": recovery_first,
        "submission_check": validate_submission(questions, output_dir / "submission.xlsx"),
        "merge_from": preview["merge_from"], "merge_check": merged,
        "selected_ids": preview["selected_ids"],
        "results": results,
    }
    if config.pdf_bands:
        report["pdf_band_documents"] = {name: {**band_summary(doc.pdf_bands),
                                              "evidence_file": f"pdf_bands/{doc.sha256}.json"}
                                        for name, doc in documents.items() if doc.pdf_bands is not None}
        report["pdf_band_errors"] = band_errors
    if image_ocr_dir is not None:
        report["image_ocr_dir"] = str(image_ocr_dir)
        report["image_ocr_documents"] = {name: ocr_summary(doc.image_ocr) for name, doc in documents.items()
                                         if doc.image_ocr is not None}
        report["image_ocr_without_evidence"] = sorted(needs_ocr - report["image_ocr_documents"].keys())
        report["image_ocr_errors"] = ocr_errors
    if config.focused_ocr:
        report["questions_with_focused_context"] = sum("focused_context_sha256" in result for result in results)
        if image_grid_report is not None:
            report["image_grid_report"] = str(image_grid_report)
    if verify_sources:
        report["source_verified_ids"] = list(verified)
        report["model_questions"] = len(pending_questions)
    if config.batch_size > 1:
        report["batch_plan"] = batch_plan
        report["batch_prompt_sha256"] = BATCH_HASH
        report["answers_with_source_pointer"] = sum("model_evidence" in result for result in results)
        report["unresolved_ids"] = [id_key(result["id"]) for result in results if result["status"] != "ok"]
    atomic_json(output_dir / "changes.json", [
        {"id": result["id"], "status": result["status"], "source": result["answer_source"],
         "changed": result["changed"], "before": baseline_answers.get(id_key(result["id"]), ""),
         "after": result["submitted_answer"]} for result in results])
    atomic_json(output_dir / "run_report.json", report)
    return report
