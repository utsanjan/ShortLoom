"""Printed text cards drawn with Pillow: the opening hook, and facts stamped on a picture."""

from __future__ import annotations

from itertools import combinations, pairwise
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from autopilot.config import VideoSettings, VisualStyle
from autopilot.ink import grain

TITLE_Y, STAMP_Y, END_Y = 0.36, 0.74, 0.5  # the middle of each, as a share of the height
TITLE_SIZE, STAMP_SIZE = 128, 104  # the largest letters. Small on purpose
TITLE_WIDTH, STAMP_WIDTH = 0.72, 0.6  # share of the frame
TILT = 2.5  # degrees a stamp is turned
BLACK, WHITE = "#000000", "#FFFFFF"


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


def stack_words(words: list[str], lines: int, font: ImageFont.FreeTypeFont) -> list[str]:
    """Split into lines whose widths are as close as possible."""
    best: tuple[float, list[str]] | None = None
    for cuts in combinations(range(1, len(words)), lines - 1):
        edges = [0, *cuts, len(words)]
        split = [" ".join(words[a:b]) for a, b in pairwise(edges)]
        widths = [font.getlength(line) for line in split]
        spread = max(widths) / min(widths)
        if best is None or spread < best[0]:
            best = (spread, split)
    assert best
    return best[1]


def worn(mask: Image.Image, seed: int = 0) -> Image.Image:
    """Letters with specks missing, in patches, like ink from a tired stamp."""
    width, height = mask.size
    rng = np.random.default_rng(seed)
    patches = Image.fromarray(rng.integers(0, 256, (height // 46 + 2, width // 46 + 2), np.uint8))
    patches = np.asarray(patches.resize(mask.size, Image.Resampling.BICUBIC), np.float32) / 255
    specks = grain(1080, 1920)[:height, :width]
    missing = np.clip((patches - 0.62) * 1.5, 0, 0.5) > specks
    return Image.fromarray(np.where(missing, 0, np.asarray(mask)).astype(np.uint8))


def strip(text: str, font: ImageFont.FreeTypeFont, paper: str, ink: str, seed: int) -> Image.Image:
    """One line of printed text on a strip of paper with uneven edges."""
    cap = -font.getbbox("H", anchor="ls")[1]
    pad_x, pad_y, rough = round(cap * 0.26), round(cap * 0.24), 3
    size = (round(font.getlength(text)) + 2 * (pad_x + rough), cap + 2 * (pad_y + rough))
    image = Image.new("RGBA", size, (0, 0, 0, 0))
    rng = np.random.default_rng(seed)
    right, bottom = size[0] - 1, size[1] - 1
    shift = iter(rng.integers(0, rough + 1, 200).tolist())
    top = [(x, next(shift)) for x in range(0, right, 60)] + [(right, next(shift))]
    base = [(x, bottom - next(shift)) for x in range(right, 0, -60)] + [(0, bottom - next(shift))]
    ImageDraw.Draw(image).polygon(top + base, fill=paper)
    letters = Image.new("L", size, 0)
    middle = (size[0] / 2, rough + pad_y + cap)
    ImageDraw.Draw(letters).text(middle, text, 255, font, anchor="ms")
    image.paste(Image.new("RGB", size, ink), (0, 0), worn(letters, seed))
    return image


def _lines(text: str, font_path: Path, largest: int, width: float, most: int) -> tuple:
    """Break the text so the letters can be as large as possible. Fewer lines win a near tie."""
    unit = ImageFont.truetype(str(font_path), 100)
    words = text.upper().split()
    options = [stack_words(words, n, unit) for n in range(1, min(len(words), most) + 1)]

    def size(lines: list[str]) -> int:
        return min(int(100 * width / max(unit.getlength(line) for line in lines)), largest)

    lines = options[0]
    for option in options[1:]:
        if size(option) > size(lines) * 1.15:
            lines = option
    return ImageFont.truetype(str(font_path), size(lines)), lines


def _stack(strips: list[Image.Image], gap: int) -> Image.Image:
    height = sum(s.height for s in strips) + gap * (len(strips) - 1)
    block = Image.new("RGBA", (max(s.width for s in strips), height), (0, 0, 0, 0))
    y = 0
    for piece in strips:
        block.alpha_composite(piece, ((block.width - piece.width) // 2, y))
        y += piece.height + gap
    return block


def _place(block: Image.Image | None, dest: Path, center_y: float, video: VideoSettings) -> Path:
    image = Image.new("RGBA", (video.width, video.height), (0, 0, 0, 0))
    if block:
        top = round(video.height * center_y - block.height / 2)
        image.paste(block, ((video.width - block.width) // 2, top), block)
    dest.parent.mkdir(parents=True, exist_ok=True)
    image.save(dest)
    return dest


def _printed(text: str, style: VisualStyle, font_path: Path, video: VideoSettings) -> Image.Image:
    """Printed strips, one a line. The last one is in color."""
    font, lines = _lines(text, font_path, TITLE_SIZE, video.width * TITLE_WIDTH, 4)
    last = len(lines) - 1
    strips = [
        strip(line, font, style.accent_color if 0 < i == last else BLACK,
              BLACK if 0 < i == last else WHITE, seed=i)
        for i, line in enumerate(lines)
    ]  # fmt: skip
    return _stack(strips, round(font.size * 0.05))


def title_card(
    text: str, dest: Path, style: VisualStyle, font_path: Path, video: VideoSettings
) -> Path:
    """The opening hook: printed strips over the first picture."""
    if not text.strip():
        return _place(None, dest, TITLE_Y, video)
    return _place(_printed(text, style, font_path, video), dest, TITLE_Y, video)


def end_card(
    text: str, dest: Path, style: VisualStyle, font_path: Path, video: VideoSettings
) -> Path:
    """A closing card: the same printed strips, in the middle of a black frame."""
    block = _printed(text, style, font_path, video)
    image = Image.new("RGB", (video.width, video.height), BLACK)
    top = round(video.height * END_Y - block.height / 2)
    image.paste(block, ((video.width - block.width) // 2, top), block)
    dest.parent.mkdir(parents=True, exist_ok=True)
    image.save(dest)
    return dest


def stamp_card(
    text: str, dest: Path, style: VisualStyle, font_path: Path, video: VideoSettings
) -> Path:
    """A short fact, stamped on the picture at a slight angle."""
    font, lines = _lines(text, font_path, STAMP_SIZE, video.width * STAMP_WIDTH, 2)
    strips = [
        strip(line, font, style.accent_color, BLACK, seed=9 + i) for i, line in enumerate(lines)
    ]
    block = _stack(strips, round(font.size * 0.06))
    return _place(block.rotate(TILT, Image.Resampling.BICUBIC, expand=True), dest, STAMP_Y, video)
