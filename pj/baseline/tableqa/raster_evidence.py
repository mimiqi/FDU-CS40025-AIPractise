"""Deterministic evidence for filled, separated red rectangles in clean diagrams."""

from collections import deque

from PIL import Image, ImageOps


def red_rectangles(path):
    with Image.open(path) as source:
        image = ImageOps.exif_transpose(source).convert("RGB")
    width, height = image.size
    if width * height > 2_000_000:
        raise ValueError("图像过大，不能可靠统计独立色块")
    mask = bytearray(r >= 160 and max(g, b) <= 75 and r - max(g, b) >= 110
                     for r, g, b in image.getdata())
    min_area = max(64, width * height // 1000)
    boxes = []
    for origin in range(len(mask)):
        if mask[origin] == 0:
            continue
        mask[origin] = 0
        frontier = deque([origin])
        x0, y0, x1, y1 = width, height, 0, 0
        area = 0
        while frontier:
            i = frontier.popleft()
            y, x = divmod(i, width)
            area += 1
            x0, y0, x1, y1 = min(x0, x), min(y0, y), max(x1, x), max(y1, y)
            neighbors = ((i - 1 if x else -1), (i + 1 if x + 1 < width else -1), i - width, i + width)
            for j in neighbors:
                if 0 <= j < len(mask) and mask[j]:
                    mask[j] = 0
                    frontier.append(j)
        if area < min_area:
            continue
        box_area = (x1 - x0 + 1) * (y1 - y0 + 1)
        if area < .88 * box_area or min(x1 - x0, y1 - y0) < 5:
            raise ValueError("发现不能确认为独立矩形的红色区域")
        boxes.append({"bbox_px": [x0, y0, x1 + 1, y1 + 1], "pixels": area})
    if not boxes:
        raise ValueError("没有清晰可计数的红色矩形")
    return sorted(boxes, key=lambda row: (row["bbox_px"][1], row["bbox_px"][0]))
