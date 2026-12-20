"""The printed look: solid black, white and one accent color, with the grain of ink on paper.

Every picture ends up as two layers, white and accent, each holding a tone from 0 to 1. `press`
turns a tone into solid ink whose edges break up into dots. Nothing in between is left, so clips,
drawings and line animations from anywhere look like one channel.
"""

from __future__ import annotations

from functools import lru_cache

import numpy as np
from PIL import Image, ImageColor

GRAIN = 3  # pixels across one speck, on a 1080-wide frame
LOOKS = 3  # versions of each drawing. Switching between them makes the lines shimmer
BOIL = 8  # switches per second, as in hand-drawn animation
DOT_PITCH = 15  # pixels between halftone dots, on a 1080-wide frame


def _even(values: np.ndarray) -> np.ndarray:
    """Spread values evenly over 0 to 1, so a tone of 0.3 inks 30% of the area."""
    marks = np.quantile(values, np.linspace(0, 1, 257))
    return np.interp(values, marks, np.linspace(0, 1, 257)).astype(np.float32)


@lru_cache(maxsize=LOOKS)
def grain(width: int, height: int, look: int = 0) -> np.ndarray:
    """Random specks. A pixel is inked where its tone is above the speck."""
    size = max(round(GRAIN * width / 1080), 1)
    rng = np.random.default_rng(look)
    specks = rng.integers(0, 256, (height // size + 1, width // size + 1), dtype=np.uint8)
    image = Image.fromarray(specks).resize((width, height), Image.Resampling.BICUBIC)
    return _even(np.asarray(image, np.float32))


@lru_cache(maxsize=2)
def dots(width: int, height: int) -> np.ndarray:
    """A halftone screen: rows of dots at 45 degrees that grow with the tone."""
    pitch = DOT_PITCH * width / 1080
    y, x = np.mgrid[0:height, 0:width].astype(np.float32)
    along, across = (x + y) / np.sqrt(2), (x - y) / np.sqrt(2)
    wave = np.cos(2 * np.pi * along / pitch) + np.cos(2 * np.pi * across / pitch)
    return _even(-wave)


def press(tone: np.ndarray, screen: np.ndarray, hardness: float = 9) -> np.ndarray:
    """Ink where the tone beats the screen. Full tones stay solid and empty ones clean."""
    return np.clip((tone * 1.16 - 0.08 - screen) * hardness + 0.5, 0, 1)


def print_frame(white: np.ndarray, accent: np.ndarray, color: str) -> np.ndarray:
    """RGB pixels from two pressed layers on black, with white on top."""
    tint = np.array(ImageColor.getrgb(color)[:3], np.float32)
    under = (accent * (1 - white))[..., None] * tint
    return (under + (white * 255)[..., None]).astype(np.uint8)


def ramp(values: np.ndarray, low: float, high: float) -> np.ndarray:
    return np.clip((values - low) / (high - low), 0, 1)
