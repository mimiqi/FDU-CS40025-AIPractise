import json
import unittest

from tableqa.answer_scope import structure_scope, validate_slots
from tableqa.document_batch import parse_response
from tableqa.schema import AnswerError
from tableqa.xlsxio import Question


class AnswerScopeTests(unittest.TestCase):
    def test_explicit_fields_keep_empty_positions(self):
        question = Question("1", "source.jpg", "extract", "请按表中顺序列出以下字段的答案：日期、单位、负责人。",
                            answer_format="json_array")
        validate_slots(question, '["","元",""]')
        with self.assertRaises(AnswerError):
            validate_slots(question, '["元"]')
        raw = json.dumps({"answers": [{"key": "q01", "answer": ["元"]}]})
        response = {"choices": [{"finish_reason": "stop", "message": {"content": raw}}]}
        self.assertEqual(parse_response(response, {"q01": question}, 1)[0]["q01"]["status"], "failed")
        archived, _ = parse_response(response, {"q01": question}, 1, enforce_slots=False)
        self.assertEqual(archived["q01"]["status"], "ok")

    def test_union_of_requested_axes_reports_missing_left_cell(self):
        question = Question("2", "source.pdf", "structure", "恢复第一行和第一列。", answer_format="json")
        value = {"row_count": 2, "col_count": 2, "cells": [
            {"row": 0, "col": 0, "rowspan": 1, "colspan": 2, "text": "header"},
        ]}
        result = structure_scope(question, json.dumps(value))
        self.assertEqual(result["status"], "scope_gap")
        self.assertIn("(1, 0)", result["details"])

    def test_source_outline_distinguishes_missing_blank_from_invented_cell(self):
        question = Question("2", "source.png", "structure", "恢复表头。", answer_format="json")
        evidence = {"row_count": 2, "col_count": 3, "top_rows": 1, "outside_table": [[0, 0]]}
        cells = [
            {"row": 0, "col": 1, "rowspan": 1, "colspan": 1, "text": "Label"},
            {"row": 0, "col": 2, "rowspan": 1, "colspan": 1, "text": ""},
        ]
        value = {"row_count": 2, "col_count": 3, "cells": cells}
        self.assertEqual(structure_scope(question, json.dumps(value), evidence)["status"], "covered")
        self.assertEqual(structure_scope(question, json.dumps(value))["status"], "scope_gap")
        missing = {**value, "cells": cells[:1]}
        self.assertIn("(0, 2)", structure_scope(question, json.dumps(missing), evidence)["details"])
        invented = {**value, "cells": [{**cells[1], "col": 0}, *cells]}
        self.assertIn("表格外的位置", structure_scope(question, json.dumps(invented), evidence)["details"])

    def test_quoted_row_order_requires_all_requested_positions(self):
        question = Question("242", "source.png", "extract", '提取“Two times a year”一行的全部数据，并按照“Inland、Mild、Total”的顺序返回。',
                            answer_format="json_array")
        validate_slots(question, '["9","","8"]')
        with self.assertRaises(AnswerError):
            validate_slots(question, '["9","8"]')
