import unittest

from tableqa.answer_consistency import check_answers
from tableqa.xlsxio import Question


class AnswerConsistencyTests(unittest.TestCase):
    def test_duplicate_group_uses_original_bytes_and_table_hint(self):
        questions = [
            Question(1, "a.png", "extract", "Amount?", "top", "number"),
            Question(2, "b.png", "extract", "Amount?", "top", "number"),
            Question(3, "b.png", "extract", "Amount?", "bottom", "number"),
            Question(4, "c.png", "extract", "Amount?", "top", "number"),
        ]
        hashes = {"a.png": "same", "b.png": "same", "c.png": "different"}
        rules = {"equivalent": [], "arithmetic": []}
        answers = {"1": "2", "2": "2.00", "3": "20", "4": "40"}
        rows = check_answers(questions, answers, hashes, rules)
        self.assertEqual([(row["ids"], row["status"]) for row in rows], [(["1", "2"], "consistent")])
        answers["2"] = "3"
        self.assertEqual(check_answers(questions, answers, hashes, rules)[0]["status"], "conflict")

    def test_arithmetic_keeps_decimals_and_blank_array_slots(self):
        questions = [
            Question(1, "table.png", "extract", "Amounts?", answer_format="json_array"),
            Question(2, "table.png", "thinking", "Total?", answer_format="number"),
        ]
        rules = {"equivalent": [], "arithmetic": [
            {"target": "2", "terms": {"1[0]": 1, "1[1]": 1}, "evidence": "Sum two amounts."}
        ]}
        hashes = {"table.png": "table"}
        for value, total, expected in [
            ('["0.1",0.2]', "0.3", "consistent"),
            ('["0.1",0.2]', "0.4", "conflict"),
            ('["",0.2]', "0.2", "missing_value"),
            ('[0.2]', "0.2", "missing_value"),
        ]:
            with self.subTest(value=value, total=total):
                result, = check_answers(questions, {"1": value, "2": total}, hashes, rules)
                self.assertEqual(result["status"], expected)
