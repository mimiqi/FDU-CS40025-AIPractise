"""Verify a schedule using source-bound regions, OCR, and original badge colors."""

import argparse
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import re
import unicodedata

from PIL import Image

from .answer_scope import ordered_fields
from .documents import document_info, file_hash, source_path, visible_rgb
from .focused_context import DAY_HEADER, TIME, midpoint, minutes, text_key
from .image_ocr import ocr_summary, read_image_ocr
from .schema import compact_json
from .xlsxio import id_key


DAY_TASK = re.compile(r"Day\s*(\d+)\s*(?:上午|下午|晚上)?\s*(\d{1,2}:\d{2})\s*-\s*(\d{1,2}:\d{2})\s*(.+)")
DAY_TOPIC = re.compile(r"Day\s*(\d+)\s*的主题是什么")
DAY_COUNT = re.compile(r"Day\s*(\d+)\s*(?:有几个正式学习/项目任务卡片|一天内包含几个正式任务卡片)[。.]不含午餐、晚餐、复盘[、和]休息")
BP = re.compile(r"BP\s*模块\s*[:：]\s*([A-Za-z]+)")
TIME_RANGE = r"\d{1,2}:\d{2}\s*-\s*\d{1,2}:\d{2}"
DAY_FILTER = re.compile(
    rf"(?:哪些天包含(?:“评审记录”|绿色“成果”标签)|"
    rf"{TIME_RANGE}\s*时段中,哪些天(?:有“评审记录”产出|的卡片带有绿色“成果”标签)|"
    rf"哪些 Day 的上午\s*{TIME_RANGE}\s*时段卡片带有 BP 模块标签|哪一天有“项目路演”)"
)


def read_timetable(image, ocr, layout):
    if not ocr or len(ocr["pages"]) != 1:
        return None
    boxes = sorted((box for box in ocr["pages"][0]["boxes"] if box[5] >= .90), key=lambda b: b[1])
    top, bottom = layout["heading_band"]
    titles = [box for box in boxes if top <= midpoint(box, 1) < bottom]
    days = sorted((box for box in titles if DAY_HEADER.fullmatch(box[4])), key=lambda b: b[0])
    labels = [DAY_HEADER.fullmatch(box[4])[1] for box in days]
    if sum(label is not None for label in labels) < 3 or any(label and int(label) != i
                                                              for i, label in enumerate(labels, 1)):
        return None
    centers = [midpoint(box, 0) for box in days]
    gutter = layout["clock_gutter_right"]
    edges = [gutter, *[(x + y) / 2 for x, y in zip(centers, centers[1:])], 1000]
    palette = {tuple(rgb): name for name, rgb in layout["badge_backgrounds"].items()}
    width, height = image.size

    def label_color(box):
        x0, y0, x1, y1 = (round(value * side / 1000) for value, side in zip(box[:4], (width, height) * 2))
        crop = image.crop((x0, y0, x1, y1))
        area = crop.width * crop.height
        if colors := crop.getcolors(area):
            count, modal = max(colors)
            if count >= area / 2:
                return palette.get(modal)
        return None

    def grouped(items, left, right):
        return [box for box in items if left <= midpoint(box, 0) < right]

    themes = {i: [b for b in grouped(titles, l, r) if b != days[i - 1]]
              for i, (l, r) in enumerate(zip(edges, edges[1:]), 1)}
    slots, previous = [], -1
    for spec in layout["bands"]:
        top, bottom = spec["y"]
        marks = [box for box in boxes if top <= midpoint(box, 1) < bottom]
        clock = [box for box in marks if box[2] <= gutter and TIME.fullmatch(box[4])]
        times = tuple(minutes(TIME.fullmatch(box[4])) for box in clock)
        if not 1 <= len(times) <= 2 or times[0] < previous or (len(times) == 2 and times[0] >= times[1]):
            return None
        previous = times[-1]
        marks = [box for box in marks if box[0] > gutter]
        heading_bands = spec.get("task_titles", [])
        items = {i: grouped(marks, l, r) for i, (l, r) in enumerate(zip(edges, edges[1:]), 1)} if heading_bands else {}
        tasks = {i: [b for b in group if any(start <= midpoint(b, 1) < end for start, end in heading_bands)]
                 for i, group in items.items()}
        badges = {i: [(box, color) for box in group if (color := label_color(box))]
                  for i, group in items.items()}
        slots.append({"times": times, "clock": clock, "marks": marks, "tasks": tasks, "badges": badges})
    return days, themes, slots


