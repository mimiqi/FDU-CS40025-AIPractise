import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tableqa.combine_rounds import read_round7
from tableqa.documents import file_hash
from tableqa.round5 import answers
from tableqa.round7 import read_source_resolutions, remaining_queue, run_round
from tableqa.xlsxio import Question, write_submission


class Round7SourceReviewTests(unittest.TestCase):
    def test_remaining_queue_retains_differences_and_conflicting_source_reviews(self):
        questions = [Question(str(i), "fixture.png", "extract", f"Field {i}?", answer_format="number")
                     for i in range(1, 6)]
        before = {"1": "10", "2": "20", "3": "30", "4": "40", "5": "50"}
        observations = [{"id": "2", "status": "needs_source_review"},
                        {"id": "5", "status": "source_review_disagrees"}]
        reviews = {"1": [{"answer": "10.0"}], "2": [{"answer": "21"}],
                   "3": [{"answer": ""}], "5": [{"answer": "50"}, {"answer": "51"}]}
        with (patch("tableqa.round7.retry_inputs", return_value=(questions, None, questions[:4])),
              patch("tableqa.round7.load_round", return_value=(None, questions, None)),
              patch("tableqa.source_review_audit.collect_reviews", return_value=(reviews, {})),
              patch("tableqa.round7.deterministic_checks", return_value={"schedule_verified_ids": ["4"]})):
            remaining, report = remaining_queue(Path("."), Path("data"), questions, before, observations)
        self.assertEqual([q.id for q in remaining], ["2", "5"])
        self.assertEqual(report["candidate_questions"], 5)
        self.assertEqual(report["source_matched_questions"], 1)
        self.assertEqual(report["held_missing_source_value_ids"], ["3"])

    def test_source_only_selection_skips_the_client_and_revalidates_at_merge(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            data = root / "data"
            files = data / "files"
            files.mkdir(parents=True)
            source = files / "fixture.png"
            source.write_bytes(b"reviewed source bytes")
            selected = [Question("1", source.name, "extract", "What is the value?", answer_format="number")]
            other = Question("2", source.name, "extract", "What is the label?", answer_format="string")
            questions = [*selected, other]
            before = {"1": "5", "2": "mark"}
            base = root / "base.xlsx"
            write_submission(base, questions, before)
            (root / "configs").mkdir()
            proof = {"1": {"file": source.name, "source_sha256": file_hash(source),
                           "question": selected[0].question, "answer": "10", "evidence": "Printed value 10."}}
            (root / "configs/reviewed_round7_content.json").write_text(json.dumps(proof), encoding="utf-8")
            output = root / "runs" / "review"
            resolved = read_source_resolutions(root, data, selected, latest_answers={"1": "10"})
            self.assertEqual(read_source_resolutions(root, data, selected, latest_answers={"1": "11"}), {})

            def unexpected(*_):
                self.fail("A source-only selection should never construct a client")

            report = run_round(root, data, questions, selected, before, base, file_hash(base), output, output,
                               1, 4, unexpected, source_resolutions=resolved)
            self.assertEqual(report["primary_statuses"], {"ok": 1})
            self.assertEqual(report["api_requests_this_run"], 0)
            self.assertEqual(report["changed_questions"], 1)
            self.assertEqual(answers(base, questions), before)
            merged, summary = read_round7(root, data, output, questions, selected, base, before)
            self.assertEqual(merged, {"1": "10", "2": "mark"})
            self.assertEqual(summary["merge_decisions"], {"source_reviewed": 1})
            source.write_bytes(b"updated source")
            with self.assertRaisesRegex(ValueError, "源材料不一致"):
                read_round7(root, data, output, questions, selected, base, before)
