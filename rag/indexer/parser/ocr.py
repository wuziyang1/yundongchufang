"""扫描页 OCR：本地 RapidOCR（PP-OCR 模型 + onnxruntime 推理），不联网、不需要密钥。

识别结果按「文档 MD5 + 页码 + DPI」缓存在 rag/cache/ocr/，重复入库时不必再识别。
双栏版式的扫描件（doc_rules.toml 的 columns）按栏拼行，否则左右两栏的文字会逐行交错。
竖排的大表（书页里转了 90° 印的表格）把页面转正后再识别。
"""

from __future__ import annotations

import json
import logging
import re
import statistics

import numpy as np
import pymupdf

from ..config import Settings
from .models import Item
from .text_utils import clean_text, is_han

# 识别置信度低于此值的识别结果多是插图里的噪点，丢弃
_MIN_SCORE = 0.5
# 含汉字的识别框另外看：正文、标题（连括号编号、笔画简单的字）基本都在 0.8 以上，
# 0.5~0.75 的全是压在插图、底纹上认出来的乱码（「热灵热和系民热干」）
_MIN_HAN_SCORE = 0.75
# 竖排的页：竖着的识别框（高超过宽、两个字以上）不少于 _SIDEWAYS_MIN 个，且占到全页识别框的 _SIDEWAYS_SHARE
_SIDEWAYS_MIN = 3
_SIDEWAYS_SHARE = 0.25
# 一行两端孤立的小识别框：不含汉字和数字、不超过这么多字、置信度不高（章名页角上的装饰字母、图框的边角，
# 被认成一个字母或一个括号）
_ORPHAN_MAX_LEN = 3
_ORPHAN_SCORE = 0.8
_ORPHAN_RE = re.compile(r"^[^\d\s一-鿿]{1,3}$")


class OcrEngine:
    def __init__(self, settings: Settings):
        self._dpi = settings.ocr_dpi
        self._cache_dir = settings.cache_dir / "ocr"
        self._engine = None
        self._unflipped = None

    def recognize(
        self, page: pymupdf.Page, doc_md5: str, columns: int = 1
    ) -> tuple[list[Item], list[float], bool]:
        """识别一页，返回 (页面上的行, 栏与栏之间空白的位置, 页面是否转了 90°)，坐标单位为 pt。

        columns 是这份文档扫描页的栏数（doc_rules.toml 的 columns）：双栏版式要按栏拼行，见 _lines_to_items。
        书页里转了 90° 印的大表（识别框又高又窄、文字竖着摞）转正后再识别：两个方向各识别一次，取认出汉字多的，
        返回的行在转正后的坐标系里，页面宽高对调。
        """
        lines = self._lines(page, doc_md5)
        angle = 0
        if _sideways(lines):
            best = None
            for candidate in (90, 270):
                turned = self._lines(page, doc_md5, candidate)
                # 两个方向转过来识别框都是横的（转错的那边是上下颠倒的横排），要靠认不认得出字来分
                key = (_quality(turned), _upright_share(turned))
                if best is None or key > best[0]:
                    best = (key, turned, candidate)
            _, lines, angle = best
        scale = 72 / self._dpi
        width, height = page.rect.width, page.rect.height
        if angle:
            lines = _edge_furniture(lines, width=height * self._dpi / 72)
        boxes = [
            {"text": line["text"], "box": [value * scale for value in line["box"]], "score": line["score"]}
            for line in lines
        ]
        return (*_lines_to_items(boxes, width=height if angle else width, columns=columns), bool(angle))

    def _lines(self, page: pymupdf.Page, doc_md5: str, angle: int = 0) -> list[dict]:
        """这一页的识别框（按置信度筛过，见 _trusted），带缓存；angle 是识别前把页面转过的角度。"""
        suffix = f"_r{angle}" if angle else ""
        cache_file = self._cache_dir / doc_md5 / f"page{page.number + 1:04d}_{self._dpi}dpi{suffix}.json"
        if cache_file.is_file():
            lines = json.loads(cache_file.read_text(encoding="utf-8"))
        else:
            lines = self._run(page, angle)
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            cache_file.write_text(json.dumps(lines, ensure_ascii=False), encoding="utf-8")
        return [line for line in lines if _trusted(line["text"], line["score"])]

    def _run(self, page: pymupdf.Page, angle: int = 0) -> list[dict]:
        zoom = pymupdf.Matrix(self._dpi / 72, self._dpi / 72)
        if angle:
            zoom = zoom * pymupdf.Matrix(angle)
        pix = page.get_pixmap(matrix=zoom, colorspace=pymupdf.csRGB, alpha=False)
        image = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
        result = self._get_engine(flip=not angle)(image)
        if result.boxes is None or result.txts is None:
            return []

        lines = []
        for box, text, score in zip(result.boxes, result.txts, result.scores):
            text = str(text).strip()
            if not text or float(score) < _MIN_SCORE:
                continue
            xs = [float(point[0]) for point in box]
            ys = [float(point[1]) for point in box]
            lines.append(
                {
                    "text": text,
                    "box": [min(xs), min(ys), max(xs), max(ys)],
                    "score": round(float(score), 3),
                }
            )
        return lines

    def _get_engine(self, flip: bool = True):
        """flip：识别前由方向分类器把倒着（转了 180°）的文字行转正，正常识别要用。

        判断竖排页该往哪边转时不能开：转错方向的页面照样认得出字，只是行序颠倒、认不出对错。
        """
        if flip:
            if self._engine is None:
                self._engine = self._make_engine()
            return self._engine
        if self._unflipped is None:
            self._unflipped = self._make_engine({"Global.use_cls": False})
        return self._unflipped

    @staticmethod
    def _make_engine(params: dict | None = None) -> object:
        from rapidocr import RapidOCR

        engine = RapidOCR(params=params)
        logging.getLogger("RapidOCR").setLevel(logging.WARNING)
        return engine


