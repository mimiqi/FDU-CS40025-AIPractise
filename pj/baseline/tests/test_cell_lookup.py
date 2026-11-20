import unittest

from tableqa.cell_lookup import array_lookup, compare_array_slots, lookup, lookup_content
from tableqa.document_batch import batch_prompt
from tableqa.documents import Document
from tableqa.xlsxio import Question


class CellLookupTests(unittest.TestCase):
    def test_text_intersection_resolves_a_split_season_number_and_date_column(self):
        boxes = [[600, 40, 645, 66, "To", .99],
                 [20, 150, 88, 176, "Summer", .99], [102, 150, 132, 176, "16", .99],
                 [611, 150, 730, 176, "8 December", .99],
                 [20, 230, 84, 256, "Summer", .99], [104, 230, 128, 256, "27", .99],
                 [608, 230, 717, 256, "1 October", .99]]
        document = Document("fixture", (), image_ocr={"pages": [{"page": 1, "boxes": boxes}]})
        question = Question("855", "source.png", "extract", "请从 原图中提取：Summer 27 的 To 日期。",
                            answer_format="string")
        hint = lookup(question, document)
        self.assertEqual((hint["row"], hint["column"], hint["value"]), ("Summer 27", "To", "1 October"))
        boxes[2][4] = "27"
        self.assertIsNone(lookup(question, document))

    def test_unspaced_balance_field_selects_the_requested_period(self):
        boxes = [[400, 50, 510, 70, "期末余额", .99], [710, 50, 820, 70, "年初余额", .99],
                 [20, 110, 140, 140, "货币资金", .99], [435, 110, 535, 140, "5288011738.39", .99],
                 [750, 110, 870, 140, "2629981089.49", .99]]
        doc = Document("fixture", (), image_ocr={"pages": [{"page": 1, "boxes": boxes}]})
        question = Question("465", "source.jpg", "extract", "请提取“货币资金年初余额”对应的值。",
                            answer_format="number")
        hint = lookup(question, doc)
        self.assertEqual((hint["row"], hint["column"], hint["value"]), ("货币资金", "年初余额", "2629981089.49"))

    def test_allowance_arrays_resolve_multilevel_column_and_skip_details(self):
        table = {"bbox": [100, 200, 950, 700], "col_count": 6,
                 "merges": [[0, 0, 3, 1], [0, 1, 1, 5], [1, 1, 1, 2], [1, 3, 1, 2], [1, 5, 2, 1]],
                 "rows": [
                     ["类别", "期末余额", None, None, None, None],
                     [None, "账面余额", None, "坏账准备", None, "账面价值"],
                     [None, "金额", "比例", "金额", "计提比例\n（%）", None],
                     ["单项计提坏账准备的应收\n账款", "100", "25", "50", "50.00", "50"],
                     ["按组合计提坏账准备的应收账款", "300", "75", "30", "10.00", "270"],
                     ["其中：信用风险特征组合", "300", "75", "30", "10.00", "270"],
                     ["合计", "400", "100", "80", "20.00", "320"],
                 ]}
        doc = Document("fixture", (), pdf_grids={"pages": [{"page": 1, "tables": [table]}]})
        q = Question("35", "source.pdf", "extract", "坏账表中，期末余额中坏账准备中，各个分类的金额是多少",
                     answer_format="json_array")
        hint = array_lookup(q, doc)
        self.assertEqual([cell["value"] for cell in hint["fields"]], ["50", "30"])
        self.assertEqual(hint["fields"][0]["column_path"], ("期末余额", "坏账准备", "金额"))
        self.assertEqual(hint["total_check"]["value"], "80")
        q_rate = Question("33", "source.pdf", "extract", "坏账表中，期末余额中单项计提坏账准备的金额和计提比例是分别是多少？",
                          answer_format="json_array")
        self.assertEqual([cell["value"] for cell in array_lookup(q_rate, doc)["fields"]], ["50", "50.00"])
        self.assertIn('"total_check"', batch_prompt({"q01": q}, False, doc))
        table["rows"][-1][3] = "110"
        self.assertIsNone(array_lookup(q, doc))

    def test_rotated_labels_use_original_row_and_column_intersections(self):
        page = {"page": 1, "boxes": [[395, 290, 435, 310, "0.91", .99],
                                      [395, 440, 435, 460, "0.32", .99]],
                "axes": {"row_labels": [[20, 270, 40, 320, "Apple", .99],
                                         [20, 425, 40, 485, "Banana", .99]],
                         "column_labels_below": [[401, 800, 424, 950, "Data1-Recall", .99]]}}
        doc = Document("fixture", (), image_ocr={"pages": [page]})
        question = Question("840", "source.png", "extract", "请从 原图中提取：Apple 在 Data1-Recall 的值。",
                            answer_format="number")
        hint = lookup(question, doc)
        self.assertEqual((hint["source"], hint["value"]), ("image_ocr_axes", "0.91"))
        page["axes"]["row_labels"].append([20, 425, 40, 485, "Apple", .99])
        self.assertIsNone(lookup(question, doc))

    def test_array_field_hints_retain_their_declared_slot_in_both_request_modes(self):
        boxes = [[600, 50, 680, 70, "Change", .99], [30, 200, 150, 225, "Net margin", .99],
                 [610, 200, 680, 225, "15.2%", .99]]
        doc = Document("fixture", (), image_ocr={"pages": [{"page": 1, "boxes": boxes}]})
        question = Question("1", "source.png", "extract", "请按表中顺序列出以下字段的答案：单位、Net margin Change、标题。",
                            answer_format="json_array")
        field, = array_lookup(question, doc)["fields"]
        self.assertEqual((field["index"], field["source_text"]), (1, "15.2%"))
        self.assertIn('"index":1', lookup_content(question, doc)[0]["text"])
        self.assertIn('"array_lookup":{"fields":[{"index":1', batch_prompt({"q01": question}, False, doc))

    def test_explicit_row_evidence_keeps_printed_symbols_and_requires_the_full_row(self):
        boxes = [[20, 200, 180, 225, "Two times a year", .99], [300, 200, 340, 225, "9", .99],
                 [420, 200, 470, 225, "7%", .99], [600, 200, 645, 225, "8", .99]]
        doc = Document("fixture", (), image_ocr={"pages": [{"page": 1, "boxes": boxes}]})
        question = Question("242", "source.png", "extract", '提取“Twice times a year”一行的全部数据，并按照“Inland、Mild、Total”的顺序返回。',
                            answer_format="json_array")
        self.assertEqual([cell["source_text"] for cell in array_lookup(question, doc)["left_to_right"]], ["9", "7%", "8"])
        boxes.pop()
        self.assertIsNone(array_lookup(question, doc))

    def test_model_row_excludes_shots_and_stops_if_a_source_row_is_incomplete(self):
        lines = [[[20, 170, "Benchmark (Metric)"], [360, 450, "# Shots"]],
                 [[20, 156, "AGIEval (EM)"], [375, 424, "0-shot"],
                  [520, 558, "80.1"], [640, 672, "82.6"], [751, 790, "83.1"]]]
        band = {"lines": lines, "bbox": [60, 80, 920, 250], "rotate_clockwise": 0}
        document = Document("fixture", (), pdf_bands={"pages": [{"page": 1, "bands": [band]}]})
        question = Question("552", "source.pdf", "extract", "请从 58.pdf 中提取：AGIEval (EM) 的三列分数。",
                            answer_format="json_array")
        result = array_lookup(question, document)
        self.assertEqual([field["value"] for field in result["fields"]], ["80.1", "82.6", "83.1"])
        lines[1].pop()
        self.assertIsNone(array_lookup(question, document))

    def test_array_audit_preserves_order_unknown_slots_and_numeric_precision(self):
        question = Question("1", "source.png", "extract", "请按表中顺序列出以下字段的答案：单位、报告比例、计量值。",
                            answer_format="json_array")
        hint = {"fields": [{"index": 1, "source_text": "15.2%"},
                           {"index": 2, "source_text": "1000000000.123456789"}]}
        answer = '["吨","15.2%",1000000000.123456789]'
        self.assertEqual(compare_array_slots(question, answer, hint)["status"], "partial_agreement")
        reordered = '["吨",1000000000.123456789,"15.2%"]'
        self.assertEqual(compare_array_slots(question, reordered, hint)["status"], "needs_source_review")
        unbound = {"left_to_right": [{"source_text": "15.2%"}]}
        self.assertEqual(compare_array_slots(question, answer, unbound)["status"], "unbound_order")

    def test_explicit_total_row_and_nested_column_remain_separate(self):
        boxes = [[475, 50, 540, 70, "Round 1", .99], [720, 50, 785, 70, "Round 2", .99],
                 [480, 69, 537, 90, "Shares", .99], [724, 69, 781, 90, "Shares", .99],
                 [20, 180, 140, 200, "Total Round 2", .99], [730, 180, 787, 200, "222,222", .99],
                 [20, 220, 65, 240, "Total", .99], [486, 220, 550, 240, "666,667", .99],
                 [730, 220, 787, 240, "888,889", .99]]
        doc = Document("fixture", (), image_ocr={"pages": [{"page": 1, "boxes": boxes}]})
        question = Question("725", "source.png", "extract", "请从 原表中提取：Total 行 Round 2 Shares。",
                            answer_format="number")
        hint = lookup(question, doc)
        self.assertEqual((hint["row"], hint["column"], hint["value"]), ("Total", "Round 2 Shares", "888889"))
        boxes.pop(1)
        self.assertIsNone(lookup(question, doc))

    def test_resolves_locative_question_with_signed_and_percent_source_cells(self):
        boxes = [[600, 50, 680, 70, "Change", .99],
                 [30, 200, 150, 225, "Operating cash", .99], [610, 200, 680, 225, "(1,234)", .99],
                 [30, 280, 150, 305, "Net margin", .99], [610, 280, 680, 305, "－15.2％", .99]]
        doc = Document("fixture", (), image_ocr={"pages": [{"page": 1, "boxes": boxes}]})
        first = Question("1", "source.png", "extract", "Operating cash 在 Change 列对应的值是什么？", answer_format="number")
        second = Question("2", "source.png", "extract", "请从 原表中提取：Net margin 的 Change。", answer_format="number")
        self.assertEqual(lookup(first, doc)["value"], "-1234")
        self.assertEqual(lookup(first, doc)["source_text"], "(1,234)")
        self.assertEqual(lookup(second, doc)["value"], "-15.2")
        self.assertEqual(lookup(second, doc)["source_text"], "－15.2％")

    def test_image_intersection_requires_the_requested_row_and_one_numeric_cell(self):
        boxes = [
            [600, 50, 670, 70, "2015", .99], [750, 50, 820, 70, "2016", .99],
            [30, 470, 140, 490, "Total Assets", .99], [600, 470, 660, 490, "267,319", .97],
            [750, 470, 820, 490, "295,951", .98], [750, 700, 820, 720, "295,351", .98],
        ]
        doc = Document("fixture", (), image_ocr={"pages": [{"page": 1, "boxes": boxes}]})
        question = Question("773", "financial.png", "extract", '请提取“2016 Total Assets”对应的值。',
                            answer_format="number")
        self.assertEqual(lookup(question, doc)["value"], "295951")
        # A second plausible source row or duplicated OCR value is not resolved arbitrarily.
        boxes.append([750, 470, 820, 490, "295,351", .98])
        self.assertIsNone(lookup(question, doc))

    def test_pdf_band_header_can_wrap_at_a_fixed_left_edge(self):
        lines = [[[410, 451, "Mean"]], [[410, 472, "annual"]],
                 [[410, 485, "rainfall"]], [[410, 451, "(mm)"]],
                 [[0, 126, "Cathedral Peak 3 (SA)"], [143, 173, "139"], [410, 450, "1504"]],
                 [[0, 126, "Lambrechtbos A (SA)"], [143, 173, "31"], [410, 450, "1134"]]]
        pdf = {"pages": [{"page": 1, "bands": [{"lines": lines, "bbox": [10, 10, 900, 990],
                                                "rotate_clockwise": 90}]}]}
        doc = Document("fixture", (), pdf_bands=pdf)
        question = Question("604", "catchment.pdf", "extract", "请从 原表中提取：Cathedral Peak 3 (SA) 的 Mean annual rainfall (mm)。",
                            answer_format="number")
        self.assertEqual(lookup(question, doc)["column"], "Mean annual rainfall (mm)")
        self.assertEqual(lookup(question, doc)["value"], "1504")
