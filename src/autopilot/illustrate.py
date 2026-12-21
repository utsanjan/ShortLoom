"""Ink drawings for scenes, from Cloudflare's free Workers AI allowance.

The model draws in red, black and white, because red is easy to tell apart. The drawing is then
split into a white and an accent layer, printed in our own colors, and animated here.
"""

from __future__ import annotations

import base64
import binascii
import io
from collections.abc import Iterator
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

from autopilot.config import VideoSettings, VisualStyle, env, require_env
from autopilot.effects import zoom_at
from autopilot.errors import AutopilotError, ConfigError
from autopilot.ink import BOIL, LOOKS, grain, press, print_frame, ramp
from autopilot.utils.ffmpeg import pipe_ffmpeg, raw_video_args
from autopilot.utils.retry import request

API = "https://api.cloudflare.com/client/v4/accounts"
MODEL = "@cf/black-forest-labs/flux-2-klein-4b"  # Apache 2.0, so commercial use is fine
KEYS = ("CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN")
# 9:16, and both sides divide by 16. Small on purpose: it costs 52 of the 10,000 free units a day
# instead of 156, and printing it in solid ink makes it sharp at any size.
WIDTH, HEIGHT = 512, 912
# Clearly drawn, so nobody can take it for a photo of the real event.
STYLE = (
    "Hand-drawn ink illustration of {subject}. Strictly black, white and red. The background is "
    "solid black. Black silhouettes with scratchy white chalk outlines, large flat red shapes, "
    "dotted grain for the shadows. Bold, tense and simple, like a crime story poster. {framing} "
    "Keep black space above the subject and at both sides. Obviously a drawing, not a photo. "
    "No text, no letters, no numbers, no logos, no flags, no frame, no border."
)
# The same style in different shots, so drawings don't all look alike. The first is the
# strongest scroll-stopper, so the opening scene always gets it.
FRAMINGS = (
    "One large subject in the center.",
    "A close-up of the subject, large in the lower half of the picture.",
    "Seen from high above, looking straight down on the subject.",
    "Seen from a low angle, the subject towering over the viewer.",
    "A small subject far away, alone in a vast empty space.",
)
APPEAR = 0.42  # seconds a drawing takes to draw itself
ACCENT_AFTER = 0.14  # the color follows the lines
PUSH = 0.07  # how far the camera moves in over a scene
WOBBLE = 1.6  # pixels the lines move between two looks, on a 1080-wide frame
WAIT_LOW = 0.11  # share of the height a drawing sits lower while the hook is up
EDGE = 0.035  # where a printed border would be, as a share of each side


class IllustrationError(AutopilotError):
    pass


def enabled() -> bool:
    """Optional: without the two Cloudflare values, scenes skip this step."""
    present = [bool(env(key)) for key in KEYS]
    if any(present) and not all(present):
        require_env(*KEYS)
    return all(present)


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {env('CLOUDFLARE_API_TOKEN')}"}


def illustrate(
    subject: str, dest: Path, job_id: str | None = None, framing: str = FRAMINGS[0]
) -> Path:
    fields = {
        "prompt": STYLE.format(subject=subject.rstrip(". "), framing=framing),
        "width": WIDTH,
        "height": HEIGHT,
    }
    response = request(
        "POST",
        f"{API}/{env('CLOUDFLARE_ACCOUNT_ID')}/ai/run/{MODEL}",
        what="Cloudflare illustration",
        job_id=job_id,
        attempts=2,
        timeout=120,
        headers=_headers(),
        files={name: (None, str(value)) for name, value in fields.items()},
    )
    try:
        data = base64.b64decode(response.json()["result"]["image"])
        image = Image.open(io.BytesIO(data)).convert("RGB")
    except (KeyError, TypeError, ValueError, binascii.Error, OSError) as exc:
        raise IllustrationError("Cloudflare's answer has no usable picture") from exc
    if not _on_black(image):
        raise IllustrationError("The drawing isn't on a black background")
    dest.parent.mkdir(parents=True, exist_ok=True)
    image.save(dest)
    return dest


def _without_border(image: Image.Image) -> Image.Image:
    """Cut off a printed frame, which shows up as a straight white line along an edge."""
    light = np.asarray(image.convert("L")) > 110
    height, width = light.shape
    x, y = round(width * EDGE), round(height * EDGE)
    strips = (light[:, :x], light[:, -x:], light[:y].T, light[-y:].T)
    if max(strip.mean(axis=0).max() for strip in strips) < 0.7:
        return image
    x, y = round(1.5 * x), round(1.5 * y)  # a little further in than where the line may be
    return image.crop((x, y, width - x, height - y))


def _on_black(image: Image.Image) -> bool:
    pixels = np.asarray(_without_border(image).convert("L"))
    edge = np.concatenate([pixels[:12].ravel(), pixels[:, :12].ravel(), pixels[:, -12:].ravel()])
    return float((edge < 60).mean()) > 0.6


def separate(picture: Path, width: int, height: int) -> tuple[np.ndarray, np.ndarray]:
    """The white and the accent tone of a drawing, enlarged to fill the frame."""
    image = _without_border(Image.open(picture).convert("RGB"))
    pixels = np.asarray(image, np.float32) / 255
    red = pixels[..., 0] - np.maximum(pixels[..., 1], pixels[..., 2])

    def enlarge(tone: np.ndarray, low: float, high: float) -> np.ndarray:
        small = Image.fromarray((np.clip(tone, 0, 1) * 255).astype(np.uint8))
        scale = max(width / small.width, height / small.height)
        size = (round(small.width * scale), round(small.height * scale))
        big = small.resize(size, Image.Resampling.BICUBIC)
        left, top = (size[0] - width) // 2, (size[1] - height) // 2
        big = big.crop((left, top, left + width, top + height))
        big = big.filter(ImageFilter.GaussianBlur(1.6 * width / 1080))
        return ramp(np.asarray(big, np.float32) / 255, low, high)

    return enlarge(pixels.min(axis=2), 0.22, 0.72), enlarge(red, 0.14, 0.5)


