"""Each video's numbers on every platform at set ages, so videos are compared fairly.

Views keep coming for weeks, so comparing videos of different ages favors the old ones.
`take_snapshots` runs with `upload-due` and saves each platform's counts once a video has been
live for 3 hours, a day and a week (`AGES`). `lift` compares a video with the channel's usual at
the same age: `timing.py` learns the publish time from it, and the story picker learns which
stories spread. When a video gets far more views than usual (`TAKEOFF`), I'm told at once, while
replies to its comments still help it spread.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Sequence
from datetime import datetime, timedelta
from statistics import median
from typing import Any, Literal

from autopilot import meta, youtube
from autopilot.config import Config, env
from autopilot.errors import AutopilotError
from autopilot.models import JobStatus, Snapshot, VideoJob, now_utc
from autopilot.state import State

log = logging.getLogger(__name__)

Platform = Literal["youtube", "instagram", "facebook"]
NAMES = {"youtube": "YouTube", "instagram": "Instagram", "facebook": "Facebook"}
AGES = {"3h": timedelta(hours=3), "1d": timedelta(days=1), "7d": timedelta(days=7)}
SPOKEN = {"3h": "3 hours", "1d": "its first day", "7d": "its first week"}
LATE = 1.5  # a snapshot not taken by 1.5 times its age is skipped: it would flatter the video
NEAR = timedelta(days=45)  # the usual comes from videos this close in time, as the channel grows
MIN_USUAL = 3  # other videos needed before there is a usual
TAKEOFF = 3  # I'm told when a video gets this many times the usual views,
MIN_TAKEOFF = 200  # and at least this many


def live_at(job: VideoJob, platform: str) -> datetime | None:
    """When the video went public on that platform, or None if it isn't there."""
    if platform == "youtube":
        return (job.youtube.publish_at or job.youtube.uploaded_at) if job.youtube.video_id else None
    post = job.social.get(platform)
    return post.live_at if post and post.id else None


def when(job: VideoJob) -> datetime:
    return job.youtube.publish_at or job.youtube.uploaded_at or job.created_at


def snapshot(job: VideoJob, platform: str, age: str) -> Snapshot | None:
    return next((s for s in job.snapshots if s.platform == platform and s.age == age), None)


def due_age(job: VideoJob, platform: str, now: datetime) -> str | None:
    """The age the video has just reached on that platform, if its snapshot is still to take."""
    live = live_at(job, platform)
    if live is None:
        return None
    for age, span in AGES.items():
        if live + span <= now <= live + span * LATE and not snapshot(job, platform, age):
            return age
    return None


def platforms(config: Config) -> list[Platform]:
    """The platforms whose numbers can be read with the keys that are set."""
    found: list[Platform] = ["youtube"] if env("YOUTUBE_REFRESH_TOKEN") else []
    return found + list(meta.platforms(config))


def _read(platform: Platform, jobs: list[VideoJob], state: State, bot: Any) -> dict[str, dict]:
    """Each video's counts on one platform, by job id. A failure skips only what failed."""
    if platform == "youtube":
        ids = {job.youtube.video_id: job.id for job in jobs if job.youtube.video_id}
        try:
            counts = youtube.statistics(list(ids))
        except AutopilotError as exc:
            log.warning("No YouTube numbers this time: %s", exc)
            return {}
        return {ids[video]: numbers for video, numbers in counts.items() if video in ids}
    read = meta.instagram_insights if platform == "instagram" else meta.facebook_numbers
    found: dict[str, dict] = {}
    for job in jobs:
        try:
            found[job.id] = read(job.social[platform].id or "", job.id)
        except AutopilotError as exc:
            if platform == "instagram" and meta.lacks_permission(exc):
                meta.insights_refused(state, bot)
                return found
            log.warning("No %s numbers for %s this time: %s", NAMES[platform], job.id, exc)
    if found and platform == "instagram":
        meta.solved(state, "instagram_insights_permission")
    return found


