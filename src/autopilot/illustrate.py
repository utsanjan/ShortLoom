"""AI illustrations for scenes without footage, from Cloudflare's free Workers AI allowance."""

from __future__ import annotations

import base64
import binascii
import io
from pathlib import Path

from PIL import Image

from autopilot.config import VideoSettings, env, require_env
from autopilot.errors import AutopilotError, ConfigError
from autopilot.utils.retry import request

API = "https://api.cloudflare.com/client/v4/accounts"
MODEL = "@cf/black-forest-labs/flux-2-klein-4b"  # Apache 2.0, so commercial use is fine
KEYS = ("CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN")
# 9:16, and both sides divide by 16. About 160 of the 10,000 free units a day.
WIDTH, HEIGHT = 864, 1536
ZOOM = 0.10
# Clearly drawn, so nobody can take it for a photo of the real event.
STYLE = (
    "Flat vector illustration of {subject}. Bold simple shapes with clean edges, in teal, warm "
    "orange and cream, on a dark navy background that fills the whole frame, with a few large "
    "faint navy shapes behind. Obviously a drawing, not a photo. One large subject in the exact "
    "center of the frame, with empty background above and below it. "
    "No text, no letters, no numbers, no logos, no brand names, no flags, no real people."
)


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


def illustrate(subject: str, dest: Path, job_id: str | None = None) -> Path:
    fields = {"prompt": STYLE.format(subject=subject), "width": WIDTH, "height": HEIGHT}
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
    dest.parent.mkdir(parents=True, exist_ok=True)
    image.save(dest)
    return dest


def build_motion_args(
    picture: Path,
    dest: Path,
    seconds: float,
    zoom_in: bool,
    video: VideoSettings,
    snap: str = "1",
) -> list[str]:
    """A slow zoom, times any snap zooms.

    It works at twice the size, because zoompan moves in whole pixels.
    """
    frames = max(round(seconds * video.fps), 1)
    size = f"{video.width * 2}:{video.height * 2}"
    progress = f"on/{frames}" if zoom_in else f"(1-on/{frames})"
    graph = (
        f"scale={size}:force_original_aspect_ratio=increase:flags=lanczos,crop={size},"
        f"zoompan=z='(1+{ZOOM}*{progress})*({snap})':x='(iw-iw/zoom)/2':y='(ih-ih/zoom)/2'"
        f":d={frames}:s={video.width}x{video.height}:fps={video.fps},setsar=1,format=yuv420p"
    )
    return [
        "-i", str(picture), "-vf", graph, "-t", f"{seconds:.3f}", "-an",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", str(dest),
    ]  # fmt: skip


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