def _smooth_noise(rng: np.random.Generator, width: int, height: int) -> np.ndarray:
    """Slow waves between -1 and 1."""
    small = Image.fromarray(rng.integers(0, 256, (24, 14), dtype=np.uint8))
    return (
        np.asarray(small.resize((width, height), Image.Resampling.BICUBIC), np.float32) / 127.5 - 1
    )


def _wobble(layers: tuple[np.ndarray, ...], look: int) -> tuple[np.ndarray, ...]:
    """The same drawing, as if it had been drawn again by hand."""
    height, width = layers[0].shape
    rng = np.random.default_rng(100 + look)
    reach = WOBBLE * width / 1080
    rows = np.arange(height)[:, None] + reach * _smooth_noise(rng, width, height)
    columns = np.arange(width)[None] + reach * _smooth_noise(rng, width, height)
    at = (
        np.clip(np.rint(rows).astype(np.int32), 0, height - 1),
        np.clip(np.rint(columns).astype(np.int32), 0, width - 1),
    )
    return tuple(layer[at] for layer in layers)


def _distance(width: int, height: int, side: int) -> np.ndarray:
    """How late each pixel is drawn, from 0 to 1: from below, from the left or from the middle."""
    y, x = np.mgrid[0:height, 0:width].astype(np.float32)
    x, y = x / width, y / height
    late = (1 - y, x, np.hypot(x - 0.5, y - 0.5) / 0.72)[side % 3]
    rough = _smooth_noise(np.random.default_rng(side), width, height)
    return np.clip(late * 0.86 + 0.07 + 0.07 * rough, 0, 1)


def drawing_frames(
    picture: Path,
    seconds: float,
    video: VideoSettings,
    color: str,
    zooms: list[float] | None = None,
    hook_until: float = 0,
    side: int = 0,
) -> Iterator[bytes]:
    """The drawing draws itself, shimmers, and comes closer. `zooms` are the snap zoom times.

    While the hook is up, it sits lower, then rises to the middle.
    """
    width, height = video.width, video.height
    layers = separate(picture, width, height)
    grains = [grain(width, height, look) for look in range(LOOKS)]
    drawn = [_wobble(layers, look) for look in range(LOOKS)]
    printed = [
        print_frame(press(white, specks), press(accent, specks), color)
        for (white, accent), specks in zip(drawn, grains, strict=True)
    ]
    late = _distance(width, height, side)
    for index in range(max(round(seconds * video.fps), 1)):
        t = index / video.fps
        look = int(t * BOIL) % LOOKS
        # The opening picture is there at once, because its first frame has to stop the scroll.
        if t < APPEAR + ACCENT_AFTER and not hook_until:
            (white, accent), specks = drawn[look], grains[look]
            shown = [ramp((t - wait) / APPEAR * 1.25 - late, 0, 0.25) for wait in (0, ACCENT_AFTER)]
            frame = print_frame(
                press(white * shown[0], specks), press(accent * shown[1], specks), color
            )
        else:
            frame = printed[look]
        # Half of the usual snap zoom, so the drawing isn't cut off at the sides.
        zoom = (1 + PUSH * t / seconds) * (1 + zoom_at(t, zooms or [])) / 2
        rise = min(max((t - hook_until) / 0.3, 0), 1) if hook_until else 1
        drop = WAIT_LOW * (1 - rise) ** 3
        yield _camera(Image.fromarray(frame), zoom, drop)


def _camera(image: Image.Image, zoom: float, drop: float) -> bytes:
    """Move in without jitter: the crop box doesn't have to fall on whole pixels."""
    if zoom <= 1.0005 and drop < 0.0005:
        return image.tobytes()
    width, height = image.size
    if drop >= 0.0005:
        lower = Image.new("RGB", image.size)
        lower.paste(image, (0, round(drop * height)))
        image = lower
    x, y = width * (1 - 1 / zoom) / 2, height * (1 - 1 / zoom) / 2
    box = (x, y, width - x, height - y)
    return image.resize(image.size, Image.Resampling.BILINEAR, box=box).tobytes()


def render_drawing(
    picture: Path,
    dest: Path,
    seconds: float,
    style: VisualStyle,
    video: VideoSettings,
    zooms: list[float] | None = None,
    hook_until: float = 0,
    side: int = 0,
    job_id: str | None = None,
) -> None:
    frames = drawing_frames(picture, seconds, video, style.accent_color, zooms, hook_until, side)
    pipe_ffmpeg(frames, raw_video_args(dest, seconds, video), job_id=job_id)


def check() -> str:
    """Test the token without using any of the daily allowance."""
    if not enabled():
        return "off (optional)"
    response = request(
        "GET",
        f"{API}/{env('CLOUDFLARE_ACCOUNT_ID')}/ai/models/search",
        what="Cloudflare check",
        headers=_headers(),
        params={"search": "flux-2-klein-4b", "per_page": 5},
    )
    names = [model.get("name") for model in response.json().get("result") or []]
    if MODEL not in names:
        raise ConfigError(f"the token works, but {MODEL} is no longer offered")
    return "working"
