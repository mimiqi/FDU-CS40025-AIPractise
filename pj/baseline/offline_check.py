"""Offline integration check using real inputs and hand-written test responses.

No model inference, no HTTP, no competition submission is generated for delivery.
Temporary predictions only exercise the pipeline, then are removed.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
from unittest.mock import patch

from tableqa.documents import document_info, file_hash, prepare_document, source_path
from tableqa.pipeline import Config, atomic_json, run
from tableqa.pdf_text import PDF_TEXT_GUIDANCE
from tableqa.round3 import load_selection, sample_questions
from tableqa.schema import AnswerError, normalize_response
from tableqa.structure import PLAN_PROMPT, requested_positions
from tableqa.structure_v2 import PLAN_PROMPT as INVENTORY_PROMPT
from tableqa.xlsxio import read_questions, read_rows, validate_submission


ROOT = Path(__file__).resolve().parent
DATA = ROOT.parent / "multimodal_table_recognition"


def fixture_structure() -> dict:
    # Hand-transcribed test fixture for the first row / first three columns of 001.pdf.
    rows = [
        ["公司名称", "工具名称", "国别", "功能"],
        ["OpenAI", "AgentKit", "美国"],
        ["OpenAI", "Agent SDK", "美国"],
        ["OpenAI", "Responses API", "美国"],
        ["CrewAI", "CrewAI", "美国"],
        ["LangChain", "LangChain", "美国"],
        ["微软", "AutoGen", "美国"],
        ["字节跳动", "扣子", "中国"],
        ["百度", "AgentBuilder", "中国"],
        ["腾讯", "元器智能体平台", "中国"],
        ["华为", "Versatile-AI", "中国"],
    ]
    return {"row_count": 11, "col_count": 4, "cells": [
        {"text": text, "row": r, "col": c, "rowspan": 1, "colspan": 1}
        for r, row in enumerate(rows) for c, text in enumerate(row)
    ]}


class OfflineFixtureClient:
    """Injected test double. Never instantiate QwenClient in an offline check."""

    def __init__(self, questions):
        self.questions = {q.question: q for q in questions}
        self.request_count = 0  # Actual HTTP requests, always zero.
        self.fixture_calls = 0
        self.usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        self.seen = Counter()

    def complete(self, messages, max_tokens, *, json_mode=True):
        content = messages[0]["content"]
        if not any(part.get("type") == "image_url" for part in content):
            raise AssertionError("测试请求没有携带真实文档的页面图像")
        prompt = content[0]["text"]
        question_text = json.loads(prompt.split("题目数据：\n", 1)[1])["question"]
        question = self.questions[question_text]
        self.fixture_calls += 1
        self.seen[question.question_type] += 1
        if question.question_type == "structure" and self.seen["structure"] == 1:
            raw = "{intentionally invalid JSON for repair test"
        elif question.question_type == "structure":
            raw = json.dumps({"answer": fixture_structure()}, ensure_ascii=False)
        elif question.question_type == "extract":
            raw = json.dumps({"answer": "全场景低代码开发工具平台，支持拖拽式工作流设计。"}, ensure_ascii=False)
        else:
            # Intentionally wrong scalar verifies that Decimal arithmetic replaces it.
            raw = json.dumps({"answer": "999", "calculations": [
                {"index": None, "expression": "3+1+1+1", "decimals": 0, "suffix": ""}
            ]})
        return {"model": "offline-fixture-NOT-A-MODEL",
                "choices": [{"finish_reason": "stop", "message": {"content": raw}}]}


class RoundOneFixtureClient:
    """Synthetic 4x4 geometry only. These answers never leave a temporary directory."""
    def __init__(self, questions):
        self.questions = {q.question.replace(q.file_name, "该文档"): q for q in questions}
        self.request_count = 0
        self.fixture_calls = 0
        self.usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

    def complete(self, messages, max_tokens, **kwargs):
        content = messages[0]["content"]
        assert any(part.get("type") == "image_url" for part in content)
        prompt = content[0]["text"]
        q = self.questions[json.loads(prompt.split("题目数据：\n", 1)[1])["question"]]
        self.fixture_calls += 1
        plan = {"row_count": 4, "col_count": 4, "header_rows": 1,
                "row_labels": [f"synthetic row {i}" for i in range(4)],
                "column_labels": [f"synthetic col {i}" for i in range(4)]}
        if prompt.startswith(PLAN_PROMPT):
            payload = {"plan": plan}
        else:
            positions = requested_positions(q, plan)
            assert positions is not None, "当前结构题的请求范围尚未被识别"
            payload = {"answer": {"row_count": 4, "col_count": 4, "cells": [
                {"text": f"synthetic-{r}-{c}", "row": r, "col": c, "rowspan": 1, "colspan": 1}
                for r, c in sorted(positions)]}}
        return {"model": "offline-fixture-NOT-A-MODEL", "choices": [
            {"finish_reason": "stop", "message": {"content": json.dumps(payload)}}]}


class RoundTwoFixtureClient(RoundOneFixtureClient):
    def complete(self, messages, max_tokens, **kwargs):
        content = messages[0]["content"]
        assert any(part.get("type") == "image_url" for part in content)
        prompt = content[0]["text"]
        q = self.questions[json.loads(prompt.split("题目数据：\n", 1)[1])["question"]]
        self.fixture_calls += 1
        p = {"row_count": 4, "col_count": 4, "header_rows": 1,
             "row_labels": [f"synthetic row {i}" for i in range(4)],
             "column_labels": [f"synthetic column {i}" for i in range(4)]}
        if prompt.startswith(INVENTORY_PROMPT):
            payload = {"plan": {k: v for k, v in p.items() if k not in ("row_count", "col_count")}}
        else:
            positions = requested_positions(q, p)
            assert positions is not None
            payload = {"answer": {"cells": [
                {"text": f"synthetic-{r}-{c}", "row": r, "col": c, "rowspan": 1, "colspan": 1}
                for r, c in sorted(positions)]}}
        return {"model": "offline-fixture-NOT-A-MODEL", "choices": [
            {"finish_reason": "stop", "message": {"content": json.dumps(payload)}}]}


class RoundThreeFixtureClient:
    """Check real native evidence, while generating deliberately synthetic answers."""
    def __init__(self):
        self.request_count = 0
        self.fixture_calls = 0
        self.usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

    def complete(self, messages, max_tokens, **kwargs):
        parts = messages[0]["content"]
        fields = json.loads(parts[0]["text"].split("题目数据：\n", 1)[1])
        native = next(p["text"] for p in parts if p.get("text", "").startswith(PDF_TEXT_GUIDANCE))
        payload = json.loads(native[len(PDF_TEXT_GUIDANCE):])
        assert payload["coordinates"] == "rendered-page-normalized-1000"
        assert len(payload["pages"]) == sum(p["type"] == "image_url" for p in parts)
        words = [w for page in payload["pages"] for w in page["words"]]
        assert words and len({w[0] for w in words}) == len(words)
        assert all(len(w) == 6 and isinstance(w[-1], str) and w[1] <= w[3] and w[2] <= w[4] for w in words)
        self.fixture_calls += 1
        fmt = fields["answer_format"]
        answer = ["offline-fixture", 123] if fmt == "json_array" else "123" if fmt in {"number", "json"} else "offline-fixture"
        return {"model": "offline-fixture-NOT-A-MODEL", "choices": [
            {"finish_reason": "stop", "message": {"content": json.dumps({"answer": answer})}}]}


def verify_round3(questions, work):
    frozen = ROOT / "runs/baseline_71_30/submission.xlsx"
    if not frozen.is_file():
        return {"status": "skipped", "reason": "No 71.30 snapshot exists yet"}
    selected = load_selection(ROOT, DATA)
    sample = sample_questions(selected)
    before_hash = file_hash(frozen)
    original = read_rows(frozen, {"id", "answer"})
    config = Config(model="offline-fixture-NOT-A-MODEL", workers=1, pdf_text=True)
    smoke_client = RoundThreeFixtureClient()
    smoke = run(questions, DATA / "files", work / "round3_smoke", config, smoke_client,
                ids=",".join(str(q.id) for q in sample), merge_from=frozen,
                progress=lambda _: None)
    smoke_rows = read_rows(work / "round3_smoke/submission.xlsx", {"id", "answer"})
    smoke_ids = {str(q.id) for q in sample}
    assert smoke["statuses"] == {"ok": 6} and smoke_client.fixture_calls == 6
    assert len(smoke_rows) == 908 and smoke["merge_check"]["preserved_questions"] == 902
    assert all(a == b for a, b in zip(original, smoke_rows) if str(a["id"]) not in smoke_ids)
    full_client = RoundThreeFixtureClient()
    full = run(questions, DATA / "files", work / "round3", config, full_client,
               ids=",".join(str(q.id) for q in selected), merge_from=frozen,
               cache_from=work / "round3_smoke", progress=lambda _: None)
    merged = read_rows(work / "round3/submission.xlsx", {"id", "answer"})
    ids = {str(q.id) for q in selected}
    assert len(merged) == 908 and [x["id"] for x in merged] == [q.id for q in questions]
    assert all(before == after and type(before["id"]) is type(after["id"])
               for before, after in zip(original, merged) if str(before["id"]) not in ids)
    assert full["statuses"] == {"ok": 198} and full["cached_questions"] == 6
    assert full_client.fixture_calls == 192 and len(full["native_documents"]) == 21
    assert full["merge_check"]["preserved_questions"] == 710
    assert full["submission_check"] == {"rows": 908, "nonempty": 905, "blank": 3, "format_valid": True}
    assert full["merge_check"]["blank_ids"] == ["241", "459", "869"]
    assert file_hash(frozen) == before_hash
    # This rechecks the PDF hashes after reading/rendering all selected documents.
    assert load_selection(ROOT, DATA) == selected
    print("[离线PDF实验] 6题试跑、198题合并、6题缓存复用及其余710题逐项不变均通过")
    return {"status": "passed", "selected_questions": 198, "preserved_questions": 710,
            "smoke_questions": 6, "smoke_preserved_questions": 902, "reused_smoke_results": 6,
            "native_documents": 21, "native_pages": sum(x["pages"] for x in full["native_documents"].values()),
            "largest_native_evidence_characters": max(x["characters"] for x in full["native_documents"].values()),
            "fixture_responses": 198, "api_calls": 0, "model_inference_verified": False,
            "unselected_unchanged": True, "xlsx_values_and_id_order_verified": True,
            "baseline_sha256": before_hash}


def verify() -> dict:
    question_path = DATA / "tests.xlsx"
    template_path = DATA / "submit-template.xlsx"
    hashes_before = {str(p): file_hash(p) for p in (question_path, template_path)}
    fixes = json.loads((ROOT / "configs/downloaded_data_fixes.json").read_text(encoding="utf-8"))
    questions = read_questions(question_path, fixes=fixes)
    expected_types = {"structure": 39, "extract": 653, "thinking": 216}
    if len(questions) != 908 or dict(Counter(q.question_type for q in questions)) != expected_types:
        raise AssertionError("数据版本与当前离线测试不一致，请重新核对题单")
    by_id = {str(q.id): q for q in questions}
    assert by_id["63"].question_type == "extract"
    assert by_id["569"].file_name == "060.pdf"
    names = list(dict.fromkeys(q.file_name for q in questions))
    paths = [source_path(DATA / "files", name) for name in names]
    info = {p.name: document_info(p) for p in paths}
    assert len(paths) == 89 and sum(v["pages"] for v in info.values()) == 97
    assert all(v["bytes"] > 0 for v in info.values())
    selected = questions[:3]
    assert [str(q.id) for q in selected] == ["1", "2", "3"]
    assert [q.question_type for q in selected] == ["structure", "extract", "thinking"]
    assert all(q.file_name == "001.pdf" for q in selected)
    config = Config(model="offline-fixture-NOT-A-MODEL", workers=1, repair_attempts=1)
    round1_check = {"status": "skipped", "reason": "No frozen baseline exists yet"}
    round2_check = {"status": "skipped", "reason": "No 71.10 snapshot exists yet"}
    with tempfile.TemporaryDirectory(prefix="tableqa-offline-") as temporary:
        work = Path(temporary)
        rendered = {}
        # Check both PDF pagination and all supplied image file types.
        for name in ["001.pdf", "002.pdf", "010.png", "011.jpg", "027.webp"]:
            document = prepare_document(DATA / "files" / name, work / "pages")
            assert len(document.images) == document_info(DATA / "files" / name)["pages"]
            assert all(p.stat().st_size > 0 for p in document.images)
            rendered[name] = len(document.images)
        client = OfflineFixtureClient(selected)
        first = run(questions, DATA / "files", work / "pipeline", config, client,
                    limit=3, recovery_attempts=0, progress=lambda message: print("[离线测试] " + message))
        assert first["statuses"] == {"ok": 3}
        assert first["submission_check"] == {"rows": 908, "nonempty": 3, "blank": 905, "format_valid": True}
        assert first["results"][0]["attempts"] == 2 and client.fixture_calls == 4
        assert first["results"][2]["answer"] == "6"
        submission = work / "pipeline/submission.xlsx"
        rows = read_rows(submission, {"id", "answer"})
        assert [row["id"] for row in rows] == [q.id for q in questions]
        assert all(row["answer"] in (None, "") for row in rows[3:])
        validate_submission(questions, submission)
        second_client = OfflineFixtureClient(selected)
        second = run(questions, DATA / "files", work / "pipeline", config, second_client,
                     limit=3, recovery_attempts=0, progress=lambda message: print("[离线续跑] " + message))
        assert second["cached_questions"] == 3 and second_client.fixture_calls == 0
        assert second["submission_check"] == first["submission_check"]
        try:
            normalize_response('{"answer":"1+1","calculations":[{"index":null,"expression":"__import__(0)"}]}', "thinking", "number")
        except AnswerError:
            pass
        else:
            raise AssertionError("数值校验未拒绝不允许的表达式")
        frozen = ROOT / "runs/baseline_70_40/submission.xlsx"
        if frozen.is_file():
            before_hash = file_hash(frozen)
            round1_client = RoundOneFixtureClient(questions)
            round1 = run(questions, DATA / "files", work / "round1",
                         Config(model="offline-fixture-NOT-A-MODEL", workers=1,
                                structure_strategy="planned"), round1_client,
                         question_type="structure", merge_from=frozen, recovery_attempts=0,
                         progress=lambda message: print("[离线结构实验] " + message))
            assert round1["selected_questions"] == 39 and round1["statuses"] == {"ok": 39}
            assert round1["merge_check"]["preserved_questions"] == 869
            assert round1["merge_check"]["unselected_unchanged"]
            original = {str(x["id"]): x["answer"] for x in read_rows(frozen, {"id", "answer"})}
            merged = {str(x["id"]): x["answer"] for x in read_rows(work / "round1/submission.xlsx", {"id", "answer"})}
            assert all(merged[str(q.id)] == original[str(q.id)] for q in questions if q.question_type != "structure")
            assert file_hash(frozen) == before_hash and round1_client.fixture_calls == 78
            round1_check = {"status": "passed", "selected_questions": 39,
                            "preserved_questions": 869, "unselected_unchanged": True,
                            "fixture_responses": 78, "api_calls": 0,
                            "all_structure_ranges_recognized": True,
                            "model_inference_verified": False}
        frozen_v2 = ROOT / "runs/baseline_71_10/submission.xlsx"
        if frozen_v2.is_file():
            from manage import upstream_args
            args = upstream_args("round2", ["--dry-run"])
            ids = args[args.index("--ids") + 1]
            before_hash = file_hash(frozen_v2)
            round2_client = RoundTwoFixtureClient(questions)
            round2 = run(questions, DATA / "files", work / "round2",
                         Config(model="offline-fixture-NOT-A-MODEL", workers=1,
                                structure_strategy="planned_v2"), round2_client,
                         ids=ids, question_type="structure", merge_from=frozen_v2,
                         progress=lambda message: print("[离线13题实验] " + message))
            assert round2["selected_questions"] == 13 and round2["statuses"] == {"ok": 13}
            assert round2["merge_check"]["preserved_questions"] == 895
            assert round2["merge_check"]["unselected_unchanged"]
            original = read_rows(frozen_v2, {"id", "answer"})
            merged = read_rows(work / "round2/submission.xlsx", {"id", "answer"})
            assert [x["id"] for x in original] == [x["id"] for x in merged] == [q.id for q in questions]
            selected_ids = set(ids.split(","))
            assert all(before == after and type(before["id"]) is type(after["id"])
                       for before, after in zip(original, merged) if str(before["id"]) not in selected_ids)
            assert file_hash(frozen_v2) == before_hash and round2_client.fixture_calls == 26
            assert round2["submission_check"] == {"rows": 908, "nonempty": 906, "blank": 2, "format_valid": True}
            round2_check = {"status": "passed", "selected_questions": 13,
                            "preserved_questions": 895, "unselected_unchanged": True,
                            "xlsx_values_and_id_order_verified": True, "baseline_sha256": before_hash,
                            "fixture_responses": 26, "api_calls": 0, "model_inference_verified": False}
        round3_check = verify_round3(questions, work)
    assert hashes_before == {str(p): file_hash(p) for p in (question_path, template_path)}
    return {
        "status": "passed", "mode": "offline_fixture", "model_inference_verified": False,
        "api_calls": 0, "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "question_count": len(questions), "types": expected_types,
        "referenced_documents": len(paths), "pages": sum(v["pages"] for v in info.values()),
        "sample_ids": [q.id for q in selected], "sample_types": [q.question_type for q in selected],
        "rendered_samples": rendered, "first_run_fixture_responses": client.fixture_calls,
        "resumed_run_fixture_responses": second_client.fixture_calls,
        "export_check": first["submission_check"],
        "checks": ["dataset_fixes", "all_referenced_files", "pdf_and_image_rendering",
                   "three_question_types", "invalid_json_retry", "decimal_recalculation",
                   "xlsx_ids_and_blank_rows", "resume_cache", "reject_invalid_expression",
                   "source_workbooks_unchanged"],
        "source_workbook_sha256": hashes_before,
        "round1_check": round1_check,
        "round2_check": round2_check,
        "round3_check": round3_check,
        "note": "使用手写测试响应验证程序流程；未运行模型，不代表答题正确率。临时预测文件已清理。",
    }


def main() -> int:
    # Enforce no network even if a future refactor accidentally instantiates a client.
    with patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("离线测试禁止网络请求")):
        report = verify()
    report_path = ROOT / "runs/offline/verification.json"
    atomic_json(report_path, report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"离线验证报告：{report_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
