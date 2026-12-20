"""Animated graphics: numbers, comparisons, lists, timelines and quotes, printed on solid black."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

from PIL import Image, ImageDraw, ImageFont

from autopilot.cards import fit_text, worn, wrap_text
from autopilot.config import VideoSettings, VisualStyle
from autopilot.errors import AutopilotError
from autopilot.models import Graphic
from autopilot.utils.ffmpeg import pipe_ffmpeg, raw_video_args

WIDTH, HEIGHT = 1080, 1920  # frames are drawn at this size
MIDDLE = 960  # below the captions, where the drawings are
ROOM = 600  # the tallest a graphic may be. Small on purpose, with most of the frame left empty
INNER = 900  # the widest
HEADING = 46
ENTER = 0.45  # seconds each element takes to appear
COUNT_UP = 1.0
WHITE = "#FFFFFF"

Draw = Callable[[Image.Image, float], None]


class GraphicError(AutopilotError):
    pass


class Kit(NamedTuple):
    """What a layout draws with."""

    body: Path  # the font for sentences
    title: Path  # the font for figures and dates
    accent: str  # for one thing at a time: the figure or date to notice first


@dataclass
class Layer:
    """One element that slides in and fades in."""

    image: Image.Image
    x: float
    y: float
    start: float
    dx: float = 0
    dy: float = 0


@dataclass
class Drawing:
    """Elements around x 0, the middle of the frame, and from y 0 at their top."""

    height: float
    layers: list[Layer] = field(default_factory=list)
    moving: list[Draw] = field(default_factory=list)  # drawn fresh on every frame
    done: float = 0.0  # nothing changes after this
    shift: int = 0  # moves everything sideways

    def add(self, layer: Layer) -> None:
        self.layers.append(layer)
        self.done = max(self.done, layer.start + ENTER)

    @property
    def origin(self) -> tuple[float, float]:
        return WIDTH / 2 + self.shift, MIDDLE - self.height / 2

    def frame(self, t: float) -> Image.Image:
        canvas = Image.new("RGB", (WIDTH, HEIGHT))
        for draw in self.moving:
            draw(canvas, t)
        left, top = self.origin
        for layer in self.layers:
            progress = ease((t - layer.start) / ENTER)
            if progress <= 0:
                continue
            mask = layer.image.getchannel("A")
            if progress < 1:
                mask = mask.point(lambda v, p=progress: int(v * p))
            x = left + layer.x + layer.dx * (1 - progress)
            y = top + layer.y + layer.dy * (1 - progress)
            canvas.paste(layer.image, (round(x), round(y)), mask)
        return canvas


def ease(x: float) -> float:
    """0 to 1, fast at first and slowing down."""
    return 1 - (1 - min(max(x, 0.0), 1.0)) ** 3


def balance(text: str, font: ImageFont.FreeTypeFont, width: float, count: int) -> list[str]:
    """Wrap to the same number of lines, but of similar length, so no word is left alone."""
    best = wrap_text(text, font, width)
    while (width := width - 20) > 0:
        lines = wrap_text(text, font, width)
        if len(lines) > count or max(font.getlength(line) for line in lines) > width:
            break
        best = lines
    return best


def text_image(
    text: str, font_path: Path, size: float, width: float, lines: int, color: str = WHITE,
    center: bool = False, printed: bool = False,
) -> Image.Image:  # fmt: skip
    """The text on a transparent background. `printed` gives large letters the wear of a stamp."""
    font, wrapped = fit_text(text, font_path, round(size), width, lines)
    if len(wrapped) > 1:
        wrapped = balance(text, font, width, len(wrapped))
    widest = max(font.getlength(line) for line in wrapped)
    if len(wrapped) > lines or widest > width:
        raise GraphicError("The text doesn't fit")
    step = font.size * 1.16
    mask = Image.new("L", (round(widest) + 4, round(step * len(wrapped)) + 4))
    draw = ImageDraw.Draw(mask)
    x = mask.width / 2 if center else 0
    for index, line in enumerate(wrapped):
        draw.text((x, step * (index + 0.5)), line, 255, font, anchor="mm" if center else "lm")
    image = Image.new("RGBA", mask.size, color)
    image.putalpha(worn(mask) if printed else mask)
    return image


# Counting numbers

MONTHS = re.compile(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)", re.IGNORECASE)


def counter(value: str) -> Callable[[float], str]:
    """The text to show at each point from 0 to 1. Dates, years and tiny numbers don't count up."""
    numbers = list(re.finditer(r"\d[\d,]*(?:\.\d+)?", value))
    if len(numbers) != 1 or MONTHS.search(value):
        return lambda progress: value
    match = numbers[0]
    digits = match[0].rstrip(",")
    target = float(digits.replace(",", ""))
    if target < 10 or re.fullmatch(r"(19|20)\d\d", digits):
        return lambda progress: value
    whole, _, decimals = digits.partition(".")
    groups = [len(part) for part in reversed(whole.split(","))]  # 1,00,000 keeps its own grouping

    def group(number: str) -> str:
        if len(groups) == 1:
            return number
        parts, sizes = [], iter(groups)
        while number:
            size = next(sizes, 3)
            parts.append(number[-size:])
            number = number[:-size]
        return ",".join(reversed(parts))

    def show(progress: float) -> str:
        if progress >= 1:
            return value
        now_whole, _, now_decimals = f"{target * progress:.{len(decimals)}f}".partition(".")
        now = group(now_whole) + (f".{now_decimals}" if decimals else "")
        return value[: match.start()] + now + value[match.start() + len(digits) :]

    return show


