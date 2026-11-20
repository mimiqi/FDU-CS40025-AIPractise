"""Instructions for recurring document-level questions in the task data."""

import hashlib


FAMILIES = {
    "该表主要使用哪种语言或语言组合？": "language",
    "该表最左侧的表头或字段名是什么？": "left_header",
    "该表最右侧的表头或字段名是什么？": "right_header",
    "请给出该表可见主表的最左侧的表头或字段名是什么？": "left_header",
    "请给出该表可见主表的最右侧的表头或字段名是什么？": "right_header",
    "请给出该表可见主表的列数；如果图片基本为空则填写 0。": "column_count",
    "该文件中主表或主区域的标题是什么？": "title",
    "该文件中第一个表的标题是什么？": "title",
    "该表第一行的标题是什么？": "title",
}

HEADER = ("先找到主表的实际边界，避开页面边栏、表外注释、页码和其他表。"
          "检查所问边缘列真正所属的表头，区分覆盖多列的表名/分组和对应字段名。"
          "如果只有上层合并表头覆盖该列，则可以使用它。保留原文，不能把相邻列补作答案。")
PROMPTS = {
    "language": ("判断主表的表头和内容文字使用什么语言。数字、缩写、型号或个别外文专名，"
                 "本身不足以判为多语。若表头或主要内容同时用两种语言，给出语言组合。"
                 "只填简短语言名称，不能把表内关于授课语言之类的字段值直接当作答案。"),
    "left_header": HEADER,
    "right_header": HEADER,
    "column_count": ("先选出可见主表。在多条行边界之间核对稳定的纵向分隔。"
                     "合并表头与跨行单元格不改变列数，格内换行或空格也不新增列。"
                     "行标签列、首尾空表头只有在确属同一表格时计入。核对有真实边界的最左与最右侧，"
                     "不要数并排其他表格的列。只有画面基本为空且无可辨主表时才输出0。"),
    "title": ("先定位图中主表或主区域，寻找直接命名该区域的可见标题。"
               "核对表上方、表内横跨多列的标题和转正后的侧边标题。"
               "按题干指定范围抄标题原文。首列标签、公司页眉或概括的主题不能充当标题。"
               "指定范围内确实没有可见标题时，返回空字符串。"),
}


def field_guidance(question):
    family = FAMILIES.get(question.question)
    if family is None or question.question_type == "structure":
        return ""
    # Recovery requests reuse the same instructions, so both modes share a cache version.
    side = {"left_header": "此题只查最左列。", "right_header": "此题只查最右列。"}.get(family, "")
    return "\n本题读表检查：" + PROMPTS[family] + side


def field_prompt_hash(question):
    return hashlib.sha256(field_guidance(question).encode()).hexdigest()
