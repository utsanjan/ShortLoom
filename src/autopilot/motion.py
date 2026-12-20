"""Line animations in chalk: thin lines on black, and one bright dot that acts out the idea.

The dot carries over between neighboring scenes, and ends where it started, so a replay has no seam.
Everything is drawn here with Pillow, so it costs nothing and never shows garbled text.
"""

from __future__ import annotations

import math
import random
from collections import deque
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from autopilot.config import VideoSettings, VisualStyle
from autopilot.ink import BOIL, LOOKS, grain, press, print_frame, ramp
from autopilot.models import Scene
from autopilot.utils.ffmpeg import pipe_ffmpeg, raw_video_args

Point = tuple[float, float]

# Motions are written on a 1080 by 1920 frame around CX, CY, then made smaller by `place`.
WIDTH, HEIGHT = 1080, 1920
CX, CY = 540, 800
SCALE, THIN = 0.66, 0.8  # small and light on purpose, with most of the frame left empty
MIDDLE = 960  # where the middle of a drawing goes
HOME: Point = (540, 1330)  # where the dot waits while the hook is up
DETAIL = 2  # drawn this much larger, then scaled down for smooth edges
DRAW_ON = 0.5  # seconds the lines take to draw themselves
LEAVE = 0.22  # seconds they take to disappear
TRAVEL = 0.4  # seconds the dot takes to reach the next drawing
DOT = 15
LINE = 5
SOFT = 120  # brightness of lines that only support the main shape


def place(at: Point) -> Point:
    return CX + (at[0] - CX) * SCALE, MIDDLE + (at[1] - CY) * SCALE


def ease(x: float) -> float:
    x = min(max(x, 0.0), 1.0)
    return x * x * (3 - 2 * x)


def mix(a: Point, b: Point, x: float) -> Point:
    return a[0] + (b[0] - a[0]) * x, a[1] + (b[1] - a[1]) * x


def arc(
    center: Point, rx: float, ry: float | None = None, start: float = -90, sweep: float = 360,
    turn: float = 0,
) -> list[Point]:  # fmt: skip
    """Points along an ellipse. Angles are in degrees, clockwise from the right."""
    ry = rx if ry is None else ry
    count = max(int(abs(sweep) / 4), 2)
    cos, sin = math.cos(math.radians(turn)), math.sin(math.radians(turn))
    points = []
    for index in range(count + 1):
        angle = math.radians(start + sweep * index / count)
        x, y = rx * math.cos(angle), ry * math.sin(angle)
        points.append((center[0] + x * cos - y * sin, center[1] + x * sin + y * cos))
    return points


def box(left: float, top: float, right: float, bottom: float, r: float = 36) -> list[Point]:
    """A rounded rectangle, from the middle of its top edge."""
    return [
        ((left + right) / 2, top),
        *arc((right - r, top + r), r, start=-90, sweep=90),
        *arc((right - r, bottom - r), r, start=0, sweep=90),
        *arc((left + r, bottom - r), r, start=90, sweep=90),
        *arc((left + r, top + r), r, start=180, sweep=90),
        ((left + right) / 2, top),
    ]


def curve(a: Point, b: Point, c: Point, d: Point) -> list[Point]:
    """A cubic Bézier curve."""
    points = []
    for index in range(33):
        t = index / 32
        k = ((1 - t) ** 3, 3 * t * (1 - t) ** 2, 3 * t * t * (1 - t), t**3)
        points.append(tuple(k[0] * a[i] + k[1] * b[i] + k[2] * c[i] + k[3] * d[i] for i in (0, 1)))
    return points  # type: ignore[return-value]


def along(points: Sequence[Point], share: float) -> Point:
    """The point this far along a path, from 0 to 1."""
    return trim(points, 0, share)[-1]


def trim(points: Sequence[Point], start: float, end: float) -> list[Point]:
    """The part of a path between two shares of its length."""
    lengths = [math.dist(a, b) for a, b in zip(points, points[1:], strict=False)]
    total = sum(lengths) or 1
    start, end = min(max(start, 0), 1) * total, min(max(end, 0), 1) * total
    kept: list[Point] = []
    done = 0.0
    for a, b, length in zip(points, points[1:], lengths, strict=False):
        if length and done + length >= start and done <= end:
            if not kept:
                kept.append(mix(a, b, max(start - done, 0) / length))
            kept.append(mix(a, b, min((end - done) / length, 1)))
        done += length
    return kept or [points[0]]


