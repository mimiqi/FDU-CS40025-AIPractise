"""Native-text geometry, evidence propagation, partial merging and cache isolation."""

from dataclasses import replace
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pymupdf as fitz

import baseline
import manage
import test_round1 as fixtures
from test_round1 import ScriptedClient
from tableqa.cloud import StopRun
from tableqa.documents import Document, prepare_document
from tableqa.pdf_text import extract_native_text, PDF_TEXT_GUIDANCE
from tableqa.pipeline import Config, fingerprint, run
from tableqa.round3 import load_selection, sample_questions
from tableqa.xlsxio import read_rows, write_submission


def make_pdf(path, *, rotation=0, crop=False):
    with fitz.open() as pdf:
        page = pdf.new_page(width=400, height=300)
        page.insert_text((60, 80), "Revenue -1234.50 USD", fontsize=12)
        page.insert_text((60, 120), "Previous 1000.00 USD", fontsize=12)
        if crop:
            page.set_cropbox(fitz.Rect(20, 30, 380, 270))
        page.set_rotation(rotation)
        pdf.new_page(width=200, height=300)  # No native text; still supplied as an image.
        pdf.save(path)


class NativeGeometryTests(unittest.TestCase):
    def test_word_positions_match_rendered_rotated_and_cropped_pages(self):
        with tempfile.TemporaryDirectory() as tmp:
            for angle in (0, 90, 180, 270):
                for crop in (False, True):
                    with self.subTest(angle=angle, crop=crop):
                        source = Path(tmp) / f"table-{angle}-{crop}.pdf"
                        make_pdf(source, rotation=angle, crop=crop)
                        before = hashlib.sha256(source.read_bytes()).hexdigest()
                        result = extract_native_text(source)
                        self.assertEqual(len(result["pages"]), 2)
                        self.assertEqual(result["pages"][1]["words"], [])
                        with fitz.open(source) as pdf:
                            page = pdf[0]
                            raw = page.get_text("words", sort=True)[0]
                            box = fitz.Rect(raw[:4])
                            # Independent corner mapping, not PyMuPDF's rotation matrix.
                            width, height = page.cropbox.width, page.cropbox.height
                            corners = [(x, y) for x in (box.x0, box.x1) for y in (box.y0, box.y1)]
                            mapping = {0: lambda x,y:(x,y), 90: lambda x,y:(height-y,x),
                                       180: lambda x,y:(width-x,height-y), 270: lambda x,y:(y,width-x)}
                            mapped = [mapping[angle](x,y) for x,y in corners]
                            expected = [min(x for x,y in mapped)/page.rect.width*1000,
                                        min(y for x,y in mapped)/page.rect.height*1000,
                                        max(x for x,y in mapped)/page.rect.width*1000,
                                        max(y for x,y in mapped)/page.rect.height*1000]
                        word = result["pages"][0]["words"][0]
                        self.assertEqual(word[0], "p1w0")
                        self.assertEqual(word[-1], "Revenue")
                        for actual, target in zip(word[1:5], expected):
                            self.assertAlmostEqual(actual, target, places=2)
                        self.assertIn("-1234.50", [w[-1] for w in result["pages"][0]["words"]])
                        rendered = prepare_document(source, Path(tmp)/"pages", pdf_text=True)
                        self.assertEqual(len(rendered.images), 2)
                        self.assertEqual(rendered.native_text, result)
                        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), before)

    def test_oversized_evidence_is_rejected_without_truncation(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp)/"table.pdf"
            make_pdf(source)
            with patch("tableqa.pdf_text.MAX_EVIDENCE_CHARS", 30):
                with self.assertRaisesRegex(ValueError, "未截断"):
                    extract_native_text(source)


