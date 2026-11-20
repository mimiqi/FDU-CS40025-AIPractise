"""Resolve allowance grids with two account classes and a separate detail row."""

from decimal import Decimal
import re

from .pdf_grid import column_paths
from .year_cells import amount


CATEGORY_AMOUNTS = re.compile(r"坏账表中[，,](期[末初]余额)中坏账准备(?:中)?[，,]各个分类的金额是多少[。？?]?")
AMOUNT_AND_RATE = re.compile(r"坏账表中[，,](期[末初]余额)中单项计提坏账准备的金额和计提比例是?分别是多少[。？?]?")
CLASSES = ("单项计提坏账准备的应收账款", "按组合计提坏账准备的应收账款")


def allowance_query(question):
    if question.question_type == "extract" and question.answer_format == "json_array":
        return CATEGORY_AMOUNTS.fullmatch(question.question) or AMOUNT_AND_RATE.fullmatch(question.question)
    return None


def allowance_hint(question, grids):
    query = allowance_query(question)
    if not query or not grids:
        return None
    period = query[1]
    cells = {}
    for page in grids["pages"]:
        for table in page["tables"]:
            rows = table.get("rows", [])
            if len(rows) < 4 or rows[0][0] != "类别":
                continue
            paths = list(column_paths(table, 3))
            amount_path = (period, "坏账准备", "金额")
            rates = [path for path in paths if path[:2] == amount_path[:2] and len(path) == 3
                     and path[-1] in {"计提比例（%）", "计提比例(%)"}]
            if paths.count(amount_path) != 1 or len(rates) != 1 or paths.count(rates[0]) != 1:
                continue
            for row_number, row in enumerate(rows[3:], 3):
                category = "".join((row[0] or "").split())
                if category.startswith(("其中：", "其中:")):
                    continue
                if category not in (*CLASSES, "合计") or category in cells:
                    return None
                pair = []
                for path in (amount_path, rates[0]):
                    column = paths.index(path)
                    source_text = row[column]
                    value = amount(source_text) if source_text is not None else None
                    if value is None or value.endswith("%"):
                        return None
                    pair.append({"source": "pdf_grid", "page": page["page"], "table_bbox": table["bbox"],
                                 "field": f"{category} / {path[-1]}", "row": category, "column_path": path,
                                 "cell": [row_number, column], "source_text": source_text, "value": value})
                cells[category] = pair
    if set(cells) != {*CLASSES, "合计"}:
        return None
    rolled_up = sum(Decimal(cells[label][0]["value"]) for label in CLASSES)
    if rolled_up != Decimal(cells["合计"][0]["value"]):
        return None
    values = ([pair[0] for label, pair in cells.items() if label in CLASSES]
              if query.re is CATEGORY_AMOUNTS else cells[CLASSES[0]])
    return {"fields": [{"index": i, **cell} for i, cell in enumerate(values)],
            "scope": "带有“其中：”的行是一级分类的明细。一级分类金额之和与对应期间的合计一致。",
            "total_check": cells["合计"][0]}
