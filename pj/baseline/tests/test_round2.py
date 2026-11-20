"""Regression cases from round 1; all model responses here are synthetic."""

from dataclasses import replace
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import manage
from tableqa.schema import AnswerError, compact_json
from tableqa.structure import parse_plan
from tableqa.xlsxio import read_rows
import test_round1 as fixtures
from test_round1 import ScriptedClient, header_answer, plan


class RoundTwoTests(unittest.TestCase):
    setUp = fixtures.RoundOneTests.setUp
    tearDown = fixtures.RoundOneTests.tearDown
    execute = fixtures.RoundOneTests.execute

    def v2(self):
        self.config = replace(self.config, structure_strategy="planned_v2")

    def inventory(self):
        p = plan()
        return {k: v for k, v in p.items() if k not in ("row_count", "col_count")}

    def cells(self):
        return {"answer": {"cells": header_answer()["cells"]}}

    def sparse_grid(self):
        return {"answer": {"texts": {"a": "A", "b": "B", "c": "C"},
                           "grid": [{"row": 0, "cells": ["a", "b", "c"]}]}}

    def test_self_consistent_bare_plan_is_accepted(self):
        # The final response for 649 fixed its counts but omitted the envelope.
        self.assertEqual(parse_plan(compact_json(plan())), plan())

    def test_inventory_counts_and_cells_only_reach_submission(self):
        self.v2()
        client = ScriptedClient([{"plan": self.inventory()}, self.cells()])
        report = self.execute(client)
        self.assertEqual(report["statuses"], {"ok": 1})
        self.assertEqual(client.request_count, 2)
        answer = json.loads(report["results"][0]["answer"])
        self.assertEqual((answer["row_count"], answer["col_count"]), (3, 3))
        self.assertTrue(report["merge_check"]["unselected_unchanged"])
        rows = read_rows(self.root / "experiment/submission.xlsx", {"id", "answer"})
        self.assertEqual([r["answer"] for r in rows[1:]], ["unchanged text", "7"])
        resumed = self.execute(ScriptedClient([]))
        self.assertEqual(resumed["cached_questions"], 1)
        self.assertEqual(resumed["api_requests_this_run"], 0)

    def test_contradictory_counts_are_repaired_not_silently_overwritten(self):
        self.v2()
        invalid = {**plan(), "row_count": 2}
        wrong_dimensions = {"answer": {**header_answer(), "row_count": 1}}
        client = ScriptedClient([{"plan": invalid}, {"plan": self.inventory()},
                                 wrong_dimensions, self.cells()])
        report = self.execute(client)
        self.assertEqual(report["statuses"], {"ok": 1})
        self.assertEqual(client.request_count, 4)
        for index in (1, 3):
            # Diagnosis and original images must be in the same fresh request.
            self.assertEqual(len(client.messages[index]), 1)
            content = client.messages[index][0]["content"]
            self.assertIn("上次失败", content[0]["text"])
            self.assertTrue(any(p.get("type") == "image_url" for p in content))

    def test_missing_real_blank_is_repaired_before_acceptance(self):
        self.v2()
        incomplete = self.cells()
        incomplete["answer"]["cells"] = incomplete["answer"]["cells"][1:]
        corrected = self.cells()
        corrected["answer"]["cells"][0]["text"] = ""
        client = ScriptedClient([{"plan": self.inventory()}, incomplete, corrected])
        report = self.execute(client)
        self.assertEqual(report["statuses"], {"ok": 1})
        self.assertIn("缺失位置", client.messages[-1][0]["content"][0]["text"])

    def test_sparse_grid_repairs_missing_text_and_wrong_width(self):
        self.v2()
        missing_text = self.sparse_grid()
        del missing_text["answer"]["texts"]["c"]
        wrong_width = self.sparse_grid()
        wrong_width["answer"]["grid"][0]["cells"].pop()
        client = ScriptedClient([{"plan": self.inventory()}, {"answer": ""}, {"answer": ""},
                                 missing_text, wrong_width, self.sparse_grid()])
        report = self.execute(client, recovery_attempts=3)
        self.assertEqual(report["statuses"], {"ok": 1})
        self.assertEqual(client.request_count, 6)
        self.assertIn("texts", client.messages[4][0]["content"][0]["text"])
        self.assertIn("长度", client.messages[5][0]["content"][0]["text"])
        self.assertEqual(json.loads(report["results"][0]["answer"])["row_count"], 3)

    def test_nonrectangular_merge_and_full_table_nulls_are_rejected(self):
        self.v2()
        self.questions[0] = replace(self.questions[0], question="恢复整个表格")
        invalid = {"answer": {"texts": {"a": "merged", "b": "B"}, "grid": [
            {"row": 0, "cells": ["a", "a", "b"]},
            {"row": 1, "cells": ["a", None, None]},
        ]}}
        missing = self.sparse_grid()
        corrected = {"answer": {"texts": {"a": "merged", "b": "B", "c": "", "d": "D"}, "grid": [
            {"row": 0, "cells": ["a", "a", "b"]},
            {"row": 1, "cells": ["a", "a", "c"]},
            {"row": 2, "cells": ["d", "d", "d"]},
        ]}}
        client = ScriptedClient([{"plan": self.inventory()}, {"answer": ""}, {"answer": ""},
                                 invalid, missing, corrected])
        report = self.execute(client, recovery_attempts=3)
        self.assertEqual(report["statuses"], {"ok": 1})
        self.assertEqual(client.request_count, 6)
        self.assertIn("矩形", client.messages[4][0]["content"][0]["text"])
        self.assertIn("缺失位置", client.messages[5][0]["content"][0]["text"])

    def test_exhausted_grid_repairs_retain_scored_answer(self):
        self.v2()
        client = ScriptedClient([{"plan": self.inventory()}] + [{"answer": ""}] * 5)
        report = self.execute(client, recovery_attempts=3)
        self.assertEqual(report["statuses"], {"failed": 1})
        self.assertEqual(client.request_count, 6)
        self.assertEqual(report["results"][0]["submitted_answer"], self.old_answers["structure"])
        self.assertFalse(list((self.root / "experiment/records").glob("*.json")))

    def test_round2_entry_locks_selection_and_baseline_without_credentials(self):
        args = manage.upstream_args("round2", ["--dry-run"])
        self.assertEqual(args[0], "run")
        ids = args[args.index("--ids") + 1].split(",")
        self.assertEqual(len(ids), 13)
        self.assertIn("869", ids)
        self.assertEqual(Path(args[args.index("--merge-from") + 1]).parent.name, "baseline_71_10")
        for extra in (["--ids", "1"], ["--limit=1"], ["--merge-from", "other.xlsx"],
                      ["--question-type=extract"], ["--structure-strategy", "baseline"], ["--sheet", "other"]):
            with self.assertRaises(ValueError):
                manage.upstream_args("round2", extra)
        with patch.object(manage, "load_env", side_effect=AssertionError("No credentials")), \
             patch("baseline.main", return_value=0), patch("os.chdir"):
            self.assertEqual(manage.main(["round2", "--dry-run"]), 0)


if __name__ == "__main__":
    unittest.main()
