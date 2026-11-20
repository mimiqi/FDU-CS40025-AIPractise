"""Locate submitted scalar answers in cached OCR for source review."""

import argparse
from collections import Counter
from decimal import Decimal
import json
from pathlib import Path
import re
import unicodedata

from .documents import document_info, file_hash, source_path
from .image_ocr import EXPLICIT_FIELD, QUOTED_FIELD, read_image_ocr
from .pipeline import atomic_json
from .round5 import answers, load_round
from .visual_fields import FAMILIES
from .xlsxio import id_key
from .year_cells import amount


NUMBER_TOKEN = re.compile(r"(?<![\w.,+−-])(?:\([\d,.]+\)|[+−-]?[\d,.]+%?)(?![\w.,])")


def text_key(text):
    return "".join(unicodedata.normalize("NFKC", text).casefold().split())


def numeric_matches(submitted, text):
    expected = Decimal(submitted)
    normalized = unicodedata.normalize("NFKC", text)
    for match in NUMBER_TOKEN.finditer(normalized):
        token = match.group().rstrip(".,")
        value = amount(token)
        if value is not None and Decimal(value.removesuffix("%")) == expected:
            return True
    return False


def locate(submitted, answer_format, ocr):
    if not ocr or not any(page["boxes"] for page in ocr["pages"]):
        return "no_ocr", []
    if not submitted:
        return "blank_answer", []
    target = text_key(submitted)
    matches = []
    for page in ocr["pages"]:
        for left, top, right, bottom, text, confidence in page["boxes"]:
            if confidence < .85:
                continue
            if answer_format == "number":
                matched = numeric_matches(submitted, text)
            else:
                normalized = text_key(text)
                matched = target == normalized or (len(target) >= 4 and target in normalized)
            if matched:
                matches.append({"page": page["page"], "bbox": [left, top, right, bottom],
                                "text": text, "confidence": confidence})
    return ("literal_in_ocr" if matches else "review_original"), matches


def main(root, data, argv):
    parser = argparse.ArgumentParser(prog="literal-source-audit", allow_abbrev=False)
    parser.add_argument("--submission", type=Path, required=True)
    args = parser.parse_args(argv)
    _, questions, _ = load_round(root, data)
    submission_hash = file_hash(args.submission)
    submitted = answers(args.submission, questions)
    documents, counts, results = {}, Counter(), []
    for question in questions:
        if (question.question_type != "extract" or question.answer_format not in {"number", "string"}
                or Path(question.file_name).suffix.lower() == ".pdf"):
            continue
        title = FAMILIES.get(question.question) == "title"
        if not title and not (QUOTED_FIELD.fullmatch(question.question) or EXPLICIT_FIELD.fullmatch(question.question)):
            continue
        name = question.file_name
        if name not in documents:
            path = source_path(data / "files", name)
            digest = file_hash(path)
            cache = read_image_ocr(root / "runs/offline/image_ocr", digest, document_info(path)["pages"])
            if file_hash(path) != digest:
                raise ValueError(f"核对期间源图发生变化：{name}")
            documents[name] = digest, cache
        digest, cache = documents[name]
        key = id_key(question.id)
        status, matches = locate(submitted[key], question.answer_format, cache)
        kind = "title" if title else "field"
        counts[(kind, status)] += 1
        results.append({"id": key, "file": name, "source_sha256": digest, "kind": kind,
                        "question": question.question, "answer": submitted[key], "status": status,
                        "match_count": len(matches), "positions": matches[:6]})
    if file_hash(args.submission) != submission_hash:
        raise ValueError("核对期间提交文件发生变化")
    output = root / "runs/offline" / f"literal_source_audit_{submission_hash[:12]}.json"
    report = {"submission_sha256": submission_hash, "questions": len(results),
              "by_kind": {kind: {status: n for (group, status), n in counts.items() if group == kind}
                          for kind in ("title", "field")},
              "metric": "ocr_literal_presence_only", "real_api_requests": 0}
    atomic_json(output, {**report, "results": results})
    print(json.dumps({**report, "report": str(output)}, indent=2, ensure_ascii=False))
    return 0
