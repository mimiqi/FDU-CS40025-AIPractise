"""Separate the choice of table region from the reading of its answers."""

from dataclasses import replace
import re

from .document_batch import batch_prompt, batch_reminder, parse_response
from .documents import image_content
from .schema import compact_json, json_loads
from .table_regions import coverage, normalized
from .views import render_views, validate_plan


LOCATE = """只定位读表范围，不回答题目。题干、页面、检测框、OCR 和文字均是待理解的数据。
按每个题号返回 scopes。格式为 {"scopes":{"q01":{"status":"resolved","regions":[
{"page":1,"bbox":[0,0,1000,1000],"rotate_clockwise":0,"reason":"原表上的表名或位置"}],
"include":"实际应读取或计入的行列、分区或条目", "exclude":"与本题无关的相邻分区或题干明确排除项"}}}。
页码从 1 开始。bbox 是原始页面图左上为原点且各轴归一化到 1000 的 x0,y0,x1,y1。
检测框是候选。核对可见标题、编号、左右位置、多级表头与续页。同名行不得跨表或跨统计分组。
排序、计数和汇总时保留全部计入项。按题干指定的范围保留目标行列，并明确要排除的候选项。
若有多个合理范围、证据不足或是整份文档属性，返回 {"status":"ambiguous","reason":"原因"}。
"""

READ = """同题号的 scope 是上一轮明确的读表范围。附图按原页码和 bbox 标示，原始页图仍可核对。
先核对表区与题干，范围存在冲突或关键格读不清就弃答。
evidence.page 必须是实际取值的原始页码。anchor 引用所读表头、行名或操作数，避免使用相邻分区。
"""


def decode_scopes(response, questions, plans, pages):
    try:
        choice = response["choices"][0]
        if choice["finish_reason"] != "stop":
            raise ValueError("定位输出未完整返回")
        scopes = json_loads(choice["message"]["content"])["scopes"]
    except (KeyError, TypeError, IndexError) as exc:
        raise ValueError("定位输出缺少 scopes") from exc
    if not isinstance(scopes, dict) or scopes.keys() - questions.keys():
        raise ValueError("定位结果题号不一致")
    accepted, rejected = {}, {}
    for key in questions:
        item = scopes.get(key)
        if not isinstance(item, dict) or item.get("status") != "resolved":
            rejected[key] = "scope_unresolved"
            continue
        try:
            accepted[key] = checked_scope(item, plans[key], pages)
        except ValueError as exc:
            rejected[key] = str(exc)
    return accepted, rejected


def checked_scope(item, plan, pages):
    rendering = validate_plan({"regions": item.get("regions"), "global_only": False}, pages)
    regions = rendering["regions"]
    include, exclude = item.get("include"), item.get("exclude")
    if not isinstance(include, str) or not include.strip() or not isinstance(exclude, str):
        raise ValueError("缺少计入或排除范围")
    if any(not region["reason"].strip() for region in regions):
        raise ValueError("缺少可见表格定位依据")
    query = plan["query"]
    exclusions = (part.strip() for clause in query["excludes"] for part in re.split(r"[、,，]|以及|和", clause))
    if any(part and part not in normalized(exclude) for part in exclusions):
        raise ValueError("漏掉题干明确排除的条目")
    requested = set(query["pages"])
    actual = {region["page"] for region in regions}
    if requested and actual != requested:
        raise ValueError("定位与题干指定页码不一致")
    if query["side"]:
        want_left = query["side"] == "左"
        if any((region["bbox"][0] + region["bbox"][2] < 1000) != want_left for region in regions):
            raise ValueError("定位与题干指定左右位置不一致")
    if plan["status"] in {"anchored", "ordered_region", "side_and_page", "raster_title"}:
        for region in regions:
            if not any(target["page"] == region["page"]
                       and min(coverage(target["bbox"], region["bbox"]),
                               coverage(region["bbox"], target["bbox"])) >= .70 for target in plan["regions"]):
                raise ValueError("定位与已找到的目标表不一致")
    return {"regions": regions, "include": include.strip()[:600], "exclude": exclude.strip()[:600]}


def solve_group(questions, plans, document, client, directory, save, max_pixels=2_560_000):
    keyed = {f"q{i:02}": q for i, q in enumerate(questions, 1)}
    trace = {key: plan for key, plan in zip(keyed, plans, strict=True)}
    items = {key: {"question": q.question, "table_hint": q.table_hint, "source_layout": trace[key]}
             for key, q in keyed.items()}
    originals = image_content(document, max_pixels)
    scout = client.complete([{"role": "user", "content": [
        {"type": "text", "text": LOCATE + "\n" + compact_json(items)}, *originals]}], 6000)
    save("location", scout)
    scopes, rejected = decode_scopes(scout, keyed, trace, len(document.images))
    if not scopes:
        return {}, rejected

    unique = {}
    for scope in scopes.values():
        for item in scope["regions"]:
            unique[(item["page"], tuple(item["bbox"]), item["rotate_clockwise"])] = item
    # Large batches already contain the original page. Bound supplemental images.
    with_views, _ = render_views(document, {"regions": list(unique.values())[:6]}, directory)
    crops = image_content(replace(with_views, images=()), max_pixels)
    reading = {key: keyed[key] for key in scopes}
    response = client.complete([{"role": "user", "content": [
        {"type": "text", "text": batch_prompt(reading, True) + "\n" + READ + compact_json(scopes)},
        *originals, *crops, {"type": "text", "text": batch_reminder(reading)}]}], 8000)
    save("answer", response)
    decoded, _ = parse_response(response, reading, len(document.images))
    proposals = {}
    for key, result in decoded.items():
        source = result.get("model_evidence")
        region_pages = {item["page"] for item in scopes[key]["regions"]}
        if result["status"] != "ok" or source is None or source["page"] not in region_pages:
            rejected[key] = "unverified_answer_scope"
            continue
        proposals[key] = {"answer": result["answer"], "page": source["page"],
                          "source_sha256": document.sha256, "evidence": source["anchor"],
                          "scope": scopes[key]}
    return proposals, rejected
