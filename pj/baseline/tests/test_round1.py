"""Offline integration tests: selection, preservation, two stages and recovery."""

from dataclasses import replace
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

import baseline
import manage
from tableqa.cloud import StopRun
from tableqa.documents import Document
from tableqa.experiments import prepare_experiment, select_questions
from tableqa.pipeline import Config, fingerprint, run
from tableqa.schema import AnswerError, compact_json
from tableqa.structure import parse_plan, requested_positions, validate_scope
from tableqa.xlsxio import Question, read_rows, write_submission


def grid(rows=3, cols=3):
    return {"row_count": rows, "col_count": cols, "cells": [
        {"text": f"r{r}c{c}", "row": r, "col": c, "rowspan": 1, "colspan": 1}
        for r in range(rows) for c in range(cols)]}


def plan(rows=3, cols=3, headers=1):
    return {"row_count": rows, "col_count": cols, "header_rows": headers,
            "row_labels": [f"row {r}" for r in range(rows)],
            "column_labels": [f"column {c}" for c in range(cols)]}


def header_answer(rows=3, cols=3):
    value = grid(rows, cols)
    value["cells"] = value["cells"][:cols]
    return value


class ScriptedClient:
    """No networking; every response is synthetic and its sequence is asserted."""
    def __init__(self, payloads):
        self.payloads = iter(payloads)
        self.request_count = 0
        self.usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        self.messages = []

    def complete(self, messages, max_tokens, **kwargs):
        self.request_count += 1
        self.messages.append(json.loads(json.dumps(messages)))
        value = next(self.payloads)
        if isinstance(value, Exception):
            raise value
        return {"model": "synthetic-test-only", "choices": [
            {"finish_reason": "stop", "message": {"content": compact_json(value)}}]}


class RoundOneTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="pj-round1-test-")
        self.root = Path(self.tmp.name)
        self.image = self.root / "table.png"
        Image.new("RGB", (40, 40), "white").save(self.image)
        self.questions = [
            Question("structure", "table.png", "structure", "恢复表头行结构", answer_format="json"),
            Question("extract", "table.png", "extract", "提取一个值", answer_format="string"),
            Question("thinking", "table.png", "thinking", "计算数量", answer_format="number"),
        ]
        self.old_answers = {"structure": compact_json(header_answer()), "extract": "unchanged text", "thinking": "7"}
        self.base = self.root / "baseline.xlsx"
        write_submission(self.base, self.questions, self.old_answers)
        self.base_hash = hashlib.sha256(self.base.read_bytes()).hexdigest()
        self.config = Config(model="synthetic-test-only", workers=1, repair_attempts=1,
                             structure_strategy="planned")
        self.network = patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("No network in tests"))
        self.network.start()

    def tearDown(self):
        self.network.stop()
        self.tmp.cleanup()

    def execute(self, client, **kwargs):
        options = dict(question_type="structure", merge_from=self.base, recovery_attempts=0,
                       progress=lambda _: None)
        options.update(kwargs)
        return run(self.questions, self.root, self.root / "experiment", self.config, client, **options)

    def test_selection_intersection_order_and_invalid_ids(self):
        self.assertEqual(select_questions(self.questions, ids="thinking,structure"),
                         [self.questions[0], self.questions[2]])
        self.assertEqual(select_questions(self.questions, question_type="structure", ids="thinking,structure"),
                         [self.questions[0]])
        for ids in ("missing", "structure,", ""):
            with self.assertRaises(ValueError):
                select_questions(self.questions, ids=ids)
        with self.assertRaises(ValueError):
            select_questions(self.questions, question_type="extract", ids="thinking")

    def test_dry_run_is_read_only_and_needs_no_credentials(self):
        report = self.execute(None, dry_run=True)
        self.assertEqual(report["selected_ids"], ["structure"])
        self.assertEqual(report["preserved_questions"], 2)
        self.assertEqual(report["api_requests_this_run"], 0)
        self.assertFalse((self.root / "experiment").exists())
        with patch.object(manage, "load_env", side_effect=AssertionError("Must not load credentials")), \
             patch.object(baseline, "main", return_value=0), patch("os.chdir"):
            self.assertEqual(manage.main(["round1", "--dry-run"]), 0)

    def test_partial_run_requires_base_and_protects_snapshot(self):
        with self.assertRaisesRegex(ValueError, "merge-from"):
            prepare_experiment(self.questions, self.root / "x", ids="structure")
        with self.assertRaises(ValueError):
            prepare_experiment(self.questions, self.root, ids="structure",
                               merge_from=self.root / "submission.xlsx")
        frozen = self.root / "frozen"
        frozen.mkdir()
        (frozen / "manifest.json").write_text('{"kind":"baseline_snapshot"}', encoding="utf-8")
        with self.assertRaises(ValueError):
            prepare_experiment(self.questions, frozen / "nested", merge_from=self.base)

    def test_modified_frozen_baseline_is_rejected(self):
        (self.root / "manifest.json").write_text(json.dumps({
            "kind": "baseline_snapshot", "files_sha256": {self.base.name: "wrong-digest"}
        }), encoding="utf-8")
        with self.assertRaises(ValueError):
            prepare_experiment(self.questions, self.root.parent / "separate-output",
                               merge_from=self.base, question_type="structure")

    def test_success_merge_and_resume_preserve_unselected_answers(self):
        new_answer = header_answer()
        new_answer["cells"][0]["text"] = "new header"
        client = ScriptedClient([{"plan": plan()}, {"answer": new_answer}])
        first = self.execute(client)
        self.assertEqual(first["statuses"], {"ok": 1})
        self.assertEqual(first["api_requests_this_run"], 2)
        self.assertEqual(first["merge_check"]["changed_questions"], 1)
        self.assertTrue(first["merge_check"]["unselected_unchanged"])
        rows = read_rows(self.root / "experiment/submission.xlsx", {"id", "answer"})
        self.assertEqual([x["id"] for x in rows], [q.id for q in self.questions])
        self.assertEqual([x["answer"] for x in rows[1:]], ["unchanged text", "7"])
        self.assertEqual(hashlib.sha256(self.base.read_bytes()).hexdigest(), self.base_hash)
        self.assertEqual(len(list((self.root / "experiment/plans").glob("*.json"))), 1)
        second = self.execute(ScriptedClient([]))
        self.assertEqual(second["cached_questions"], 1)
        self.assertEqual(second["api_requests_this_run"], 0)
        self.assertEqual(second["results"][0]["submitted_answer"], first["results"][0]["submitted_answer"])

    def test_failure_and_request_budget_keep_previous_answer(self):
        report = self.execute(ScriptedClient([StopRun("fixture budget reached")]))
        self.assertEqual(report["statuses"], {"failed": 1})
        self.assertEqual(report["merge_check"]["baseline_fallback_questions"], 1)
        self.assertEqual(report["submission_check"]["nonempty"], 3)
        self.assertEqual(report["results"][0]["submitted_answer"], self.old_answers["structure"])
        self.assertFalse(report["results"][0]["changed"])

    def test_abstained_scalar_keeps_old_answer(self):
        report = self.execute(ScriptedClient([{"answer": ""}, {"answer": ""}]), question_type="extract")
        self.assertEqual(report["statuses"], {"abstained": 1})
        self.assertEqual(report["results"][0]["submitted_answer"], "unchanged text")

    def test_file_failure_preserves_base_and_is_reported(self):
        self.image.unlink()
        report = self.execute(ScriptedClient([]))
        self.assertEqual(report["statuses"], {"failed": 1})
        self.assertEqual(report["merge_check"]["baseline_fallback_questions"], 1)

    def test_plan_and_scope_errors_trigger_image_grounded_repair(self):
        wrong_plan = plan()
        wrong_plan["row_labels"] = ["header only"]
        incomplete = header_answer()
        incomplete["cells"] = incomplete["cells"][:1]
        client = ScriptedClient([{"plan": wrong_plan}, {"plan": plan()},
                                 {"answer": incomplete}, {"answer": header_answer()}])
        report = self.execute(client)
        self.assertEqual(report["statuses"], {"ok": 1})
        self.assertEqual(report["results"][0]["attempts"], 4)
        self.assertTrue(all(any(part.get("type") == "image_url" for part in m[0]["content"])
                            for m in client.messages))
        self.assertIn("请求范围校验失败", client.messages[-1][-1]["content"])

    def test_grid_recovery_also_enforces_scope(self):
        grid_answer = {"row_count": 3, "col_count": 3,
                       "texts": {"a": "A", "b": "B", "c": "C"},
                       "grid": [["a", "b", "c"], [None] * 3, [None] * 3]}
        client = ScriptedClient([{"plan": plan()}, {"answer": ""}, {"answer": ""}, {"answer": grid_answer}])
        report = self.execute(client, recovery_attempts=1)
        self.assertEqual(report["statuses"], {"ok": 1})
        self.assertEqual(report["results"][0]["attempts"], 4)

    def test_failed_planned_run_does_not_poison_resume_cache(self):
        first = self.execute(ScriptedClient([StopRun("fixture stop")]))
        self.assertEqual(first["statuses"], {"failed": 1})
        second = self.execute(ScriptedClient([{"plan": plan()}, {"answer": header_answer()}]))
        self.assertEqual(second["statuses"], {"ok": 1})
        self.assertEqual(second["cached_questions"], 0)

    def test_changed_selection_requires_separate_output(self):
        self.execute(ScriptedClient([{"plan": plan()}, {"answer": header_answer()}]))
        with self.assertRaisesRegex(ValueError, "输出目录"):
            self.execute(ScriptedClient([]), question_type="thinking", dry_run=True)

    def test_cache_does_not_depend_on_unrelated_prompt_or_workers(self):
        document = Document("fixturehash", (self.image,))
        question = self.questions[1]
        key = fingerprint(question, document, self.config)
        self.assertEqual(key, fingerprint(question, document, replace(self.config, workers=3, structure_strategy="baseline")))
        with patch.dict("tableqa.prompts.PROMPTS", {"structure": "unrelated change"}):
            self.assertEqual(key, fingerprint(question, document, self.config))
        with patch.dict("tableqa.prompts.PROMPTS", {"extract": "relevant change"}):
            self.assertNotEqual(key, fingerprint(question, document, self.config))


