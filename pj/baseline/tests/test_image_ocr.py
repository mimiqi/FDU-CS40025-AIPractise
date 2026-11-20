import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pymupdf
from PIL import Image

from tableqa.document_batch import batch_prompt
from tableqa.documents import Document
from tableqa.image_ocr import (FORMAT, PDF_FIGURES_PREPROCESSING, apply_reviewed_cells, decimal_cell, embedded_figures, extract_pdf,
                               normalized_piece, ocr_content, question_anchors,
                               read_image_ocr, restore_axis_box, scanned_pages, supplement_numeric_crops,
                               supplement_text_crops)
from tableqa.literal_source import locate, numeric_matches
from tableqa.xlsxio import Question


class ImageOcrEvidenceTests(unittest.TestCase):
    def test_reviewed_text_correction_applies_only_to_a_unique_box_in_the_scope(self):
        target = [760, 820, 877, 871, "10ctober", .99]
        outside = [760, 620, 877, 671, "10ctober", .99]
        correction = {"bbox": [750, 815, 883, 878], "from": "10ctober", "to": "1 October"}
        apply_reviewed_cells([target, outside, list(target)], [correction])
        self.assertEqual(target[4], "10ctober")
        apply_reviewed_cells([target, outside], [correction])
        self.assertEqual((target[4], outside[4]), ("1 October", "10ctober"))

    def test_small_cell_crop_restores_coordinates_without_duplicate_boxes(self):
        boxes = [[0, 0, 100, 100, "seed", .99]]
        rgb = Image.new("RGB", (100, 100), "yellow")

        def recognize(image, *, use_cls):
            self.assertEqual(image.size, (100, 50))
            return [([[10, 5], [90, 5], [90, 45], [10, 45]], "500000", .952)], None

        crop = [10, 70, 30, 80]
        supplement_text_crops(boxes, rgb, [crop, crop], recognize, lambda image: image)
        self.assertEqual(boxes[1:], [[120, 710, 280, 790, "500000", .952]])
        self.assertEqual(locate("500000", "number", {"pages": [{"page": 1, "boxes": boxes}]})[0],
                         "literal_in_ocr")

    def test_literal_audit_tests_numeric_tokens_and_preserves_their_sign(self):
        self.assertTrue(numeric_matches("-1200.5", "Cell (1,200.50)"))
        self.assertFalse(numeric_matches("1200.5", "Cell (1,200.50)"))
        self.assertFalse(numeric_matches("500000", "3750000"))

    def test_numeric_crop_replaces_a_malformed_detection_after_two_matching_reads(self):
        old = [210, 115, 390, 190, "1.8l", .93]
        other = [710, 115, 790, 190, "17%", .99]
        boxes = [old, other]
        rgb = Image.new("RGB", (100, 100), "white")
        spec = {"bbox": [20, 10, 40, 20], "decimals": 1}

        def recognize(image, *, use_det, use_cls, use_rec):
            self.assertFalse(use_det or use_cls)
            self.assertTrue(use_rec)
            return [("1.8", .98)], None

        record, = supplement_numeric_crops(boxes, rgb, [spec], recognize, lambda image: image)
        self.assertEqual(record["status"], "confirmed")
        self.assertEqual(record["prior"], [old])
        self.assertEqual(boxes, [other, [200, 100, 400, 200, "1.8", .98]])
        self.assertEqual(decimal_cell("−5,288.011,738.39", 2), "-5288011738.39")
        self.assertIsNone(decimal_cell("5.288,011,738.3", 2))
        self.assertIsNone(decimal_cell("518.027.64", 3))

        boxes[1][4] = "1.6"
        conflict, = supplement_numeric_crops(boxes, rgb, [spec], recognize, lambda image: image)
        self.assertEqual(conflict["status"], "conflicts_with_prior")
        self.assertEqual(boxes[1][4], "1.6")

    def test_rotated_box_is_mapped_to_original_page(self):
        restored = restore_axis_box([200, 300, 700, 600, "Data1-Recall", .99], (100, 600, 900, 1000), (1000, 1000))
        self.assertEqual(restored, [340, 720, 580, 920, "Data1-Recall", .99])

    def test_refined_cache_keeps_the_base_artifact_available(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            original = {"format": FORMAT, "source_sha256": "source", "pages": [{"page": 1, "boxes": []}]}
            (folder / "source.json").write_text(json.dumps(original), encoding="utf-8")
            refined = {**original, "pages": [{"page": 1, "boxes": [[10, 20, 30, 40, "91", .99]]}]}
            (folder / "refined").mkdir()
            (folder / "refined/source.json").write_text(json.dumps(refined), encoding="utf-8")
            self.assertEqual(read_image_ocr(folder, "source", 1), refined)
            self.assertEqual(read_image_ocr(folder, "source", 1, prefer_refined=False), original)

    def test_scanned_pdf_ocr_preserves_original_page_numbers(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            scan = folder / "scan.png"
            Image.new("RGB", (400, 500), "white").save(scan)
            path = folder / "hybrid.pdf"
            with pymupdf.open() as pdf:
                pdf.new_page().insert_text((50, 60), "A selectable text header with native text")
                page = pdf.new_page(width=500, height=400)
                page.insert_image(page.rect, filename=scan)
                page.set_rotation(90)
                pdf.save(path)

            def recognize(image, *, use_cls):
                self.assertEqual(image.mode, "RGB")
                width, height = image.size
                self.assertLess(width, height)
                self.assertLessEqual(height, 2400)
                return [([[0, 0], [width / 2, 0], [width / 2, height / 2], [0, height / 2]], "5,201.11", .98)], None

            indices = scanned_pages(path)
            self.assertEqual(indices, {1})
            self.assertEqual(extract_pdf(path, indices, recognize, lambda image: image), [
                {"page": 1, "boxes": []}, {"page": 2, "boxes": [[0, 0, 500, 500, "5,201.11", .98]]}])

    def test_embedded_figure_ocr_restores_page_coordinates(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            image = folder / "table.png"
            Image.new("RGB", (600, 400), "white").save(image)
            path = folder / "forecast.pdf"
            with pymupdf.open() as pdf:
                page = pdf.new_page(width=500, height=600)
                page.insert_text((50, 60), "A native paragraph above the embedded table")
                page.insert_image(pymupdf.Rect(50, 200, 450, 500), filename=image, keep_proportion=False)
                pdf.save(path)

            def recognize(crop, *, use_cls):
                width, height = crop.size
                self.assertAlmostEqual(width / height, 4 / 3, places=2)
                return [([[0, 0], [width / 2, 0], [width / 2, height / 2], [0, height / 2]], "21,021", .99)], None

            pages = extract_pdf(path, set(), recognize, lambda pixels: pixels, figure_regions=embedded_figures(path))
            figure = {"format": FORMAT, "source_sha256": "source", "pages": pages,
                      "preprocessing": PDF_FIGURES_PREPROCESSING}
            (folder / "figures").mkdir()
            (folder / "figures/source.json").write_text(json.dumps(figure), encoding="utf-8")
            self.assertEqual(read_image_ocr(folder, "source", 1), figure)
            self.assertEqual(pages, [{"page": 1, "boxes": [[100, 333, 500, 583, "21,021", .99]]}])
            self.assertIn("嵌入的图片", ocr_content(figure)[0]["text"])

    def test_question_anchors_keep_repeated_row_labels_and_the_target_heading(self):
        evidence = {"pages": [{"page": 1, "boxes": [
            [305, 30, 480, 72, "Contactarea (cm²)", .97],
            [20, 92, 70, 128, "Young", .99],
            [300, 490, 560, 540, "Peak pressure (kPa)", .98],
            [20, 602, 70, 648, "Young", .99],
            [188, 607, 285, 645, "270.869±70.830", .98],
        ]}]}
        question = Question("407", "table.png", "extract", '请提取“Young total peak pressure A”对应的值。')
        anchors = {item["term"]: item["positions"] for item in question_anchors(question, evidence)}
        self.assertEqual(anchors["peak pressure"], [[1, 300, 490, 560, 540, "Peak pressure (kPa)"]])
        self.assertEqual([position[2] for position in anchors["young"]], [92, 602])
        self.assertNotIn("270.869", json.dumps(anchors))
        prompt = batch_prompt({"q01": question}, False, Document("fixture", (), image_ocr=evidence))
        self.assertIn("ocr_anchors", prompt)
        self.assertNotIn("ocr_anchors", batch_prompt({"q01": question}, False))

    def test_confidence_filter_and_normalized_bounds(self):
        polygon = [[-1, 5], [25, 5], [25, 15], [-1, 15]]
        self.assertEqual(normalized_piece([polygon, " -0.0014 ", .91], 100, 50),
                         [0, 100, 250, 300, "-0.0014", .91])
        self.assertIsNone(normalized_piece([polygon, "0.0014", .65], 100, 50))

    def test_cache_requires_matching_source_and_original_pages(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            path = folder / "source.json"
            data = {"format": FORMAT, "source_sha256": "source", "pages": [
                {"page": 1, "boxes": [[10, 20, 30, 40, "local structure", .99]]}]}
            path.write_text(json.dumps(data), encoding="utf-8")
            self.assertEqual(read_image_ocr(folder, "source", 1), data)
            self.assertIn("local structure", ocr_content(data)[0]["text"])
            self.assertIsNone(read_image_ocr(folder, "missing", 1))
            with self.assertRaises(ValueError):
                read_image_ocr(folder, "source", 2)
            data["source_sha256"] = "other"
            path.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaises(ValueError):
                read_image_ocr(folder, "source", 1)