def percentage(value: str) -> float | None:
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s?%\s*", value)
    return float(match[1]) / 100 if match and float(match[1]) <= 100 else None


# Layouts. Each draws at the given scale and returns None if it's too tall.


def _steps(count: int, seconds: float) -> list[float]:
    """When each item appears: spread over the first part of the scene."""
    gap = min(0.6 * seconds / count, 1.6)
    return [0.35 + gap * index for index in range(count)]


def _number(g: Graphic, kit: Kit, seconds: float, scale: float) -> Drawing | None:
    big, _ = fit_text(g.value, kit.title, round(250 * scale), INNER, 1)
    if big.getlength(g.value) > INNER:
        raise GraphicError("The number doesn't fit")
    title = text_image(g.title, kit.body, HEADING * scale, INNER, 2, center=True)
    cap = -big.getbbox("0", anchor="ls")[1]
    bar_y, title_y = cap + 48, cap + 92
    if title_y + title.height > ROOM:
        return None
    drawing = Drawing(title_y + title.height, done=COUNT_UP)
    show, share = counter(g.value), percentage(g.value)
    width, thick = (440 if share is not None else 120), 8
    box = (round(big.getlength(g.value)) + 40, cap + 40)

    def draw(canvas: Image.Image, t: float) -> None:
        progress = ease(t / COUNT_UP)
        pen = ImageDraw.Draw(canvas)
        x, top = drawing.origin
        mask = Image.new("L", box)
        text = show(progress)
        ImageDraw.Draw(mask).text((box[0] / 2, cap + 10), text, 255, big, anchor="ms")
        canvas.paste(kit.accent, (round(x - box[0] / 2), round(top) - 10), worn(mask))
        if share is not None:
            left, right = x - width / 2, x + width / 2
            pen.rectangle((left, top + bar_y + 3, right, top + bar_y + thick - 4), fill=WHITE)
            end = left + max(width * share * progress, thick)
            pen.rectangle((left, top + bar_y - 2, end, top + bar_y + thick + 1), fill=kit.accent)
        else:
            half = max(width * progress / 2, 6)
            pen.rectangle((x - half, top + bar_y, x + half, top + bar_y + thick), fill=WHITE)

    drawing.moving.append(draw)
    drawing.add(Layer(title, -title.width / 2, title_y, 0.3, dy=40))
    return drawing