class StructureScopeTests(unittest.TestCase):
    def test_union_rejects_intersection_and_accepts_all_requested_positions(self):
        q = Question("fixture", "table.png", "structure", "恢复第一行和前两列", answer_format="json")
        p = plan()
        required = requested_positions(q, p)
        self.assertEqual(len(required), 7)
        value = grid()
        value["cells"] = [c for c in value["cells"] if (c["row"], c["col"]) in required]
        validate_scope(value, q, p)
        value["cells"] = value["cells"][:2]
        with self.assertRaisesRegex(AnswerError, "缺失位置"):
            validate_scope(value, q, p)

    def test_headers_require_whole_table_dimensions_and_exclude_body(self):
        q = Question("fixture", "table.png", "structure", "恢复表头行结构", answer_format="json")
        validate_scope(header_answer(), q, plan())
        with self.assertRaises(AnswerError):
            validate_scope(header_answer(1), q, plan())
        with self.assertRaisesRegex(AnswerError, "范围外"):
            validate_scope(grid(), q, plan())

    def test_merged_cell_crossing_requested_boundary_keeps_full_span(self):
        q = Question("fixture", "table.png", "structure", "恢复表头行结构", answer_format="json")
        p = plan(3, 2)
        value = {"row_count": 3, "col_count": 2, "cells": [
            {"text": "merged", "row": 0, "col": 0, "rowspan": 2, "colspan": 1},
            {"text": "header", "row": 0, "col": 1, "rowspan": 1, "colspan": 1}]}
        validate_scope(value, q, p)

    def test_empty_real_cells_are_required_and_unknown_ranges_are_not_guessed(self):
        q = Question("fixture", "table.png", "structure", "恢复表头行结构", answer_format="json")
        value = header_answer()
        value["cells"][0]["text"] = ""
        validate_scope(value, q, plan())
        custom = replace(q, question="恢复阴影标记区域")
        self.assertIsNone(requested_positions(custom, plan()))

    def test_plan_rejects_inconsistent_inventory_and_invalid_sizes(self):
        p = plan()
        self.assertEqual(parse_plan(compact_json({"plan": p})), p)
        for invalid in ({**p, "row_count": 1}, {**p, "header_rows": 4}, {**p, "row_count": True}, None):
            with self.assertRaises(AnswerError):
                parse_plan(compact_json({"plan": invalid}))


if __name__ == "__main__":
    unittest.main()
