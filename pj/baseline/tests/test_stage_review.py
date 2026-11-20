import unittest

from tableqa.source_proposals import array_candidate
from tableqa.stage_review import holdout_passed, score_group
from tableqa.xlsxio import Question


class StageReviewTests(unittest.TestCase):
    def test_scores_a_win_a_loss_and_retains_the_baseline_on_missing_proposal(self):
        ids = ("1", "2", "3", "4")
        rows = [{"id": key, "file_name": f"{key}.pdf", "question_type": "extract"} for key in ids]
        questions = {key: Question(key, f"{key}.pdf", "extract", "题干", answer_format="number") for key in ids}
        before = dict.fromkeys(ids, "12")
        proposals = {key: {"answer": "15"} for key in ("1", "2", "4")}
        labels = {"1": {"answer": "15.0"}, "2": {"answer": "12"}, "3": {"answer": "12"},
                  "4": {"status": "ambiguous"}}
        result = score_group(rows, questions, before, proposals, labels)
        self.assertEqual(result["counts"], {"win": 1, "loss": 1, "both_match": 1, "ambiguous": 1})
        self.assertEqual(result["net"], 0)
        self.assertEqual(result["scored"], 3)

    def test_holdout_requires_every_release_condition(self):
        risk = {"scored": 32, "net": 6, "losses": 2, "win_documents": 3}
        control = {"scored": 16, "losses": 0}
        self.assertTrue(holdout_passed({"holdout_risk": risk, "holdout_control": control}))
        for field, value in (("scored", 31), ("net", 5), ("losses", 3), ("win_documents", 2)):
            with self.subTest(field=field):
                self.assertFalse(holdout_passed({"holdout_risk": risk | {field: value},
                                                 "holdout_control": control}))
        self.assertFalse(holdout_passed({"holdout_risk": risk, "holdout_control": control | {"losses": 1}}))
        self.assertFalse(holdout_passed({"holdout_risk": risk, "holdout_control": control | {"scored": 15}}))

    def test_ordered_array_requires_distinct_cells_in_one_region(self):
        question = Question(1, "a.pdf", "extract", "请按表中顺序列出以下字段的答案：甲、乙。", answer_format="json_array")
        first = {"page": 1, "region_bbox": [0, 0, 20, 20], "cell_bbox": [0, 5, 8, 8],
                 "index": 0, "source_text": "1,234"}
        second = first | {"index": 1, "cell_bbox": [8, 5, 16, 8], "source_text": "5"}
        self.assertEqual(array_candidate(question, {"fields": [first, second]}), ('["1234","5"]', 1))
        for replacement in ({"region_bbox": [0, 20, 20, 40]}, {"cell_bbox": first["cell_bbox"]}, {"page": 2}):
            self.assertIsNone(array_candidate(question, {"fields": [first, second | replacement]}))