class Stage:
    """One frame. `u` goes from 0 to 1 over the scene's action, and `t` is in seconds."""

    def __init__(self, t: float, seconds: float) -> None:
        self.t, self.seconds = t, seconds
        self.placed = False  # True once points are final, and shouldn't be scaled
        self.on = ease(t / DRAW_ON)
        self.off = ease((t - seconds + LEAVE) / LEAVE)
        self.u = min(max((t - TRAVEL) / max(seconds - TRAVEL - LEAVE - 0.1, 0.1), 0), 1)
        frame = (WIDTH * DETAIL, HEIGHT * DETAIL)
        self.white, self.accent = Image.new("L", frame), Image.new("L", frame)
        self._pens = ImageDraw.Draw(self.white), ImageDraw.Draw(self.accent)

    def step(self, start: float, length: float = 0.2) -> float:
        """Eased progress of one part of the action."""
        return ease((self.u - start) / length)

    def line(
        self, points: Sequence[Point], progress: float | None = None, width: float = LINE,
        level: float = 255, accent: bool = False,
    ) -> None:  # fmt: skip
        """Draws itself on, and is wiped away from its start when the scene ends."""
        end = self.on if progress is None else progress
        if end <= self.off or level <= 0 or self.off >= 1:
            return
        shown = trim(points, self.off, end)
        shown = shown if self.placed else [place(point) for point in shown]
        kept = [(x * DETAIL, y * DETAIL) for x, y in shown]
        if len(kept) < 2:
            return
        if not self.placed:
            width = max(width * THIN, min(width, 3))  # thinner lines would flicker
        pen, shade = self._pens[accent], round(min(level, 255))
        pen.line(kept, shade, round(width * DETAIL), joint="curve")
        radius = width * DETAIL / 2
        for x, y in (kept[0], kept[-1]):
            pen.ellipse((x - radius, y - radius, x + radius, y + radius), shade)

    def disc(self, at: Point, radius: float, level: float = 255, accent: bool = False) -> None:
        if not self.placed:
            radius = max(radius * SCALE, min(radius, 5))
        radius *= DETAIL * (1 - self.off)
        if radius < 1 or level <= 0:
            return
        x, y = (side * DETAIL for side in (at if self.placed else place(at)))
        box = (x - radius, y - radius, x + radius, y + radius)
        self._pens[accent].ellipse(box, round(min(level, 255)))

    def ripple(self, at: Point, since: float, size: float = 110, accent: bool = False) -> None:
        """A ring that grows and fades, for an impact `since` seconds ago."""
        if 0 < since < 0.6:
            x = since / 0.6
            self.line(arc(at, DOT + size * ease(x)), 1, 4, 200 * (1 - x), accent)


Motion = Callable[[Stage], Point]


# The motions. Each draws its lines and returns where the dot is.


def _climb(s: Stage) -> Point:
    tops = [(220 + 160 * i, 1080 - 125 * i) for i in range(5)]
    for i, (x, y) in enumerate(tops):
        s.line([(x - 62, y), (x + 62, y)], ease(s.t / 0.3 - i * 0.25))
    x, y = tops[-1]
    s.line([(x + 40, y), (x + 40, y - 130)])
    s.line([(x + 40, y - 130), (x + 96, y - 106), (x + 40, y - 82)], None, LINE, 255, True)
    place = s.u * 4.25
    i = min(int(place), 3)
    hop = min((place - i) / 0.75, 1)
    x, y = mix(tops[i], tops[i + 1], ease(hop))
    return x, y - DOT - 5 - 110 * 4 * hop * (1 - hop) * (hop < 1)


def _chart(s: Stage, points: list[Point]) -> Point:
    s.line([(170, 480), (170, 1110), (910, 1110)], None, 4, SOFT)
    for y in (640, 800, 960):
        s.line([(170, y), (910, y)], None, 2, 45)
    share = ease(s.u / 0.85)
    s.line(points, share, 8)
    s.ripple(points[-1], (s.u - 0.85) * s.seconds, accent=True)
    return along(points, share)


def _rise(s: Stage) -> Point:
    return _chart(s, [(200, 1050), (340, 960), (460, 1000), (620, 790), (730, 830), (880, 540)])


def _fall(s: Stage) -> Point:
    return _chart(s, [(200, 560), (330, 620), (450, 570), (600, 800), (710, 770), (880, 1050)])


