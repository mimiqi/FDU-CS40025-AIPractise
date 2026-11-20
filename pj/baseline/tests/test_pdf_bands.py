from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pymupdf as fitz

from tableqa.pdf_bands import BAND_GUIDANCE, extract_bands, positioned_lines, text_segments
from tableqa.pipeline import Config, run
from tableqa.xlsxio import Question
from test_round1 import ScriptedClient, header_answer, plan


class PdfBandsTests(unittest.TestCase):
    def test_structure_strategies_attach_bands_and_ignore_pre_evidence_cache(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            with fitz.open() as pdf:
                page = pdf.new_page(width=440, height=380)
                for y in (50, 87, 160):
                    page.draw_line((30, y), (400, y))
                for y, row in [(74, ("Site", "Area", "Rainfall", "Years")),
                               (104, ("A", "12", "1504", "3")),
                               (126, ("B", "13", "1134", "4")),
                               (148, ("C", "14", "1088", "5"))]:
                    for x, value in zip((42, 130, 210, 315), row):
                        page.insert_text((x, y), value, fontsize=10)
                pdf.save(folder / "source.pdf")

            question = Question("1", "source.pdf", "structure", "恢复表头行结构", answer_format="json")
            header = {"answer": header_answer(4, 4)}
            for strategy in ("baseline", "planned", "planned_v2"):
                with self.subTest(strategy=strategy):
                    payloads = [header] if strategy == "baseline" else [{"plan": plan(4, 4)}, header]
                    output = folder / strategy
                    run([question], folder, output, Config(workers=1, structure_strategy=strategy),
                        ScriptedClient(payloads), progress=lambda _: None)
                    client = ScriptedClient(payloads)
                    report = run([question], folder, output,
                                 Config(workers=1, structure_strategy=strategy, pdf_bands=True),
                                 client, progress=lambda _: None)
                    self.assertEqual(report["statuses"], {"ok": 1})
                    self.assertEqual(client.request_count, len(payloads))
                    for messages in client.messages:
                        content = messages[0]["content"]
                        evidence = next(p["text"] for p in content if p.get("text", "").startswith(BAND_GUIDANCE))
                        self.assertIn('"Rainfall"', evidence)
                        self.assertTrue(any(p["type"] == "image_url" for p in content))

    def test_subscript_stays_with_its_label_and_does_not_create_a_new_row(self):
        def span(text, left, baseline, size):
            chars = [{"c": char, "origin": (left + i * 3, baseline),
                      "bbox": (left + i * 3, baseline - size, left + (i + 1) * 3, baseline + 1)}
                     for i, char in enumerate(text)]
            return {"chars": chars, "origin": (left, baseline), "size": size, "flags": 4}

        lines = [{"spans": [span("TAPAS", 14, 40, 7), span("LARGE", 29, 41, 5)]},
                 {"spans": [span("15.1%", 66, 40, 7)]},
                 {"spans": [span("TAPAS", 14, 55, 7), span("BASE", 29, 56, 5)]}]
        rows = positioned_lines(lines, fitz.Matrix(1, 1))
        self.assertEqual([y for y, _ in rows], [40, 55])
        values = [[text for _, _, text in text_segments(glyphs, fitz.Rect(0, 0, 100, 100))]
                  for _, glyphs in rows]
        self.assertEqual(values, [["TAPASLARGE", "15.1%"], ["TAPASBASE"]])

    def test_rotated_horizontal_rules_keep_headers_and_rows_aligned(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "source.pdf"
            with fitz.open() as pdf:
                page = pdf.new_page(width=440, height=380)
                for y in (50, 87, 160):
                    page.draw_line((30, y), (400, y))
                for y, row in [(74, ("Site", "Area", "Rainfall", "Years")),
                               (104, ("A", "12", "1504", "3")),
                               (126, ("B", "13", "1134", "4")),
                               (148, ("C", "14", "1088", "5")),
                               (178, ("Footnote", "91", "92", "93"))]:
                    for x, value in zip((42, 130, 210, 315), row):
                        page.insert_text((x, y), value, fontsize=10)
                page.set_rotation(90)
                pdf.save(path)

            result = extract_bands(path)
            band, = result["pages"][0]["bands"]
            self.assertEqual(band["rotate_clockwise"], 270)
            lines = [[text for _, _, text in line] for line in band["lines"]]
            self.assertEqual(lines, [["Site", "Area", "Rainfall", "Years"],
                                     ["A", "12", "1504", "3"],
                                     ["B", "13", "1134", "4"],
                                     ["C", "14", "1088", "5"]])
            self.assertEqual(band["lines"][0][2][0], band["lines"][1][2][0])
