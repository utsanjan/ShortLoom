"""One moving picture per scene: a graphic, an ink drawing, halftone footage or a line animation."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

import numpy as np
from PIL import Image
from pydantic import BaseModel

from autopilot.config import Config, VideoSettings, VisualStyle, env
from autopilot.effects import ZOOM, snap_zoom
from autopilot.errors import AutopilotError
from autopilot.graphics import plan_graphic, render_graphic
from autopilot.illustrate import FRAMINGS, enabled, illustrate, render_drawing
from autopilot.ink import DOT_PITCH, dots
from autopilot.llm.base import JSONGenerator, load_prompt
from autopilot.models import Scene, VideoJob
from autopilot.motion import HOME, Point, choose_motions, render_motion
from autopilot.render import HOOK_SECONDS
from autopilot.state import State
from autopilot.utils.ffmpeg import COLORS, TO_VIDEO, FFmpegError, read_ffmpeg, run_ffmpeg
from autopilot.utils.logging import for_job
from autopilot.utils.retry import download, request
from autopilot.variety import recent_drawings, repeats

log = logging.getLogger(__name__)

RECENT_VIDEOS = 10
PER_PAGE = 20
# What scenes without a graphic show, in turn. Drawings carry the style, so they come up most.
TURNS = ("drawing", "clip", "drawing", "lines")
DRAWERS = 3  # pictures to ask for at the same time
MIDTONE = 0.34  # where the middle brightness of a clip ends up. Low, so most of it stays black
CLIP_FPS = 15  # halftone footage moves like an animation, and the dots stay calm
HOLDING = (0.75, 0.5, 0.25)  # ink the screen holds back in a clip's first frames, so dots grow
TOP = 1.25  # the highest threshold of a screen. Above 1, so it can hold back solid white as well
MIN_SIDE = 700  # smaller clips look blurry when they fill the frame. Some 720p files have 719
FULL_SIDE = 1060  # the same for 1080p. Anything larger is only a slower download
SEARCH_CACHE_SECONDS = 24 * 3600  # Pixabay's API rules ask for this
# Both are searched for every scene and the more relevant clip wins. Coverr wins a tie, since its
# clips are hand-picked. Its library is small, so its first result often only shares a tag.
PROVIDERS = {"coverr": "COVERR_API_KEY", "pixabay": "PIXABAY_API_KEY"}
SMALL_WORDS = {"a", "an", "and", "at", "for", "in", "of", "on", "the", "to", "with"}


@dataclass(frozen=True)
class Clip:
    id: str  # "<provider>_<id>", also the cache file name
    url: str
    width: int
    height: int
    duration: float
    match: float = 1.0  # the share of the search words that describe it

    @property
    def portrait(self) -> bool:
        return self.height > self.width


class SimplerQueries(BaseModel):
    queries: list[str]


def relevance(query: str, description: str) -> float:
    """The share of the search words found in what describes a clip."""
    wanted = _words(query)
    return len(wanted & _words(description)) / len(wanted) if wanted else 0.0


def relevant(match: float) -> bool:
    return 3 * match >= 2 - 1e-9  # at least two thirds of the search words


def parse_coverr(data: dict, query: str) -> list[Clip]:
    """Clips whose title and description hold two thirds of the search words. Not their tags:
    Coverr tags a food delivery with "police" because a police car is parked behind it."""
    clips = []
    for hit in data.get("hits", []):
        match = relevance(query, f"{hit.get('title') or ''} {hit.get('description') or ''}")
        if not relevant(match):
            continue
        url = (hit.get("urls") or {}).get("mp4_download")
        width, height = hit.get("max_width") or 0, hit.get("max_height") or 0
        # Free keys get premium clips with a watermark. AI clips could pass for real events.
        if hit.get("is_premium") or hit.get("is_ai_generated"):
            continue
        if url and min(width, height) >= MIN_SIDE:
            clips.append(
                Clip(f"coverr_{hit['id']}", url, width, height, float(hit["duration"]), match)
            )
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
    return parse_coverr(response.json(), query)


def _words(text: str) -> set[str]:
    """Lower case, without plurals or small words."""
    return {w.removesuffix("s") for w in re.findall(r"\w+", text.lower())} - SMALL_WORDS


def parse_pixabay(data: dict, query: str) -> list[Clip]:
    """Clips tagged with at least two thirds of the search words.

    Pixabay fills up its results with loose matches, such as a bedroom for "server room".
    """
    clips = []
    for hit in data.get("hits", []):
        if hit.get("isAiGenerated") or hit.get("isLowQuality"):
            continue
        match = relevance(query, hit.get("tags", ""))
        if not relevant(match):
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
                float(hit["duration"]), match,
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
    """The most relevant suitable clip; then portrait ones, then the provider's own order."""
    usable = [c for c in clips if c.id not in avoid and c.duration >= max(seconds, min_seconds)]
    usable.sort(key=lambda c: (-round(c.match, 3), portrait and not c.portrait))
    return usable[0] if usable else None