def _clock(s: Stage) -> Point:
    for i in range(12):
        angle = math.radians(30 * i)
        ray = (math.sin(angle), -math.cos(angle))
        inner = 262 if i % 3 else 246
        s.line(
            [(CX + inner * ray[0], CY + inner * ray[1]), (CX + 285 * ray[0], CY + 285 * ray[1])],
            ease(s.t / 0.25 - i * 0.12), LINE, 255 if i % 3 == 0 else SOFT,
        )  # fmt: skip
    turn = 330 * ease(s.u)
    s.line(arc((CX, CY), 320, sweep=max(turn, 1)), 1 if turn > 1 else 0, 8, 255, True)
    angle = math.radians(turn)
    s.line([(CX, CY), (CX + 205 * math.sin(angle), CY - 205 * math.cos(angle))])
    small = angle / 12 - 1
    s.line([(CX, CY), (CX + 125 * math.sin(small), CY - 125 * math.cos(small))], None, 8)
    return CX + 320 * math.sin(angle), CY - 320 * math.cos(angle)


def _fill(s: Stage) -> Point:
    left, right, top, bottom = 360, 720, 500, 1110
    s.line(box(left, top, right, bottom, 60))
    s.line([(480, 462), (600, 462)], None, 10)
    level = ease(s.u / 0.9)
    surface = bottom - 40 - (bottom - top - 100) * level
    y = bottom - 34
    while y > surface + 8:
        wave = 8 * math.sin(s.t * 4 + y / 40)
        near = max(0.35, 1 - (y - surface) / 420)
        high = y < top + 150
        s.line([(left + 38 + wave, y), (right - 38 + wave, y)], 1, 10, 235 * near, high)
        y -= 30
    return CX + 60 * math.sin(s.t * 2.2), surface - DOT - 2 + 4 * math.sin(s.t * 5)


def _shrink(s: Stage) -> Point:
    for i in range(24):
        s.line(arc((CX, CY), 320, start=15 * i, sweep=8), None, 4, SOFT)
    size = ease((s.u - 0.15) / 0.5)
    radius = 320 - 205 * size
    s.line(arc((CX, CY), radius), None, 8, 255, size > 0.98)
    for i in range(4):
        angle = math.radians(45 + 90 * i)
        ray = (math.cos(angle), math.sin(angle))
        a, b = radius + 130, radius + 50
        arrow = [(CX + a * ray[0], CY + a * ray[1]), (CX + b * ray[0], CY + b * ray[1])]
        s.line(arrow, 1, LINE, 200 * math.sin(math.pi * min(max(s.u / 0.7, 0), 1)))
    return CX, CY


def _vanish(s: Stage) -> Point:
    """The dot runs along the rows and clears everything on its way."""
    spots = [
        (CX + 150 * (c if r % 2 == 0 else -c), 530 + 135 * r)
        for r in range(5) for c in range(-2, 3)
    ]  # fmt: skip
    place = ease(s.u) * (len(spots) - 1)
    for i, spot in enumerate(spots):
        gone = place - i
        if gone < 0:
            s.disc(spot, 13 * min(s.t / 0.25, 1), 190)
        else:
            s.ripple(spot, gone * 0.12, 40)
    return along(spots, place / (len(spots) - 1))


def _spread(s: Stage) -> Point:
    rng = random.Random(4)
    for i in range(8):
        angle = math.radians(45 * i + rng.uniform(-12, 12))
        far = 245 + 75 * (i % 2)
        end = (CX + far * 1.12 * math.cos(angle), CY + far * math.sin(angle))
        reach = s.step(0.05 + 0.07 * i, 0.2)
        s.line([(CX, CY), end], reach, 4, 190)
        if reach >= 1:
            s.disc(end, 17, 255, i == 5)
            pulse = (s.t * 0.9 + i * 0.37) % 1
            s.disc(mix((CX, CY), end, pulse), 7)
            s.ripple(end, (s.u - 0.25 - 0.07 * i) * s.seconds, 50, i == 5)
    s.line(arc((CX, CY), 52 + 5 * math.sin(s.t * 4)), None, 4)
    return CX, CY


def _fork(s: Stage) -> Point:
    stem = [(CX, 1120), (CX, 900)]
    right = [*stem, *curve((CX, 900), (CX, 740), (800, 760), (800, 560))]
    left = curve((CX, 900), (CX, 740), (280, 760), (280, 560))
    chosen = s.step(0.45, 0.2)
    s.line(left, s.on, LINE, 255 - 190 * chosen)
    s.line(arc((280, 520), 40), None, LINE, 255 - 190 * chosen)
    s.line(right)
    s.line(arc((800, 520), 40), None, LINE, 255, chosen > 0.5)
    wait = 0.36 * ease(s.u / 0.3)  # it stops at the split, then picks a side
    return along([*right, (800, 520)], wait + (1 - wait) * ease((s.u - 0.42) / 0.45))


