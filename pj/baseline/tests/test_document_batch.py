import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from PIL import Image

from tableqa.document_batch import parse_response, plan_jobs
from tableqa.documents import file_hash
from tableqa.image_ocr import FORMAT as OCR_FORMAT, GUIDANCE as OCR_GUIDANCE
from tableqa.pipeline import Config, run
from tableqa.schema import AnswerError
from tableqa.xlsxio import Question, read_rows, write_submission


def response(payload, finish_reason="stop"):
    return {"model": "fixture", "choices": [{"finish_reason": finish_reason,
                                             "message": {"content": json.dumps(payload)}}]}


class Client:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.calls = []
        self.request_count = 0
        self.usage = {}
        self.stopped = SimpleNamespace(is_set=lambda: False)

    def complete(self, messages, max_tokens, **kwargs):
        self.request_count += 1
        self.calls.append(messages)
        return next(self.responses)


class DocumentBatchTests(unittest.TestCase):
    def setUp(self):
        self.questions = [Question(str(i), "same.png", "extract", f"请提取“probe {i}”对应的值。", answer_format="number")
                          for i in range(1, 5)]

    def test_plan_never_combines_documents_or_structure_questions(self):
        q = Question("5", "same.png", "structure", "header", answer_format="json")
        other = Question("6", "other.png", "extract", "value", answer_format="number")
        jobs = plan_jobs([*self.questions, q, other], 3)
        self.assertEqual(jobs, [(False, (q,)), (True, tuple(self.questions[:3])),
                                (True, (self.questions[3],)), (True, (other,))])

    def test_response_maps_keys_and_keeps_calculation_per_question(self):
        compute = Question("8", "same.png", "thinking", "subtract", answer_format="number")
        results, unknown = parse_response(response({"answers": [
            {"key": "q02", "answer": "placeholder", "calculations": [
                {"index": None, "expression": "(2.25-4.5)", "decimals": 2, "suffix": ""}]},
            {"key": "q01", "answer": "17", "evidence": {"page": 1, "anchor": "row A, column B"}},
            {"key": "q09", "answer": "100"},
        ]}), {"q01": self.questions[0], "q02": compute}, 1)
        self.assertEqual((results["q01"]["answer"], results["q02"]["answer"], unknown), ("17", "-2.25", 1))
        self.assertEqual(results["q01"]["model_evidence"]["page"], 1)
        with self.assertRaises(AnswerError):
            parse_response(response({"answers": []}, "length"), {"q01": self.questions[0]}, 1)

    def test_bare_array_is_read_by_key_and_still_validates_each_item(self):
        replies = [{"key": "q02", "answer": 22}, {"key": "q01", "answer": 11},
                   {"key": "q03", "answer": 33}, {"key": "q03", "answer": 99},
                   {"key": "q04", "answer": "15%"}, {"key": "q77", "answer": 77}]
        questions = {f"q{i:02}": question for i, question in enumerate(self.questions, 1)}
        for payload in (replies, [{"answers": replies}]):
            decoded, unknown = parse_response(response(payload), questions, 1)
            self.assertEqual({k: v["answer"] for k, v in decoded.items()},
                             {"q01": "11", "q02": "22", "q03": "", "q04": ""})
            self.assertEqual([decoded[k]["status"] for k in ("q03", "q04")], ["failed", "failed"])
            self.assertEqual(unknown, 1)
        with self.assertRaises(AnswerError):
            parse_response(response(replies, "length"), questions, 1)

    def test_answer_list_without_keys_is_never_assigned_by_position(self):
        questions = {"q01": self.questions[0]}
        decoded, unknown = parse_response(response([{"answer": 17}]), questions, 1)
        self.assertEqual(decoded["q01"]["status"], "failed")
        self.assertEqual(unknown, 1)

    def test_object_keys_bind_answers_and_conflicting_inner_keys_are_rejected(self):
        selected = {"q01": self.questions[0], "q02": self.questions[1], "q03": self.questions[2]}
        decoded, unknown = parse_response(response({"answers": {
            "q02": {"answer": "22"}, "q01": {"answer": "11", "key": "q03"}, "q03": {"answer": ""},
        }}), selected, 1)
        self.assertEqual(decoded["q02"]["answer"], "22")
        self.assertEqual(decoded["q01"]["status"], "failed")
        self.assertEqual(decoded["q03"]["status"], "abstained")
        self.assertEqual(unknown, 1)

    def test_partial_group_uses_baseline_and_retries_only_unresolved(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            Image.new("RGB", (48, 64), "white").save(root / "same.png")
            source_hash = file_hash(root / "same.png")
            ocr_dir = root / "ocr"
            ocr_dir.mkdir()
            (ocr_dir / f"{source_hash}.json").write_text(json.dumps({
                "format": OCR_FORMAT, "source_sha256": source_hash,
                "pages": [{"page": 1, "boxes": [[10, 20, 40, 50, "probe 1", 0.95]]}],
            }), encoding="utf-8")
            other = Question("5", "same.png", "extract", "outside scope", answer_format="number")
            questions = [*self.questions, other]
            base, out = root / "base.xlsx", root / "run"
            write_submission(base, questions, {q.id: "9" for q in questions})
            config = Config(batch_size=4, workers=1, repair_attempts=0)
            options = dict(ids="1,2,3,4", merge_from=base, image_ocr_dir=ocr_dir,
                           progress=lambda _: None, recovery_attempts=0)
            first = Client([response({"answers": {
                "q01": {"answer": "11"}, "q02": {"answer": "22", "key": "q77"},
                "q03": {"answer": "not a number"},
            }})])
            checked = run(questions, root, out, config, first, **options)
            self.assertEqual(checked["unresolved_ids"], ["2", "3", "4"])
            self.assertEqual(first.request_count, 1)
            content = first.calls[0][0]["content"]
            self.assertEqual(sum(item["type"] == "image_url" for item in content), 1)
            self.assertEqual(content[-2]["type"], "image_url")
            self.assertEqual(content[0]["text"].count('输出 {"answer":'), 0)
            self.assertIn('整次回复', content[0]["text"])
            self.assertIn('"ocr_anchors":', content[0]["text"])
            self.assertFalse(any(OCR_GUIDANCE in item.get("text", "") for item in content))
            self.assertIn('只返回带有 answers 字段', content[-1]["text"])
            self.assertIn('["q01","q02","q03","q04"]', content[-1]["text"])
            expected = ["11", "9", "9", "9", "9"]
            self.assertEqual([r["answer"] for r in read_rows(out / "submission.xlsx", {"id", "answer"})], expected)

            next_run = Client([response({"answer": answer}) for answer in ("22", "33", "44")])
            retried = run(questions, root, out, config, next_run, retry_single=True, **options)
            self.assertEqual(next_run.request_count, 3)
            self.assertEqual(retried["cached_questions"], 1)
            self.assertEqual(retried["unresolved_ids"], [])
            self.assertEqual([r["answer"] for r in read_rows(out / "submission.xlsx", {"id", "answer"})],
                             ["11", "22", "33", "44", "9"])
            no_api = Client([])
            cached = run(questions, root, out, config, no_api, **options)
            self.assertEqual((no_api.request_count, cached["cached_questions"]), (0, 4))


if __name__ == "__main__":
    unittest.main()