class NativePipelineTests(unittest.TestCase):
    tearDown = fixtures.RoundOneTests.tearDown

    def setUp(self):
        fixtures.RoundOneTests.setUp(self)
        make_pdf(self.root/"table.pdf")
        self.questions[1:] = [replace(q, file_name="table.pdf") for q in self.questions[1:]]
        self.config = Config(model="synthetic-test-only", workers=1, pdf_text=True)

    def execute(self, client, *, output="experiment", ids="extract,thinking", **kwargs):
        return run(self.questions, self.root, self.root/output, self.config, client,
                   ids=ids, merge_from=self.base, progress=lambda _: None, **kwargs)

    def test_native_and_images_reach_model_and_decimal_math_still_runs(self):
        client = ScriptedClient([{"answer":"new value"}, {"answer":"999", "calculations":[
            {"index":None, "expression":"2+3", "decimals":0, "suffix":""}]}])
        report = self.execute(client)
        self.assertEqual(report["statuses"], {"ok":2})
        self.assertEqual(report["results"][1]["answer"], "5")
        self.assertTrue(report["merge_check"]["unselected_unchanged"])
        actual = read_rows(self.root/"experiment/submission.xlsx", {"id","answer"})
        self.assertEqual(actual[0]["answer"], self.old_answers["structure"])
        self.assertEqual(hashlib.sha256(self.base.read_bytes()).hexdigest(), self.base_hash)
        self.assertEqual(len(list((self.root/"experiment/native_text").glob("*.json"))), 1)
        for messages in client.messages:
            parts = messages[0]["content"]
            evidence = next(p["text"] for p in parts if p.get("text", "").startswith(PDF_TEXT_GUIDANCE))
            self.assertIn("-1234.50", evidence)
            self.assertEqual(sum(p["type"]=="image_url" for p in parts), 2)
        self.assertEqual(report["native_documents"]["table.pdf"]["pages_with_text"], 1)

    def test_repair_and_recovery_keep_native_text_and_all_images(self):
        self.questions[1] = replace(self.questions[1], answer_format="number")
        write_submission(self.base, self.questions, {**self.old_answers, "extract":"1"})
        client = ScriptedClient([{"answer":"bad"}, {"answer":"still bad"}, {"answer":"12"}])
        report = self.execute(client, ids="extract")
        self.assertEqual(report["statuses"], {"ok":1})
        self.assertEqual(report["results"][0]["generation_mode"], "text")
        self.assertEqual(client.request_count, 3)
        for messages in client.messages:
            self.assertTrue(any(p.get("text", "").startswith(PDF_TEXT_GUIDANCE) for p in messages[0]["content"]))
            self.assertEqual(sum(p["type"]=="image_url" for p in messages[0]["content"]), 2)

    def test_full_run_reuses_matching_smoke_results_and_resume_is_free(self):
        self.execute(ScriptedClient([{"answer":"from smoke"}]), output="smoke", ids="extract")
        client = ScriptedClient([{"answer":"8"}])
        full = self.execute(client, output="full", cache_from=self.root/"smoke")
        self.assertEqual(full["cached_questions"], 1)
        self.assertEqual(client.request_count, 1)
        self.assertEqual(full["results"][0]["answer"], "from smoke")
        resumed = self.execute(ScriptedClient([]), output="full")
        self.assertEqual(resumed["cached_questions"], 2)
        self.assertEqual(resumed["api_requests_this_run"], 0)

    def test_changed_config_and_failed_cache_are_not_reused(self):
        self.execute(ScriptedClient([{"answer":"sample"}]), output="smoke", ids="extract")
        self.config = replace(self.config, max_tokens=2048)
        client = ScriptedClient([{"answer":"new config"}, {"answer":"8"}])
        full = self.execute(client, output="full", cache_from=self.root/"smoke")
        self.assertEqual(full["cached_questions"], 0)
        self.assertEqual(client.request_count, 2)
        failed = self.execute(ScriptedClient([StopRun("budget")]), output="failed", ids="extract", recovery_attempts=0)
        self.assertEqual(failed["statuses"], {"failed":1})
        self.assertEqual(failed["results"][0]["submitted_answer"], self.old_answers["extract"])
        self.assertFalse(list((self.root/"failed/records").glob("*.json")))

    def test_evidence_changes_cache_only_for_enabled_nonstructure_questions(self):
        doc = prepare_document(self.root/"table.pdf", self.root/"pages", pdf_text=True)
        changed = json.loads(json.dumps(doc.native_text))
        changed["pages"][0]["words"][0][-1] = "different evidence"
        other = replace(doc, native_text=changed)
        self.assertNotEqual(fingerprint(self.questions[1],doc,self.config), fingerprint(self.questions[1],other,self.config))
        disabled = replace(self.config, pdf_text=False)
        self.assertEqual(fingerprint(self.questions[1],doc,disabled), fingerprint(self.questions[1],other,disabled))
        self.assertEqual(fingerprint(self.questions[0],doc,self.config), fingerprint(self.questions[0],other,disabled))


class NativeEntryTests(unittest.TestCase):
    def test_frozen_selection_sample_and_scope_guards(self):
        selected = load_selection(manage.ROOT, manage.DATA)
        self.assertEqual(len(selected),198)
        sample = sample_questions(selected)
        self.assertEqual(len(sample),6)
        self.assertEqual({q.question_type for q in sample},{"extract","thinking"})
        self.assertEqual(len({(q.question_type,q.answer_format) for q in sample}),6)
        self.assertGreaterEqual(len({q.file_name for q in sample}),4)
        for action in ("round3","round3-smoke"):
            args = manage.upstream_args(action,["--dry-run"])
            self.assertIn("--pdf-text",args)
            self.assertEqual(len(args[args.index("--ids")+1].split(",")),6 if action.endswith("smoke") else 198)
            for extra in (["--ids","1"],["--merge-from=other.xlsx"],["--question-type=structure"],["--tests=x.xlsx"]):
                with self.assertRaises(ValueError):manage.upstream_args(action,extra)
        with self.assertRaises(ValueError):manage.upstream_args("round3",["--limit","6"])
        args = manage.upstream_args("round3-smoke",["--limit","3"])
        self.assertEqual(len(args[args.index("--ids")+1].split(",")),3)
        with patch.object(manage,"load_env",side_effect=AssertionError("No credentials")), \
             patch.object(baseline,"main",return_value=0),patch("os.chdir"):
            self.assertEqual(manage.main(["round3","--dry-run"]),0)
        with patch("tableqa.round3.file_sha",return_value="tampered"):
            with self.assertRaisesRegex(ValueError,"校验失败"):load_selection(manage.ROOT,manage.DATA)


if __name__ == "__main__":
    unittest.main()
