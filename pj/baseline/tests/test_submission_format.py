from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tableqa.submission_format import array_number_json, excel_number, plan, verify_export, workbook_answers
from tableqa.xlsxio import Question, write_submission


class SubmissionFormatTests(unittest.TestCase):
    def test_array_keeps_order_precision_and_text(self):
        raw = '["12","001","",["0.100","25%",1234567890123456.123456789]]'
        converted, count = array_number_json(raw)
        self.assertEqual(converted, '[12,"001","",[0.100,"25%",1234567890123456.123456789]]')
        self.assertEqual(count, 2)
        self.assertEqual(array_number_json('[ "ABC", 1.25 ]'), ('[ "ABC", 1.25 ]', 0))

    def test_decimal_cell_conversion_skips_leading_zeros_and_excess_precision(self):
        self.assertEqual(excel_number("-15.50"), Decimal("-15.50"))
        self.assertIsNone(excel_number("001"))
        self.assertIsNone(excel_number("0.1234567890123456"))
        self.assertIsNone(excel_number("9007199254740993"))

    def test_export_changes_only_selected_cells_and_preserves_numeric_values(self):
        questions = [Question("1", "table.pdf", "extract", "余额", answer_format="number"),
                     Question("2", "table.pdf", "extract", "多个金额", answer_format="json_array"),
                     Question("3", "table.pdf", "extract", "编号和金额", answer_format="json_array"),
                     Question("4", "table.pdf", "extract", "无值项", answer_format="number"),
                     Question("5", "table.pdf", "extract", "当前差额", answer_format="number")]
        original = {"1": "42.125", "2": '["25",""]', "3": '["23","24"]', "4": "", "5": 0}
        with TemporaryDirectory() as directory:
            output = Path(directory) / "submission.xlsx"
            for mode, selected, actual, cell_type in [
                ("excel-numbers", "1", 42.125, float),
                ("json-numbers", "2", '[25,""]', str),
            ]:
                planned, changes = plan(questions, original, mode)
                self.assertEqual([item["id"] for item in changes], [selected])
                write_submission(output, questions, planned)
                verify_export(output, planned)
                decoded = workbook_answers(output)
                self.assertIs(type(decoded[selected]), cell_type)
                self.assertEqual(decoded[selected], actual)
                self.assertEqual(decoded["3"], original["3"])
                self.assertEqual(decoded["5"], 0)
