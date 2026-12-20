"""Stock footage: search Pexels then Pixabay, download, and cut to 9:16 scene clips."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel

from autopilot.cards import text_card
from autopilot.config import Config, VideoSettings, VisualStyle, env
from autopilot.errors import AutopilotError
from autopilot.llm.base import JSONGenerator, load_prompt
from autopilot.models import Scene, VideoJob
from autopilot.state import State
from autopilot.utils.ffmpeg import FFmpegError, run_ffmpeg
from autopilot.utils.logging import for_job
from autopilot.utils.retry import download, request

log = logging.getLogger(__name__)

RECENT_VIDEOS = 10
PER_PAGE = 20
GRADIENTS = [("0x1B1F3B", "0x53257A"), ("0x0B3C49", "0x16697A"), ("0x2D1E2F", "0x8C2F39")]


@dataclass(frozen=True)
class Clip:
    id: str  # "<provider>_<id>", also the cache file name
    url: str
    width: int
    height: int
    duration: float

    @property
    def portrait(self) -> bool:
        return self.height > self.width


class SimplerQueries(BaseModel):
    queries: list[str]


def _best_file(files: list[dict], url_key: str) -> dict | None:
    """Smallest file that still covers a 1080-wide frame, or else the largest one under 4K."""
    usable = [f for f in files if f.get(url_key) and f.get("width") and f.get("height")]
    usable = [f for f in usable if min(f["width"], f["height"]) <= 1440]
    sharp = [f for f in usable if min(f["width"], f["height"]) >= 1080]
    if sharp:
        return min(sharp, key=lambda f: f["width"] * f["height"])
    return max(usable, key=lambda f: f["width"] * f["height"], default=None)


def parse_pexels(data: dict) -> list[Clip]:
    clips = []
    for video in data.get("videos", []):
        files = [f for f in video["video_files"] if f.get("file_type") == "video/mp4"]
        if best := _best_file(files, "link"):
            clips.append(
                Clip(
                    f"pexels_{video['id']}",
                    best["link"],
                    best["width"],
                    best["height"],
                    video["duration"],
                )
            )
    return clips


def parse_pixabay(data: dict) -> list[Clip]:
    clips = []
    for hit in data.get("hits", []):
        if best := _best_file(list(hit["videos"].values()), "url"):
            clips.append(
                Clip(
                    f"pixabay_{hit['id']}",
                    best["url"],
                    best["width"],
                    best["height"],
                    hit["duration"],
                )
            )
    return clips


def search_pexels(query: str, portrait: bool, job_id: str | None = None) -> list[Clip]:
    params = {"query": query, "per_page": PER_PAGE}
    if portrait:
        params["orientation"] = "portrait"
    response = request(
        "GET",
        "https://api.pexels.com/videos/search",
        what="Pexels search",
        job_id=job_id,
        headers={"Authorization": env("PEXELS_API_KEY")},
        params=params,
    )
    return parse_pexels(response.json())


def search_pixabay(query: str, portrait: bool, job_id: str | None = None) -> list[Clip]:
    # Pixabay can't filter videos by orientation, so `portrait` only affects the ranking.
    response = request(
        "GET",
        "https://pixabay.com/api/videos/",
        what="Pixabay search",
        job_id=job_id,
        params={
            "key": env("PIXABAY_API_KEY"),
            "q": query,
            "per_page": PER_PAGE,
            "safesearch": "true",
        },
    )
    return parse_pixabay(response.json())


SEARCHES: dict[str, tuple[str, Callable[..., list[Clip]]]] = {
    "pexels": ("PEXELS_API_KEY", search_pexels),
    "pixabay": ("PIXABAY_API_KEY", search_pixabay),
}


def choose_clip(
    clips: list[Clip], seconds: float, avoid: set[str], min_seconds: float, portrait: bool
) -> Clip | None:
    """First suitable result, since providers sort by relevance. Portrait clips go first."""
    usable = [c for c in clips if c.id not in avoid and c.duration >= max(seconds, min_seconds)]
    if portrait:
        usable.sort(key=lambda c: not c.portrait)
    return usable[0] if usable else None


def find_clip(
    query: str, seconds: float, avoid: set[str], config: Config, job_id: str | None = None
) -> Clip | None:
    settings = config.settings.broll
    for name in settings.provider_order:
        key, search = SEARCHES[name]
        if not env(key):
            continue
        try:
            clips = search(query, settings.prefer_portrait, job_id)
        except AutopilotError as exc:
            for_job(log, job_id).warning("%s search failed: %s", name, exc)
            continue
        if clip := choose_clip(
            clips, seconds, avoid, settings.min_clip_seconds, settings.prefer_portrait
        ):
            return clip
    return None


def build_normalize_args(
    source: Path, dest: Path, seconds: float, video: VideoSettings
) -> list[str]:
    size = f"{video.width}:{video.height}"
    filters = (
        f"scale={size}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={size},fps={video.fps},setsar=1,format=yuv420p"
    )
    return [
        "-i", str(source), "-t", f"{seconds:.3f}", "-vf", filters, "-an",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", str(dest),
    ]  # fmt: skip


def build_gradient_args(
    card: Path, dest: Path, seconds: float, colors: tuple[str, str], video: VideoSettings
) -> list[str]:
    source = (
        f"gradients=s={video.width}x{video.height}:r={video.fps}:d={seconds:.3f}"
        f":c0={colors[0]}:c1={colors[1]}:n=2:speed=0.02"
    )
    return [
        "-f", "lavfi", "-i", source, "-i", str(card),
        "-filter_complex", "[0:v][1:v]overlay=0:0,setsar=1,format=yuv420p",
        "-t", f"{seconds:.3f}", "-an",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", str(dest),
    ]  # fmt: skip


def card_text(scene: Scene, index: int) -> str:
    """Large text for a scene without footage: its shortest punchy sentence, if it has one.

    The opening scene stays clear, because the hook card is on screen then.
    """
    if index == 0:
        return ""
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", scene.text)]
    short = [s for s in sentences if 2 <= len(s.split()) <= 8]
    return min(short, key=len) if short else ""


def _simpler_queries(
    scenes: list[Scene], config: Config, llm: JSONGenerator, job_id: str
) -> list[str]:
    listing = "\n".join(
        f'{n}. Said: "{scene.text}" Failed search: "{scene.broll_query}"'
        for n, scene in enumerate(scenes, 1)
    )
    try:
        answer = llm.generate_json(
            load_prompt(config.root, "broll_queries", scenes=listing),
            SimplerQueries,
            check=lambda a: (
                [] if len(a.queries) == len(scenes) else [f"give exactly {len(scenes)} queries"]
            ),
            job_id=job_id,
        )
    except AutopilotError as exc:
        for_job(log, job_id).warning("No simpler b-roll queries: %s", exc)
        return []
    return answer.queries


def gather_clips(
    job: VideoJob,
    durations: list[float],
    style: VisualStyle,
    font_path: Path,
    config: Config,
    state: State,
    llm: JSONGenerator,
) -> list[Path]:
    """One normalized clip per scene, each exactly as long as asked."""
    assert job.script
    logger = for_job(log, job.id)
    scenes = job.script.lines
    video = config.settings.video
    folder = config.output_dir / job.id / "clips"
    folder.mkdir(parents=True, exist_ok=True)

    earlier = [other for other in state.jobs if other.id != job.id and other.clips]
    avoid = {clip for other in earlier[-RECENT_VIDEOS:] for clip in other.clips}
    chosen: dict[int, Clip] = {}

    def search(index: int, query: str) -> None:
        if clip := find_clip(query, durations[index], avoid, config, job.id):
            chosen[index] = clip
            avoid.add(clip.id)

    if any(env(SEARCHES[name][0]) for name in config.settings.broll.provider_order):
        for index, scene in enumerate(scenes):
            search(index, scene.broll_query)
        if missing := [i for i in range(len(scenes)) if i not in chosen]:
            queries = _simpler_queries([scenes[i] for i in missing], config, llm, job.id)
            for index, query in zip(missing, queries, strict=False):
                search(index, query)
    else:
        logger.warning("No stock footage key is set; using gradient backgrounds")

    paths, used = [], []
    for index, (scene, seconds) in enumerate(zip(scenes, durations, strict=True)):
        dest = folder / f"scene_{index:02}.mp4"
        clip = chosen.get(index)
        if clip:
            cached = config.cache_dir / "broll" / f"{clip.id}.mp4"
            try:
                if not cached.exists():
                    download(clip.url, cached, what=f"Download {clip.id}", job_id=job.id)
                run_ffmpeg(build_normalize_args(cached, dest, seconds, video), job_id=job.id)
                used.append(clip.id)
            except FFmpegError as exc:
                logger.warning("Clip %s is unusable: %s", clip.id, exc)
                cached.unlink(missing_ok=True)
                clip = None
            except AutopilotError as exc:
                logger.warning("Clip %s could not be downloaded: %s", clip.id, exc)
                clip = None
        if clip is None:
            card = text_card(
                card_text(scene, index), folder / f"scene_{index:02}.png", style, font_path,
                video, size=150, center_y=0.38, plate=False,
            )  # fmt: skip
            colors = GRADIENTS[index % len(GRADIENTS)]
            run_ffmpeg(build_gradient_args(card, dest, seconds, colors, video), job_id=job.id)
        paths.append(dest)
    job.clips = used
    logger.info("Prepared %d clips, %d from stock footage", len(paths), len(used))
    return paths
