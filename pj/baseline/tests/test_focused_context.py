from dataclasses import replace
from pathlib import Path
import unittest

from tableqa.documents import Document
from tableqa.focused_context import focused_context, main_table_for_source, main_table_value, raster_for_source, schedule_boxes
from tableqa.pipeline import Config, fingerprint
from tableqa.raster_grid import reviewed_main_table
from tableqa.xlsxio import Question


class FocusedContextTests(unittest.TestCase):
    def test_count_region_groups_multiline_cells_and_requires_ocr_in_each_column(self):
        spec = {"source_sha256": "fixture", "page": 1, "bbox": [0, 200, 850, 450],
                "column_edges": [0, 300, 600, 850], "col_count": 3, "scope": "populated fields"}
        boxes = [[30, 205, 90, 230, "Label", .99], [30, 235, 90, 252, "continuation", .99],
                 [330, 220, 415, 243, "Value", .99], [700, 220, 770, 243, "Other value", .99],
                 [860, 210, 920, 239, "Outside selected band", .99]]
        ocr = {"pages": [{"page": 1, "boxes": boxes}]}
        table = reviewed_main_table(spec, "fixture", ocr)
        question = Question("1", "source.png", "extract", "请给出该表可见主表的列数；如果图片基本为空则填写 0。",
                            answer_format="number")
        self.assertEqual(main_table_value(question, table), ("column_count", 3))
        edge = replace(question, question="该表最右侧的表头或字段名是什么？", answer_format="string")
        self.assertIsNone(main_table_value(edge, table))
        boxes.pop(3)
        self.assertIsNone(reviewed_main_table(spec, "fixture", ocr))

    def test_reviewed_region_excludes_unrelated_table_and_skewed_first_data_row(self):
        source = "fixture"
        spec = {"source_sha256": source, "page": 1, "bbox": [0, 300, 1000, 600],
                "header_y_at_edges": [[310, 330], [340, 360]], "col_count": 2, "scope": "lower table"}
        boxes = [[80, 85, 140, 105, "Top table", .99], [80, 315, 140, 330, "Partida", .99],
                 [800, 336, 920, 353, "Consumo", .98], [80, 344, 140, 362, "334.06", .99]]
        ocr = {"pages": [{"page": 1, "boxes": boxes}]}
        region = reviewed_main_table(spec, source, ocr)
        self.assertEqual([box[4] for box in region["headers_left_to_right"]], ["Partida", "Consumo"])
        index = {"source.png": {"source_sha256": source, "reviewed_main_table": region}}
        self.assertIsNone(main_table_for_source(index, "source.png", "stale"))
        doc = Document(source, (), image_ocr=ocr, reviewed_main_table=region)
        question = Question("1", "source.png", "extract", "该表最左侧的表头或字段名是什么？", answer_format="string")
        context = focused_context(question, doc)
        self.assertIn("Partida", context)
        self.assertNotIn("Top table", context)
        self.assertNotIn("reviewed_main_table", focused_context(replace(question, question="其他字段"), doc))

    def test_geometry_retains_a_narrow_column_without_ocr_in_the_selected_table(self):
        spec = {"source_sha256": "source", "page": 1, "bbox": [0, 300, 1000, 700],
                "column_edges": [0, 160, 187, 1000], "col_count": 3, "scope": "reviewed table",
                "require_raster_grid": True}
        boxes = [[32, 320, 143, 338, "Course", .99], [700, 322, 802, 345, "Remarks", .98]]
        ocr = {"pages": [{"page": 1, "boxes": boxes}]}
        grid = {"page": 1, "bbox": spec["bbox"], "col_count": 3,
                "x_edges": spec["column_edges"], "y_edges": [300, 400, 700]}
        other = {**grid, "bbox": [0, 20, 1000, 200]}
        self.assertIsNone(reviewed_main_table(spec, "source", ocr, [other]))
        self.assertIsNone(reviewed_main_table(spec, "source", ocr, [grid, grid]))
        table = reviewed_main_table(spec, "source", ocr, [other, grid])
        question = Question("1", "source.jpg", "thinking", "请给出该表可见主表的列数；如果图片基本为空则填写 0。",
                            answer_format="number")
        self.assertEqual(main_table_value(question, table), ("column_count", 3))
        self.assertFalse(table["column_evidence"][1]["ocr"])
        self.assertEqual(table["raster_geometry"]["bbox"], spec["bbox"])

    def test_counted_region_can_bind_both_edges_to_one_merged_heading(self):
        heading = {"bbox": [40, 300, 960, 380], "text": "Component & Specification"}
        profile = {"source_sha256": "source", "page": 1, "bbox": [40, 300, 960, 620],
                   "column_edges": [40, 440, 960], "col_count": 2, "scope": "named specification",
                   "edge_headers": {"left": heading, "right": heading}}
        boxes = [[80, 90, 200, 115, "Socket", .99], [340, 325, 600, 350, "Component&Specification", .99],
                 [80, 424, 141, 462, "The Box", .99], [800, 422, 880, 461, "A metal box", .99]]
        page = {"pages": [{"page": 1, "boxes": boxes}]}
        table = reviewed_main_table(profile, "source", page)
        left = Question("1", "source.png", "extract", "请给出该表可见主表的最左侧的表头或字段名是什么？")
        right = replace(left, question="该表最右侧的表头或字段名是什么？")
        self.assertEqual(main_table_value(left, table), ("left_header", heading["text"]))
        self.assertEqual(main_table_value(right, table), ("right_header", heading["text"]))
        boxes[1][4] = "Other heading"
        self.assertIsNone(main_table_value(left, reviewed_main_table(profile, "source", page)))

    def test_reviewed_header_joins_multiple_lines_only_in_the_same_region(self):
        header = {"bbox": [500, 300, 900, 375], "text": "合同签订时间"}
        spec = {"source_sha256": "source", "page": 1, "bbox": [0, 300, 900, 520],
                "column_edges": [0, 450, 900], "col_count": 2, "scope": "source table",
                "edge_headers": {"right": header}}
        boxes = [[530, 343, 565, 362, "间", .98], [540, 107, 640, 132, "无关表头", .99],
                 [510, 311, 645, 335, "合同签订时", .99], [20, 420, 230, 444, "机构甲", .99]]
        page = {"pages": [{"page": 1, "boxes": boxes}]}
        result = reviewed_main_table(spec, "source", page)
        self.assertEqual(result["edge_headers"]["right"]["ocr_parts"], [boxes[2], boxes[0]])
        boxes[0][1:4:2] = [390, 409]
        self.assertNotIn("edge_headers", reviewed_main_table(spec, "source", page))

    def test_day_time_context_uses_header_order_without_rewriting_ocr(self):
        boxes = [[x, 50, x + 40, 70, name, .98] for x, name in
                 [(180, "Day 1"), (350, "Day 2"), (520, "Day"), (690, "Day 4")]]
        boxes.extend([[30, 400, 75, 420, "14:00", .98], [30, 440, 75, 460, "17:30", .98],
                      [520, 415, 560, 448, "目标任务", .98], [690, 415, 730, 448, "同时间其他列", .98],
                      [520, 650, 560, 680, "同一天其他时段", .98]])
        found = schedule_boxes("Day 3 14:00-17:30 的任务是什么？", boxes)
        self.assertEqual([box[4] for box in found], ["Day", "目标任务"])

    def test_source_hash_and_cache_only_depend_on_attached_context(self):
        document = Document("source", (Path("render/page.jpg"),))
        grid = {"page": 1, "bbox": [0, 0, 800, 800], "x_edges": [0, 400, 800], "cells": []}
        index = {"table.jpg": {"source_sha256": "source", "stable_grids": [grid]}}
        self.assertEqual(raster_for_source(index, "table.jpg", "changed"), ())
        enriched = replace(document, raster_grids=raster_for_source(index, "table.jpg", document.sha256))
        question = Question("1", "table.jpg", "extract", "该表最左侧的表头或字段名是什么？", answer_format="string")
        unrelated = replace(question, id="2", question="请提取“净利润”对应的值。")
        config = Config(focused_ocr=True)
        self.assertNotEqual(fingerprint(question, document, config), fingerprint(question, enriched, config))
        self.assertEqual(fingerprint(unrelated, document, config), fingerprint(unrelated, enriched, config))
