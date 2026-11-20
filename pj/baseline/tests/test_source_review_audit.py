import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tableqa.documents import file_hash
from tableqa.round5 import audit_run
from tableqa.source_rankings import operands, rank
from tableqa.source_review_audit import grid_content_value
from tableqa.xlsxio import Question


class SourceReviewAuditTests(unittest.TestCase):
    def test_ranking_across_one_row_maps_values_to_reviewed_column_labels(self):
        spec = {"y": [10, 12], "metric": [30, 80], "across_row": True,
                "column_labels": ["A", "B", "C"], "expected_count": 3,
                "operation": "max", "return": "label"}
        rows = [(11, [[67, 73, "83.1"], [36, 43, "80.1"], [51, 58, "82.6"]])]
        self.assertEqual(rank(operands(rows, spec), spec, "string"), ("C", [2]))
        self.assertIsNone(operands([(11, rows[0][1][1:])], spec))

    def test_pdf_band_query_resolves_repeated_columns_by_group_and_position(self):
        source = Path("table.pdf")
        band = {"bbox": [100, 200, 900, 500], "rotate_clockwise": 0, "lines": [
            [[300, 450, "Before Perturb"], [700, 900, "After Perturb"]],
            [[330, 390, "test"], [740, 800, "test"]],
            [[30, 120, "Model A"], [335, 375, "82.0"], [746, 790, "79.2"]],
        ]}
        tables = {(source, "bands"): {"pages": [{"page": 1, "bands": [band]}]}}
        question = Question("1", source.name, "extract", "After Perturb test score?", answer_format="number")
        rule = {"kind": "pdf_band_query", "table": "test_scores", "header_rows": 2, "operation": "read",
                "where": [{"column": ["Model"], "value": "Model A"}],
                "columns": [["After Perturb", "test"]], "profile": {
                    "page": 1, "bbox": band["bbox"], "anchors": ["Before Perturb", "After Perturb"],
                    "columns": [{"path": ["Model"], "x_range": [0, 250]},
                                {"path": ["Before Perturb", "test"], "x_range": [300, 500]},
                                {"path": ["After Perturb", "test"], "x_range": [700, 920]}],
                }}
        value, trace = grid_content_value(question, source, rule, tables)
        self.assertEqual(value, "79.2")
        self.assertEqual(trace["source_column_ranges"], [[700, 920]])
        band["lines"][2].pop()
        with self.assertRaisesRegex(ValueError, "原文缺失"):
            grid_content_value(question, source, rule, tables)

    def test_raster_query_uses_merged_headers_and_rejects_absent_ocr(self):
        source = Path("raster.png")
        grid = {"page": 1, "bbox": [0, 0, 800, 800], "row_count": 3, "col_count": 3,
                "row_and_merge_agreement": True, "merges": [[0, 1, 1, 2]],
                "cells": [{"row": row, "col": column, "ocr": [[0, 0, 30, 30, value, .99]]}
                          for row, column, value in [(0, 1, "Count"), (1, 0, "Actual"), (1, 1, "Fail"),
                                                     (1, 2, "Pass"), (2, 0, "Fail"), (2, 1, "34"), (2, 2, "9")]]}
        index = {source.name: {"source_sha256": "source", "stable_grids": [grid]}}
        rule = {"kind": "raster_grid_query", "source_sha256": "source", "page": 1,
                "bbox": grid["bbox"], "header_rows": 2, "operation": "sum",
                "columns": [["Count", "Fail"], ["Count", "Pass"]]}
        question = Question("1", source.name, "thinking", "Count 合计是多少？", answer_format="number")
        value, trace = grid_content_value(question, source, rule, {}, index)
        self.assertEqual(value, "43")
        self.assertEqual([cell["text"] for cell in trace["source_cells"]], ["34", "9"])
        grid["cells"].pop()
        with self.assertRaisesRegex(ValueError, "原文缺失"):
            grid_content_value(question, source, rule, {}, index)
        with self.assertRaisesRegex(ValueError, "缺少匹配"):
            grid_content_value(question, source, {**rule, "source_sha256": "stale"}, {}, index)

    def test_grid_review_disambiguates_period_and_checks_subtotal_against_same_column(self):
        source = Path("fixture.pdf")
        table = {"id": "p1t1", "bbox": [10, 20, 990, 990], "col_count": 3,
                 "merges": [[0, 0, 2, 1]],
                 "rows": [["项目", "期末余额", "期初余额"], [None, "金额", "金额"],
                          ["甲", "1,100.20", "900.00"], ["乙", "20.00", "200.00"],
                          ["合计", "1,120.20", "1,100.00"]]}
        grids = {source: {"pages": [{"page": 1, "tables": [table]}]}}
        question = Question("1", source.name, "extract", "期末合计是多少？", answer_format="number")
        rule = {"table": "p1t1", "header_rows": 2, "operation": "read",
                "where": [{"column": ["项目"], "value": "合计"}],
                "columns": [["期末余额", "金额"]], "component_rows": [2, 4]}
        answer, report = grid_content_value(question, source, rule, grids)
        self.assertEqual(answer, "1120.20")
        self.assertEqual(report["subtotal_check"]["amounts"], ["1100.20", "20.00"])
        with self.assertRaisesRegex(ValueError, "多级表头不能唯一定位"):
            grid_content_value(question, source, {**rule, "columns": [["金额"]]}, grids)
        table["rows"][-1][1] = "1,120.21"
        with self.assertRaisesRegex(ValueError, "同列明细之和不一致"):
            grid_content_value(question, source, rule, grids)

    def test_grid_arithmetic_respects_operand_order_and_rounding(self):
        source = Path("scores.pdf")
        table = {"id": "p1t1", "bbox": [0, 0, 1000, 1000], "col_count": 4, "merges": [],
                 "rows": [["Metric", "First", "Second", "Third"], ["Target", "85.9", "83.2", "79.3"],
                          ["Other", "2.0", "－", "1.0"]]}
        grids = {source: {"pages": [{"page": 1, "tables": [table]}]}}
        question = Question("1", source.name, "thinking", "Target average?", answer_format="number")
        rule = {"table": "p1t1", "header_rows": 1, "operation": "mean", "decimals": 2,
                "where": [{"column": ["Metric"], "value": "Target"}],
                "columns": [["First"], ["Second"], ["Third"]]}
        answer, trace = grid_content_value(question, source, rule, grids)
        self.assertEqual(answer, "82.80")
        self.assertEqual(trace["expression"], "((85.9)+(83.2)+(79.3))/3")
        difference, _ = grid_content_value(question, source, {**rule, "operation": "difference", "decimals": None,
                                                              "columns": [["Second"], ["First"]]}, grids)
        self.assertEqual(difference, "-2.7")
        with self.assertRaisesRegex(ValueError, "无效数值"):
            grid_content_value(question, source, {**rule, "where": []}, grids)

    def test_scalar_extremum_reports_ties_without_selecting_one(self):
        source = Path("ranks.pdf")
        table = {"id": "p1t1", "bbox": [0, 0, 1000, 1000], "col_count": 2, "merges": [],
                 "rows": [["Name", "Index"], ["A", "0.9658"], ["B", "0.8000"], ["C", "0.9658"]]}
        grids = {source: {"pages": [{"page": 1, "tables": [table]}]}}
        rule = {"table": "p1t1", "header_rows": 1, "operation": "read", "maximum": ["Index"],
                "columns": [["Name"]]}
        scalar = Question("1", source.name, "thinking", "Highest Index?", answer_format="string")
        with self.assertRaisesRegex(ValueError, "没有唯一单元格"):
            grid_content_value(scalar, source, rule, grids)
        multiple = Question("2", source.name, "thinking", "Highest Index?", answer_format="json_array")
        value, trace = grid_content_value(multiple, source, rule, grids)
        self.assertEqual(value, '["A","C"]')
        self.assertEqual(trace["rank_evidence"]["values"][2], {"row": 3, "value": "0.9658"})

    def test_requires_final_report_and_verifies_selected_and_preserved_answers(self):
        with TemporaryDirectory() as directory:
            run = Path(directory)
            base = run / "baseline.xlsx"
            base.write_bytes(b"scored workbook fixture")
            original = {"1": "A", "2": "B"}
            clean = {"1": "new", "2": "B"}
            with self.assertRaisesRegex(ValueError, "缺少完整运行报告"):
                audit_run(run, base, original, clean)

            recorded = {"id": 1, "status": "ok", "submitted_answer": "new"}
            report = {"merge_from": {"sha256": file_hash(base)}, "selected_ids": ["1"], "results": [recorded]}
            (run / "run_report.json").write_text(json.dumps(report), encoding="utf-8")
            self.assertEqual(audit_run(run, base, original, clean), {"1": recorded})
            for invalid in ({"1": "older", "2": "B"}, {"1": "new", "2": "altered"}):
                with self.assertRaisesRegex(ValueError, "工作簿答案与运行报告不一致"):
                    audit_run(run, base, original, invalid)