def _trusted(text: str, score: float) -> bool:
    return score >= (_MIN_HAN_SCORE if any(is_han(ch) for ch in text) else _MIN_SCORE)


def _sideways(lines: list[dict]) -> bool:
    """这一页是不是转了 90° 印的：竖着的识别框（高超过宽，两个字以上）占到全页的这么多。"""
    return len(lines) >= _SIDEWAYS_MIN and 1 - _upright_share(lines) >= _SIDEWAYS_SHARE


def _upright_share(lines: list[dict]) -> float:
    """横向的识别框（宽不小于高）占两个字以上的识别框的比例。竖排的页几乎全是竖向的，用来判断要不要转。"""
    stacked = [line for line in lines if len(line["text"]) >= 2]
    if not stacked:
        return 1.0
    return sum(1 for line in lines if len(line["text"]) >= 2 and _width(line) >= _height(line)) / len(stacked)


def _quality(lines: list[dict]) -> float:
    """认出的汉字越多、越有把握越好。判断竖排页往哪边转靠它：关掉方向分类器后，转错方向的页面
    （文字上下颠倒）几乎认不出字来。"""
    return sum(len(line["text"]) * line["score"] for line in lines if any(is_han(ch) for ch in line["text"]))


# 转正的表格页上，原书的页码贴着转正后页面的左右边缘（离边缘不超过这么宽）
_EDGE_SHARE = 0.06


def _edge_furniture(lines: list[dict], width: float) -> list[dict]:
    """转正的表格页上去掉原书的页眉、页码。

    页眉横排在书页的上边缘、页码在下边缘，页面转了 90° 之后它们竖着排在左右边缘：页眉成了一摞竖着的字
    （「第一章」「体力活动的益处和风险」），页码是贴边的小框。表格里的文字都是横排的，不会被误删。
    """
    kept = []
    for line in lines:
        box = line["box"]
        stacked = len(line["text"]) >= 2 and _height(line) > _width(line)
        at_edge = box[2] < _EDGE_SHARE * width or box[0] > (1 - _EDGE_SHARE) * width
        if stacked or (at_edge and not any(is_han(ch) for ch in line["text"])):
            continue
        kept.append(line)
    return kept


def _center(line: dict) -> float:
    return (line["box"][1] + line["box"][3]) / 2


def _height(line: dict) -> float:
    return line["box"][3] - line["box"][1]


def _width(line: dict) -> float:
    return line["box"][2] - line["box"][0]


# 双栏页的栏间空白：两侧各有至少这么多文字，跨过空白的文字不超过这么多（与 pdf_parser._find_gutters 的口径一致，
# 但上限放宽：通栏的表格、标题在扫描的书里很常见，一页里占三成文字的表格不该让这一页分不了栏）
_GUTTER_SIDE_SHARE = 0.15
_GUTTER_CROSS_SHARE = 0.5
# 正文逐行排到栏边：一行里两侧的文字离栏间空白不超过这么多个行高。表格的单元格文字长短不一、到不了列边，
# 不会被当成栏
_GUTTER_REACH_HEIGHTS = 1.2
_GUTTER_MIN_ROWS = 3
_GUTTER_REACH_SHARE = 0.6


