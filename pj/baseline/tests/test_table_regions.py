from pathlib import Path
import unittest

from tableqa.documents import file_hash
from tableqa.focused_context import read_raster_index
from tableqa.pdf_bands import extract_bands
from tableqa.scope_solver import checked_scope
from tableqa.scoped_values import pdf_candidate
from tableqa.table_regions import catalog, plan_scope, query_scope
from tableqa.xlsxio import Question


class TableRegionTests(unittest.TestCase):
    def test_table_range_in_context_does_not_override_explicit_target(self):
        question = Question(1, "060.pdf", "extract", "请从 60.pdf 的“Table 9-11 评估”中提取：Table 10 的 Output。",
                            "Table 9-11 评估", "number")
        query = query_scope(question)
        self.assertEqual(query["caption"], "table:10")
        self.assertFalse(query["caption_comparison_or_range"])

    def test_count_keeps_explicit_exclusions(self):
        question = Question(1, "010.png", "thinking", "Day 2 有几个正式任务卡片？不含午餐、晚餐、复盘和休息。",
                            answer_format="number")
        query = query_scope(question)
        self.assertEqual(query["kind"], "count")
        self.assertEqual(query["excludes"], ["午餐、晚餐、复盘和休息"])
        item = {"regions": [{"page": 1, "bbox": [100, 100, 200, 800], "rotate_clockwise": 0,
                             "reason": "Day 2 列"}], "include": "任务卡片", "exclude": ""}
        with self.assertRaisesRegex(ValueError, "排除"):
            checked_scope(item, {"query": query, "status": "needs_scope_review"}, 1)

    def test_locators_use_three_different_regions_in_same_pdf_page(self):
        files = Path(__file__).resolve().parents[2] / "multimodal_table_recognition/files"
        pdf = files / "060.pdf"
        inventory = catalog(pdf, file_hash(pdf), {})
        matched = []
        for number in (9, 10, 11):
            question = Question(number, pdf.name, "extract", f"读取 Table {number} 的合计。", answer_format="number")
            plan = plan_scope(question, inventory, 1)
            self.assertEqual(plan["status"], "anchored", number)
            matched.append(plan["regions"][0])
        a, b, c = (region["bbox"] for region in matched)
        self.assertLess(a[3], b[1])
        self.assertLess(b[3], c[1])
        item = {"regions": [{"page": 1, "bbox": c, "rotate_clockwise": 0, "reason": "页底表"}],
                "include": "Output 列", "exclude": "其他表"}
        with self.assertRaisesRegex(ValueError, "目标表"):
            checked_scope(item, plan_scope(Question(10, pdf.name, "extract", "读取 Table 10 的 Output。"),
                                          inventory, 1), 1)
        question = Question(577, pdf.name, "thinking", "请计算 Table 10 中两种版本 Output tokens 的差值。",
                            answer_format="number")
        plan = plan_scope(question, inventory, 1)
        bands = extract_bands(pdf, minimum_numeric_rows=2, minimum_numeric_columns=2)
        value, trace = pdf_candidate(question, plan, bands)
        self.assertEqual(value, "218")
        self.assertEqual(trace["expression"], "1526 - 1308")

    def test_printed_raster_title_takes_precedence_over_a_different_reviewed_section(self):
        root = Path(__file__).resolve().parents[1]
        source = root.parent / "multimodal_table_recognition/files/012.jpg"
        offline = root / "runs/offline"
        inventory = catalog(source, file_hash(source), read_raster_index(offline / "raster_grid_audit.json"),
                            ocr_dir=offline / "image_ocr")
        question = Question(111, source.name, "extract", "请给出该表可见主表的列数；如果图片基本为空则填写 0。",
                            "Co-Scholastic Achievement", "number")
        plan = plan_scope(question, inventory, 1)
        self.assertEqual(plan["status"], "raster_title")
        self.assertEqual(plan["regions"][0]["column_count"], 3)

    def test_subtotal_selection_stays_inside_the_requested_pdf_group(self):
        files = Path(__file__).resolve().parents[2] / "multimodal_table_recognition/files"
        source = files / "060.pdf"
        digest = file_hash(source)
        inventory = catalog(source, digest, {})
        bands = extract_bands(source, minimum_numeric_rows=2, minimum_numeric_columns=2)
        for section, target in (("Objective Q&A", "289"), ("Subjective Q&A", "667")):
            question = Question(573, source.name, "extract",
                                f"请从 60.pdf 的“Table 9-11 Search Q&A 评估”中提取：Table 11 {section} Subtotal 的 #。",
                                answer_format="number")
            plan = plan_scope(question, inventory, 1) | {"source_sha256": digest}
            self.assertEqual(pdf_candidate(question, plan, bands)[0], target)
        plan["query"]["request"] = "Table 11 Subtotal 的 #。"
        self.assertIsNone(pdf_candidate(question, plan, bands))

    def test_repeated_leaf_columns_bind_to_their_own_parent(self):
        files = Path(__file__).resolve().parents[2] / "multimodal_table_recognition/files"
        source = files / "068.pdf"
        digest = file_hash(source)
        inventory = catalog(source, digest, {})
        bands = extract_bands(source, minimum_numeric_rows=2, minimum_numeric_columns=2)
        for group, target in (("Before Perturb", "72.3"), ("After Perturb", "71.2")):
            question = Question(651, source.name, "extract",
                                f"请从 68.pdf 的“第一张表”中提取：TAPASBASE 在 {group} 的 test。",
                                answer_format="number")
            plan = plan_scope(question, inventory, 1) | {"source_sha256": digest}
            self.assertEqual(plan["status"], "ordered_region")
            self.assertEqual(pdf_candidate(question, plan, bands)[0], target)
