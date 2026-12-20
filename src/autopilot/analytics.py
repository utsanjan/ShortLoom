"""Weekly stats: score recent videos and send a summary."""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Callable, Iterable
from datetime import timedelta
from statistics import mean
from typing import Any

from autopilot import youtube
from autopilot.errors import ProviderError
from autopilot.models import JobStatus, Performance, VideoJob, VideoStats, now_utc
from autopilot.state import State
from autopilot.telegram import Telegram

log = logging.getLogger(__name__)

WINDOW_DAYS = 28
METRICS = ["views", "averageViewPercentage", "likes", "subscribersGained"]
MIN_FOR_ADVICE = 4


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


def score(jobs: Iterable[VideoJob], rows: dict[str, dict[str, float]]) -> Performance:
    videos = []
    for job in jobs:
        row = rows.get(job.youtube.video_id or "", {})
        videos.append(
            VideoStats(
                job_id=job.id,
                video_id=job.youtube.video_id or "",
                title=job.metadata.title if job.metadata else job.topic.title,
                format_id=job.format_id,
                cluster=job.script.cluster if job.script else "",
                views=int(row.get("views", 0)),
                avg_view_pct=round(row.get("averageViewPercentage", 0), 1),
                likes=int(row.get("likes", 0)),
                subs_gained=int(row.get("subscribersGained", 0)),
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
    retention = (
        mean(v.avg_view_pct for v in videos if v.views) if any(v.views for v in videos) else 0
    )
    if retention < 60:
        return f"Viewers watch {retention:.0f}% on average. Try tighter hooks and shorter scripts."
    if len(formats) > 1 and formats[0][1] > 2 * max(formats[-1][1], 1):
        return f"“{formats[0][0]}” far outperforms “{formats[-1][0]}”. Rework or drop the weak one."
    if performance.by_cluster:
        return f"“{next(iter(performance.by_cluster))}” does best. Send me an idea: on that theme."
    return "Performance is even across formats. Try a bolder opinion next week."


def summary_text(performance: Performance) -> str:
    def line(video: VideoStats) -> str:
        return f"• {video.title}: {video.views:,} views, {video.avg_view_pct:.0f}% watched"

    videos = performance.videos
    parts = [f"📊 Last {WINDOW_DAYS} days: {len(videos)} videos", "\nTop"]
    parts += [line(video) for video in videos[:3]]
    if bottom := videos[3:][-3:]:
        parts += ["\nBottom", *(line(video) for video in bottom)]
    parts.append(f"\nBest format: {next(iter(performance.by_format), 'none yet')}")
    parts.append(f"Suggestion: {suggestion(performance)}")
    return "\n".join(parts)


def run_analytics(state: State, bot: Telegram) -> Performance | None:
    jobs = recent_jobs(state)
    if not jobs:
        log.info("No linked uploads in the last %d days", WINDOW_DAYS)
        bot.send_message(f"📊 No tracked uploads in the last {WINDOW_DAYS} days.")
        return None
    rows = fetch_rows([job.youtube.video_id for job in jobs if job.youtube.video_id])
    state.performance = score(jobs, rows)
    state.save_performance()
    bot.send_message(summary_text(state.performance))
    return state.performance
