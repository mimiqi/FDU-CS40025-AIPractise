"""Check PDF numeric answers against the line of an explicitly named row.

The same number can occur in several rows. This audit can find negative evidence,
but a matching number alone does not establish that the correct column was used.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from decimal import Decimal
import json
from pathlib import Path
import re
import unicodedata

import pymupdf

from .documents import file_hash, source_path
from .pipeline import atomic_json
from .round5 import answers, load_round
from .xlsxio import id_key


DIRECT_ROW = re.compile(r"^请从 .+?中提取[：:]\s*(.+?)\s*的\s*(.+?)[。？?]?$", re.S)
NUMBER = re.compile(r"(?<![\w.])[-+]?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?(?![\w.])")


def normalize(text):
    return " ".join(unicodedata.normalize("NFKC", text).replace("−", "-").casefold().split())


def numbers(text):
    return {Decimal(item.group().replace(",", "")) for item in NUMBER.finditer(normalize(text))}


def named_row(question):
    if question.question_type != "extract" or question.answer_format != "number":
        return None
    match = DIRECT_ROW.fullmatch(question.question)
    if match is None:
        return None
    row, column = map(str.strip, match.groups())
    if len(row) < 3 or not any(c.isalpha() for c in row):
        return None
    return row, column


def page_stripes(page):
    flags = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES
    groups = defaultdict(list)
    for block in page.get_text("dict", flags=flags)["blocks"]:
        for line in block.get("lines", []):
            dx, dy = line["dir"]
            x, y = round(dx), round(dy)
            if abs(x) + abs(y) != 1:
                continue
            for span in line["spans"]:
                ox, oy = span["origin"]
                text = span["text"].strip()
                if text:
                    groups[x, y].append((x * oy - y * ox, x * ox + y * oy, text))
    for direction, entries in groups.items():
        stripes = []
        for offset, along, payload in sorted(entries):
            if not stripes or offset - stripes[-1][0] > 1.5:
                stripes.append((offset, []))
            stripes[-1][1].append((along, payload))
        for offset, spans in stripes:
            yield {"direction": list(direction), "baseline_pt": round(offset, 2),
                   "line": " ".join(text for _, text in sorted(spans))}


def label_pattern(label):
    # Source typography can use different spacing around parenthetical row labels.
    tokens = re.split(r"(\s+|[()\[\]])", normalize(label))
    pattern = "".join(r"\s*" if token.isspace() else re.escape(token) for token in tokens)
    return re.compile(r"(?<!\w)" + pattern + r"(?!\w)")


def audit_question(stripes, target, answer):
    if not answer:
        return {"status": "blank_baseline"}
    proposed = Decimal(answer)
    row_label, _ = target
    pattern = label_pattern(row_label)
    candidates = []
    for stripe in stripes:
        line = normalize(stripe["line"])
        match = pattern.search(line)
        if match is None:
            continue
        values = numbers(line[match.end():])
        if values:
            candidates.append((stripe, values))
    if len(candidates) != 1:
        return {"status": "row_not_unique_or_not_readable", "candidate_count": len(candidates)}
    stripe, values = candidates[0]
    if proposed in values:
        status = "value_present_on_row"
    elif any(proposed in numbers(item["line"]) for item in stripes if item is not stripe):
        status = "value_only_found_elsewhere"
    else:
        status = "value_not_found_in_pdf_text"
    return {"status": status, "evidence": stripe, "row_numbers": [str(value) for value in sorted(values)]}


def audit(root, data):
    _, questions, base = load_round(root, data)
    current = answers(base, questions)
    older = answers(root / "runs/pdf_native_v1/submission.xlsx", questions)
    stripes_by_document = {}
    rows = []
    for question in questions:
        target = named_row(question)
        if not target or Path(question.file_name).suffix.lower() != ".pdf":
            continue
        if question.file_name not in stripes_by_document:
            source = source_path(data / "files", question.file_name)
            with pymupdf.open(source) as document:
                stripes = [{"page": page.number + 1, **stripe} for page in document for stripe in page_stripes(page)]
            stripes_by_document[question.file_name] = (file_hash(source), stripes)
        digest, stripes = stripes_by_document[question.file_name]
        key = id_key(question.id)
        checked = audit_question(stripes, target, current[key])
        row = {"id": key, "file": question.file_name, "source_sha256": digest, "row": target[0],
               "column": target[1], "baseline": current[key], **checked}
        if older[key] != current[key]:
            row["existing_pdf_variant"] = {"answer": older[key], **audit_question(stripes, target, older[key])}
        rows.append(row)
    summary = {"checked_questions": len(rows), "documents": len(stripes_by_document),
               "counts": dict(Counter(row["status"] for row in rows)), "new_api_requests": 0,
               "baseline_sha256": file_hash(base), "checks_column": False}
    path = root / "runs/offline/pdf_row_audit.json"
    atomic_json(path, {**summary, "results": rows})
    return {**summary, "report": str(path)}


def main(root, data, argv):
    import argparse
    argparse.ArgumentParser(prog="pdf-row-audit").parse_args(argv)
    print(json.dumps(audit(root, data), ensure_ascii=False, indent=2))
    return 0
