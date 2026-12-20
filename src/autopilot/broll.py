"""One clip per scene: a graphic, stock footage, an AI illustration or a gradient card."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel

from autopilot.cards import text_card
from autopilot.config import Config, VideoSettings, VisualStyle, env
from autopilot.effects import ZOOM, snap_zoom
from autopilot.errors import AutopilotError
from autopilot.graphics import render_graphic
from autopilot.illustrate import build_motion_args, enabled, illustrate
from autopilot.llm.base import JSONGenerator, load_prompt
from autopilot.models import Scene, VideoJob
from autopilot.state import State
from autopilot.utils.ffmpeg import FFmpegError, run_ffmpeg
from autopilot.utils.logging import for_job
from autopilot.utils.retry import download, request

log = logging.getLogger(__name__)

RECENT_VIDEOS = 10
PER_PAGE = 20
MIN_SIDE = 700  # smaller clips look blurry when they fill the frame. Some 720p files have 719
FULL_SIDE = 1060  # the same for 1080p. Anything larger is only a slower download
SEARCH_CACHE_SECONDS = 24 * 3600  # Pixabay's API rules ask for this
PROVIDERS = {"coverr": "COVERR_API_KEY", "pixabay": "PIXABAY_API_KEY"}  # in search order
SMALL_WORDS = {"a", "an", "and", "at", "for", "in", "of", "on", "the", "to", "with"}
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


def parse_coverr(data: dict) -> list[Clip]:
    clips = []
    for hit in data.get("hits", []):
        url = (hit.get("urls") or {}).get("mp4_download")
        width, height = hit.get("max_width") or 0, hit.get("max_height") or 0
        # Free keys get premium clips with a watermark. AI clips could pass for real events.
        if hit.get("is_premium") or hit.get("is_ai_generated"):
            continue
        if url and min(width, height) >= MIN_SIDE:
            clips.append(Clip(f"coverr_{hit['id']}", url, width, height, float(hit["duration"])))
    return clips


def search_coverr(query: str, portrait: bool, job_id: str | None = None) -> list[Clip]:
    wanted = "is_premium:false,is_ai_generated:false"
    response = request(
        "GET",
        "https://api.coverr.co/videos",
        what="Coverr search",
        job_id=job_id,
        headers={"x-api-key": env("COVERR_API_KEY")},
        params={
            "query": query,
            "page_size": PER_PAGE,
            "urls": "true",
            "filter": f"{wanted},is_vertical:true" if portrait else wanted,
        },
    )
    return parse_coverr(response.json())


def _words(text: str) -> set[str]:
    """Lower case, without plurals or small words."""
    return {w.removesuffix("s") for w in re.findall(r"\w+", text.lower())} - SMALL_WORDS


def parse_pixabay(data: dict, query: str) -> list[Clip]:
    """Clips tagged with at least two thirds of the search words.

    Pixabay fills up its results with loose matches, such as a bedroom for "server room".
    """
    wanted = _words(query)
    clips = []
    for hit in data.get("hits", []):
        if hit.get("isAiGenerated") or hit.get("isLowQuality"):
            continue
        if 3 * len(wanted & _words(hit.get("tags", ""))) < 2 * len(wanted):
            continue
        files = [f for f in hit["videos"].values() if f.get("url")]
        files.sort(key=lambda f: min(f["width"], f["height"]))
        files = [f for f in files if min(f["width"], f["height"]) >= MIN_SIDE]
        if not files:
            continue
        sharp = [f for f in files if min(f["width"], f["height"]) >= FULL_SIDE]
        best = sharp[0] if sharp else files[-1]
        clips.append(
            Clip(
                f"pixabay_{hit['id']}", best["url"], best["width"], best["height"],
                float(hit["duration"]),
            )
        )  # fmt: skip
    return clips


def search_pixabay(query: str, cache_dir: Path, job_id: str | None = None) -> list[Clip]:
    """All shapes at once, because video searches have no filter for vertical clips."""
    name = hashlib.sha256(query.strip().lower().encode()).hexdigest()[:24]
    cached = cache_dir / "search" / f"pixabay_{name}.json"
    if cached.exists() and time.time() - cached.stat().st_mtime < SEARCH_CACHE_SECONDS:
        return parse_pixabay(json.loads(cached.read_text(encoding="utf-8")), query)
    response = request(
        "GET",
        "https://pixabay.com/api/videos/",
        what="Pixabay search",
        job_id=job_id,
        params={
            "key": env("PIXABAY_API_KEY"),
            "q": query[:100],  # the longest search it accepts
            "video_type": "film",
            "safesearch": "true",
            "per_page": 100,  # many, since parse_pixabay is strict
        },
    )
    data = response.json()
    cached.parent.mkdir(parents=True, exist_ok=True)
    cached.write_text(json.dumps(data), encoding="utf-8")
    return parse_pixabay(data, query)


def choose_clip(
    clips: list[Clip], seconds: float, avoid: set[str], min_seconds: float, portrait: bool
) -> Clip | None:
    """First suitable result, since providers sort by relevance. Portrait clips go first."""
    usable = [c for c in clips if c.id not in avoid and c.duration >= max(seconds, min_seconds)]
    if portrait:
        usable.sort(key=lambda c: not c.portrait)
    return usable[0] if usable else None


def find_clip(
    query: str,
    seconds: float,
    avoid: set[str],
    provider: str,
    config: Config,
    job_id: str | None = None,
) -> Clip | None:
    """Vertical clips first, if preferred, then any shape."""
    settings = config.settings.broll
    prefer = settings.prefer_portrait
    if provider == "pixabay":
        clips = search_pixabay(query, config.cache_dir, job_id)
        return choose_clip(clips, seconds, avoid, settings.min_clip_seconds, prefer)
    for portrait in (True, False) if prefer else (False,):
        clips = search_coverr(query, portrait, job_id)
        if clip := choose_clip(clips, seconds, avoid, settings.min_clip_seconds, prefer):
            return clip
    return None


def build_normalize_args(
    source: Path, dest: Path, seconds: float, video: VideoSettings, snap: str = "1"
) -> list[str]:
    """Fill the frame, add the snap zooms, and lift the color a little."""
    # Scaled for the closest zoom, so zooming in doesn't blur.
    size = ":".join(str(round(side * (1 + ZOOM) / 2) * 2) for side in (video.width, video.height))
    filters = (
        f"fps={video.fps},scale={size}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={size},zoompan=z='{snap}':x='(iw-iw/zoom)/2':y='(ih-ih/zoom)/2'"
        f":d=1:s={video.width}x{video.height}:fps={video.fps},"
        "eq=contrast=1.05:saturation=1.12,setsar=1,format=yuv420p"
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
    snaps: list[list[float]] | None = None,
) -> list[Path]:
    """One normalized clip per scene, each exactly as long as asked. `snaps` times the zooms."""
    assert job.script
    logger = for_job(log, job.id)
    scenes = job.script.lines
    video = config.settings.video
    folder = config.output_dir / job.id / "clips"
    folder.mkdir(parents=True, exist_ok=True)

    earlier = [other for other in state.jobs if other.id != job.id and other.clips]
    avoid = {clip for other in earlier[-RECENT_VIDEOS:] for clip in other.clips}
    chosen: dict[int, Clip] = {}

    def scene_file(index: int) -> Path:
        return folder / f"scene_{index:02}.mp4"

    for index, scene in enumerate(scenes):
        if not scene.graphic:
            continue
        colors = GRADIENTS[index % len(GRADIENTS)]
        try:
            render_graphic(
                scene.graphic, scene_file(index), durations[index], colors, style, font_path,
                video, job.id,
            )  # fmt: skip
        except AutopilotError as exc:
            logger.warning("Graphic for scene %d failed, using footage: %s", index, exc)
            scene.graphic = None
    footage = [i for i, scene in enumerate(scenes) if not scene.graphic]

    providers = [name for name, key in PROVIDERS.items() if env(key)]
    if not providers:
        logger.warning("No stock footage key is set")

    def search(queries: Iterable[tuple[int, str]]) -> None:
        """Each provider gets the scenes that the one before it had nothing for."""
        queries = list(queries)
        for provider in list(providers):
            for index, query in queries:
                if index in chosen:
                    continue
                try:
                    clip = find_clip(query, durations[index], avoid, provider, config, job.id)
                except AutopilotError as exc:  # perhaps its limit is used up, so don't keep asking
                    logger.warning("Footage search stopped: %s", exc)
                    providers.remove(provider)
                    break
                if clip:
                    chosen[index] = clip
                    avoid.add(clip.id)

    search((i, scenes[i].broll_query) for i in footage)

    pictures: dict[int, Path] = {}
    if enabled():
        for index in [i for i in footage if i not in chosen]:
            picture = folder / f"illustration_{index:02}.png"
            try:
                pictures[index] = illustrate(scenes[index].broll_query, picture, job.id)
            except AutopilotError as exc:  # perhaps today's allowance is used up
                logger.warning("Illustrations stopped: %s", exc)
                break

    missing = [i for i in footage if i not in chosen and i not in pictures]
    if providers and missing:
        queries = _simpler_queries([scenes[i] for i in missing], config, llm, job.id)
        search(zip(missing, queries, strict=False))

    zooms = [
        snap_zoom(times, video.fps, opening=index == 0)
        for index, times in enumerate(snaps or [[] for _ in scenes])
    ]
    paths, used = [], []
    for index, (scene, seconds) in enumerate(zip(scenes, durations, strict=True)):
        dest = scene_file(index)
        paths.append(dest)
        if scene.graphic:
            continue
        if picture := pictures.get(index):
            run_ffmpeg(
                build_motion_args(picture, dest, seconds, index % 2 == 0, video, zooms[index]),
                job_id=job.id,
            )
            continue
        clip = chosen.get(index)
        if clip:
            cached = config.cache_dir / "broll" / f"{clip.id}.mp4"
            try:
                if not cached.exists():
                    download(clip.url, cached, what=f"Download {clip.id}", job_id=job.id)
                run_ffmpeg(
                    build_normalize_args(cached, dest, seconds, video, zooms[index]), job_id=job.id
                )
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
    job.clips, job.illustrations = used, len(pictures)
    graphics = len(scenes) - len(footage)
    logger.info("Prepared %d scenes: %d graphics, %d clips, %d illustrations",
        len(paths), graphics, len(used), len(pictures),
    )  # fmt: skip
    return paths