def _lines_to_items(
    lines: list[dict], width: float = 0.0, columns: int = 1
) -> tuple[list[Item], list[float]]:
    """把同一视觉行上的识别框（如表格的各个单元格）按从左到右拼成一行。

    双栏版式的页（columns > 1）先找出栏与栏之间的空白，同一行上分属两栏的识别框各拼各行，返回的第二个值是
    各处空白的位置。不拆开的话，左栏的一行和右栏的一行会接成一句，两栏的文字逐行交错，没法读。
    """
    rows: list[list[dict]] = []
    for line in sorted(lines, key=_center):
        if rows:
            last = rows[-1]
            last_center = statistics.mean(_center(item) for item in last)
            last_height = min(_height(item) for item in last)
            if abs(_center(line) - last_center) < 0.5 * min(_height(line), last_height):
                last.append(line)
                continue
        rows.append([line])

    gutters = _find_gutters(rows, width) if columns > 1 else []
    items: list[Item] = []
    for row in rows:
        for part in _split_row(row, gutters):
            part = _without_orphans(part)
            if not part:
                continue
            part.sort(key=lambda item: item["box"][0])
            text = clean_text(" ".join(item["text"] for item in part))
            if not text:
                continue
            items.append(
                Item(
                    text=text,
                    x0=min(item["box"][0] for item in part),
                    y0=min(item["box"][1] for item in part),
                    x1=max(item["box"][2] for item in part),
                    y1=max(item["box"][3] for item in part),
                    line_height=statistics.median(_height(item) for item in part),
                    min_height=min(_height(item) for item in part),
                )
            )
    return items, gutters


def _without_orphans(part: list[dict]) -> list[dict]:
    """去掉一行两端孤立的小识别框（章名页角上的装饰字母、图框的边角，被认成「E」「」」，紧挨着行尾）。

    拼进行里会让页眉的重复规律认不出来（「第三章健康体适能相关测试和分析 E」）。只看两端，且一行里已有汉字：
    单元格里的数字、整行都是西文的（「FITT」「LOUEE BACK」）不动。
    """
    if len(part) < 2 or not any(is_han(ch) for item in part for ch in item["text"]):
        return part

    def orphan(item: dict) -> bool:
        return item["score"] < _ORPHAN_SCORE and _ORPHAN_RE.match(item["text"]) is not None

    part = sorted(part, key=lambda item: item["box"][0])
    while len(part) > 1 and orphan(part[0]):
        part = part[1:]
    while len(part) > 1 and orphan(part[-1]):
        part = part[:-1]
    return part


def _find_gutters(rows: list[list[dict]], width: float) -> list[float]:
    """双栏页栏间空白的位置。只认正文那样的分栏：多数行两侧的文字都排到了空白的旁边。"""
    if not width or len(rows) < 6:
        return []
    boxes = [item for row in rows for item in row]
    total = sum(len(item["text"]) for item in boxes)
    if not total:
        return []
    reach = _GUTTER_REACH_HEIGHTS * statistics.median(_height(item) for item in boxes)

    def sides(row: list[dict], x: float) -> tuple[list[dict], list[dict]]:
        """这一行空白左、右两侧的识别框（跨过空白的框不算）。"""
        return (
            [item for item in row if item["box"][2] <= x + 2],
            [item for item in row if item["box"][0] >= x - 2],
        )

    def reaches(left: list[dict], right: list[dict], x: float) -> bool:
        return bool(left and right) and (
            x - max(item["box"][2] for item in left) <= reach
            or min(item["box"][0] for item in right) - x <= reach
        )

    def text_length(picked: list[dict]) -> int:
        return sum(len(item["text"]) for item in picked)

    def crossing(x: float) -> int:
        return text_length([item for item in boxes if item["box"][0] < x - 2 and item["box"][2] > x + 2])

    def qualifies(x: float) -> bool:
        if (
            text_length([item for item in boxes if item["box"][2] <= x + 2]) < _GUTTER_SIDE_SHARE * total
            or text_length([item for item in boxes if item["box"][0] >= x - 2]) < _GUTTER_SIDE_SHARE * total
            or crossing(x) > _GUTTER_CROSS_SHARE * total
        ):
            return False
        paired = []
        for row in rows:
            left, right = sides(row, x)
            if left and right:
                paired.append((left, right))
        return len(paired) >= _GUTTER_MIN_ROWS and (
            sum(reaches(left, right, x) for left, right in paired) >= _GUTTER_REACH_SHARE * len(paired)
        )

    # 连续满足条件的 x 归为一条空白带，每条带取跨过文字最少、最靠带中间的位置
    gutters: list[float] = []
    strip: list[int] = []
    for x in [*range(int(width * 0.15), int(width * 0.85) + 1, 2), None]:
        if x is not None and qualifies(x):
            strip.append(x)
            continue
        if strip:
            center = (strip[0] + strip[-1]) / 2
            gutters.append(float(min(strip, key=lambda s: (crossing(s), abs(s - center)))))
            strip = []
    return gutters


def _split_row(row: list[dict], gutters: list[float]) -> list[list[dict]]:
    """一行按栏间空白拆开；有识别框跨过空白（通栏的标题、图注）时整行不拆。"""
    if not gutters:
        return [row]
    if any(item["box"][0] < g - 2 and item["box"][2] > g + 2 for g in gutters for item in row):
        return [row]
    parts: dict[int, list[dict]] = {}
    for item in row:
        center = (item["box"][0] + item["box"][2]) / 2
        parts.setdefault(sum(1 for g in gutters if center >= g), []).append(item)
    return [parts[index] for index in sorted(parts)]
