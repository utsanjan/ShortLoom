"""What keeps a Short moving: snap zooms on spoken words, and sound effects."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from autopilot.models import Word

SHOT_SECONDS = 2.2  # roughly how long a picture may stay the same
ZOOM = 0.16  # how far a snap zoom goes in
SNAP = 0.13  # seconds a snap zoom takes
RATE = 48000


def snap_times(words: list[Word], start: float, end: float) -> list[float]:
    """When to zoom within a scene, in seconds from its start. Zooms land on spoken words."""
    shots = round((end - start) / SHOT_SECONDS)
    times: list[float] = []
    for number in range(1, shots):
        ideal = start + (end - start) * number / shots
        options = [w.start for w in words if start + 0.8 < w.start < end - 0.8]
        if not options:
            break
        best = min(options, key=lambda t: abs(t - ideal)) - start
        if not times or best - times[-1] > 0.8:
            times.append(round(best, 3))
    return times


def snap_zoom(times: list[float], fps: int, opening: bool = False) -> str:
    """A zoompan expression: in, back out, in again. The opening shot starts with a pull-back."""
    parts = ["1"]
    for index, at in enumerate(times):
        sign = "+" if index % 2 == 0 else "-"
        parts.append(f"{sign}{ZOOM}*min(max((on/{fps}-{at:.3f})/{SNAP},0),1)")
    if opening:
        parts.append(f"+0.2*pow(max(1-on/{fps}/0.45,0),2)")
    return "".join(parts)


def zoom_at(t: float, times: list[float]) -> float:
    """The same zoom as a number, for frames that are drawn here."""
    zoom = 1.0
    for index, at in enumerate(times):
        zoom += (ZOOM if index % 2 == 0 else -ZOOM) * min(max((t - at) / SNAP, 0), 1)
    return zoom


# Sound effects. They are made here, so there's nothing to license.


def _band_noise(rng: np.random.Generator, count: int, low: float, high: float) -> np.ndarray:
    spectrum = np.fft.rfft(rng.standard_normal(count))
    freqs = np.fft.rfftfreq(count, 1 / RATE)
    spectrum *= np.exp(-((np.log2(np.maximum(freqs, 1) / np.sqrt(low * high))) ** 2) * 2)
    noise = np.fft.irfft(spectrum, count)
    return noise / np.abs(noise).max()


def _whoosh(rng: np.random.Generator) -> np.ndarray:
    """Air rushing past: the pitch of the noise rises while it swells and fades."""
    t = np.linspace(0, 1, int(RATE * 0.38), endpoint=False)
    bands = [(250, 700, 0.35), (700, 2000, 0.5), (2000, 5000, 0.62)]
    return sum(
        _band_noise(rng, len(t), low, high) * np.exp(-(((t - middle) / 0.17) ** 2))
        for low, high, middle in bands
    )


def _sweep(start: float, end: float, seconds: float) -> np.ndarray:
    freqs = np.geomspace(start, end, int(RATE * seconds))
    return np.sin(2 * np.pi * np.cumsum(freqs) / RATE)


def _pop(rng: np.random.Generator) -> np.ndarray:
    wave = _sweep(420, 980, 0.09)
    return wave * np.exp(-np.linspace(0, 5, len(wave)))


def _hit(rng: np.random.Generator) -> np.ndarray:
    wave = _sweep(150, 45, 0.55)
    wave *= np.exp(-np.linspace(0, 6, len(wave)))
    click = _band_noise(rng, len(wave), 800, 3000) * np.exp(-np.linspace(0, 60, len(wave)))
    return wave + 0.35 * click


def _riser(rng: np.random.Generator) -> np.ndarray:
    count = int(RATE * 0.9)
    swell = np.linspace(0, 1, count) ** 2.5
    return (_band_noise(rng, count, 1500, 6000) + 0.4 * _sweep(220, 880, 0.9)[:count]) * swell


def _scratch(rng: np.random.Generator) -> np.ndarray:
    """Chalk on a board: a few quick strokes."""
    count = int(RATE * 0.42)
    t = np.linspace(0, 1, count, endpoint=False)
    strokes = np.abs(np.sin(np.pi * 4.5 * t)) ** 0.7 * np.exp(-((t - 0.42) ** 2) / 0.1)
    return _band_noise(rng, count, 2200, 7000) * strokes


def _thump(rng: np.random.Generator) -> np.ndarray:
    """A rubber stamp landing on paper."""
    wave = _sweep(190, 70, 0.16)
    wave *= np.exp(-np.linspace(0, 7, len(wave)))
    return wave + 0.5 * _band_noise(rng, len(wave), 900, 2600) * np.exp(
        -np.linspace(0, 40, len(wave))
    )


SOUNDS = {
    "whoosh": (_whoosh, 0.6),
    "pop": (_pop, 0.5),
    "hit": (_hit, 1.0),
    "riser": (_riser, 0.5),
    "scratch": (_scratch, 0.45),
    "thump": (_thump, 0.8),
}
# What each kind of scene sounds like, and how long after its start.
ENTRANCES = {
    "drawing": ("scratch", 0.0),
    "lines": ("scratch", 0.0),
    "clip": ("whoosh", -0.1),
    "graphic": ("pop", 0.22),
}


def plan_sounds(
    kinds: list[str],
    cuts: list[float],
    stamps: list[float] = (),  # type: ignore[assignment]
) -> list[tuple[float, str]]:
    """(start time, sound): a hit on the hook, one per scene and stamp, and a riser to the end."""
    sounds = [(0.0, "hit")]
    for index, kind in enumerate(kinds[1:], 1):
        if index == len(kinds) - 1 and cuts[index] - cuts[index - 1] > 1.2:
            sounds.append((cuts[index] - 0.9, "riser"))
        if kind in ENTRANCES:
            name, after = ENTRANCES[kind]
            sounds.append((cuts[index] + after, name))
    return sounds + [(at, "thump") for at in stamps]


def write_sounds(sounds: list[tuple[float, str]], total: float, dest: Path) -> Path:
    """Mix the effects into one track as long as the video."""
    import soundfile

    track = np.zeros(int(total * RATE) + 1)
    for number, (start, name) in enumerate(sounds):
        make, gain = SOUNDS[name]
        wave = make(np.random.default_rng(number))
        wave = wave / np.abs(wave).max() * gain
        edge = min(len(wave), 240)  # 5 ms, so nothing clicks
        wave[:edge] *= np.linspace(0, 1, edge)
        wave[-edge:] *= np.linspace(1, 0, edge)
        at = max(int(start * RATE), 0)
        wave = wave[: max(len(track) - at, 0)]
        track[at : at + len(wave)] += wave
    dest.parent.mkdir(parents=True, exist_ok=True)
    soundfile.write(str(dest), np.clip(track, -1, 1), RATE)
    return dest
