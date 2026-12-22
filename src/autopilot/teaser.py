"""The teaser for Instagram and Facebook stories.

A story posted through the API can't link to the Reel, and a full copy would use up the views the
Reel needs. So the story shows the Reel's first scenes, stops before the answer, and ends on a card
that sends viewers to the profile, where the Reel is.
"""

from __future__ import annotations

from pathlib import Path

from autopilot.cards import end_card
from autopilot.config import Config
from autopilot.errors import AutopilotError
from autopilot.models import VideoJob
from autopilot.utils.ffmpeg import COLORS, TO_VIDEO, run_ffmpeg

TEASER_SECONDS = 12.0  # it stops at the scene boundary nearest to this
CARD_SECONDS = 2.5
CARD_TEXT = "Full story on my profile"
FADE = 0.4  # seconds the sound fades out before the card
AUDIO = "aformat=sample_rates=48000:channel_layouts=stereo"


def cut_point(cuts: list[float]) -> float:
    """Where the teaser stops: after the second scene, and before the last two, which answer the
    question the first line asks. `cuts` runs from 0 to the end, one boundary per scene."""
    if len(cuts) < 2 or cuts[-1] <= 0:
        raise AutopilotError("The video has no scene times, so no teaser can be cut")
    options = cuts[2:-3]
    if options:
        return min(options, key=lambda cut: abs(cut - TEASER_SECONDS))
    return round(min(TEASER_SECONDS, cuts[-1] * 0.4), 3)


def make_teaser(job: VideoJob, video: Path, config: Config) -> Path:
    """Cut the teaser from the finished video, once. It's saved next to it."""
    dest = video.with_name(f"{job.id}-teaser.mp4")
    if dest.exists():
        return dest
    styles = config.channel.visual_styles
    style = next((s for s in styles if s.id == job.style_id), styles[0])
    settings = config.settings.video
    font = config.assets_dir / "fonts" / f"{style.title_font}.ttf"
    card = end_card(CARD_TEXT, video.with_name(f"{job.id}-teaser.png"), style, font, settings)
    cut, fps = cut_point(job.cuts), settings.fps
    graph = [
        f"[0:v]trim=0:{cut},setpts=PTS-STARTPTS,fps={fps},{TO_VIDEO}[v0]",
        f"[0:a]atrim=0:{cut},asetpts=PTS-STARTPTS,"
        f"afade=t=out:st={max(cut - FADE, 0):.3f}:d={FADE},{AUDIO}[a0]",
        f"[1:v]fps={fps},{TO_VIDEO}[v1]",
        f"[2:a]{AUDIO}[a1]",
        "[v0][a0][v1][a1]concat=n=2:v=1:a=1[v][a]",
    ]
    partial = dest.with_name(f"{dest.stem}.part.mp4")
    run_ffmpeg(
        [
            "-i", str(video),
            "-loop", "1", "-framerate", str(fps), "-t", str(CARD_SECONDS), "-i", str(card),
            "-f", "lavfi", "-t", str(CARD_SECONDS), "-i", "anullsrc=r=48000:cl=stereo",
            "-filter_complex", ";".join(graph), "-map", "[v]", "-map", "[a]",
            "-c:v", "libx264", "-preset", settings.preset, "-crf", str(settings.crf),
            "-profile:v", "high", "-pix_fmt", "yuv420p", *COLORS, "-r", str(fps),
            "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(partial),
        ],
        job_id=job.id,
    )  # fmt: skip
    partial.replace(dest)
    return dest