def solve(question, table):
    days, themes, slots = table
    prompt = unicodedata.normalize("NFKC", question.question).rstrip("。?")
    if prompt in {"这张营期日程表一共包含几天", '请提取“天数”对应的值'}:
        return str(len(days)), days
    if prompt == "请给出该表可见主表的列数;如果图片基本为空则填写 0":
        return str(len(days) + 1), [*days, slots[0]["clock"][0]]
    if prompt == "该表最右侧的表头或字段名是什么" and DAY_HEADER.fullmatch(days[-1][4])[1]:
        return days[-1][4], [days[-1]]
    if prompt == "包含蓝色标签的模块一共有多少个":
        marks = [box for slot in slots for group in slot["badges"].values() for box, color in group if color == "blue"]
        return (str(len(marks)), marks) if marks else None
    if match := DAY_TOPIC.fullmatch(prompt):
        group = themes.get(int(match[1]), [])
        return (group[0][4], group) if len(group) == 1 else None
    if match := DAY_COUNT.fullmatch(prompt):
        marks = [box for slot in slots for box in slot["tasks"].get(int(match[1]), []) if not box[4].startswith("(")]
        return (str(len(marks)), marks) if marks else None
    timed = tuple(minutes(match) for match in TIME.finditer(prompt))
    scopes = [slot for slot in slots if slot["times"] == timed] if timed else slots
    if match := DAY_TASK.fullmatch(prompt):
        if len(scopes) != 1:
            return None
        slot, day, instruction = scopes[0], int(match[1]), match[4]
        if instruction in {"的任务是什么", "包含哪些事项", "包含哪两个任务", "包含哪两个事项"}:
            tasks = slot["tasks"].get(day, [])
            if len(tasks) == 1 and question.answer_format == "string":
                return tasks[0][4], [*slot["clock"], *tasks]
            if len(tasks) == 2 and question.answer_format == "json_array":
                return compact_json([b[4] for b in tasks]), [*slot["clock"], *tasks]
        badges = [box for box, _ in slot["badges"].get(day, [])]
        if instruction == "的 BP 模块是什么":
            found = [(hit[1], box) for box in badges if (hit := BP.fullmatch(box[4]))]
            return (found[0][0], [*slot["clock"], found[0][1]]) if len(found) == 1 else None
        if instruction in {"的产出是什么", "的成果标签是什么"} and len(badges) == 1:
            return badges[0][4], [*slot["clock"], *badges]
    if DAY_FILTER.fullmatch(prompt):
        matches = {}
        for slot in scopes:
            for day, group in slot["badges"].items():
                for box, color in group:
                    text = box[4]
                    if (("评审记录" in prompt and text == "评审记录")
                            or ("绿色“成果”标签" in prompt and color == "green" and text.startswith("成果"))
                            or ("BP 模块标签" in prompt and BP.fullmatch(text))):
                        matches[day] = box
            if prompt == "哪一天有“项目路演”":
                matches.update({day: box for day, group in slot["tasks"].items() for box in group if box[4] == "项目路演"})
        labels = [f"Day {number}" for number in sorted(matches)]
        if labels and question.answer_format == "json_array":
            return compact_json(labels), list(matches.values())
        if len(labels) == 1 and question.answer_format == "string":
            return labels[0], list(matches.values())
    if duration := re.search(r"持续(?:时间是)?多少(分钟|小时)$", prompt):
        target = re.search(r"“([^”]+)”", prompt)
        key = text_key(target[1] if target else prompt[:duration.start()].removesuffix("的"))
        hits = [(index, slot, box) for index, slot in enumerate(slots) if slot in scopes and not slot["tasks"]
                for box in slot["marks"] if key and key in text_key(box[4])]
        if len(hits) == 1:
            index, slot, box = hits[0]
            clocks = slot["clock"]
            if len(clocks) == 1 and index + 1 < len(slots):
                clocks = [*clocks, slots[index + 1]["clock"][0]]
            if len(clocks) == 2:
                elapsed = minutes(TIME.fullmatch(clocks[1][4])) - minutes(TIME.fullmatch(clocks[0][4]))
                if elapsed > 0:
                    return format(Decimal(elapsed) / (60 if duration[1] == "小时" else 1), "f"), [*clocks, box]
    if prompt == "此营最后一个活动是什么":
        final_day_tasks = [box for slot in slots for box in slot["tasks"].get(len(days), [])]
        closing = [i for i, box in enumerate(final_day_tasks) if text_key(box[4]) == "营地结束"]
        if len(closing) == 1 and closing[0] > 0:
            last_task, marker = final_day_tasks[closing[0] - 1:closing[0] + 1]
            if not unicodedata.normalize("NFKC", last_task[4]).startswith("("):
                return last_task[4], [days[-1], last_task, marker]
    if prompt == "每天晚上 22:00 后安排的事项是什么":
        slot = slots[-1]
        if len(slot["marks"]) == 1 and timed == slot["times"]:
            return slot["marks"][0][4], [*slot["clock"], *slot["marks"]]
    if match := re.fullmatch(r'请提取“是否包含\s*(项目路演|MVP)”对应的值', prompt):
        title = re.compile(r"(?<![A-Za-z])MVP(?![A-Za-z])" if match[1] == "MVP" else r"^项目路演$")
        hits = [box for slot in slots for group in slot["tasks"].values() for box in group if title.search(box[4])]
        if hits:
            return "是", hits
    if ordered_fields(question) == ("是否包含自由调整", "是否包含评审记录", "是否包含复盘", "最后时间段"):
        shared = [box for slot in slots if not slot["tasks"] for box in slot["marks"]]
        adjustment = next((box for box in shared if "自由调整" in box[4]), None)
        review = next((box for slot in slots for group in slot["badges"].values()
                       for box, _ in group if box[4] == "评审记录"), None)
        recap = next((box for box in shared if "复盘" in box[4]), None)
        last_clock = slots[-1]["clock"]
        if adjustment and review and recap and len(last_clock) == 1:
            return compact_json(["是", "是", "是", last_clock[0][4]]), [adjustment, review, recap, *last_clock]
    return None


