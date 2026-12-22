"""Encrypt everything private, so the code can live in a public repo.

In CI, state/ is stored as one encrypted file on the `state` branch (checked out at sealed/), and
videos are encrypted before they're uploaded as artifacts. AUTOPILOT_KEY opens both.
"""

from __future__ import annotations

import base64
import binascii
import gzip
import json
import logging
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from autopilot.config import COVER_LOGO, VOICE_CLIP, env, require_env
from autopilot.errors import ConfigError

log = logging.getLogger(__name__)

BUNDLE = "state.enc"
MARKER = ".unsealed"  # proves state/ was loaded, so an empty folder never replaces real state


def new_key() -> str:
    return Fernet.generate_key().decode()


def _box() -> Fernet:
    try:
        return Fernet(require_env("AUTOPILOT_KEY")[0])
    except ValueError as exc:
        raise ConfigError("AUTOPILOT_KEY is not valid. Make one with: autopilot new-key") from exc


def decrypt(data: bytes) -> bytes:
    try:
        return _box().decrypt(data)
    except InvalidToken as exc:
        raise ConfigError("AUTOPILOT_KEY does not match the key this was encrypted with") from exc


def _read_bundle(path: Path) -> dict[str, str]:
    return json.loads(gzip.decompress(decrypt(path.read_bytes())))


def sealed(root: Path, file: Path) -> Path:
    """Where the encrypted copy of a private file is kept, next to it."""
    return (root / file).with_name(f"{file.name}.enc")


def sealed_clip(root: Path) -> Path:
    return sealed(root, VOICE_CLIP)


def seal(root: Path, file: Path) -> Path:
    """Encrypt a private file, so it can be committed to the public repo."""
    path = sealed(root, file)
    path.write_bytes(_box().encrypt((root / file).read_bytes()))
    return path


def seal_voice(root: Path) -> Path:
    return seal(root, VOICE_CLIP)


def unseal(root: Path) -> None:
    """Restore state/ from the encrypted bundle, channel.yaml from its secret, your voice and
    the cover logo."""
    _box()  # fail on a missing key before anything runs
    state, bundle = root / "state", root / "sealed" / BUNDLE
    state.mkdir(exist_ok=True)
    if bundle.exists():
        for name, text in _read_bundle(bundle).items():
            (state / Path(name).name).write_text(text, encoding="utf-8")
    (state / MARKER).touch()
    channel = root / "config" / "channel.yaml"
    if not channel.exists() and (text := env("CHANNEL_YAML")):
        channel.write_text(text + "\n", encoding="utf-8")
    # The logo would tie the public repo to the channel, so it comes from a secret too.
    brand = root / "assets" / "brand"
    if (logo := env("WATERMARK_PNG")) and not any(brand.glob("*.png")):
        brand.mkdir(parents=True, exist_ok=True)
        try:
            (brand / "watermark.png").write_bytes(base64.b64decode(logo, validate=True))
        except binascii.Error as exc:
            raise ConfigError("WATERMARK_PNG is not valid base64. See docs/SETUP.md") from exc
    for file in (VOICE_CLIP, COVER_LOGO):  # your voice, and the logo with the channel's name
        plain, locked = root / file, sealed(root, file)
        if locked.exists() and not plain.exists():
            plain.write_bytes(decrypt(locked.read_bytes()))


def seal_state(root: Path) -> bool:
    """Write the encrypted bundle. Returns False when nothing changed."""
    state, bundle = root / "state", root / "sealed" / BUNDLE
    if not (state / MARKER).exists():
        raise ConfigError("state/ was never unsealed, so it was not saved")
    files = {path.name: path.read_text(encoding="utf-8") for path in sorted(state.glob("*.json"))}
    if bundle.exists() and _read_bundle(bundle) == files:
        return False
    bundle.parent.mkdir(exist_ok=True)
    plain = json.dumps(files, ensure_ascii=False).encode()
    bundle.write_bytes(_box().encrypt(gzip.compress(plain)))
    return True


def seal_videos(root: Path) -> int:
    """Encrypt each finished video next to the original, as <job id>.mp4.enc."""
    videos = [p for p in root.glob("output/*/*.mp4") if p.stem == p.parent.name]
    for video in videos:
        video.with_name(f"{video.name}.enc").write_bytes(_box().encrypt(video.read_bytes()))
    return len(videos)