def _snapshot(platform: Platform, age: str, numbers: dict, now: datetime) -> Snapshot:
    def count(name: str) -> int:
        return int(numbers.get(name) or 0)

    shot = Snapshot(platform=platform, age=age, taken_at=now, views=count("views"),
                    likes=count("likes"), comments=count("comments"))  # fmt: skip
    if platform == "instagram":
        shot.shares, shot.saves, shot.reach = count("shares"), count("saved"), count("reach")
        shot.skip_rate = numbers.get("reels_skip_rate")
    return shot


def usual(jobs: Sequence[VideoJob], job: VideoJob, platform: str, age: str) -> float | None:
    """The median views of the other videos from around the same time, on that platform at that
    age, or None while there are too few of them."""
    views = [
        shot.views
        for other in jobs
        if other.id != job.id
        and abs(when(other) - when(job)) <= NEAR
        and (shot := snapshot(other, platform, age))
    ]
    return median(views) if len(views) >= MIN_USUAL else None


def lift(job: VideoJob, jobs: Sequence[VideoJob], ages: Sequence[str] = ("1d",)) -> float | None:
    """How the video did against the usual, as the log of the ratio, averaged over platforms:
    0 is usual, 0.69 is twice and -0.69 half the usual. In logs, one viral video can't outweigh
    many ordinary ones. It uses the first of `ages` that has a usual."""
    for age in ages:
        found = [
            math.log((1 + shot.views) / (1 + normal))
            for shot in job.snapshots
            if shot.age == age and (normal := usual(jobs, job, shot.platform, age)) is not None
        ]
        if found:
            return sum(found) / len(found)
    return None


def _tell_takeoff(job: VideoJob, shot: Snapshot, jobs: list[VideoJob], state: State, bot: Any):
    """Tell me, once, that a video is doing far better than usual, while replies still help."""
    if job.takeoff_told or shot.age == "7d" or shot.views < MIN_TAKEOFF:
        return
    normal = usual(jobs, job, shot.platform, shot.age)
    if normal is None or shot.views < TAKEOFF * max(normal, 1):
        return
    title = job.metadata.title if job.metadata else job.topic.title
    try:
        bot.send_message(
            f"🚀 “{title}” is taking off on {NAMES[shot.platform]}: {shot.views:,} views in "
            f"{SPOKEN[shot.age]}, {shot.views / max(normal, 1):.0f} times your usual.\n"
            "Reply to its comments while it spreads: replies count as engagement, and a "
            "conversation keeps it in people's feeds."
        )
    except AutopilotError as exc:
        log.warning("Could not send the take-off notice: %s", exc)
        return
    job.takeoff_told = True
    state.save_job(job)


def take_snapshots(config: Config, state: State, bot: Any, now: datetime | None = None) -> int:
    """Save the counts of each video that has just reached an age in `AGES`. Returns how many."""
    now = now or now_utc()
    jobs = [
        job
        for job in state.with_status(JobStatus.UPLOADED, JobStatus.PUBLISHED)
        if not job.cancel_requested
    ]
    taken = 0
    for platform in platforms(config):
        due = {job.id: age for job in jobs if (age := due_age(job, platform, now))}
        if not due:
            continue
        numbers = _read(platform, [job for job in jobs if job.id in due], state, bot)
        for job in jobs:
            if job.id in numbers:
                shot = _snapshot(platform, due[job.id], numbers[job.id], now)
                job.snapshots.append(shot)
                state.save_job(job)
                taken += 1
                _tell_takeoff(job, shot, jobs, state, bot)
    return taken


def usual_text(jobs: Sequence[VideoJob]) -> str:
    """The usual first day on each platform, for the weekly message."""
    parts = []
    for platform in NAMES:
        views = [shot.views for job in jobs if (shot := snapshot(job, platform, "1d"))]
        if len(views) >= MIN_USUAL:
            parts.append(f"{NAMES[platform]} {median(views):,.0f}")
    return f"Usual first day: {', '.join(parts)} views" if parts else ""
