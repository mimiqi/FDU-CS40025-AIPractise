"""Retain baseline answers that match source-bound content reviews."""

import hashlib
from pathlib import Path

from .documents import file_hash, source_path
from .schema import json_loads
from .xlsxio import id_key


def matching_rows(baseline, questions, files, review_path):
    encoded = Path(review_path).read_bytes()
    review = json_loads(encoded.decode("utf-8"))
    if not isinstance(review, dict):
        raise ValueError("原表内容复核记录应按源文件组织")
    review_sha = hashlib.sha256(encoded).hexdigest()
    selected = {id_key(question.id): question for question in questions}
    seen = set()
    verified = {}
    for name, entry in review.items():
        if not isinstance(entry, dict) or not isinstance(entry.get("questions"), dict):
            raise ValueError(f"原表内容复核记录缺少题号映射：{name}")
        reviewed = entry["questions"]
        relevant = selected.keys() & reviewed.keys()
        if not relevant:
            continue
        if seen & relevant:
            raise ValueError("原表内容复核记录包含重复题号")
        seen.update(relevant)
        digest = file_hash(source_path(files, name))
        if digest != entry.get("source_sha256"):
            raise ValueError(f"原表内容复核记录与源文件指纹不一致：{name}")
        for key, row in reviewed.items():
            if key not in relevant:
                continue
            q = selected[key]
            if (not isinstance(row, dict) or q.file_name != name or q.question_type == "structure"
                    or row.get("question") != q.question):
                raise ValueError(f"第 {key} 题与原表内容复核记录不一致")
            answer, evidence = row.get("answer"), row.get("evidence")
            verified_blank = answer == "" and row.get("verified_blank") is True
            if (not isinstance(answer, str) or not (answer.strip() or verified_blank)
                    or not isinstance(evidence, str) or not evidence.strip()):
                raise ValueError(f"第 {key} 题的原表复核答案或依据为空")
            if baseline.get(key) == answer:
                verified[key] = {"kind": "reviewed_content", "file": name, "source_sha256": digest,
                                 "review_sha256": review_sha, "evidence": evidence}
                if verified_blank:
                    verified[key]["verified_blank"] = True
    return verified
