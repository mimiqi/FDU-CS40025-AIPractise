from dataclasses import replace
from pathlib import Path
import unittest

from tableqa.documents import Document, file_hash
from tableqa.pdf_grid import extract_grids, lattice
from tableqa.pipeline import Config, fingerprint
from tableqa.xlsxio import Question


DATA = Path(__file__).resolve().parents[2] / "multimodal_table_recognition" / "files"


class PdfGridTests(unittest.TestCase):
    def test_partial_and_overlapping_partitions_are_rejected(self):
        cells = [(0, 0, 2, 1), (0, 1, 1, 2), (1, 1, 2, 2)]
        self.assertEqual(lattice(2, 2, cells), ({(0, 0), (1, 0), (1, 1)}, [[0, 0, 1, 2]]))
        self.assertIsNone(lattice(2, 2, cells[:-1]))
        self.assertIsNone(lattice(2, 2, cells + [(0, 0, 1, 1)]))

    def test_ruled_rotated_table_keeps_in_border_note_and_suppresses_garbled_text(self):
        source = DATA / "073.pdf"
        original_hash = file_hash(source)
        first_page, next_page = extract_grids(source)["pages"]
        self.assertEqual(first_page["rotate_clockwise"], 90)
        self.assertEqual(next_page["page"], 2)
        table = first_page["tables"][0]
        self.assertEqual((table["row_count"], table["col_count"]), (18, 20))
        self.assertIn([17, 0, 1, 20], table["merges"])
        self.assertIn([2, 18, 1, 2], table["merges"])
        self.assertGreater(table["bbox"][3] - table["bbox"][1], table["bbox"][2] - table["bbox"][0])
        self.assertNotIn("rows", table)
        self.assertEqual(file_hash(source), original_hash)

    def test_readable_vector_cells_and_borderless_fallback(self):
        table = extract_grids(DATA / "070.pdf")["pages"][0]["tables"][0]
        self.assertEqual(table["rows"][2][0], "CostFilter [10]")
        self.assertEqual(table["rows"][2][4], "5.55")
        self.assertIsNone(extract_grids(DATA / "058.pdf"))

    def test_only_real_grid_evidence_changes_cache_identity(self):
        document = Document("fixture", (Path("fixture/page.jpg"),))
        question = Question("1", "doc.pdf", "extract", "what is the cell?", answer_format="string")
        config = Config()
        with_grid = replace(config, pdf_grid=True)
        self.assertEqual(fingerprint(question, document, config), fingerprint(question, document, with_grid))
        gridded = replace(document, pdf_grids=extract_grids(DATA / "070.pdf"))
        self.assertNotEqual(fingerprint(question, gridded, config), fingerprint(question, gridded, with_grid))


if __name__ == "__main__":
    unittest.main()