def find_clip(
    query: str,
    seconds: float,
    avoid: set[str],
    provider: str,
    config: Config,
    job_id: str | None = None,
) -> Clip | None:
    """The most relevant clip from one provider, vertical ones first if preferred."""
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


class Tone(NamedTuple):
    """How to spread one clip's brightness, so dark and bright clips print alike."""

    low: float
    high: float
    gamma: float


def measure_tone(source: Path) -> Tone:
    """From a few small frames of the first seconds."""
    width, height = 90, 160
    raw = read_ffmpeg([
        "-t", "4", "-i", str(source), "-vf",
        f"fps=2,scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},format=gray", "-f", "rawvideo",
    ])  # fmt: skip
    shades = np.frombuffer(raw, np.uint8).astype(np.float32)
    if not len(shades):
        raise FFmpegError("The clip has no readable frames")
    low, high = np.percentile(shades, (2, 98))
    high = max(high, low + 50)
    middle = float(np.clip(np.median((shades - low) / (high - low)), 0.05, 0.95))
    gamma = float(np.clip(np.log(MIDTONE) / np.log(middle), 0.6, 2.2))
    return Tone(float(low), float(high), gamma)


def write_screens(folder: Path, video: VideoSettings) -> Path:
    """The halftone screen, after a few that let less ink through. Returns their name pattern."""
    folder.mkdir(parents=True, exist_ok=True)
    for number, hold in enumerate((*HOLDING, 0)):
        shades = np.minimum(dots(video.width, video.height) + hold, TOP) / TOP * 255
        Image.fromarray(shades.astype(np.uint8)).save(folder / f"screen_{number}.png")
    return folder / "screen_%d.png"


def build_halftone_args(
    source: Path,
    screens: Path,
    dest: Path,
    seconds: float,
    video: VideoSettings,
    tone: Tone,
    snap: str = "1",
    grow: bool = True,
) -> list[str]:
    """Print the clip in black and white: solid shadows and highlights, with dots in between."""
    # Scaled for the closest zoom, so zooming in doesn't blur.
    size = ":".join(str(round(side * (1 + ZOOM) / 2) * 2) for side in (video.width, video.height))
    shade = f"pow(clip((x-{tone.low:.1f})/{tone.high - tone.low:.1f},0,1),{tone.gamma:.3f})"
    hardness = 0.35 * DOT_PITCH * video.width / 1080
    # A little more than 0 to 1, so black stays free of specks and white free of holes.
    ink = (
        f"255*clip((clip(({shade}-0.2)/0.5,0,1)*1.2-0.1-y*{TOP / 255:.6f})*{hardness:.2f}+0.5,0,1)"
    )
    graph = (
        f"[0:v]fps={video.fps},scale={size}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={size},zoompan=z='{snap}':x='(iw-iw/zoom)/2':y='(ih-ih/zoom)/2'"
        f":d=1:s={video.width}x{video.height}:fps={video.fps},fps={CLIP_FPS},format=gray[clip];"
        f"[1:v]format=gray,tpad=stop=-1:stop_mode=clone[screen];[clip][screen]lut2=c0='{ink}',fps={video.fps},"
        f"format=gbrp,{TO_VIDEO}"
    )
    return [
        "-i", str(source), "-framerate", str(CLIP_FPS),
        "-start_number", str(0 if grow else len(HOLDING)), "-i", str(screens),
        "-filter_complex", graph, "-t", f"{seconds:.3f}", "-an",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", *COLORS, str(dest),
    ]  # fmt: skip


