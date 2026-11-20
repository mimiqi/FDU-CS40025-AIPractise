import unittest

from tableqa.xlsxio import Question
from tableqa.year_cells import cells_under_years, parse_query, resolve


class YearCellTests(unittest.TestCase):
    def test_right_table_can_restart_while_left_table_has_value_rows(self):
        rows = [(100, [[50, 150, "资产负债表"], [210, 240, "2023"], [270, 300, "2024E"],
                       [420, 480, "利润表"], [590, 620, "2023"], [650, 680, "2024E"]]),
                (200, [[50, 150, "存货"], [210, 240, "100"], [270, 300, "110"],
                       [420, 480, "现金流量表"], [590, 620, "2023"], [650, 680, "2024E"]]),
                (220, [[50, 150, "负债合计"], [210, 240, "350"], [270, 300, "370"],
                       [420, 480, "净利润"], [590, 620, "200"], [650, 680, "220"]])]
        q = Question("1", "source.pdf", "extract", "请从 1.pdf 中提取：现金流量表中 2024E 净利润。",
                     answer_format="number")
        value, cells = resolve(parse_query(q), list(cells_under_years(rows, 1)))
        self.assertEqual((value, cells[0]["section"], cells[0]["row"]), ("220", "现金流量表", "净利润"))

    def test_year_extrema_require_unique_result_and_one_complete_series(self):
        rows = [(100, [[400, 440, "2022"], [500, 540, "2023"], [600, 640, "2024E"]]),
                (120, [[30, 100, "市盈率（PE）"], [400, 440, "10"], [500, 540, "8.4"], [600, 640, "10"]])]
        q = Question("1", "source.pdf", "thinking", "请根据表格找出 2022-2024E 中 PE 最低的年份。",
                     answer_format="string")
        cells = list(cells_under_years(rows, 1))
        self.assertEqual(resolve(parse_query(q), cells)[0], "2023")
        self.assertIsNone(resolve(parse_query(q), cells[:-1]))
        rows[-1][-1][-1][2] = "8.4"
        self.assertIsNone(resolve(parse_query(q), list(cells_under_years(rows, 1))))

    def test_explicit_section_selects_one_of_two_adjacent_tables(self):
        rows = [(100, [[50, 150, "资产负债表"], [210, 240, "2023"], [270, 300, "2024E"],
                       [420, 480, "利润表"], [590, 620, "2023"], [650, 680, "2024E"]]),
                (120, [[50, 80, "合计"], [210, 240, "100"], [270, 300, "110"],
                       [420, 450, "合计"], [590, 620, "200"], [650, 680, "220"]])]
        cells = list(cells_under_years(rows, 1))
        question = Question("1", "source.pdf", "extract", "请从 1.pdf 中提取：利润表中 2024E 合计。",
                            answer_format="number")
        self.assertEqual(resolve(parse_query(question), cells)[0], "220")
        self.assertIsNone(resolve(("read", [("2024E", "合计", None)]), cells))

    def test_subtraction_retains_parenthesized_negative_operand(self):
        rows = [(100, [[400, 440, "2016"], [500, 540, "2017"]]),
                (120, [[30, 100, "Sales"], [400, 440, "4,733"], [500, 540, "9,988"]]),
                (140, [[30, 100, "Purchases"], [400, 440, "(7,756)"], [500, 540, "(13,777)"]])]
        question = Question("2", "source.pdf", "thinking", "请计算 2017 Sales 减 Purchases。", answer_format="number")
        expected, operands = resolve(parse_query(question), list(cells_under_years(rows, 1)))
        self.assertEqual(expected, "23765")
        self.assertEqual(operands[1]["source_text"], "(13,777)")

    def test_resolves_explicit_cash_labels_and_heading_acronyms(self):
        rows = [(100, [[400, 440, "2016"], [500, 540, "2017"]]),
                (120, [[30, 190, "Cash and Cash Equivalents, Beginning of Period"], [400, 440, "15,890"], [500, 540, "19,334"]]),
                (140, [[30, 190, "Cash and Cash Equivalents, End of Period"], [400, 440, "19,334"], [500, 540, "20,522"]]),
                (160, [[30, 190, "Cost of Goods Sold (COGS)"], [400, 440, "11,324"], [500, 540, "12,941"]])]
        cells = list(cells_under_years(rows, 1))
        self.assertEqual(resolve(("subtract", [("2017", "期末现金", None), ("2017", "期初现金", None)]), cells)[0], "1188")
        self.assertEqual(resolve(("read", [("2017", "COGS", None)]), cells)[0], "12941")
        self.assertIsNone(resolve(("read", [("2017", "Goods Sold", None)]), cells))

    def test_cash_flow_alias_requires_the_correct_sign_and_unique_row(self):
        rows = [(100, [[400, 440, "2016"], [500, 540, "2017"]]),
                (120, [[30, 230, "Net cash provided by (used in) financing activities"],
                       [400, 440, "(3,740)"], [500, 540, "9,860"]])]
        cells = list(cells_under_years(rows, 1))
        provided = ("read", [("2017", "Net cash provided by financing activities", None)])
        used = ("read", [("2017", "Net cash used in financing activities", None)])
        self.assertEqual(resolve(provided, cells)[0], "9860")
        self.assertIsNone(resolve(used, cells))
        self.assertIsNone(resolve(provided, [*cells, *cells_under_years(rows, 2)]))
