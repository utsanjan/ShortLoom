"""Weekly stats: score recent videos and send a summary.

YouTube gives views, watch time, the views that lasted past the first seconds, and each video's
retention curve, which shows the scene where most viewers left. Instagram gives its own views,
watch time and the share of plays swiped away at once. Both feed `_lessons` in
`scriptwriter.py`, so the next scripts learn from them. The message also says what `tracking`
and `timing` learned: the usual first day on each platform, and the best publish time so far.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Callable, Iterable
from datetime import timedelta
from itertools import pairwise
from statistics import mean
from typing import Any

from autopilot import meta, timing, tracking, youtube
from autopilot.config import Schedule
from autopilot.errors import AutopilotError, ProviderError
from autopilot.models import JobStatus, Performance, VideoJob, VideoStats, now_utc
from autopilot.state import State
from autopilot.telegram import Telegram

log = logging.getLogger(__name__)

WINDOW_DAYS = 28
METRICS = ["views", "engagedViews", "averageViewPercentage", "likes", "shares", "subscribersGained"]
MIN_FOR_ADVICE = 4
MIN_FOR_CURVE = 100  # with fewer views, the retention curve is mostly noise


def fetch_rows(video_ids: list[str]) -> dict[str, dict[str, float]]:
    """Metrics for each video id. Videos without any views yet are absent."""
    from googleapiclient.errors import HttpError

    today = now_utc().date()
    api: Any = youtube.analytics_api()
    try:
        report = (
            api.reports()
            .query(
                ids="channel==MINE",
                startDate=(today - timedelta(days=WINDOW_DAYS)).isoformat(),
                endDate=today.isoformat(),
                metrics=",".join(METRICS),
                dimensions="video",
                filters="video==" + ",".join(video_ids),
            )
            .execute(num_retries=3)
        )
    except HttpError as exc:
        raise ProviderError(f"YouTube Analytics: {exc.reason}") from exc
    return {row[0]: dict(zip(METRICS, row[1:], strict=True)) for row in report.get("rows", [])}


def fetch_curve(api: Any, video_id: str) -> list[tuple[float, float]]:
    """(share of the video, share of viewers still watching) at 100 points along the video."""
    from googleapiclient.errors import HttpError

    today = now_utc().date()
    try:
        report = (
            api.reports()
            .query(
                ids="channel==MINE",
                startDate=(today - timedelta(days=WINDOW_DAYS)).isoformat(),
                endDate=today.isoformat(),
                metrics="audienceWatchRatio",
                dimensions="elapsedVideoTimeRatio",
                filters=f"video=={video_id}",
            )
            .execute(num_retries=3)
        )
    except HttpError as exc:
        raise ProviderError(f"YouTube Analytics: {exc.reason}") from exc
    return sorted((float(row[0]), float(row[1])) for row in report.get("rows", []))


def _watching(curve: list[tuple[float, float]], at: float) -> float:
    if at <= curve[0][0]:
        return curve[0][1]
    for (x0, y0), (x1, y1) in pairwise(curve):
        if at <= x1:
            return y0 + (y1 - y0) * (at - x0) / ((x1 - x0) or 1)
    return curve[-1][1]


def biggest_drop(curve: list[tuple[float, float]], cuts: list[float]) -> tuple[int, float] | None:
    """The scene that lost viewers fastest, and the share of viewers it lost, in percent.

    The opening is left out: `_lessons` already compares openings, and every Short loses most
    people in its first second.
    """
    if not curve or len(cuts) < 3 or cuts[-1] <= 0:
        return None
    total, best = cuts[-1], None
    for index, (start, end) in enumerate(pairwise(cuts)):
        if index == 0:
            continue
        lost = _watching(curve, start / total) - _watching(curve, end / total)
        rate = lost / max(end - start, 0.5)
        if lost > 0 and (best is None or rate > best[2]):
            best = (index, lost, rate)
    return (best[0], round(best[1] * 100, 1)) if best else None


def drops(jobs: Iterable[VideoJob], rows: dict[str, dict[str, float]]) -> dict[str, tuple]:
    """Where each video with enough views lost the most viewers, by job id."""
    found: dict[str, tuple] = {}
    api = None
    for job in jobs:
        video_id = job.youtube.video_id or ""
        if rows.get(video_id, {}).get("views", 0) < MIN_FOR_CURVE or len(job.cuts) < 3:
            continue
        try:
            api = api or youtube.analytics_api()
            if drop := biggest_drop(fetch_curve(api, video_id), job.cuts):
                found[job.id] = drop
        except AutopilotError as exc:
            log.warning("No retention curve for %s: %s", video_id, exc)
    return found


def instagram_rows(state: State, bot: Any, jobs: Iterable[VideoJob]) -> dict[str, dict[str, float]]:
    """Instagram's numbers for each Reel, by job id."""
    found: dict[str, dict[str, float]] = {}
    for job in jobs:
        reel = job.social.get("instagram")
        if not (reel and reel.id):
            continue
        try:
            found[job.id] = meta.instagram_insights(reel.id, job.id)
        except AutopilotError as exc:
            if meta.lacks_permission(exc):
                meta.insights_refused(state, bot)
                return {}
            log.warning("No Instagram numbers for %s: %s", reel.id, exc)
    if found:
        meta.solved(state, "instagram_insights_permission")
    return found


def recent_jobs(state: State) -> list[VideoJob]:
    cutoff = now_utc() - timedelta(days=WINDOW_DAYS)
    return [
        job
        for job in state.with_status(JobStatus.UPLOADED, JobStatus.PUBLISHED)
        if job.youtube.video_id and job.youtube.uploaded_at and job.youtube.uploaded_at >= cutoff
    ]