def plan_kinds(scenes: list[Scene], can_draw: bool, can_search: bool) -> list[str]:
    """What each scene shows, so that neighbors differ. The payoff gets a drawing if it can."""
    turns = [turn for turn in TURNS if can_draw or turn != "drawing"]
    turns = [turn for turn in turns if can_search or turn != "clip"]
    kinds, count = [], 0
    for scene in scenes:
        kinds.append("graphic" if scene.graphic else turns[count % len(turns)])
        count += not scene.graphic
    if can_draw and len(kinds) > 2 and kinds[-1] in ("clip", "lines"):
        kinds[-1] = "drawing"
        if kinds[-2] == "drawing":
            others = [turn for turn in turns if turn not in ("drawing", kinds[-3])]
            kinds[-2] = (others or ["drawing"])[0]
    return kinds


class Shot(NamedTuple):
    path: Path
    kind: str  # "graphic", "drawing", "clip" or "lines"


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


def gather_shots(
    job: VideoJob,
    durations: list[float],
    style: VisualStyle,
    font_path: Path,
    config: Config,
    state: State,
    llm: JSONGenerator,
    snaps: list[list[float]] | None = None,
) -> list[Shot]:
    """One finished clip per scene, each exactly as long as asked. `snaps` times the zooms."""
    assert job.script
    logger = for_job(log, job.id)
    scenes = job.script.lines
    video = config.settings.video
    folder = config.output_dir / job.id / "clips"
    folder.mkdir(parents=True, exist_ok=True)

    for index, scene in enumerate(scenes):
        if not scene.graphic:
            continue
        try:
            plan_graphic(scene.graphic, durations[index], style, font_path)
        except AutopilotError as exc:
            logger.warning("Graphic for scene %d failed, so it gets a picture: %s", index, exc)
            scene.graphic = None
    providers = [name for name, key in PROVIDERS.items() if env(key)]
    if not providers:
        logger.warning("No stock footage key is set")
    kinds = plan_kinds(scenes, enabled(), bool(providers))
    recent = recent_drawings(state.jobs, job.id)

    def subject(index: int) -> str:
        return scenes[index].visual or scenes[index].broll_query

    # A drawing that repeats a recent video's, or an earlier scene's, shows something else.
    planned: list[str] = []
    for index, kind in enumerate(kinds):
        if kind != "drawing":
            continue
        if not repeats(subject(index), [*recent, *planned]):
            planned.append(subject(index))
            continue
        logger.info("Scene %d would repeat a recent drawing, so it shows something else", index)
        near = {kinds[i] for i in (index - 1, index + 1) if 0 <= i < len(kinds)}
        others = [k for k in ("clip", "lines") if k not in near and (providers or k != "clip")]
        kinds[index] = (others or ["lines"])[0]
    # Same style, different shots. The opening gets the strongest, the rest take turns.
    turn = int(hashlib.sha256(job.id.encode()).hexdigest(), 16)

    earlier = [other for other in state.jobs if other.id != job.id and other.clips]
    avoid = {clip for other in earlier[-RECENT_VIDEOS:] for clip in other.clips}
    chosen: dict[int, Clip] = {}

    def search(queries: Iterable[tuple[int, str]]) -> None:
        """Every provider is asked for each scene, and the most relevant clip wins."""
        for index, query in queries:
            if index in chosen:
                continue
            found = []
            for provider in list(providers):
                try:
                    clip = find_clip(query, durations[index], avoid, provider, config, job.id)
                except AutopilotError as exc:  # perhaps its limit is used up, so don't keep asking
                    logger.warning("Footage search stopped: %s", exc)
                    providers.remove(provider)
                    continue
                if clip:
                    found.append(clip)
            if found:
                best = max(found, key=lambda clip: clip.match)  # the first wins a tie
                chosen[index] = best
                avoid.add(best.id)

    pictures: dict[int, Path] = {}

    def draw(index: int) -> None:
        picture = folder / f"drawing_{index:02}.png"
        framing = FRAMINGS[0 if index == 0 else (turn + index) % len(FRAMINGS)]
        try:
            pictures[index] = illustrate(subject(index), picture, job.id, framing)
        except AutopilotError as exc:  # perhaps today's allowance is used up
            logger.warning("No drawing for scene %d: %s", index, exc)

    def want(kind: str) -> list[int]:
        done = pictures.keys() | chosen.keys()
        return [i for i, planned in enumerate(kinds) if planned == kind and i not in done]

    with ThreadPoolExecutor(DRAWERS) as pool:
        list(pool.map(draw, want("drawing")))
    undrawn = want("drawing")
    search((i, scenes[i].broll_query) for i in [*want("clip"), *undrawn])
    if providers and (missing := want("clip")):
        queries = _simpler_queries([scenes[i] for i in missing], config, llm, job.id)
        search(zip(missing, queries, strict=False))
    if pictures and not undrawn:  # drawing works, so use it where no clip was found
        drawn = [subject(i) for i in pictures]
        fresh = [i for i in want("clip") if not repeats(subject(i), [*recent, *drawn])]
        with ThreadPoolExecutor(DRAWERS) as pool:
            list(pool.map(draw, fresh))

    screens = write_screens(folder, video) if chosen else folder
    motions = choose_motions(scenes)
    used: list[str] = []
    shots: list[Shot] = []
    dot: Point | None = None  # where the last line animation left it

    def use_clip(index: int, dest: Path) -> bool:
        """Make the scene from its clip. False if it has none, or the clip can't be used."""
        if not (clip := chosen.get(index)):
            return False
        cached = config.cache_dir / "broll" / f"{clip.id}.mp4"
        zoom = snap_zoom((snaps or {index: []})[index], video.fps, opening=index == 0)
        try:
            if not cached.exists():
                download(clip.url, cached, what=f"Download {clip.id}", job_id=job.id)
            # The opening has to be there from its first frame.
            args = build_halftone_args(
                cached, screens, dest, durations[index], video, measure_tone(cached), zoom,
                grow=index > 0,
            )  # fmt: skip
            run_ffmpeg(args, job_id=job.id)
        except FFmpegError as exc:
            logger.warning("Clip %s is unusable: %s", clip.id, exc)
            cached.unlink(missing_ok=True)
            return False
        except AutopilotError as exc:
            logger.warning("Clip %s could not be downloaded: %s", clip.id, exc)
            return False
        used.append(clip.id)
        return True

    def make(index: int, dest: Path) -> str:
        """Render one scene, and return what it shows."""
        nonlocal dot
        scene, seconds = scenes[index], durations[index]
        hook_until = HOOK_SECONDS - 0.15 if index == 0 else 0
        was, dot = dot, None
        if scene.graphic:
            try:
                render_graphic(scene.graphic, dest, seconds, style, font_path, video, job.id)
                return "graphic"
            except AutopilotError as exc:
                logger.warning("Graphic for scene %d could not be drawn: %s", index, exc)
                scene.graphic = None
        if picture := pictures.get(index):
            zooms = snaps[index] if snaps else []
            render_drawing(picture, dest, seconds, style, video, zooms, hook_until, index, job.id)
            return "drawing"
        if use_clip(index, dest):
            return "clip"
        replays = index == len(scenes) - 1 and shots and shots[0].kind == "lines"
        dot = render_motion(
            motions[index], dest, seconds, style, video, was,
            HOME if replays else None, hook_until, job.id,
        )  # fmt: skip
        return "lines"

    for index in range(len(scenes)):
        dest = folder / f"scene_{index:02}.mp4"
        shots.append(Shot(dest, make(index, dest)))
    job.clips, job.illustrations = used, sum(shot.kind == "drawing" for shot in shots)
    job.drawings = [subject(i) for i, shot in enumerate(shots) if shot.kind == "drawing"]
    shown = ", ".join(shot.kind for shot in shots)
    logger.info("Prepared %d scenes: %s", len(shots), shown)
    return shots
