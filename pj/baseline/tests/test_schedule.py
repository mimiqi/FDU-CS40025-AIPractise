import unittest

from PIL import Image

from tableqa.schedule import read_timetable, solve
from tableqa.xlsxio import Question


class ScheduleTests(unittest.TestCase):
    def test_time_bands_and_badge_background_disambiguate_repeated_text(self):
        layout = {"heading_band": [10, 110], "clock_gutter_right": 82,
                  "bands": [{"y": [130, 240], "task_titles": [[140, 170]]}, {"y": [260, 370]}],
                  "badge_backgrounds": {"blue": [239, 246, 255]}}
        image = Image.new("RGB", (100, 100), "white")
        image.paste((239, 246, 255), (44, 18, 52, 20))
        boxes = [[100, 35, 180, 55, "Day 1", .99], [430, 35, 510, 55, "Day 2", .99],
                 [700, 35, 780, 55, "Day 3", .99], [30, 145, 70, 160, "9:30", .99],
                 [30, 210, 70, 225, "12:00", .99], [440, 180, 520, 200, "BP模块：Problem", .99],
                 [700, 180, 780, 200, "BP模块：Problem", .99], [30, 275, 70, 290, "12:00", .99],
                 [30, 338, 70, 350, "14:00", .99], [420, 310, 570, 327, "自由调整+午餐", .99]]
        table = read_timetable(image, {"pages": [{"page": 1, "boxes": boxes}]}, layout)
        labels = Question("1", "source.png", "thinking",
                          "哪些 Day 的上午 9:30-12:00 时段卡片带有 BP 模块标签？", answer_format="json_array")
        self.assertEqual(solve(labels, table)[0], '["Day 2"]')
        duration = Question("2", "source.png", "thinking",
                            "从 12:00 到 14:00 的“自由调整 + 午餐”持续多少分钟？", answer_format="number")
        self.assertEqual(solve(duration, table)[0], "120")
        incomplete = read_timetable(image, {"pages": [{"page": 1, "boxes": boxes[1:]}]}, layout)
        self.assertIsNone(incomplete)

    def test_camp_closing_is_distinct_from_last_shared_time(self):
        day = [730, 40, 775, 55, "Day 1", .99]
        closing_task = [760, 500, 840, 530, "家长结营交接", .99]
        marker = [760, 735, 840, 750, "（营地结束）", .99]
        clock = [20, 935, 55, 951, "22:00", .99]
        rest = [520, 935, 565, 951, "晚间休息", .99]
        slots = [{"times": (840, 1050), "tasks": {1: [closing_task]}},
                 {"times": (1140, 1260), "tasks": {1: [marker]}},
                 {"times": (1320,), "tasks": {}, "clock": [clock], "marks": [rest]}]
        final_activity = Question("1", "source.png", "thinking", "此营最后一个活动是什么？", answer_format="string")
        after_hours = Question("2", "source.png", "thinking", "每天晚上 22:00 后安排的事项是什么？",
                               answer_format="string")
        self.assertEqual(solve(final_activity, ([day], {}, slots)), ("家长结营交接", [day, closing_task, marker]))
        self.assertEqual(solve(after_hours, ([day], {}, slots)), ("晚间休息", [clock, rest]))
        self.assertIsNone(solve(final_activity, ([day], {}, [slots[0], slots[2]])))