def _padlock(s: Stage, closing: bool) -> Point:
    moved = ease((s.u - 0.35) / 0.15)
    lift = 65 * (1 - moved if closing else moved)
    s.line(box(CX - 190, 790, CX + 190, 1110, 44), None, 7)
    top = 680 - lift
    foot = 790 if lift < 5 else 790 - lift * 0.6
    shackle = [(CX - 115, 790), *arc((CX, top), 115, start=180, sweep=180), (CX + 115, foot)]
    s.line(shackle, None, 14, 255, (moved >= 1) == closing and moved in (0, 1) and s.u > 0.4)
    s.line([(CX, 945), (CX, 1015)], None, 12)
    s.line(arc((CX, 930), 46), None, 4, SOFT)
    s.ripple((CX, 930), (s.u - 0.5) * s.seconds, 150, accent=closing)
    return CX, 930


def _lock(s: Stage) -> Point:
    return _padlock(s, closing=True)


def _unlock(s: Stage) -> Point:
    return _padlock(s, closing=False)


def _orbit(s: Stage) -> Point:
    for i in range(3):
        s.line(arc((CX, CY), 330, 122, start=0, turn=60 * i + 30), None, 4, 170)
    s.disc((CX, CY), 36 + 3 * math.sin(s.t * 5), 255, True)
    s.line(arc((CX, CY), 64 + 4 * math.sin(s.t * 5)), None, 3, SOFT)
    for i in (1, 2):
        ring = arc((CX, CY), 330, 122, start=0, turn=60 * i + 30)
        s.disc(along(ring, (s.t * 0.5 + i * 0.4) % 1), 11 * s.on, 220)
    return along(arc((CX, CY), 330, 122, start=0, turn=30), (s.t * 0.55) % 1)


def _chat(s: Stage) -> Point:
    s.line([
        *box(220, 520, 860, 900, 70)[:-1], (540, 520),
    ], None, 6)  # fmt: skip
    s.line([(330, 900), (300, 1000), (430, 900)], None, 6)
    typing = s.u < 0.4
    if typing:
        for i in (-1, 1):
            lift = 22 * max(math.sin(s.t * 8 - i), 0)
            s.disc((CX + 95 * i, 710 - lift), 19 * s.on, 170)
        return CX, 710 - 22 * max(math.sin(s.t * 8), 0)
    widths = (430, 350, 220)
    position = (310.0, 630.0)
    for i, width in enumerate(widths):
        reach = s.step(0.42 + 0.16 * i, 0.15)
        y = 630 + 80 * i
        s.line([(310, y), (310 + width, y)], reach, 12, 220, i == 2)
        if reach > 0:
            position = (310 + width * reach, y)
    return mix((CX, 710), position, ease((s.u - 0.4) / 0.06))


def _search(s: Stage) -> Point:
    rows = [(250, 540, 420), (250, 630, 560), (250, 720, 500), (250, 810, 580), (250, 900, 380)]
    rows.append((250, 990, 520))
    path = [(330, 560), (760, 640), (340, 780), (690, 810)]
    at = along(path, ease(s.u / 0.75))
    found = s.u > 0.75
    for i, (x, y, width) in enumerate(rows):
        near = abs(y - at[1]) < 60
        hit = found and i == 3
        s.line([(x, y), (x + width, y)], None, 12, 255 if hit else 150 if near else 65, hit)
    s.line(arc(at, 112), None, 9)
    s.line([(at[0] + 82, at[1] + 82), (at[0] + 175, at[1] + 175)], None, 18)
    s.ripple(at, (s.u - 0.75) * s.seconds, 170, True)
    return at


def _cloud(s: Stage) -> Point:
    outline = [
        (CX, 860), (330, 860), *arc((330, 765), 95, start=90, sweep=170),
        *arc((455, 655), 130, start=175, sweep=140), *arc((640, 700), 125, start=235, sweep=130),
        *arc((760, 775), 85, start=-75, sweep=165), (CX, 860),
    ]  # fmt: skip
    s.line(outline, None, 7)
    for i in range(9):
        x = CX + 70 * (i % 5 - 2)
        rise = (s.t * 0.75 + i * 0.31) % 1
        s.disc((x, 1130 - 270 * rise), 9, 220 * math.sin(math.pi * rise))
    rise = ease(s.u / 0.6)
    s.ripple((CX, 750), (s.u - 0.6) * s.seconds, 130, True)
    return CX, 1120 - 370 * rise


def _code(s: Stage) -> Point:
    s.line([(330, 560), (210, 670), (330, 780)], None, 14)
    s.line([(750, 560), (870, 670), (750, 780)], None, 14)
    s.line([(600, 530), (480, 810)], None, 14, 255, True)
    widths = ((210, 480), (290, 400), (290, 520), (210, 300))
    position = (210.0, 890.0)
    for i, (x, width) in enumerate(widths):
        reach = min(max((s.u - 0.23 * i) / 0.2, 0), 1)
        y = 890 + 70 * i
        s.line([(x, y), (x + width, y)], reach, 12, 190)
        if reach > 0:
            position = (x + width * reach + 34, y)
    return position