def _heading(g: Graphic, kit: Kit, scale: float, center: bool = False) -> Image.Image | None:
    return (
        text_image(g.title, kit.body, HEADING * scale, INNER, 2, center=center) if g.title else None
    )


def _compare(g: Graphic, kit: Kit, seconds: float, scale: float) -> Drawing | None:
    heading = _heading(g, kit, scale, center=True)
    space = heading.height + 50 if heading else 0
    width = 360 if scale > 0.9 else 430
    starts = (0.2, max(0.6, min(seconds * 0.35, 1.8)))
    columns = []
    for item, color in zip(g.items, (WHITE, kit.accent), strict=True):
        label = text_image(item.label, kit.body, 40 * scale, width - 40, 2, center=True)
        detail = text_image(
            item.detail, kit.title, 112 * scale, width - 40, 2, color, center=True, printed=True
        )
        columns.append((label, detail))
    top = max(label.height for label, _ in columns) + 18
    height = top + max(detail.height for _, detail in columns)
    if space + height > ROOM:
        return None
    drawing = Drawing(space + height)
    if heading:
        drawing.add(Layer(heading, -heading.width / 2, 0, 0.05, dy=30))
    for side, start, parts in zip((-1, 1), starts, columns, strict=True):
        middle = side * (width / 2 + 10)
        for part, y in zip(parts, (space, space + top), strict=True):
            drawing.add(Layer(part, middle - part.width / 2, y, start, dx=60 * side))
    rule = Image.new("RGBA", (4, round(height) - 10), WHITE)
    drawing.add(Layer(rule, -2, space + 5, 0.1))
    return drawing


