"""Find and run an FFmpeg that can burn in subtitles."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path

from autopilot.errors import AutopilotError, ConfigError
from autopilot.utils.logging import for_job

log = logging.getLogger(__name__)


class FFmpegError(AutopilotError):
    pass


def _has_subtitles(binary: str) -> bool:
    try:
        result = subprocess.run(
            [binary, "-hide_banner", "-filters"], capture_output=True, text=True, timeout=30
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return any(line.split()[1:2] == ["subtitles"] for line in result.stdout.splitlines())


@lru_cache(maxsize=1)
def find_ffmpeg() -> str:
    """FFMPEG_BIN, then the system FFmpeg, then the one bundled with imageio-ffmpeg.

    Homebrew's default FFmpeg is built without libass, so finding one on PATH is not enough.
    """
    candidates = [os.environ.get("FFMPEG_BIN"), shutil.which("ffmpeg")]
    try:
        import imageio_ffmpeg

        candidates.append(imageio_ffmpeg.get_ffmpeg_exe())
    except (ImportError, RuntimeError):
        pass
    for binary in candidates:
        if binary and _has_subtitles(binary):
            return binary
    raise ConfigError(
        "No FFmpeg with the `subtitles` filter found. Run `pip install imageio-ffmpeg`, "
        "or set FFMPEG_BIN to a build that includes libass."
    )


def run_ffmpeg(args: list[str], *, job_id: str | None = None, timeout: int = 1800) -> None:
    command = [find_ffmpeg(), "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *args]
    for_job(log, job_id).debug("ffmpeg %s", " ".join(args))
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise FFmpegError(f"FFmpeg timed out after {timeout}s") from exc
    if result.returncode != 0:
        raise FFmpegError(f"FFmpeg failed: {result.stderr.strip()[-600:]}")


def escape_filter_path(path: Path) -> str:
    """Quote a path for use as a value inside a filtergraph (two levels of escaping)."""
    value = str(path).replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")
    return "".join("\\" + c if c in "\\'[],;" else c for c in value)
