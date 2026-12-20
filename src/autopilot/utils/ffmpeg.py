"""Find and run an FFmpeg that can burn in subtitles."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import tempfile
from collections.abc import Iterable
from functools import lru_cache
from pathlib import Path

from autopilot.config import VideoSettings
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


def pipe_ffmpeg(
    frames: Iterable[bytes], args: list[str], *, job_id: str | None = None, timeout: int = 600
) -> None:
    """Run FFmpeg with raw frames written to its standard input."""
    command = [find_ffmpeg(), "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *args]
    for_job(log, job_id).debug("ffmpeg %s", " ".join(args))
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stderr=errors)
        assert process.stdin
        try:
            for frame in frames:
                process.stdin.write(frame)
            process.stdin.close()
            code = process.wait(timeout=timeout)
        except BrokenPipeError:  # FFmpeg stopped early; its own message says why
            code = process.wait(timeout=timeout) or 1
        except subprocess.TimeoutExpired as exc:
            raise FFmpegError(f"FFmpeg timed out after {timeout}s") from exc
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        if code != 0:
            errors.seek(0)
            detail = errors.read().decode(errors="replace").strip()[-600:]
            raise FFmpegError(f"FFmpeg failed: {detail}")


def read_ffmpeg(args: list[str], *, timeout: int = 120) -> bytes:
    """Run FFmpeg with its output on standard output, and return that."""
    command = [find_ffmpeg(), "-hide_banner", "-loglevel", "error", "-nostdin", *args, "pipe:1"]
    try:
        result = subprocess.run(command, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise FFmpegError(f"FFmpeg timed out after {timeout}s") from exc
    if result.returncode != 0:
        raise FFmpegError(f"FFmpeg failed: {result.stderr.decode(errors='replace').strip()[-600:]}")
    return result.stdout


# Players expect HD video to use this color standard. Without it, the accent color shifts.
COLORS = [
    "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
    "-color_range", "tv",
]  # fmt: skip
TO_VIDEO = "scale=out_color_matrix=bt709:out_range=tv,setsar=1,format=yuv420p"


def raw_video_args(
    dest: Path, seconds: float, video: VideoSettings, size: tuple[int, int] | None = None
) -> list[str]:
    """Encode RGB frames from standard input as one scene. The last frame fills any gap."""
    width, height = size or (video.width, video.height)
    return [
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{width}x{height}",
        "-r", str(video.fps), "-i", "pipe:0",
        "-vf", f"tpad=stop_mode=clone:stop_duration={seconds:.3f},"
        f"scale={video.width}:{video.height},{TO_VIDEO}",
        "-t", f"{seconds:.3f}", "-an",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", *COLORS, str(dest),
    ]  # fmt: skip


def escape_filter_path(path: Path) -> str:
    """Quote a path for use as a value inside a filtergraph (two levels of escaping)."""
    value = str(path).replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")
    return "".join("\\" + c if c in "\\'[],;" else c for c in value)