def _list(g: Graphic, kit: Kit, seconds: float, scale: float) -> Drawing | None:
    heading = _heading(g, kit, scale)
    rows = []
    for number, item in enumerate(g.items, 1):
        text = text_image(item.label, kit.body, 48 * scale, INNER - 120, 2)
        figure = text_image(str(number), kit.title, 72 * scale, 80, 1, kit.accent, printed=True)
        row = Image.new("RGBA", (96 + text.width, max(text.height, figure.height)), (0, 0, 0, 0))
        row.alpha_composite(figure, (0, (row.height - figure.height) // 2))
        row.alpha_composite(text, (96, (row.height - text.height) // 2))
        rows.append(row)
    space = heading.height + 36 if heading else 0
    total = space + sum(row.height for row in rows) + 30 * (len(rows) - 1)
    if total > ROOM:
        return None
    drawing, y = Drawing(total), space
    if heading:
        drawing.add(Layer(heading, -INNER / 2, 0, 0.05, dy=30))
    for row, start in zip(rows, _steps(len(rows), seconds), strict=True):
        drawing.add(Layer(row, -INNER / 2, y, start, dx=-60))
        y += row.height + 30
    return drawing


def _timeline(g: Graphic, kit: Kit, seconds: float, scale: float) -> Drawing | None:
    heading = _heading(g, kit, scale)
    rows = []
    for item in g.items:
        date = text_image(
            item.label, kit.title, 66 * scale, INNER - 80, 1, kit.accent, printed=True
        )
        detail = text_image(item.detail, kit.body, 44 * scale, INNER - 80, 2)
        row = Image.new("RGBA", (INNER - 70, date.height + detail.height + 4), (0, 0, 0, 0))
        row.alpha_composite(date, (0, 0))
        row.alpha_composite(detail, (0, date.height + 4))
        rows.append((row, date.height / 2))
    space = heading.height + 40 if heading else 0
    total = space + sum(row.height for row, _ in rows) + 38 * (len(rows) - 1)
    if total > ROOM:
        return None
    drawing, y = Drawing(total), space
    if heading:
        drawing.add(Layer(heading, -INNER / 2, 0, 0.05, dy=30))
    dots = []
    for (row, middle), start in zip(rows, _steps(len(rows), seconds), strict=True):
        drawing.add(Layer(row, -INNER / 2 + 70, y, start, dx=50))
        dots.append((y + middle, start))
        y += row.height + 38

    def draw(canvas: Image.Image, t: float) -> None:
        pen, (left, top) = ImageDraw.Draw(canvas), drawing.origin
        x = left - INNER / 2 + 16
        for (above, _), (below, start) in zip(dots, dots[1:], strict=False):
            if (progress := ease((t - start) / ENTER)) > 0:
                end = above + (below - above) * progress
                pen.line((x, top + above, x, top + end), fill=WHITE, width=4)
        for middle, start in dots:
            if (progress := ease((t - start) / ENTER)) > 0:
                r, y = 13 * progress, top + middle
                pen.ellipse((x - r, y - r, x + r, y + r), fill=WHITE)

    drawing.moving.append(draw)
    return drawing


def _quote(g: Graphic, kit: Kit, seconds: float, scale: float) -> Drawing | None:
    face, lines = fit_text(g.value, kit.body, round(62 * scale), INNER - 40, 5)
    images = [text_image(line, kit.body, face.size, INNER, 1) for line in lines]
    speaker = text_image(f"— {g.title}", kit.body, 38, INNER - 40, 1, kit.accent)
    mark_font = ImageFont.truetype(str(kit.title), 190)
    box = mark_font.getbbox("“")
    mark = Image.new("RGBA", (round(box[2] - box[0]) + 4, round(box[3] - box[1]) + 4), (0, 0, 0, 0))
    ImageDraw.Draw(mark).text((-box[0] + 2, -box[1] + 2), "“", kit.accent, mark_font)
    total = mark.height + 24 + sum(i.height for i in images) + 34 + speaker.height
    if total > ROOM:
        return None
    drawing, left, y = Drawing(total), -INNER / 2, mark.height + 24
    drawing.add(Layer(mark, left, 0, 0.05, dy=30))
    gap = min(0.4 * seconds / len(images), 0.5)
    for index, image in enumerate(images):
        drawing.add(Layer(image, left, y, 0.25 + gap * index, dy=30))
        y += image.height
    drawing.add(Layer(speaker, left, y + 34, 0.4 + gap * len(images), dx=-50))
    return drawing


LAYOUTS = {
    "number": _number, "compare": _compare, "list": _list, "timeline": _timeline, "quote": _quote,
}  # fmt: skip


def lay_out(graphic: Graphic, kit: Kit, seconds: float) -> Drawing:
    """Raises GraphicError if the text can't fit."""
    for scale in (1.0, 0.9, 0.8, 0.7, 0.6):
        if drawing := LAYOUTS[graphic.kind](graphic, kit, seconds, scale):
            if box := drawing.frame(drawing.done).getbbox():  # center short text
                drawing.shift = round((WIDTH - box[0] - box[2]) / 2)
            return drawing
    raise GraphicError(f"The {graphic.kind} graphic has too much text")


def plan_graphic(graphic: Graphic, seconds: float, style: VisualStyle, font: Path) -> Drawing:
    kit = Kit(font, font.with_name(f"{style.title_font}.ttf"), style.accent_color)
    return lay_out(graphic, kit, seconds)


def render_graphic(
    graphic: Graphic,
    dest: Path,
    seconds: float,
    style: VisualStyle,
    font: Path,
    video: VideoSettings,
    job_id: str | None = None,
) -> None:
    drawing = plan_graphic(graphic, seconds, style, font)
    # Once everything has appeared, FFmpeg repeats the last frame.
    count = max(min(int(min(drawing.done, seconds) * video.fps) + 2, int(seconds * video.fps)), 1)

    def frames() -> Iterator[bytes]:
        for index in range(count):
            yield drawing.frame(index / video.fps).tobytes()

    pipe_ffmpeg(frames(), raw_video_args(dest, seconds, video, (WIDTH, HEIGHT)), job_id=job_id)
