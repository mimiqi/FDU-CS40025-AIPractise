"""Read keyed responses for multiple content questions on one document."""

import hashlib
from collections import defaultdict

from .answer_scope import validate_slots
from .cell_lookup import ARRAY_GUIDANCE, GUIDANCE as LOOKUP_GUIDANCE, array_lookup, lookup
from .image_ocr import question_anchors
from .prompts import CALCULATION_RULES, EXTRACTION_RULES, LOCATE_OPERANDS, READING_RULES
from .schema import AnswerError, compact_json, json_loads, normalize_response
from .visual_fields import field_guidance


GUIDANCE = """一次回答同一份文档的多道独立题。按 questions 中的 key 对应题目。
先找到每题的目标表和行列，再读值。遇到同名行或多张表时核对题目标识、页码、年份与上层表头。
整次回复使用一个 JSON 对象，answers 的每个属性名就是题号。输出形状如下：
{"answers":{"q01":{"answer":"该题答案","calculations":[],
"evidence":{"page":1,"anchor":"所读的表名、行列或操作数"}},"q02":{"answer":""}}}。
每个给定题号都要有一项，属性名只出现一次，保留原样。答案为数组时，把数组放在本题 answer 内。
page 为原始页码，从1开始；anchor 简短引用实际所读的位置和值。只能从给出的文档作答。
需要四则运算时，每个计算项填写 index、expression、decimals、suffix 四个字段，放在本题的 calculations 内；其余题的 calculations 填 []。
answer_format 为 number 时，百分比保留数值部分，比如 12.5% 填 12.5，计算项的 suffix 为空。
不确定某题时保留该 key，将 answer 写为空字符串。
"""
RESPONSE_REMINDER = ("只返回带有 answers 字段的一个 JSON 对象。answers 是以题号为属性名的对象。"
                     "每个题号对象包含 answer。OCR 坐标和计算项仅用于读表或计算。"
                     "本批 answers 的属性名为 ")
BATCH_PROMPT = READING_RULES + EXTRACTION_RULES + LOCATE_OPERANDS + CALCULATION_RULES + GUIDANCE
BATCH_HASH = hashlib.sha256((BATCH_PROMPT + RESPONSE_REMINDER).encode()).hexdigest()


def plan_jobs(questions, size):
    """Return (use_batch_prompt, questions). Structure questions stay independent."""
    jobs, documents = [], defaultdict(list)
    if size == 1:
        return [(False, (question,)) for question in questions]
    for question in questions:
        if question.question_type == "structure":
            jobs.append((False, (question,)))
        else:
            documents[question.file_name].append(question)
    for group in documents.values():
        jobs.extend((True, tuple(group[i:i + size])) for i in range(0, len(group), size))
    return jobs


def batch_prompt(questions, field_prompts, document=None):
    items = []
    image_ocr = document.image_ocr if document else None
    for key, question in questions.items():
        item = {"key": key, "question_type": question.question_type,
                "question": question.question.replace(question.file_name, "该文档"),
                "table_hint": question.table_hint, "answer_format": question.answer_format}
        note = field_guidance(question) if field_prompts else ""
        if note:
            item["read_check"] = note.strip()
        anchors = question_anchors(question, image_ocr)
        if anchors:
            item["ocr_anchors"] = anchors
        cell = lookup(question, document) if document else None
        if cell:
            item["cell_lookup"] = cell
        fields = array_lookup(question, document) if document else None
        if fields:
            item["array_lookup"] = fields
        items.append(item)
    guidance = LOOKUP_GUIDANCE if any("cell_lookup" in item for item in items) else ""
    if any("array_lookup" in item for item in items):
        guidance += ARRAY_GUIDANCE
    return BATCH_PROMPT + guidance + "\n题目数据：\n" + compact_json({"questions": items})


def batch_reminder(questions):
    return RESPONSE_REMINDER + compact_json(list(questions)) + "。"


def parse_response(response, questions, page_count, *, enforce_slots=True):
    try:
        choice = response["choices"][0]
        content = choice["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise AnswerError("分组响应缺少有效的内容字段") from exc
    if choice.get("finish_reason") != "stop" or not isinstance(content, str):
        raise AnswerError("分组响应未完整结束，未采用不完整的答复")
    payload = json_loads(content)
    if isinstance(payload, list) and len(payload) == 1 and isinstance(payload[0], dict) and set(payload[0]) == {"answers"}:
        payload = payload[0]
    entries = payload.get("answers") if isinstance(payload, dict) else payload
    if isinstance(entries, dict):
        entries = [{**item, "key": key} if isinstance(item, dict) and item.get("key", key) == key else None
                   for key, item in entries.items()]
    if not isinstance(entries, list):
        raise AnswerError("分组响应缺少按题号组织的 answers")

    items, unexpected = defaultdict(list), 0
    for item in entries:
        key = item.get("key") if isinstance(item, dict) else None
        if not isinstance(key, str) or key not in questions:
            unexpected += 1
            continue
        items[key].append(item)

    results = {}
    for key, question in questions.items():
        if len(items[key]) != 1:
            results[key] = {"status": "failed", "answer": "",
                            "error": "分组响应重复返回该题" if items[key] else "分组响应缺少该题"}
            continue
        item = items[key][0]
        try:
            answer = normalize_response(compact_json(item), question.question_type, question.answer_format)
            if enforce_slots:
                validate_slots(question, answer)
        except (ValueError, TypeError) as exc:
            results[key] = {"status": "failed", "answer": "", "error": str(exc)}
            continue
        result = {"status": "ok" if answer else "abstained", "answer": answer}
        evidence = item.get("evidence")
        if isinstance(evidence, dict):
            page, anchor = evidence.get("page"), evidence.get("anchor")
            if type(page) is int and 1 <= page <= page_count and isinstance(anchor, str) and anchor.strip():
                result["model_evidence"] = {"page": page, "anchor": anchor.strip()[:240]}
        results[key] = result
    return results, unexpected
