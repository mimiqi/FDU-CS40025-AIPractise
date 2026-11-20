import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pymupdf

from tableqa.documents import file_hash
from tableqa.pdf_row_audit import audit_question, page_stripes
from tableqa.raster_evidence import red_rectangles
from tableqa.reviewed_content import matching_rows
from tableqa.source_rankings import operands as ranking_operands, rank
from tableqa.source_review_audit import audit, review_status, reviewed_changes
from tableqa.xlsxio import Question


DATA = Path(__file__).resolve().parents[2] / "multimodal_table_recognition" / "files"


class OfflineSourceEvidenceTests(unittest.TestCase):
    def test_rotated_pdf_distinguishes_wrong_row_from_same_row(self):
        with pymupdf.open(DATA / "063.pdf") as document:
            stripes = list(page_stripes(document[0]))
        target = ("Cathedral Peak 3 (SA)", "Mean annual rainfall (mm)")
        self.assertEqual(audit_question(stripes, target, "1134")["status"], "value_only_found_elsewhere")
        self.assertEqual(audit_question(stripes, target, "1504")["status"], "value_present_on_row")
        self.assertEqual(audit_question(stripes, target, "1504")["evidence"]["direction"], [0, -1])

    def test_ambiguous_target_is_not_called_a_mismatch(self):
        stripes = [{"line": "Example row 34"}, {"line": "Example row 56"}]
        result = audit_question(stripes, ("Example row", "Value"), "11")
        self.assertEqual(result["status"], "row_not_unique_or_not_readable")

    def test_transparent_black_lines_separate_touching_red_boxes(self):
        boxes = red_rectangles(DATA / "089.png")
        self.assertEqual(len(boxes), 10)
        for index, first in enumerate(boxes):
            x0, y0, x1, y1 = first["bbox_px"]
            for second in boxes[index + 1:]:
                sx0, sy0, sx1, sy1 = second["bbox_px"]
                self.assertTrue(x1 <= sx0 or sx1 <= x0 or y1 <= sy0 or sy1 <= y0)

    def test_reviewed_content_only_keeps_matching_current_answers(self):
        source = DATA / "031.png"
        question = Question("304", source.name, "extract", "Select the first score.", answer_format="number")
        entry = {"source_sha256": file_hash(source), "questions": {"304": {
            "question": question.question, "answer": "9.3", "evidence": "First Nota cell reads 9,3."}}}
        with TemporaryDirectory() as folder:
            review = Path(folder) / "review.json"
            review.write_text(json.dumps({source.name: entry}), encoding="utf-8")
            records = matching_rows({"304": "9.3"}, [question], DATA, review)
            self.assertEqual(records["304"]["review_sha256"], file_hash(review))
            self.assertEqual(records["304"]["source_sha256"], file_hash(source))
            self.assertFalse(matching_rows({"304": "9.4"}, [question], DATA, review))
            row = entry["questions"]["304"]
            row.update(answer="", evidence="The score cell has a dash for missing data.")
            review.write_text(json.dumps({source.name: entry}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "依据为空"):
                matching_rows({"304": ""}, [question], DATA, review)
            row["verified_blank"] = True
            review.write_text(json.dumps({source.name: entry}), encoding="utf-8")
            self.assertTrue(matching_rows({"304": ""}, [question], DATA, review)["304"]["verified_blank"])
            self.assertFalse(matching_rows({"304": "9.4"}, [question], DATA, review))
            entry["source_sha256"] = "changed"
            review.write_text(json.dumps({source.name: entry}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "源文件指纹不一致"):
                matching_rows({"304": "9.3"}, [question], DATA, review)

    def test_review_audit_distinguishes_structure_formatting_from_spans(self):
        question = Question("1", "table.pdf", "structure", "Restore the header.", answer_format="json")
        cell = {"row": 0, "col": 0, "rowspan": 1, "colspan": 1, "text": "Score¹"}
        structure = {"row_count": 1, "col_count": 2, "cells": [cell]}
        reference = json.dumps(structure)
        cell["text"] = "Score 1"
        self.assertEqual(review_status(question, json.dumps(structure), reference), "representation_only")
        cell["colspan"] = 2
        self.assertEqual(review_status(question, json.dumps(structure), reference), "review_needed")

    def test_review_audit_flags_conflicting_sources_and_missing_titles(self):
        first = Question("1", "table.png", "extract", "What is the value?", answer_format="number")
        second = Question("2", "table.png", "extract", "What is the title?", answer_format="string")
        reviews = {"1": [{"answer": "1"}, {"answer": "2"}], "2": [{"answer": ""}]}
        result = audit([first, second], reviews, {"1": "1", "2": "Table"}, {"1": "2", "2": ""})
        self.assertEqual([row["status"] for row in result], ["conflicting_evidence", "source_value_missing"])
        self.assertEqual([row["reference_status"] for row in result], ["conflicting_evidence", "matches"])

    def test_source_comparison_requires_a_supported_answer_and_reference_mismatch(self):
        questions = [Question(str(i), "table.png", "extract", f"Read field {i}.", answer_format="string")
                     for i in range(1, 6)]
        evidence = {"1": [{"answer": "Correct"}], "2": [{"answer": "Correct"}, {"answer": "Different"}],
                    "3": [{"answer": ""}], "4": [{"answer": "Correct"}]}
        before = {"1": "Wrong", "2": "Wrong", "3": "Proposed title", "4": "Correct", "5": "Original"}
        candidate = {"1": "Correct", "2": "Correct", "3": "", "4": "Correct", "5": "Guessed"}
        rows = audit(questions, evidence, candidate, before)
        self.assertEqual(reviewed_changes(rows, before), [{"id": "1", "before": "Wrong", "after": "Correct",
                                                           "evidence": evidence["1"]}])

    def test_ranking_checks_all_expected_rows_before_returning_ties(self):
        rows = [(50, [[12, 50, "outside"], [420, 455, "9"]]),
                (80, [[12, 51, "First"], [420, 455, "0.9658"]]),
                (100, [[12, 51, "Lower"], [420, 455, "0.9"]]),
                (120, [[12, 51, "Second"], [420, 455, "0.96580"]])]
        spec = {"y": [75, 125], "label": [10, 100], "metric": [400, 480],
                "expected_count": 3, "operation": "max", "return": "label"}
        cells = ranking_operands(rows, spec)
        self.assertEqual(rank(cells, spec, "string"), (None, [0, 2]))
        self.assertEqual(rank(cells, spec, "json_array"), ('["First","Second"]', [0, 2]))
        self.assertIsNone(ranking_operands(rows[:-1], spec))

    def test_ranking_reads_associated_value_from_the_winner_row(self):
        spec = {"y": [75, 125], "metric": [400, 480], "related": [700, 780],
                "expected_count": 2, "operation": "max", "return": "related"}
        rows = [(80, [[420, 455, "6652"], [723, 765, "36.6"]]),
                (120, [[420, 455, "3159"], [723, 765, "38.8"]])]
        self.assertEqual(rank(ranking_operands(rows, spec), spec, "number"), ("36.6", [0]))


if __name__ == "__main__":
    unittest.main()