def _averages(videos: list[VideoStats], key: Callable[[VideoStats], str]) -> dict[str, float]:
    groups: dict[str, list[float]] = defaultdict(list)
    for video in videos:
        if name := key(video):
            groups[name].append(video.score)
    ranked = sorted(groups.items(), key=lambda item: -mean(item[1]))
    return {name: round(mean(scores), 1) for name, scores in ranked}


def score(
    jobs: Iterable[VideoJob],
    rows: dict[str, dict[str, float]],
    instagram: dict[str, dict[str, float]] | None = None,
    drops: dict[str, tuple] | None = None,
) -> Performance:
    videos = []
    for job in jobs:
        row = rows.get(job.youtube.video_id or "", {})
        ig = (instagram or {}).get(job.id, {})
        seconds = job.cuts[-1] if job.cuts else 0
        watch_ms = ig.get("ig_reels_avg_watch_time", 0)
        drop_scene, drop_pct = (drops or {}).get(job.id, (None, 0))
        videos.append(
            VideoStats(
                job_id=job.id,
                video_id=job.youtube.video_id or "",
                title=job.metadata.title if job.metadata else job.topic.title,
                format_id=job.format_id,
                cluster=job.script.cluster if job.script else "",
                views=int(row.get("views", 0)),
                engaged_views=int(row.get("engagedViews", 0)),
                avg_view_pct=round(row.get("averageViewPercentage", 0), 1),
                likes=int(row.get("likes", 0)),
                shares=int(row.get("shares", 0)),
                subs_gained=int(row.get("subscribersGained", 0)),
                seconds=seconds,
                drop_scene=drop_scene,
                drop_pct=drop_pct,
                ig_views=int(ig.get("views", 0)),
                ig_reach=int(ig.get("reach", 0)),
                ig_saves=int(ig.get("saved", 0)),
                ig_shares=int(ig.get("shares", 0)),
                ig_watch_pct=round(watch_ms / 10 / seconds, 1) if seconds else 0,
                ig_skip_rate=ig.get("reels_skip_rate"),
            )
        )
    videos.sort(key=lambda v: v.score, reverse=True)
    return Performance(
        updated_at=now_utc(),
        videos=videos,
        by_format=_averages(videos, lambda v: v.format_id),
        by_cluster=_averages(videos, lambda v: v.cluster),
    )


def suggestion(performance: Performance) -> str:
    videos, formats = performance.videos, list(performance.by_format.items())
    if len(videos) < MIN_FOR_ADVICE:
        return "Too few videos to compare yet. Keep publishing."
    watched = [v.watched for v in videos if v.views or v.ig_views]
    retention = mean(watched) if watched else 0
    if retention < 60:
        return f"Viewers watch {retention:.0f}% on average. Try tighter hooks and shorter scripts."
    if len(formats) > 1 and formats[0][1] > 2 * max(formats[-1][1], 1):
        return f"“{formats[0][0]}” far outperforms “{formats[-1][0]}”. Rework or drop the weak one."
    if performance.by_cluster:
        return f"“{next(iter(performance.by_cluster))}” does best. Send me an idea: on that theme."
    return "Performance is even across formats. Try a bolder opinion next week."


def summary_text(performance: Performance, notes: Iterable[str] = ()) -> str:
    def line(video: VideoStats) -> str:
        text = f"• {video.title}: {video.views:,} views, {video.avg_view_pct:.0f}% watched"
        if video.ig_views:
            text += f"; Instagram {video.ig_views:,} views, {video.ig_watch_pct:.0f}% watched"
        return text

    videos = performance.videos
    parts = [f"📊 Last {WINDOW_DAYS} days: {len(videos)} videos", "\nTop"]
    parts += [line(video) for video in videos[:3]]
    if bottom := videos[3:][-3:]:
        parts += ["\nBottom", *(line(video) for video in bottom)]
    if dropped := [v for v in videos if v.drop_scene is not None]:
        worst = max(dropped, key=lambda v: v.drop_pct)
        parts.append(
            f"\nBiggest drop: {worst.drop_pct:.0f}% of viewers left in scene "
            f"{(worst.drop_scene or 0) + 1} of “{worst.title}”"
        )
    if len(hooked := [v for v in videos if v.stayed is not None]) >= 2:
        best = max(hooked, key=lambda v: v.stayed or 0)
        parts.append(
            f"Strongest opening: {best.stayed:.0f}% stayed past the first seconds of “{best.title}”"
        )
    if shared := [v for v in videos if v.shares + v.ig_shares]:
        top = max(shared, key=lambda v: v.shares + v.ig_shares)
        parts.append(f"Most shared: “{top.title}”, {top.shares + top.ig_shares:,} shares")
    if notes := [note for note in notes if note]:
        parts += ["", *notes]
    parts.append(f"\nBest format: {next(iter(performance.by_format), 'none yet')}")
    parts.append(f"Suggestion: {suggestion(performance)}")
    return "\n".join(parts)


def run_analytics(
    state: State, bot: Telegram, schedule: Schedule | None = None
) -> Performance | None:
    jobs = recent_jobs(state)
    if not jobs:
        log.info("No linked uploads in the last %d days", WINDOW_DAYS)
        bot.send_message(f"📊 No tracked uploads in the last {WINDOW_DAYS} days.")
        return None
    rows = fetch_rows([job.youtube.video_id for job in jobs if job.youtube.video_id])
    state.performance = score(jobs, rows, instagram_rows(state, bot, jobs), drops(jobs, rows))
    state.save_performance()
    notes = [tracking.usual_text(jobs), timing.summary(state, schedule) if schedule else ""]
    bot.send_message(summary_text(state.performance, notes))
    return state.performance
