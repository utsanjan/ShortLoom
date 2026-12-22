"""The Reel's cover on the Instagram grid, where it sits between the news posts.

It copies their layout to the pixel: a picture that fades into their dark grey, a tag, a large
headline at the bottom and the logo in the same place. The news posts are 1080 by 1440, exactly
the part of a cover the grid shows (GRID_TOP to GRID_BOTTOM), so a post's y is a cover's y minus
GRID_TOP. It keeps the Reel's look: the ink picture from the video itself, and the hook in
printed letters, the last line on a strip in the accent color. The picture starts at the top, so
the full cover in the Reels tab has no empty band either.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from autopilot.cards import BLACK, fit_text, strip
from autopilot.config import COVER_LOGO, Config
from autopilot.errors import AutopilotError
from autopilot.models import VideoJob
from autopilot.render import HOOK_SECONDS
from autopilot.utils.ffmpeg import run_ffmpeg

TAG = "TRUE STORY"
WIDTH, HEIGHT = 1080, 1920
GRID_TOP, GRID_BOTTOM = 240, 1680  # the 3:4 part the profile grid shows
PAPER = "#161616"  # the news posts' background
CLEAN_FROM = 470  # a video frame below its captions; the scenes used have no stamps
FADE = (800, 1240)  # where the picture fades into PAPER: 560 to 1000 on a news post
MARGIN = 72  # the news posts' left edge
HEADLINE_SIZE, HEADLINE_BOTTOM = 118, 1530
# The news posts' pill: 45 high, fully round, 18 either side of Poppins Bold 24 in a dark teal
TAG_FONT, TAG_SIZE, TAG_INK = "Poppins-Bold", 24, "#041E1E"
TAG_HEIGHT, TAG_PAD, TAG_GAP = 45, 18, 40
LOGO_LEFT, LOGO_TOP, LOGO_HEIGHT = 77, 1561, 37  # what shows of it: 77, 1321, 37 on a news post


PICTURES = ("drawing", "clip")  # line animations and graphics are often thin
FULL = 0.35  # a picture covering less of its frame than this is brought closer
CLOSEST = 2.5  # how far it may be brought closer, before the dots look blown up
SEEN = (WIDTH, 1000)  # the part of the cover where the picture shows before it fades
MOST_FRAMES = 8
MOST_BYTES = 2_000_000


def picture_times(job: VideoJob) -> list[float]:
    """The ends of the scenes after the hook with a picture and nothing stamped over it, drawings
    first, then footage. Never the last two scenes, which give away the answer, unless no other
    scene is clear."""
    if not job.script or len(job.cuts) < 2:
        raise AutopilotError("The video has no scene times, so no cover can be made")
    ends, last = job.cuts[1:], len(job.script.lines) - 2
    clear = [
        index
        for index, (scene, end) in enumerate(zip(job.script.lines, ends, strict=False))
        if end >= HOOK_SECONDS + 0.4 and not scene.label and not scene.graphic
    ]
    early = [index for index in clear if index < last] or clear
    kinds = dict(enumerate(job.shots))
    rank = {kind: n for n, kind in enumerate(PICTURES)}
    early.sort(key=lambda index: rank.get(kinds.get(index, ""), len(PICTURES)))
    times = [round(ends[index] - 0.2, 3) for index in early]
    return times or [round(max(ends[0] - 0.2, min(HOOK_SECONDS + 0.4, job.cuts[-1] - 0.2)), 3)]


def _ink(picture: Image.Image) -> np.ndarray:
    return np.asarray(picture.convert("L")) > 40


def fullness(picture: Image.Image) -> float:
    """How much of the picture is covered, from 0 to 1. A lone icon on black scores low."""
    return float(_ink(picture).mean())


def fill(picture: Image.Image) -> Image.Image:
    """Bring a thin picture closer, so what's in it fills the part of the cover that shows."""
    ink = _ink(picture)
    if ink.mean() >= FULL or not ink.any():
        return picture
    rows, cols = np.where(ink.any(axis=1))[0], np.where(ink.any(axis=0))[0]
    box = (cols[0], rows[0], cols[-1] + 1, rows[-1] + 1)
    zoom = min(CLOSEST, 0.85 * min(SEEN[0] / (box[2] - box[0]), SEEN[1] / (box[3] - box[1])))
    if zoom <= 1.05:
        return picture
    big = picture.resize((round(picture.width * zoom), round(picture.height * zoom)), Image.LANCZOS)
    middle = ((box[0] + box[2]) / 2 * zoom, (box[1] + box[3]) / 2 * zoom)
    left = int(np.clip(middle[0] - SEEN[0] / 2, 0, big.width - picture.width))
    top = int(np.clip(middle[1] - SEEN[1] / 2, 0, big.height - picture.height))
    return big.crop((left, top, left + picture.width, top + picture.height))


def _picture(job: VideoJob, video: Path) -> Image.Image:
    """The fullest of the candidate frames, below the captions, brought closer if thin."""
    best, score = None, -1.0
    for n, at in enumerate(picture_times(job)[:MOST_FRAMES]):
        path = video.with_name(f"{job.id}-cover-frame.png")
        run_ffmpeg(["-ss", f"{at:.3f}", "-i", str(video), "-frames:v", "1", str(path)],
                   job_id=job.id)  # fmt: skip
        frame = Image.open(path).convert("RGB").resize((WIDTH, HEIGHT))
        path.unlink(missing_ok=True)
        picture = frame.crop((0, CLEAN_FROM, WIDTH, HEIGHT))
        mark = fullness(picture) * (1 - 0.02 * n)  # near-ties go to the preferred kind
        if mark > score:
            best, score = picture, mark
    assert best is not None
    return fill(best)


