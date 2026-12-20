"""Animated graphics: numbers, comparisons, lists, timelines and quotes.

Each is laid out on a 1080-wide area between the source credit and the captions. Frames are
drawn with Pillow and piped to FFmpeg, which puts them over a moving gradient.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from autopilot.cards import fit_text, wrap_text
from autopilot.config import VideoSettings, VisualStyle
from autopilot.errors import AutopilotError
from autopilot.models import Graphic
from autopilot.utils.ffmpeg import pipe_ffmpeg

WIDTH, HEIGHT = 1080, 780
AREA_TOP = 290 / 1920  # below the credit; the area ends just above the captions
MARGIN = 60
INNER = WIDTH - 2 * MARGIN
ENTER = 0.45  # seconds each element takes to appear
COUNT_UP = 1.0
WHITE, DARK = "#FFFFFF", "#12141C"
PLATE = (255, 255, 255, 30)

Draw = Callable[[Image.Image, float], None]


class GraphicError(AutopilotError):
    pass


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
    layers: list[Layer] = field(default_factory=list)
    moving: list[Draw] = field(default_factory=list)  # drawn fresh on every frame
    done: float = 0.0  # nothing changes after this

    def add(self, layer: Layer) -> None:
        self.layers.append(layer)
        self.done = max(self.done, layer.start + ENTER)

    def frame(self, t: float) -> Image.Image:
        canvas = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
        for draw in self.moving:
            draw(canvas, t)
        for layer in self.layers:
            progress = ease((t - layer.start) / ENTER)
            if progress <= 0:
                continue
            image = layer.image
            if progress < 1:
                image = image.copy()
                image.putalpha(image.getchannel("A").point(lambda v, p=progress: int(v * p)))
            left = layer.x + layer.dx * (1 - progress)
            top = layer.y + layer.dy * (1 - progress)
            canvas.alpha_composite(image, (max(round(left), 0), max(round(top), 0)))
        return canvas


def ease(x: float) -> float:
    """0 to 1, fast at first and slowing down."""
    return 1 - (1 - min(max(x, 0.0), 1.0)) ** 3


def accent(style: VisualStyle) -> str:
    """The style's color that isn't white."""
    colors = (style.highlight_color, style.caption_color)
    return next((c for c in colors if c.upper() != WHITE), colors[0])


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
    text: str, font_path: Path, size: float, width: float, lines: int, color: str,
    center: bool = False,
) -> Image.Image:  # fmt: skip
    font, wrapped = fit_text(text, font_path, round(size), width, lines)
    if len(wrapped) > 1:
        wrapped = balance(text, font, width, len(wrapped))
    widest = max(font.getlength(line) for line in wrapped)
    if len(wrapped) > lines or widest > width:
        raise GraphicError("The text doesn't fit")
    step = font.size * 1.16
    image = Image.new("RGBA", (round(widest) + 4, round(step * len(wrapped)) + 4), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    x = image.width / 2 if center else 0
    for index, line in enumerate(wrapped):
        draw.text((x, step * (index + 0.5)), line, color, font, anchor="mm" if center else "lm")
    return image


def plate(width: float, height: float, color: str | tuple[int, ...] = PLATE) -> Image.Image:
    """A rounded box, drawn large and scaled down so its corners are smooth."""
    big = Image.new("RGBA", (round(width) * 2, round(height) * 2), (0, 0, 0, 0))
    ImageDraw.Draw(big).rounded_rectangle((0, 0, big.width - 1, big.height - 1), 56, fill=color)
    return big.resize((round(width), round(height)), Image.Resampling.LANCZOS)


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


def _number(g: Graphic, font: Path, color: str, seconds: float, scale: float) -> Drawing | None:
    drawing = Drawing()
    big, _ = fit_text(g.value, font, round(300 * scale), INNER, 1)
    if big.getlength(g.value) > INNER:
        raise GraphicError("The number doesn't fit")
    title = text_image(g.title, font, 64 * scale, INNER, 2, WHITE, center=True)
    value_height = big.size * 1.1
    top = (HEIGHT - value_height - 100 - title.height) / 2
    show, share = counter(g.value), percentage(g.value)
    bar_top, bar_width = top + value_height + 22, 760 if share is not None else 220

    def draw(canvas: Image.Image, t: float) -> None:
        progress = ease(t / COUNT_UP)
        pen = ImageDraw.Draw(canvas)
        middle = (WIDTH / 2, top + value_height / 2)
        pen.text(middle, show(progress), color, big, anchor="mm")
        left = (WIDTH - bar_width) / 2
        if share is not None:
            box = (left, bar_top, left + bar_width, bar_top + 28)
            pen.rounded_rectangle(box, 14, fill=(255, 255, 255, 50))
            filled = max(bar_width * share * progress, 28)
            pen.rounded_rectangle((left, bar_top, left + filled, bar_top + 28), 14, fill=color)
        else:
            half = max(bar_width * progress / 2, 6)
            box = (WIDTH / 2 - half, bar_top + 8, WIDTH / 2 + half, bar_top + 20)
            pen.rounded_rectangle(box, 6, fill=color)

    drawing.moving.append(draw)
    drawing.done = COUNT_UP
    x = (WIDTH - title.width) / 2
    drawing.add(Layer(title, x, top + value_height + 80, 0.3, dy=40))
    return drawing


def _heading(
    drawing: Drawing, g: Graphic, font: Path, color: str, scale: float
) -> Image.Image | None:
    return text_image(g.title, font, 64 * scale, INNER, 2, color) if g.title else None


def _compare(g: Graphic, font: Path, color: str, seconds: float, scale: float) -> Drawing | None:
    drawing = Drawing()
    heading = (
        text_image(g.title, font, 64 * scale, INNER, 2, WHITE, center=True) if g.title else None
    )
    space = heading.height + 44 if heading else 0
    width, height = 460, 380
    top = (HEIGHT - height - space) / 2
    if heading:
        drawing.add(Layer(heading, (WIDTH - heading.width) / 2, top, 0.05, dy=30))
    starts = (0.2, max(0.6, min(seconds * 0.35, 1.8)))
    for index, (item, start) in enumerate(zip(g.items, starts, strict=True)):
        strong = index == 1
        card = plate(width, height, color if strong else PLATE)
        ink = DARK if strong else WHITE
        label = text_image(item.label, font, 46 * scale, width - 60, 2, ink, center=True)
        detail = text_image(item.detail, font, 120 * scale, width - 60, 2, ink, center=True)
        card.alpha_composite(label, (round((width - label.width) / 2), 36))
        room = height - 36 - label.height
        y = 36 + label.height + (room - detail.height) / 2 - 8
        if y < 36 + label.height:
            return None
        card.alpha_composite(detail, (round((width - detail.width) / 2), round(y)))
        x = MARGIN + index * (width + 40)
        drawing.add(Layer(card, x, top + space, start, dx=60 if strong else -60))
    return drawing


def _list(g: Graphic, font: Path, color: str, seconds: float, scale: float) -> Drawing | None:
    drawing = Drawing()
    heading = _heading(drawing, g, font, color, scale)
    rows = []
    for number, item in enumerate(g.items, 1):
        text = text_image(item.label, font, 54 * scale, INNER - 170, 2, WHITE)
        row = plate(INNER, max(text.height + 40, 112))
        badge = plate(72, 72, color)
        figure = text_image(str(number), font, 46, 72, 1, DARK, center=True)
        badge.alpha_composite(figure, ((72 - figure.width) // 2, (72 - figure.height) // 2))
        row.alpha_composite(badge, (28, (row.height - 72) // 2))
        row.alpha_composite(text, (132, (row.height - text.height) // 2))
        rows.append(row)
    space = heading.height + 30 if heading else 0
    total = space + sum(row.height for row in rows) + 20 * (len(rows) - 1)
    if total > HEIGHT:
        return None
    y = (HEIGHT - total) / 2
    if heading:
        drawing.add(Layer(heading, MARGIN, y, 0.05, dy=30))
    y += space
    for row, start in zip(rows, _steps(len(rows), seconds), strict=True):
        drawing.add(Layer(row, MARGIN, y, start, dx=-60))
        y += row.height + 20
    return drawing


def _timeline(g: Graphic, font: Path, color: str, seconds: float, scale: float) -> Drawing | None:
    drawing = Drawing()
    heading = _heading(drawing, g, font, WHITE, scale)
    rows = []
    for item in g.items:
        date = text_image(item.label, font, 58 * scale, INNER - 110, 1, color)
        detail = text_image(item.detail, font, 50 * scale, INNER - 110, 2, WHITE)
        row = Image.new("RGBA", (INNER - 100, date.height + detail.height + 4), (0, 0, 0, 0))
        row.alpha_composite(date, (0, 0))
        row.alpha_composite(detail, (0, date.height + 4))
        rows.append((row, date.height / 2))
    space = heading.height + 36 if heading else 0
    total = space + sum(row.height for row, _ in rows) + 34 * (len(rows) - 1)
    if total > HEIGHT:
        return None
    y = (HEIGHT - total) / 2
    if heading:
        drawing.add(Layer(heading, MARGIN, y, 0.05, dy=30))
    y += space
    dots = []
    for (row, middle), start in zip(rows, _steps(len(rows), seconds), strict=True):
        drawing.add(Layer(row, MARGIN + 100, y, start, dx=50))
        dots.append((y + middle, start))
        y += row.height + 34

    def draw(canvas: Image.Image, t: float) -> None:
        pen, x = ImageDraw.Draw(canvas), MARGIN + 34
        for (above, _), (below, start) in zip(dots, dots[1:], strict=False):
            if (progress := ease((t - start) / ENTER)) > 0:
                end = above + (below - above) * progress
                pen.line((x, above, x, end), fill=(255, 255, 255, 120), width=6)
        for middle, start in dots:
            if (progress := ease((t - start) / ENTER)) > 0:
                radius = 20 * progress
                pen.ellipse((x - radius, middle - radius, x + radius, middle + radius), fill=color)

    drawing.moving.append(draw)
    return drawing


def _quote(g: Graphic, font: Path, color: str, seconds: float, scale: float) -> Drawing | None:
    drawing = Drawing()
    face, lines = fit_text(g.value, font, round(76 * scale), INNER - 40, 5)
    images = [text_image(line, font, face.size, INNER, 1, WHITE) for line in lines]
    speaker = text_image(f"— {g.title}", font, 48, INNER - 40, 1, color)
    mark_font = ImageFont.truetype(str(font), 260)
    box = mark_font.getbbox("“")
    mark = Image.new("RGBA", (round(box[2] - box[0]) + 4, round(box[3] - box[1]) + 4), (0, 0, 0, 0))
    ImageDraw.Draw(mark).text((-box[0] + 2, -box[1] + 2), "“", color, mark_font)
    total = mark.height + 10 + sum(i.height for i in images) + 34 + speaker.height
    if total > HEIGHT:
        return None
    y = (HEIGHT - total) / 2
    drawing.add(Layer(mark, MARGIN, y, 0.05, dy=30))
    y += mark.height + 10
    gap = min(0.4 * seconds / len(images), 0.5)
    for index, image in enumerate(images):
        drawing.add(Layer(image, MARGIN, y, 0.25 + gap * index, dy=30))
        y += image.height
    drawing.add(Layer(speaker, MARGIN, y + 34, 0.4 + gap * len(images), dx=-50))
    return drawing


LAYOUTS = {
    "number": _number, "compare": _compare, "list": _list, "timeline": _timeline, "quote": _quote,
}  # fmt: skip


def lay_out(graphic: Graphic, font: Path, color: str, seconds: float) -> Drawing:
    for scale in (1.25, 1.1, 1.0, 0.9, 0.8, 0.7):
        if drawing := LAYOUTS[graphic.kind](graphic, font, color, seconds, scale):
            return drawing
    raise GraphicError(f"The {graphic.kind} graphic has too much text")


def render_graphic(
    graphic: Graphic,
    dest: Path,
    seconds: float,
    colors: tuple[str, str],
    style: VisualStyle,
    font: Path,
    video: VideoSettings,
    job_id: str | None = None,
) -> None:
    drawing = lay_out(graphic, font, accent(style), seconds)
    # Once everything has appeared, FFmpeg repeats the last frame.
    count = max(min(int(min(drawing.done, seconds) * video.fps) + 2, int(seconds * video.fps)), 1)

    def frames() -> Iterator[bytes]:
        for index in range(count):
            yield drawing.frame(index / video.fps).tobytes()

    background = (
        f"gradients=s={video.width}x{video.height}:r={video.fps}:d={seconds:.3f}"
        f":c0={colors[0]}:c1={colors[1]}:n=2:speed=0.02"
    )
    top = round(video.height * AREA_TOP)
    args = [
        "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{WIDTH}x{HEIGHT}", "-r", str(video.fps),
        "-i", "pipe:0", "-f", "lavfi", "-i", background,
        "-filter_complex",
        f"[0:v]scale={video.width}:-2[art];"
        f"[1:v][art]overlay=0:{top}:eof_action=repeat,setsar=1,format=yuv420p",
        "-t", f"{seconds:.3f}", "-an",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", str(dest),
    ]  # fmt: skip
    pipe_ffmpeg(frames(), args, job_id=job_id)
