import unittest
from pathlib import Path

from PIL import Image, ImageDraw

from tableqa.documents import file_hash
from tableqa.structure_recover import build_pdf_answer, join_pdf_continuation, raster_spans, verify_source
from tableqa.xlsxio import Question


class StructureRecoveryTests(unittest.TestCase):
    def test_source_proof_can_bind_the_table_hint(self):
        source = Path(__file__)
        question = Question(1, source.name, "extract", "Which column?", table_hint="First table")
        evidence = {"file": source.name, "question": question.question, "source_sha256": file_hash(source)}
        verify_source(question, source, evidence)
        verify_source(question, source, {**evidence, "table_hint": "First table"})
        with self.assertRaisesRegex(ValueError, "表格提示"):
            verify_source(question, source, {**evidence, "table_hint": "Second table"})

    def test_same_color_does_not_merge_through_a_drawn_border(self):
        img = Image.new("RGB", (42, 42), "#ffcc40")
        draw = ImageDraw.Draw(img)
        draw.line((1, 20, 39, 20), fill="black")
        draw.line((20, 1, 20, 19), fill="black")
        self.assertEqual(raster_spans(img, [1, 20, 39], [1, 20, 39]),
                         [(0, 0, 1, 1), (0, 1, 1, 1), (1, 0, 1, 2)])

    def test_scope_union_preserves_complete_pdf_grid_dimensions(self):
        table = {"row_count": 3, "col_count": 3, "merges": [[0, 0, 1, 2]],
                 "rows": [["AB", None, "C"], ["x", "1", "2"], ["y", "3", "4"]]}
        result = build_pdf_answer(table, 1, 1)
        self.assertEqual((result["row_count"], result["col_count"]), (3, 3))
        self.assertEqual([(c["row"], c["col"], c["colspan"], c["text"]) for c in result["cells"]],
                         [(0, 0, 2, "AB"), (0, 2, 1, "C"), (1, 0, 1, "x"), (2, 0, 1, "y")])

    def test_outline_excludes_missing_positions_and_preserves_empty_cells(self):
        table = {"row_count": 2, "col_count": 3, "merges": [], "outside_table": [[0, 0]]}
        result = build_pdf_answer(table, 1, 0, {(0, 1): "Label", (0, 2): ""})
        self.assertEqual((result["row_count"], result["col_count"]), (2, 3))
        self.assertEqual([(c["col"], c["text"]) for c in result["cells"]], [(1, "Label"), (2, "")])
        with self.assertRaises(ValueError):
            build_pdf_answer(table, 1, 0, {(0, 1): "Label"})
        with self.assertRaises(ValueError):
            build_pdf_answer({**table, "merges": [[0, 0, 1, 2]]}, 1, 0, {(0, 2): ""})

    def test_pdf_continuation_counts_one_header_and_offsets_footer_span(self):
        heading = ["Name", "Composition"]
        first = {"row_count": 2, "col_count": 2, "merges": [],
                 "rows": [heading, ["TB2", "Ti"]]}
        continued = {"row_count": 3, "col_count": 2, "merges": [[2, 0, 1, 2]],
                     "rows": [heading, ["TB5", "Ti"], ["Footnote", None]]}
        table = join_pdf_continuation([(1, first), (2, continued)], 1)
        result = build_pdf_answer(table, 1, 0)
        self.assertEqual((result["row_count"], result["col_count"]), (4, 2))
        self.assertEqual([cell["text"] for cell in result["cells"]], heading)
        self.assertEqual(table["merges"], [[3, 0, 1, 2]])
        self.assertEqual(table["rows"][2:], continued["rows"][1:])
        with self.assertRaises(ValueError):
            join_pdf_continuation([(1, first), (3, continued)], 1)
        other = {**continued, "rows": [["Name", "Comments"], *continued["rows"][1:]]}
        with self.assertRaises(ValueError):
            join_pdf_continuation([(1, first), (2, other)], 1)
        crossing_span = {**continued, "merges": [[0, 0, 2, 1], *continued["merges"]]}
        with self.assertRaises(ValueError):
            join_pdf_continuation([(1, crossing_span), (2, crossing_span)], 1)