def _headline(text: str, font_path: Path, accent: str) -> tuple[Image.Image, int, int]:
    """The hook, left-aligned like the posts' headlines. Returns it, with how far its letters
    sit from its left and top edges."""
    font, lines = fit_text(text.upper(), font_path, HEADLINE_SIZE, WIDTH - 2 * MARGIN, 4)
    last = len(lines) - 1
    strips = [
        strip(line, font, accent if i == last else "#00000000",
              BLACK if i == last else "#FFFFFF", seed=20 + i)
        for i, line in enumerate(lines)
    ]  # fmt: skip
    cap = -font.getbbox("H", anchor="ls")[1]
    left, top = round(cap * 0.26) + 3, round(cap * 0.24) + 3  # the padding strip() adds
    gap = round(font.size * 0.05)
    height = sum(s.height for s in strips) + gap * (len(strips) - 1)
    block = Image.new("RGBA", (max(s.width for s in strips), height))
    y = 0
    for piece in strips:
        block.alpha_composite(piece, (0, y))
        y += piece.height + gap
    return block, left, top


def _tag(fonts: Path, accent: str) -> Image.Image:
    """The posts' "ANDROID" or "APPLE" pill, measured on them."""
    font = ImageFont.truetype(str(fonts / f"{TAG_FONT}.ttf"), TAG_SIZE)
    left, _, right, _ = font.getbbox(TAG, anchor="ls")
    cap = -font.getbbox("H", anchor="ls")[1]
    width = right - left + 2 * TAG_PAD
    tag = Image.new("RGBA", (width, TAG_HEIGHT), (0, 0, 0, 0))
    draw = ImageDraw.Draw(tag)
    draw.rounded_rectangle((0, 0, width - 1, TAG_HEIGHT - 1), radius=TAG_HEIGHT / 2, fill=accent)
    baseline = round((TAG_HEIGHT + cap) / 2)  # capitals centered, as on the posts
    draw.text((TAG_PAD - left, baseline), TAG, TAG_INK, font, anchor="ls")
    return tag


def _logo(config: Config) -> Image.Image | None:
    """The logo with the name, as on the posts; or else the video's watermark."""
    path = config.root / COVER_LOGO
    found = [path] if path.exists() else sorted((config.assets_dir / "brand").glob("*.png"))
    if not found:
        return None
    logo = Image.open(found[0]).convert("RGBA")
    logo = logo.crop(logo.getchannel("A").point(lambda a: 255 if a > 128 else 0).getbbox())
    return logo.resize((round(logo.width * LOGO_HEIGHT / logo.height), LOGO_HEIGHT), Image.LANCZOS)


def _fade(cover: Image.Image) -> Image.Image:
    """Blend the picture into PAPER from FADE's top to its bottom, eased like the posts. Its
    black becomes PAPER too, so no line shows where the video's black meets the grey."""
    t = np.clip((np.arange(HEIGHT) - FADE[0]) / (FADE[1] - FADE[0]), 0, 1)
    alpha = (t * t * (3 - 2 * t))[:, None, None]
    paper = np.array(Image.new("RGB", (1, 1), PAPER).getpixel((0, 0)), float)
    pixels = paper + np.asarray(cover, float) * (1 - paper / 255) * (1 - alpha)
    return Image.fromarray(pixels.round().astype(np.uint8))


def make_cover(job: VideoJob, video: Path, config: Config) -> Path:
    """Draw the cover from the finished video, once. It's saved next to it as a JPEG."""
    dest = video.with_name(f"{job.id}-cover.jpg")
    if dest.exists():
        return dest
    if not job.script:
        raise AutopilotError("The video has no script, so no cover can be made")
    styles = config.channel.visual_styles
    style = next((s for s in styles if s.id == job.style_id), styles[0])
    font = config.assets_dir / "fonts" / f"{style.title_font}.ttf"
    cover = Image.new("RGB", (WIDTH, HEIGHT), PAPER)
    cover.paste(_picture(job, video), (0, 0))  # from the very top
    cover = _fade(cover).convert("RGBA")
    headline, left, top = _headline(job.script.hook or job.topic.title, font, style.accent_color)
    headline_top = HEADLINE_BOTTOM - headline.height
    cover.alpha_composite(headline, (MARGIN - left, headline_top))
    cover.alpha_composite(_tag(font.parent, style.accent_color),
                          (MARGIN, headline_top + top - TAG_GAP - TAG_HEIGHT))  # fmt: skip
    if logo := _logo(config):
        cover.alpha_composite(logo, (LOGO_LEFT, LOGO_TOP))
    picture, quality = cover.convert("RGB"), 92
    picture.save(dest, quality=quality)
    while dest.stat().st_size > MOST_BYTES and quality > 60:  # YouTube's limit for thumbnails
        quality -= 8
        picture.save(dest, quality=quality)
    return dest