def _coins(s: Stage) -> Point:
    landed = 0
    count = 6
    for i in range(count):
        drop = min(max((s.u - 0.13 * i) / 0.13, 0), 1)
        if drop <= 0:
            break
        y = 1070 - 62 * i - 260 * (1 - drop * drop)
        level = 255 * min(drop * 2, 1)
        s.line([(CX - 170, y), (CX - 170, y + 42)], 1, LINE, level)
        s.line([(CX + 170, y), (CX + 170, y + 42)], 1, LINE, level)
        s.line(arc((CX, y + 42), 170, 46, start=0, sweep=180), 1, LINE, level)
        s.line(arc((CX, y), 170, 46), 1, LINE, level, i == count - 1)
        landed += drop >= 1
    rest = 1070 - 62 * landed
    nearest = min(max((s.u - 0.13 * landed) / 0.13, 0), 1) if landed < count else 0
    return CX, rest - 40 - 200 * math.sin(math.pi * nearest)


def _wall(s: Stage) -> Point:
    """It keeps running into the wall and never gets through."""
    for r in range(8):
        y = 500 + 76 * r
        for c in range(3):
            left = 660 + 110 * c - (55 if r % 2 else 0)
            a, b = max(left, 660), min(left + 100, 935)
            if b - a > 12:
                s.line(box(a, y, b, y + 66, 8), ease(s.t / 0.35 - r * 0.1), 4, 210)
    s.line([(150, 1112), (640, 1112)], None, 4, SOFT)
    beat = s.u * 3
    i = min(int(beat), 2)
    x = beat - i
    y = 800 + 90 * (i - 1)
    hit = (x - 0.45) * s.seconds / 3
    s.ripple((645, y), hit, 130, True)
    if x < 0.45:
        return 250 + (640 - DOT - 250) * (x / 0.45) ** 2, y
    back = ease((x - 0.45) / 0.55)
    next_y = y + 90 if i < 2 else y
    return 640 - DOT - (640 - DOT - 250) * back, y + (next_y - y) * back


def _cradle(s: Stage) -> Point:
    """Newton's cradle: one thing sets off another."""
    s.line([(250, 500), (830, 500)], None, 8)
    swing = 0.62 * math.sin(s.t * 4.2 + 1.2)
    place: Point = (CX, 930)
    for i in range(5):
        top = CX + 2 * 34 * (i - 2)
        angle = max(swing, 0) if i == 4 else min(swing, 0) if i == 0 else 0
        ball = (top + 440 * math.sin(angle), 500 + 440 * math.cos(angle))
        s.line([(top, 500), ball], None, 3, 170)
        if i == 4:
            place = ball
        else:
            s.disc(ball, 33 * s.on, 235)
    s.line(arc(place, 33), None, 4)
    return place


def _phone(s: Stage) -> Point:
    s.line(box(350, 460, 730, 1130, 64), None, 8)
    s.line([(490, 505), (590, 505)], None, 12, SOFT)
    slide = ease((s.u - 0.05) / 0.15)
    shake = 9 * math.sin(s.t * 45) * max(1 - abs(s.u - 0.28) / 0.1, 0)
    y = 610 - 90 * (1 - slide)
    card = box(385 + shake, y, 695 + shake, y + 130, 30)
    s.line(card, 1, 6, 255 * slide, True)
    s.line([(500 + shake, y + 46), (650 + shake, y + 46)], 1, 11, 255 * slide)
    s.line([(500 + shake, y + 86), (600 + shake, y + 86)], 1, 11, 130 * slide)
    for i in range(2):
        later = s.step(0.45 + 0.18 * i, 0.15)
        top = 780 + 155 * i + 40 * (1 - later)
        s.line(box(385, top, 695, top + 125, 30), 1, 5, 130 * later)
        s.line([(425, top + 62), (620, top + 62)], 1, 11, 90 * later)
    s.ripple((442, y + 65), (s.u - 0.2) * s.seconds, 80)
    return 442 + shake, y + 65


def _question(s: Stage) -> Point:
    hook = [
        *arc((CX, 660), 150, start=190, sweep=215),
        *curve((646, 766), (590, 830), (CX, 840), (CX, 950)),
    ]
    s.line(hook, ease(s.u / 0.45), 26)
    fall = min(max((s.u - 0.45) / 0.13, 0), 1)
    after = max(s.u - 0.58, 0) * s.seconds
    bounce = 50 * abs(math.sin(after * 7)) * math.exp(-after * 4)
    s.ripple((CX, 1040), after, 110, True)
    if s.u < 0.45:
        return along(hook, ease(s.u / 0.45))
    return CX, 950 + 90 * fall * fall - bounce


