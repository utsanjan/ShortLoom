"""Build the .ass subtitle file: short chunks on a strip of color, lit up word by word."""

from __future__ import annotations

import random
import re
import struct
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path

from PIL import ImageFont

from autopilot.config import VideoSettings, VisualStyle
from autopilot.models import Word

Measure = Callable[[str], float]

FONT_SIZE = 50
MAX_WORDS = 5
MIN_WORDS = 2
LONG_PAUSE = 0.45
HOLD = 0.35  # how long a chunk stays up when nothing follows it
CAPTION_Y = 0.195  # near the top, so the picture stays clear
CREDIT_SIZE = 28
CREDIT_Y = 0.147
SIDE_MARGIN = 130
PAD_X, PAD_Y = 26, 15  # paper around the words
CREDIT_PAD = 14
ROUGH = 2.5  # pixels the edge of the paper is uneven
WAITING = "&H9C&"  # transparency of the words that are yet to be spoken


def ass_color(hex_color: str) -> str:
    """#RRGGBB to ASS's &HAABBGGRR."""
    r, g, b = hex_color[1:3], hex_color[3:5], hex_color[5:7]
    return f"&H00{b}{g}{r}".upper()


def ass_time(seconds: float) -> str:
    cs = max(round(seconds * 100), 0)
    return f"{cs // 360000}:{cs // 6000 % 60:02}:{cs // 100 % 60:02}.{cs % 100:02}"


def ass_text(text: str) -> str:
    """Keep user text from being read as ASS override tags."""
    return text.replace("\\", "/").replace("{", "(").replace("}", ")").replace("\n", " ")


@lru_cache(maxsize=8)
def _font(path: Path, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(path), size)


def font_family(path: Path) -> str:
    """The name libass looks the font up by."""
    family, style = _font(path, 20).getname()
    return family if style in ("Regular", "Bold") else f"{family} {style}"


@lru_cache(maxsize=8)
def ass_size_ratio(path: Path) -> float:
    """How much larger an ASS font size must be to match the same size in Pillow.

    libass scales a font so its Windows ascent + descent equals the font size. Pillow scales the
    em square. The gap is large for some fonts: 1.76 for Poppins.
    """
    data = path.read_bytes()
    count = struct.unpack_from(">H", data, 4)[0]
    records = (struct.unpack_from(">4sIII", data, 12 + 16 * i) for i in range(count))
    tables = {tag: offset for tag, _, offset, _ in records}
    units_per_em = struct.unpack_from(">H", data, tables[b"head"] + 18)[0]
    ascent, descent = struct.unpack_from(">HH", data, tables[b"OS/2"] + 74)
    return (ascent + descent) / units_per_em


# A number that belongs with the next word, as in "15 GB" or "30 Jun". Years don't.
COUNTED = re.compile(r"(?!(?:19|20)\d\d$)[₹$€]?\d(?:[\d.,]*\d)?")


def chunk_words(
    words: list[Word], measure: Measure, max_width: float, most: int = MAX_WORDS
) -> list[list[Word]]:
    """Group words into captions of 2 to 5 words that fit on one line.

    A chunk can hold a single word when a sentence ends, a pause follows or the word is long.
    """
    chunks: list[list[Word]] = []
    current: list[Word] = []

    def close_early() -> None:
        """Close a full chunk, but move a number at its end down to join its unit."""
        nonlocal current
        split = len(current)
        if split > 1 and COUNTED.fullmatch(current[-1].word):
            split -= 1
        chunks.append(current[:split])
        current = current[split:]

    for index, word in enumerate(words):
        if current and measure(" ".join(w.word for w in [*current, word])) > max_width:
            close_early()
        current.append(word)
        following = words[index + 1] if index + 1 < len(words) else None
        ends_sentence = word.word.rstrip("\"'”’)").endswith((".", "!", "?"))
        ends_clause = word.word.endswith((",", ";", ":", "—")) and len(current) >= MIN_WORDS
        pause = following is not None and following.start - word.end > LONG_PAUSE
        pause = pause and not COUNTED.fullmatch(word.word)  # timings are loose around numbers
        if ends_sentence or ends_clause or pause:
            chunks.append(current)
            current = []
        elif len(current) == most:
            close_early()
    if current:
        chunks.append(current)
    return chunks