def source_rows(questions, files, ocr_dir, layout_path):
    encoded = layout_path.read_bytes()
    layout = json.loads(encoded)
    layout_sha = hashlib.sha256(encoded).hexdigest()
    documents, tables = {}, {}
    for question in questions:
        name = question.file_name
        if question.question_type == "structure" or Path(name).suffix.lower() != ".png":
            continue
        if name not in documents:
            path = source_path(files, name)
            digest = file_hash(path)
            if digest == layout["source_sha256"] and digest not in tables:
                table, ocr_sha = None, None
                try:
                    ocr = read_image_ocr(ocr_dir, digest, document_info(path)["pages"])
                    if ocr:
                        ocr_sha = ocr_summary(ocr)["sha256"]
                        with Image.open(path) as image:
                            table = read_timetable(visible_rgb(image), ocr, layout)
                except (ValueError, OSError):
                    pass
                if file_hash(path) != digest:
                    raise ValueError(f"日程表核对期间源图发生变化：{name}")
                tables[digest] = table, ocr_sha
            documents[name] = digest
        digest = documents[name]
        table, ocr_sha = tables.get(digest, (None, None))
        if table is not None and (outcome := solve(question, table)):
            value, marks = outcome
            yield question, {"kind": "schedule_grid", "source_sha256": digest, "source_value": value,
                             "layout_sha256": layout_sha, "ocr_sha256": ocr_sha, "boxes": marks}


def matching_rows(baseline, questions, files, ocr_dir, layout_path):
    from .review import canonical

    verified = {}
    for question, evidence in source_rows(questions, files, ocr_dir, layout_path):
        key = id_key(question.id)
        before = baseline.get(key)
        if before and canonical(before, question, comparison="values") == canonical(
                evidence["source_value"], question, comparison="values"):
            verified[key] = evidence
    return verified


def main(root, data, argv):
    from .disagreement import comparison_key
    from .pipeline import atomic_json
    from .round5 import answers, load_round

    parser = argparse.ArgumentParser(prog="schedule-source-audit", allow_abbrev=False)
    parser.add_argument("--submission", type=Path, required=True)
    args = parser.parse_args(argv)
    _, questions, _ = load_round(root, data)
    digest = file_hash(args.submission)
    submitted = answers(args.submission, questions)
    results = []
    for question, evidence in source_rows(questions, data / "files", root / "runs/offline/image_ocr",
                                          root / "configs/schedule_grid.json"):
        key = id_key(question.id)
        agrees = comparison_key(evidence["source_value"], question) == comparison_key(submitted[key], question)
        results.append({"id": key, "file": question.file_name, "question": question.question,
                        "baseline_answer": submitted[key], "agrees": agrees, **evidence})
    if file_hash(args.submission) != digest:
        raise ValueError("核对期间提交文件发生变化")
    output = root / "runs/offline" / f"schedule_source_audit_{digest[:12]}.json"
    summary = {"resolved_questions": len(results), "agrees": sum(row["agrees"] for row in results),
               "review_ids": [row["id"] for row in results if not row["agrees"]],
               "api_requests": 0, "submission_sha256": digest, "output": str(output)}
    atomic_json(output, {**summary, "results": results})
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0
