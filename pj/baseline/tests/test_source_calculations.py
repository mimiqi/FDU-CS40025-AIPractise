import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tableqa.documents import file_hash
from tableqa.source_calculations import (band_operands, calculate, calculation_plan, calculation_rows,
                                         configured_plan, join_wrapped_rows)
from tableqa.xlsxio import Question


class SourceCalculationTests(unittest.TestCase):
    def test_difference_preserves_operand_order_and_sign(self):
        question = Question("1", "table.pdf", "thinking", "请计算 Model 的 Before ALL 与 After ALL 差值。",
                            answer_format="number")
        operation, axes, decimals = calculation_plan(question)
        spec = {"page": 1, "bbox": [10, 10, 990, 300], "row_label_end": 200,
                "columns": {"Before ALL": [300, 480], "After ALL": [600, 800]}}
        band = {"lines": [[[20, 150, "Model"], [325, 350, "72.3"], [675, 700, "72.4"]]]}
        self.assertEqual(calculate(operation, band_operands(axes, spec, band), decimals),
                         ("-0.1", "(72.3)-(72.4)"))
        band["lines"].append(list(band["lines"][0]))
        self.assertIsNone(band_operands(axes, spec, band))

    def test_footnote_only_stripped_for_the_configured_column(self):
        question = Question("2", "table.pdf", "thinking",
                            "请计算 Cathedral Peak 2 和 Cathedral Peak 3 的 Estimated total flow reduction 平均值。",
                            answer_format="number")
        operation, axes, decimals = calculation_plan(question)
        spec = {"page": 1, "bbox": [10, 10, 990, 300], "row_label_end": 200,
                "columns": {"Estimated total flow reduction": [600, 800]}}
        band = {"lines": [[[20, 150, "Cathedral Peak 2"], [650, 675, "57"]],
                          [[20, 150, "Cathedral Peak 3"], [650, 690, "62d"]]]}
        self.assertIsNone(band_operands(axes, spec, band))
        spec["footnote_suffix"] = {"Estimated total flow reduction": "d"}
        operands = band_operands(axes, spec, band)
        self.assertEqual(operands[1]["source_text"], "62d")
        self.assertEqual(calculate(operation, operands, decimals)[0], "59.5")

    def test_grouped_difference_keeps_all_distinct_signed_cells(self):
        first = [("young", "end"), ("old", "end")]
        second = [("young", "start"), ("old", "start")]
        spec = {"page": 1, "bbox": [10, 10, 990, 300], "row_label_end": 200,
                "columns": {"end": [300, 480], "start": [600, 800]}}
        band = {"kind": "pdf_native_region", "y": [32.1, 43.5],
                "lines": [[[20, 150, "young"], [320, 375, "(12.50)"], [650, 710, "4"]],
                          [[20, 150, "old"], [320, 375, "5.25"], [650, 710, "(3.25)"]]]}
        cells = band_operands(first + second, spec, band)
        self.assertEqual([cell["row_y"] for cell in cells], [32.1, 43.5, 32.1, 43.5])
        self.assertEqual(calculate("差值", cells, 2)[0], "-8.00")
        self.assertIsNone(band_operands(first + [second[0], first[0]], spec, band))
        self.assertIsNone(calculate("差值", cells[:3], 2))

    def test_weighted_rate_and_three_value_average(self):
        def operands(*amounts):
            return [{"amount": amount} for amount in amounts]

        self.assertEqual(calculate("比例", operands("5", "3", "16", "3"), 2)[0], "42.11")
        self.assertIsNone(calculate("比例", operands("5", "0"), 2))
        self.assertIsNone(calculate("比例", operands("5%", "50%"), 2))
        self.assertEqual(calculate("平均值", operands("85.9", "83.2", "79.3"), 2)[0], "82.80")

    def test_wrapped_labels_keep_values_in_their_own_logical_row(self):
        rows = [(10, [[2, 25, "期末账"]]), (15, [[40, 52, "100.25"], [68, 79, "200"]]),
                (20, [[2, 25, "面价值"]]), (24, [[40, 50, "99"]])]
        spec = {"page": 2, "bbox": [0, 5, 100, 27], "row_label_end": 30,
                "columns": {"设备一": [35, 55], "设备二": [65, 85]}}
        axes = [("期末账面价值", "设备一"), ("期末账面价值", "设备二")]
        windows = [[8, 21]]
        source = {"kind": "pdf_native_region", "row_windows": windows,
                  "lines": join_wrapped_rows(rows, windows, spec["row_label_end"])}
        cells = band_operands(axes, spec, source)
        self.assertEqual(calculate("合计", cells, None)[0], "300.25")
        self.assertEqual([cell["row_y_range"] for cell in cells], [[8, 21], [8, 21]])
        source["lines"] = join_wrapped_rows(rows, [[8, 24]], spec["row_label_end"])
        self.assertIsNone(band_operands(axes, spec, source))
        with self.assertRaises(ValueError):
            join_wrapped_rows(rows, [[8, 21], [20, 24]], spec["row_label_end"])

    def test_configured_plan_requires_exact_text(self):
        question = Question("3", "table.pdf", "thinking", "计算合计。", answer_format="number")
        plan = {"question": "计算合计。"}
        self.assertEqual(configured_plan(question, {"plans": {"3": plan}}), plan)
        self.assertIsNone(configured_plan(question, {"plans": {"3": {"question": "计算平均值。"}}}))

    def test_image_operands_preserve_parentheses_and_require_printed_total_agreement(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "expenses.png"
            source.write_bytes(b"source image fixture")
            question = Question("1", source.name, "thinking", "请计算两项费用合计。", answer_format="number")
            layout = root / "layout.json"
            layout.write_text(json.dumps({source.name: {"source_sha256": file_hash(source),
                "image_regions": {"expenses": {"page": 1, "bbox": [10, 30, 940, 160], "row_label_end": 300,
                                                "columns": {"Year 1": [720, 940]}}},
                "plans": {"1": {"question": question.question, "region": "expenses", "operation": "合计",
                                "axes": [["Marketing", "Year 1"], ["Research", "Year 1"]],
                                "check_total": ["Total", "Year 1"]}}}}), encoding="utf-8")
            boxes = [[20, y, 100, y + 9, label, .99] for y, label in [(40, "Marketing"), (70, "Research"), (100, "Total")]]
            boxes.extend([[760, y, 830, y + 9, value, .99] for y, value in [(40, "(300)"), (70, "(250)"), (100, "(550)")]])
            ocr = {"pages": [{"page": 1, "boxes": boxes}]}
            with patch("tableqa.source_calculations.document_info", return_value={"pages": 1}), \
                 patch("tableqa.source_calculations.read_image_ocr", return_value=ocr):
                [(resolved, proof)] = calculation_rows([question], root, root, layout)
                self.assertEqual(resolved, question)
                self.assertEqual(proof["source_value"], "-550")
                self.assertEqual(proof["printed_total"]["source_text"], "(550)")
                boxes[-1][4] = "550"
                self.assertEqual(list(calculation_rows([question], root, root, layout)), [])