def word_events(chunk: list[Word], chunk_ends: float) -> list[tuple[float, float, str]]:
    """One event per spoken word: the whole chunk, with the words so far in full black."""
    events = []
    for index, word in enumerate(chunk):
        end = chunk[index + 1].start if index + 1 < len(chunk) else chunk_ends
        if end <= word.start:
            continue
        said = " ".join(ass_text(w.word) for w in chunk[: index + 1])
        rest = "".join(f" {ass_text(w.word)}" for w in chunk[index + 1 :])
        events.append((word.start, end, said + (f"{{\\1a{WAITING}}}{rest}" if rest else "")))
    return events


def chunk_end(chunks: list[list[Word]], number: int, total: float) -> float:
    chunk = chunks[number]
    following = chunks[number + 1][0].start if number + 1 < len(chunks) else total
    return min(max(chunk[-1].end + HOLD, chunk[-1].start + 0.1), following)


def paper(width: float, height: float, seed: int) -> str:
    """An ASS drawing of a strip with slightly uneven edges."""
    rng = random.Random(seed)

    def uneven() -> float:
        return rng.uniform(0, ROUGH)

    steps = [width * i / 8 for i in range(9)]
    top = [(x, uneven()) for x in steps]
    bottom = [(x, height - uneven()) for x in reversed(steps)]
    (x, y), *others = top + bottom
    lines = " ".join(f"l {x:.1f} {y:.1f}" for x, y in others)
    return f"m {x:.1f} {y:.1f} {lines}"


def build_ass(
    words: list[Word],
    total: float,
    style: VisualStyle,
    font_path: Path,
    video: VideoSettings,
    credit: str = "",
    credit_from: float = 0.0,
) -> str:
    font = _font(font_path, FONT_SIZE)
    measure = font.getlength
    max_width = video.width - 2 * SIDE_MARGIN
    family, ratio = font_family(font_path), ass_size_ratio(font_path)
    bold = -1 if font.getname()[1] == "Bold" else 0

    def style_line(name: str, size: int, color: str) -> str:
        return (
            f"Style: {name},{family},{round(size * ratio)},{color},{color},&H00000000,&H00000000,"
            f"{bold},0,0,0,100,100,0,0,1,0,0,5,0,0,0,1"
        )

    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {video.width}",
        f"PlayResY: {video.height}",
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        "YCbCr Matrix: TV.709",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        style_line("Caption", FONT_SIZE, "&H00000000"),
        style_line("Credit", CREDIT_SIZE, "&H70FFFFFF"),
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]

    def add(layer: int, start: float, end: float, name: str, text: str) -> None:
        span = f"{ass_time(start)},{ass_time(end)}"
        lines.append(f"Dialogue: {layer},{span},{name},,0,0,0,,{text}")

    middle, y = video.width / 2, round(video.height * CAPTION_Y)

    def strip(width: float, height: float, y: float, color: str, seed: int = 0) -> str:
        """A piece of paper to put behind a line of text."""
        corner = f"\\an7\\pos({middle - width / 2:.1f},{y - height / 2:.1f})"
        return f"{{{corner}\\1c{ass_color(color)}&\\p1}}{paper(width, height, seed)}"

    ascent = -font.getbbox("H", anchor="ls")[1]
    height = ascent + 2 * PAD_Y + 12  # room for letters that hang below the line
    chunks = chunk_words(words, measure, max_width)
    for number, chunk in enumerate(chunks):
        ends, shrink = chunk_end(chunks, number, total), ""
        width = measure(" ".join(w.word for w in chunk))
        if width > max_width:  # a single very long word
            shrink = f"\\fs{int(FONT_SIZE * ratio * max_width / width)}"
            width = max_width
        box = strip(width + 2 * PAD_X, height, y, style.accent_color, number)
        add(0, chunk[0].start, ends, "Caption", box)
        for start, end, text in word_events(chunk, ends):
            add(1, start, end, "Caption", f"{{\\pos({middle:.0f},{y}){shrink}}}{text}")
    if credit and credit_from < total:
        y = round(video.height * CREDIT_Y)
        width = _font(font_path, CREDIT_SIZE).getlength(credit) + 2 * CREDIT_PAD
        # Black, so it only shows over a bright picture.
        add(0, credit_from, total, "Caption", strip(width, 1.5 * CREDIT_SIZE, y, "#000000"))
        add(1, credit_from, total, "Credit", f"{{\\pos({middle:.0f},{y})}}{ass_text(credit)}")
    return "\n".join(lines) + "\n"
