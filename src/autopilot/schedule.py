"""Publish slots: local times in config, UTC everywhere else."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from autopilot import timing
from autopilot.config import Config, Schedule
from autopilot.errors import AutopilotError
from autopilot.models import JobStatus, VideoJob
from autopilot.state import State

LEAD = timedelta(minutes=30)  # time YouTube needs to process the upload
HORIZON_DAYS = 90


def taken_slots(state: State) -> list[datetime]:
    jobs = state.with_status(JobStatus.UPLOADED, JobStatus.PUBLISHED)
    return [job.youtube.publish_at for job in jobs if job.youtube.publish_at]


def next_free_slot(
    schedule: Schedule,
    taken: list[datetime],
    now: datetime,
    order: Callable[[date], list[str]] | None = None,
) -> datetime:
    """The first free slot. `order` gives each day's times in the order to try them."""
    zone = ZoneInfo(schedule.timezone)
    used = {slot.astimezone(UTC) for slot in taken}
    per_day = Counter(slot.astimezone(zone).date() for slot in taken)
    today = now.astimezone(zone).date()
    for offset in range(HORIZON_DAYS):
        day = today + timedelta(days=offset)
        if per_day[day] >= schedule.max_videos_per_day:
            continue
        for text in order(day) if order else schedule.publish_slots:
            slot = datetime.combine(day, time.fromisoformat(text), zone).astimezone(UTC)
            if slot >= now + LEAD and slot not in used:
                return slot
    raise AutopilotError(f"No free publish slot in the next {HORIZON_DAYS} days")


def upcoming_slot(state: State, schedule: Schedule, now: datetime) -> datetime:
    """The next free slot, each day's times tried in the order `timing` learned."""
    return next_free_slot(schedule, taken_slots(state), now, timing.ranking(state, schedule))


def publish_time(job: VideoJob, config: Config, state: State, now: datetime) -> datetime:
    """Everything waits for a slot, unless stories are set to go out "soon", as news should."""
    schedule, taken = config.channel.schedule, taken_slots(state)
    if job.topic.source == "story" and config.settings.stories.publish == "soon":
        soon = now + LEAD
        soon = soon.replace(second=0, microsecond=0) + timedelta(minutes=-soon.minute % 5 or 5)
        day = soon.astimezone(ZoneInfo(schedule.timezone)).date()
        same_day = [t for t in taken if t.astimezone(ZoneInfo(schedule.timezone)).date() == day]
        if len(same_day) < schedule.max_videos_per_day:
            return soon
    return upcoming_slot(state, schedule, now)


def local_label(moment: datetime, schedule: Schedule) -> str:
    return moment.astimezone(ZoneInfo(schedule.timezone)).strftime("%a %d %b, %H:%M")