def _check(s: Stage) -> Point:
    ring, tick = arc((CX, CY), 270), [(415, 805), (505, 900), (680, 690)]
    round_ = ease(s.u / 0.45)
    done = ease((s.u - 0.5) / 0.2)
    s.line(ring, round_, 9)
    s.line(tick, done, 22, 255, True)
    s.ripple((CX, CY), (s.u - 0.7) * s.seconds, 380, True)
    if s.u < 0.45:
        return along(ring, round_)
    return along([ring[-1], *tick], 0.43 * ease((s.u - 0.45) / 0.05) + 0.57 * done)


def _target(s: Stage) -> Point:
    for i, radius in enumerate((310, 205, 100)):
        s.line(arc((CX, CY), radius, start=-90 + 60 * i), None, 7, 255, i == 2 and s.u > 0.5)
    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        ends = [(CX + 345 * dx, CY + 345 * dy), (CX + 280 * dx, CY + 280 * dy)]
        s.line(ends, None, LINE, SOFT)
    way = curve((200, 1120), (200, 560), (900, 420), (CX, CY))
    s.ripple((CX, CY), (s.u - 0.5) * s.seconds, 260, True)
    return along(way, (min(s.u / 0.5, 1)) ** 2)


def _people(s: Stage) -> Point:
    spots = [(CX, 720), (340, 780), (740, 780), (190, 850), (890, 850)]
    for i, (x, y) in enumerate(spots):
        shown = ease(s.t / 0.35 - i * 0.25)
        size = 1 - 0.14 * ((i + 1) // 2)
        level = 255 - 60 * ((i + 1) // 2)
        bob = 5 * math.sin(s.t * 3 + i)
        s.line(arc((x, y + bob), 62 * size), shown, 7, level, i == 0)
        s.line(
            arc((x, y + 235 * size + bob), 120 * size, 130 * size, start=180, sweep=180),
            shown, 7, level, i == 0,
        )  # fmt: skip
    return CX, 720 + 5 * math.sin(s.t * 3)


def _page(s: Stage) -> Point:
    s.line([(330, 470), (650, 470), (750, 570), (750, 1120), (330, 1120), (330, 470)], None, 7)
    s.line([(650, 470), (650, 570), (750, 570)], None, 5, SOFT)
    position = (390.0, 640.0)
    for i, width in enumerate((260, 300, 220, 300)):
        reach = min(max((s.u - 0.17 * i) / 0.16, 0), 1)
        y = 640 + 80 * i
        s.line([(390, y), (390 + width, y)], reach, 11, 190)
        if reach > 0:
            position = (390 + width * reach, y)
    scribble = [(470 + 8 * i, 1030 + 26 * math.sin(i * 1.1)) for i in range(28)]
    signed = min(max((s.u - 0.74) / 0.22, 0), 1)
    s.line(scribble, signed, 7, 255, True)
    return along(scribble, signed) if signed > 0 else position


def _merge(s: Stage) -> Point:
    near = 280 - 165 * ease(s.u / 0.5)
    s.line(arc((CX - near, CY), 200, start=0), None, 7)
    s.line(arc((CX + near, CY), 200, start=180), None, 7)
    joined = ease((s.u - 0.5) / 0.15)
    half = math.degrees(math.acos(min(near / 200, 1))) if near < 200 else 0
    if joined:
        s.line(arc((CX - near, CY), 200, start=-half, sweep=2 * half), joined, 10, 255, True)
        s.line(arc((CX + near, CY), 200, start=180 - half, sweep=2 * half), joined, 10, 255, True)
    s.ripple((CX, CY), (s.u - 0.5) * s.seconds, 300)
    return CX, CY


def _speed(s: Stage) -> Point:
    rng = random.Random(7)
    for i in range(22):
        y = 480 + 30 * i + rng.uniform(-8, 8)
        length, pace = rng.uniform(120, 420), rng.uniform(1.1, 2.2)
        flown = (s.t * pace + rng.random()) % 1
        x = 1200 - flown * 1500
        level = (70 + 150 * rng.random()) * s.on * min(1, 5 * flown, 5 * (1 - flown))
        s.line([(x, y), (x + length, y)], 1, 4, level, i == 8)
    shiver = 5 * math.sin(s.t * 38)
    x, y = CX + 130 * ease(s.u), CY + shiver
    for i in range(1, 9):
        s.disc((x - 34 * i, y), DOT * (1 - i / 9.5), 130 * (1 - i / 9))
    return x, y


def _scales(s: Stage) -> Point:
    tilt = math.radians(16 * ease((s.u - 0.2) / 0.3) + 2.5 * math.sin(s.t * 3) * (1 - s.u))
    s.line([(CX, 1110), (CX, 560)], None, 8)
    s.line([(CX - 120, 1112), (CX + 120, 1112)], None, 8)
    ends = [
        (CX + side * 300 * math.cos(tilt), 560 + side * 300 * math.sin(tilt)) for side in (-1, 1)
    ]
    s.line(ends, None, 8)
    s.disc((CX, 560), 15 * s.on)
    for i, (x, y) in enumerate(ends):
        for dx in (-105, 105):
            s.line([(x, y), (x + dx, y + 220)], None, 3, 160)
        s.line(arc((x, y + 220), 115, 62, start=180, sweep=-180), None, 7, 255, i == 1)
        s.line([(x - 115, y + 220), (x + 115, y + 220)], None, 5)
    s.disc((ends[0][0], ends[0][1] + 200), 13 * s.on, 200)
    x, y = ends[1]
    drop = min(max((s.u - 0.08) / 0.14, 0), 1)
    return x, y + 200 - 180 * (1 - drop * drop)


def _chip(s: Stage) -> Point:
    s.line(box(370, 630, 710, 970, 40), None, 8)
    s.line(box(440, 700, 640, 900, 24), None, 4, SOFT)
    for i in range(4):
        shift = 412 + 85 * i
        for a, b in (
            ((shift, 630), (shift, 500)), ((shift, 970), (shift, 1100)),
            ((370, shift + 260), (240, shift + 260)), ((710, shift + 260), (840, shift + 260)),
        ):  # fmt: skip
            s.line([a, b], None, LINE, 200)
            flow = (s.t * 1.2 + i * 0.27) % 1
            s.disc(mix(b, a, flow), 8 * s.on, 255, i == 2)
            s.disc(b, 9 * s.on, 200)
    s.line(arc((CX, CY), 40 + 8 * math.sin(s.t * 6)), None, 4, 200, True)
    return CX, CY


def _eye(s: Stage) -> Point:
    blink = 1 - math.exp(-(((s.u - 0.62) / 0.04) ** 2))
    tall = 215 * blink + 4
    upper = curve((200, CY), (380, CY - tall), (700, CY - tall), (880, CY))
    lower = curve((880, CY), (700, CY + tall), (380, CY + tall), (200, CY))
    s.line(upper, None, 8)
    s.line(lower, None, 8)
    look = 95 * math.sin(s.u * 2 * math.pi)
    if blink > 0.6:
        s.line(arc((CX + look, CY), 105), None, 7, 255, True)
        for i in range(12):
            angle = math.radians(30 * i)
            ray = (math.cos(angle), math.sin(angle))
            middle = CX + look
            rays = [(middle + r * ray[0], CY + r * ray[1]) for r in (62, 88)]
            s.line(rays, None, 3, SOFT)
    return CX + look, CY


MOTIONS: dict[str, tuple[Motion, str]] = {
    "climb": (_climb, "steps up to a flag: progress, learning, a goal"),
    "rise": (_rise, "a chart going up: growth, a price rise"),
    "fall": (_fall, "a chart going down: losses, a price cut"),
    "clock": (_clock, "a clock running: deadlines, waiting, time"),
    "fill": (_fill, "a container filling up: storage, limits, battery"),
    "shrink": (_shrink, "a circle squeezed small: cuts, less of something"),
    "vanish": (_vanish, "a grid cleared dot by dot: deletion, layoffs, loss"),
    "spread": (_spread, "lines reaching new points: launches, networks, sharing"),
    "fork": (_fork, "a path that splits: choices, options"),
    "lock": (_lock, "a padlock closing: security, no access"),
    "unlock": (_unlock, "a padlock opening: access, free, hacked"),
    "orbit": (_orbit, "an atom: AI models, science, technology"),
    "chat": (_chat, "a chat bubble: chatbots, messages, talking"),
    "search": (_search, "a magnifier finding a line: details, the catch, research"),
    "cloud": (_cloud, "data rising into a cloud: uploads, online services"),
    "code": (_code, "code being typed: software, developers, bugs"),
    "coins": (_coins, "coins stacking up: money, salaries, costs"),
    "wall": (_wall, "a dot that can't pass a wall: bans, blocks, problems"),
    "cradle": (_cradle, "a swinging Newton's cradle: cause and effect"),
    "phone": (_phone, "a phone getting alerts: apps, devices, updates"),
    "question": (_question, "a question mark: doubts, open questions"),
    "check": (_check, "a tick in a circle: approved, done, what to do"),
    "target": (_target, "a hit in the center: jobs, aims, who is affected"),
    "people": (_people, "a group of people: students, users, workers"),
    "page": (_page, "a page written and signed: laws, exams, papers, terms"),
    "merge": (_merge, "two circles joining: deals, partnerships, overlap"),
    "speed": (_speed, "a dot rushing ahead: speed, races, urgency"),
    "scales": (_scales, "scales tipping: comparisons, courts, fairness"),
    "chip": (_chip, "a processor: hardware, computing, data centers"),
    "eye": (_eye, "an eye looking around: privacy, tracking, attention"),
}
NEUTRAL = ("orbit", "spread", "cradle", "speed", "search", "eye", "climb", "target")


def choose_motions(scenes: list[Scene]) -> list[str]:
    """What each scene shows. A missing or repeated motion is replaced by one that fits anything."""
    used: set[str] = set()
    chosen = []
    wanted = {scene.motion for scene in scenes}
    for scene in scenes:
        name = scene.motion
        if name not in MOTIONS or name in used:
            spare = [n for n in NEUTRAL if n not in used]
            name = next((n for n in spare if n not in wanted), (spare or NEUTRAL)[0])
        if not scene.graphic:
            used.add(name)
        chosen.append(name)
    return chosen


def motion_frames(
    name: str,
    seconds: float,
    fps: int,
    accent: str,
    start: Point | None = None,
    end: Point | None = None,
    hook_until: float = 0,
    track: list[Point] | None = None,
) -> Iterator[np.ndarray]:
    """Every frame of one scene. Without a `start`, the dot appears in place.

    Until `hook_until` it waits below the hook. With an `end`, it returns there for the replay.
    Its positions are added to `track`.
    """
    draw = MOTIONS[name][0]
    trail: deque[Point] = deque(maxlen=6)
    first = start
    for index in range(max(round(seconds * fps), 1)):
        t = index / fps - hook_until
        stage = Stage(max(t, 0), seconds - hook_until)
        if t < 0:
            stage = Stage(1, 10)  # only the ripples below
            stage.placed = True
            beat = (t + hook_until) % 0.9
            stage.ripple(HOME, beat, 150 * SCALE)
            at = (HOME[0], HOME[1] - 10 * math.sin(math.pi * min(beat / 0.45, 1)))
            first = at
        else:
            at = place(draw(stage))
            if first and t < TRAVEL:
                at = mix(first, at, ease(t / TRAVEL))
        radius = DOT * (1 + 0.06 * math.sin(index / fps * 5))
        if not first:
            radius *= ease(t / 0.2)
        if end:
            at = mix(at, end, ease((t + hook_until - seconds + 0.45) / 0.42))
        if track is not None:
            track.append(at)
        stage.off, stage.placed = 0, True  # the dot stays when the lines leave
        trail.append(at)
        for step, (a, b) in enumerate(zip(trail, list(trail)[1:], strict=False), 1):
            if math.dist(a, b) > 4:
                for part in range(6):  # small parts, so the trail tapers smoothly
                    share = (step - 1 + (part + 1) / 6) / (len(trail) - 1)
                    ends = [mix(a, b, part / 6), mix(a, b, (part + 1) / 6)]
                    stage.line(ends, 1, radius * 1.8 * share, 170 * share**2)
        stage.disc(at, radius)
        yield _chalk(stage, accent, int(index / fps * BOIL) % LOOKS)


def _chalk(stage: Stage, accent: str, look: int) -> np.ndarray:
    """Scale down, and break the lines up into specks."""
    specks = grain(WIDTH, HEIGHT, look)
    layers = [
        press(ramp(np.asarray(layer.reduce(DETAIL), np.float32) / 255, 0.06, 0.62), specks)
        for layer in (stage.white, stage.accent)
    ]
    return print_frame(*layers, accent)


def render_motion(
    name: str,
    dest: Path,
    seconds: float,
    style: VisualStyle,
    video: VideoSettings,
    start: Point | None = None,
    end: Point | None = None,
    hook_until: float = 0,
    job_id: str | None = None,
) -> Point:
    """Draw one scene, and return where the dot ends up."""
    track: list[Point] = []
    frames = motion_frames(
        name, seconds, video.fps, style.accent_color, start, end, hook_until, track
    )
    args = raw_video_args(dest, seconds, video, (WIDTH, HEIGHT))
    pipe_ffmpeg((frame.tobytes() for frame in frames), args, job_id=job_id)
    return track[-1]
