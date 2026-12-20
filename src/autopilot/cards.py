"""Text cards drawn with Pillow: the opening hook, and text for scenes without footage."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from autopilot.config import VideoSettings, VisualStyle


def wrap_text(text: str, font: ImageFont.FreeTypeFont, max_width: float) -> list[str]:
    lines: list[str] = []
    for word in text.split():
        if lines and font.getlength(f"{lines[-1]} {word}") <= max_width:
            lines[-1] += f" {word}"
        else:
            lines.append(word)
    return lines


def fit_text(
    text: str, font_path: Path, size: int, max_width: float, max_lines: int
) -> tuple[ImageFont.FreeTypeFont, list[str]]:
    while True:
        font = ImageFont.truetype(str(font_path), size)
        lines = wrap_text(text, font, max_width)
        fits = len(lines) <= max_lines and all(font.getlength(line) <= max_width for line in lines)
        if fits or size <= 40:
            return font, lines
        size -= 6


def text_card(
    text: str,
    dest: Path,
    style: VisualStyle,
    font_path: Path,
    video: VideoSettings,
    *,
    size: int = 132,
    center_y: float = 0.36,
    plate: bool = True,
) -> Path:
    """Transparent full-frame PNG with large centered text."""
    image = Image.new("RGBA", (video.width, video.height), (0, 0, 0, 0))
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not text.strip():
        image.save(dest)
        return dest
    draw = ImageDraw.Draw(image)
    font, lines = fit_text(text, font_path, size, video.width * 0.78, 4)
    line_height = font.size * 1.14
    block = line_height * len(lines)
    top = video.height * center_y - block / 2
    middle = video.width / 2
    if plate:
        half = max(font.getlength(line) for line in lines) / 2 + 56
        box = (middle - half, top - 48, middle + half, top + block + 48)
        draw.rounded_rectangle(box, radius=36, fill=(0, 0, 0, 205))
        bar = (middle - half, box[3] - 14, middle + half, box[3])
        draw.rectangle(bar, fill=style.highlight_color)
    for index, line in enumerate(lines):
        draw.text(
            (middle, top + line_height * (index + 0.5)),
            line,
            font=font,
            fill=style.caption_color,
            anchor="mm",
            stroke_width=0 if plate else 8,
            stroke_fill="black",
        )
    image.save(dest)
    return dest
