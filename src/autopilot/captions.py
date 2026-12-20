"""Build the .ass subtitle file: short chunks with the spoken word highlighted."""

from __future__ import annotations

import struct
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path

from PIL import ImageFont

from autopilot.config import VideoSettings, VisualStyle
from autopilot.models import Scene, Word

Measure = Callable[[str], float]

FONT_SIZE = 92
LABEL_SIZE = 120
MAX_WORDS = 4
MIN_WORDS = 2
LONG_PAUSE = 0.45
HOLD = 0.35  # how long a chunk stays up when nothing follows it
CAPTION_Y = 0.60
LABEL_Y = 0.20
CREDIT_SIZE = 40
CREDIT_Y = 0.12
ACTIVE_SCALE = 112
POP_FROM, POP_MS = 78, 90  # each new caption grows from this size, in percent
SIDE_MARGIN = 70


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
    em square. The gap is large for some fonts: 1.56 for Montserrat.
    """
    data = path.read_bytes()
    count = struct.unpack_from(">H", data, 4)[0]
    records = (struct.unpack_from(">4sIII", data, 12 + 16 * i) for i in range(count))
    tables = {tag: offset for tag, _, offset, _ in records}
    units_per_em = struct.unpack_from(">H", data, tables[b"head"] + 18)[0]
    ascent, descent = struct.unpack_from(">HH", data, tables[b"OS/2"] + 74)
    return (ascent + descent) / units_per_em


def chunk_words(words: list[Word], measure: Measure, max_width: float) -> list[list[Word]]:
    """Group words into captions of 2 to 4 words that fit on one line.

    A chunk can hold a single word when a sentence ends, a pause follows or the word is long.
    """
    chunks: list[list[Word]] = []
    current: list[Word] = []
    for index, word in enumerate(words):
        if current and measure(" ".join(w.word for w in [*current, word])) > max_width:
            chunks.append(current)
            current = []
        current.append(word)
        following = words[index + 1] if index + 1 < len(words) else None
        ends_sentence = word.word.rstrip("\"'”’)").endswith((".", "!", "?"))
        ends_clause = word.word.endswith((",", ";", ":", "—")) and len(current) >= MIN_WORDS
        pause = following is not None and following.start - word.end > LONG_PAUSE
        if len(current) == MAX_WORDS or ends_sentence or ends_clause or pause:
            chunks.append(current)
            current = []
    if current:
        chunks.append(current)
    return chunks


def caption_events(
    chunks: list[list[Word]],
    total: float,
    highlight: str,
    measure: Measure,
    max_width: float,
    ass_size: float = FONT_SIZE,
    primary: str = "&H00FFFFFF",
) -> list[tuple[float, float, str]]:
    """One event per spoken word: the whole chunk, with that word highlighted."""
    events = []
    for number, chunk in enumerate(chunks):
        next_start = chunks[number + 1][0].start if number + 1 < len(chunks) else total
        chunk_end = min(max(chunk[-1].end + HOLD, chunk[-1].start + 0.1), next_start)
        width = measure(" ".join(w.word for w in chunk))
        shrink = f"{{\\fs{int(ass_size * max_width / width)}}}" if width > max_width else ""
        for index, word in enumerate(chunk):
            end = chunk[index + 1].start if index + 1 < len(chunk) else chunk_end
            if end <= word.start:
                continue
            parts = []
            for position, other in enumerate(chunk):
                text = ass_text(other.word)
                if index == 0:
                    color, size = (highlight, ACTIVE_SCALE) if position == 0 else (primary, 100)
                    small = round(size * POP_FROM / 100)
                    text = (
                        f"{{\\c{color}&\\fscx{small}\\fscy{small}"
                        f"\\t(0,{POP_MS},\\fscx{size}\\fscy{size})}}{text}"
                    )
                elif position == index:
                    text = (
                        f"{{\\c{highlight}&\\fscx{ACTIVE_SCALE}\\fscy{ACTIVE_SCALE}}}"
                        f"{text}{{\\r}}{shrink}"
                    )
                parts.append(text)
            events.append((word.start, end, shrink + " ".join(parts)))
    return events


def build_ass(
    words: list[Word],
    scenes: list[Scene],
    cuts: list[float],
    style: VisualStyle,
    font_path: Path,
    video: VideoSettings,
    label_from: float = 0.0,
    credit: str = "",
) -> str:
    """`cuts` are the scene boundaries; labels and the credit are held back until `label_from`."""
    caption_font = _font(font_path, FONT_SIZE)
    # Leave room for the highlighted word, which is drawn slightly larger.
    max_width = (video.width - 2 * SIDE_MARGIN) / (ACTIVE_SCALE / 100)
    family = font_family(font_path)
    bold = -1 if caption_font.getname()[1] == "Bold" else 0
    ratio = ass_size_ratio(font_path)
    primary, highlight = ass_color(style.caption_color), ass_color(style.highlight_color)
    outline = "&H00000000"

    def style_line(name: str, size: int, color: str, outline_width: int = 7) -> str:
        return (
            f"Style: {name},{family},{round(size * ratio)},{color},{color},{outline},&H80000000,"
            f"{bold},0,0,0,100,100,0,0,1,{outline_width},3,5,{SIDE_MARGIN},{SIDE_MARGIN},0,1"
        )

    center = video.width // 2
    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {video.width}",
        f"PlayResY: {video.height}",
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        style_line("Caption", FONT_SIZE, primary),
        style_line("Label", LABEL_SIZE, highlight),
        style_line("Credit", CREDIT_SIZE, "&H00FFFFFF", outline_width=3),
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    measure = caption_font.getlength
    chunks = chunk_words(words, measure, max_width)
    for start, end, text in caption_events(
        chunks, cuts[-1], highlight, measure, max_width, FONT_SIZE * ratio, primary
    ):
        position = f"{{\\pos({center},{round(video.height * CAPTION_Y)})}}"
        lines.append(
            f"Dialogue: 0,{ass_time(start)},{ass_time(end)},Caption,,0,0,0,,{position}{text}"
        )
    if credit and label_from < cuts[-1]:
        text = f"{{\\pos({center},{round(video.height * CREDIT_Y)})}}{ass_text(credit)}"
        span = f"{ass_time(label_from)},{ass_time(cuts[-1])}"
        lines.append(f"Dialogue: 1,{span},Credit,,0,0,0,,{text}")
    label_font = _font(font_path, LABEL_SIZE)
    for scene, start, end in zip(scenes, cuts, cuts[1:], strict=False):
        start = max(start, label_from)
        if not scene.label or scene.graphic or start >= end:  # a graphic has its own title
            continue
        text = ass_text(scene.label)
        size = int(min(LABEL_SIZE, LABEL_SIZE * max_width / label_font.getlength(text)))
        position = f"\\pos({center},{round(video.height * LABEL_Y)})"
        tags = f"{{{position}\\fs{round(size * ratio)}\\fad(120,0)}}"
        lines.append(f"Dialogue: 1,{ass_time(start)},{ass_time(end)},Label,,0,0,0,,{tags}{text}")
    return "\n".join(lines) + "\n"
