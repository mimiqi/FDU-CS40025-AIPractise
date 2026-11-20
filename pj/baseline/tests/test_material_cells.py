from decimal import Decimal
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PIL import Image, ImageDraw

from tableqa.material_cells import amount_interval, check_status, read_cell, threshold_check, threshold_counts
from tableqa.pdf_grid import attach_cell_ocr, grid_summary


class MaterialCellTests(unittest.TestCase):
    def test_edge_rule_does_not_turn_printed_dash_into_a_fake_number(self):
        cell = Image.new("RGB", (55, 28), "white")
        draw = ImageDraw.Draw(cell)
        draw.line((1, 0, 1, 27), fill="black")
        draw.line((21, 14, 33, 14), fill="black")

        def unexpected(*args, **kwargs):
            self.fail("The cell contains a single dash after removing the rule")

        self.assertEqual(read_cell(cell, unexpected, lambda value: value),
                         {"text": "—", "method": "horizontal_dash"})

    def test_interval_thresholds_distinguish_lower_and_upper_bounds(self):
        values = threshold_counts(["TB9", "TB17", "TB15"], ["3.5～4.5", "0.5~2.5", "—"], Decimal("1.5"))
        self.assertEqual(values["lower_bound_above"], ["TB9"])
        self.assertEqual(values["upper_bound_above"], ["TB9", "TB17"])
        check = threshold_check(values)
        self.assertEqual(check["possible_counts"], ["1", "2"])
        self.assertEqual(check_status(check, "3"), "outside_possible_counts")
        self.assertEqual(check_status(check, "2"), "review_interpretation")
        fixed = threshold_check(threshold_counts(["TB9"], ["3.5~4.5"], Decimal("1.5")))
        self.assertEqual(check_status(fixed, "1"), "agrees")
        self.assertIsNone(threshold_counts(["TB9"], [None], Decimal("1.5")))
        self.assertEqual(amount_interval("0.012 5"), (Decimal("0.0125"), Decimal("0.0125")))

    def test_attach_cell_ocr_matches_source_and_keeps_field_order(self):
        table = {"bbox": [159, 107, 488, 902], "row_count": 18, "col_count": 20}
        evidence = {"pages": [{"page": 1, "tables": [table]}]}
        columns = [["grade", 0], ["Al", 3], ["main_Fe", 7], ["impurity_Fe", 13]]
        rows = [{"row": 5, "text": ["TB6", "2.6~3.4", "1.6~2.2", "—"]}]
        cached = {**table, "source_sha256": "source", "page": 1, "columns": columns, "rows": rows}

        with TemporaryDirectory() as folder:
            directory = Path(folder)
            cache = directory / "pdf_cells" / "source.json"
            cache.parent.mkdir()
            for mismatched in ({"source_sha256": "other"}, {"bbox": [0, 0, 100, 100]}):
                cache.write_text(json.dumps({**cached, **mismatched}), encoding="utf-8")
                attach_cell_ocr(evidence, directory, "source")
                self.assertNotIn("cell_ocr", table)
            cache.write_text(json.dumps(cached, sort_keys=True), encoding="utf-8")
            attach_cell_ocr(evidence, directory, "source")

        self.assertEqual(table["cell_ocr"], {"columns_in_text_order": columns, "rows": rows})
        self.assertEqual(grid_summary(evidence)["tables_with_cell_ocr"], 1)
