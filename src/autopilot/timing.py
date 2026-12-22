"""Learn which publish time reaches the most people, by trying them.

`publish_slots` lists the times ShortLoom may publish at. When it lists more of them than
`max_videos_per_day`, ShortLoom learns which work best, from each video's views after its first
day on every platform (`tracking`). A video's reach depends mostly on its story and on how big
the channel was that week, so `effects` compares videos only with others from the same week on
the same platform: each platform and week gets its own level, each time one effect shared by
all platforms, fitted together by least squares. Comparing each video with a plain "usual"
would not do: as the best time gets more of the days, the usual becomes that time, and its lead
melts away. Priors keep the fit calm: `SPREAD` expects times to differ by about a third, a
video counts as four times its week's middle at most (`CAP`), and a video weighs as one however
many platforms it is on, since its story is the same on all of them.

Thompson sampling then picks each day's time: it draws how good every time might be, as far as
the fit allows, and takes the best draw. So it mostly uses the best time so far, still tries
the others now and then, and tries them less as it grows sure. Each day's draw is seeded with
its date, so every run, message and button agrees on it until new numbers come in.
"""

from __future__ import annotations

import math
import random
from collections import defaultdict
from collections.abc import Callable
from datetime import date
from statistics import mean, median
from typing import NamedTuple
from zoneinfo import ZoneInfo

import numpy as np

from autopilot.config import Schedule
from autopilot.models import JobStatus, VideoJob
from autopilot.state import State

AGE = "1d"  # the snapshot that judges a time: its first day, while the time still matters
SPREAD = 0.3  # how far apart publish times are expected to be, in log reach: about 35%
LEVEL = 3.0  # a platform's week can be anywhere: its level has almost no prior
NOISE = 1.0  # how far a video strays from its week whatever its time, until it is measured
NOISE_RANGE = (0.5, 1.5)
MIN_FOR_NOISE = 8  # comparisons within weeks before the noise is measured
CAP = math.log(4)  # a video counts as four times its week's middle at most, or a quarter
MIN_SHOWN = 5  # videos at each of two times before the weekly message names the best
DRAWS = 2000


class Row(NamedTuple):
    platform: str
    week: int
    slot: str
    views: float  # log(1 + views)
    weight: float


class Fit(NamedTuple):
    mean: np.ndarray  # each time's effect, as log reach against your times on average
    cov: np.ndarray
    videos: dict[str, int]  # how many videos each time was measured with


def learns(schedule: Schedule) -> bool:
    return len(schedule.publish_slots) > schedule.max_videos_per_day


def slot_of(job: VideoJob, schedule: Schedule) -> str | None:
    """The publish time a video went out at, if it is one of `publish_slots`."""
    if not job.youtube.publish_at:
        return None
    local = job.youtube.publish_at.astimezone(ZoneInfo(schedule.timezone)).strftime("%H:%M")
    return local if local in schedule.publish_slots else None


def _rows(state: State, schedule: Schedule) -> list[Row]:
    zone, rows = ZoneInfo(schedule.timezone), []
    for job in state.with_status(JobStatus.UPLOADED, JobStatus.PUBLISHED):
        slot = slot_of(job, schedule)
        shots = [shot for shot in job.snapshots if shot.age == AGE]
        if slot and shots and job.youtube.publish_at:
            week = job.youtube.publish_at.astimezone(zone).date().toordinal() // 7
            weight = 1 / len(shots)
            rows += [Row(s.platform, week, slot, math.log1p(s.views), weight) for s in shots]
    groups = defaultdict(list)
    for row in rows:
        groups[row.platform, row.week].append(row.views)
    capped = []
    for row in rows:
        middle = median(groups[row.platform, row.week])
        capped.append(row._replace(views=min(max(row.views, middle - CAP), middle + CAP)))
    return capped


def _noise(rows: list[Row]) -> float:
    """How far videos of the same week and platform differ, pooled."""
    groups = defaultdict(list)
    for row in rows:
        groups[row.platform, row.week].append(row.views)
    free = sum(len(values) - 1 for values in groups.values())
    if free < MIN_FOR_NOISE:
        return NOISE
    spread = sum((v - mean(values)) ** 2 for values in groups.values() for v in values)
    return min(NOISE_RANGE[1], max(NOISE_RANGE[0], math.sqrt(spread / free)))


def effects(state: State, schedule: Schedule) -> Fit:
    """How much each time adds to a video's first day, and how sure that is."""
    slots, rows = schedule.publish_slots, _rows(state, schedule)
    videos = {slot: sum(r.weight for r in rows if r.slot == slot) for slot in slots}
    videos = {slot: round(count) for slot, count in videos.items()}
    if not rows:
        return Fit(np.zeros(len(slots)), np.eye(len(slots)) * SPREAD**2, videos)
    groups = sorted({(row.platform, row.week) for row in rows})
    column = {group: n for n, group in enumerate(groups)}
    column |= {slot: len(groups) + n for n, slot in enumerate(slots)}
    centers = {
        platform: mean(r.views for r in rows if r.platform == platform)
        for platform in {r.platform for r in rows}
    }
    design = np.zeros((len(rows), len(column)))
    for n, row in enumerate(rows):
        design[n, column[row.platform, row.week]] = design[n, column[row.slot]] = 1
    seen = np.array([row.views - centers[row.platform] for row in rows])
    weighted = design.T * np.array([row.weight for row in rows]) / _noise(rows) ** 2
    prior = [1 / LEVEL**2] * len(groups) + [1 / SPREAD**2] * len(slots)
    cov = np.linalg.inv(weighted @ design + np.diag(prior))
    found = cov @ (weighted @ seen)
    return Fit(found[len(groups) :], cov[len(groups) :, len(groups) :], videos)


def _root(fit: Fit) -> np.ndarray:
    return np.linalg.cholesky(fit.cov + 1e-12 * np.eye(len(fit.mean)))


def ranking(state: State, schedule: Schedule) -> Callable[[date], list[str]] | None:
    """The order to try each day's times in, or None when there is nothing to choose."""
    if not learns(schedule):
        return None
    fit = effects(state, schedule)
    root, slots = _root(fit), schedule.publish_slots

    def order(day: date) -> list[str]:
        draw = random.Random(day.isoformat())
        sample = fit.mean + root @ np.array([draw.gauss(0, 1) for _ in slots])
        return [slot for _, slot in sorted(zip(-sample, slots, strict=True))]

    return order


def chances(fit: Fit, slots: list[str]) -> dict[str, float]:
    """How likely each time is to be the best, which is also how often it gets used."""
    draws = fit.mean + np.random.default_rng(0).standard_normal((DRAWS, len(slots))) @ _root(fit).T
    wins = np.bincount(draws.argmax(axis=1), minlength=len(slots))
    return {slot: wins[n] / DRAWS for n, slot in enumerate(slots)}


def summary(state: State, schedule: Schedule) -> str:
    """The weekly message's line on publish times."""
    if not learns(schedule):
        return ""
    slots, fit = schedule.publish_slots, effects(state, schedule)
    if sum(fit.videos[slot] >= MIN_SHOWN for slot in slots) < 2:
        measured = sum(fit.videos.values())
        return (
            f"⏰ Trying the publish times {', '.join(slots)}. {measured} "
            f"{'video' if measured == 1 else 'videos'} measured so far, too few to tell."
        )
    odds = chances(fit, slots)
    best = max(slots, key=lambda slot: odds[slot])
    gain = math.exp(fit.mean[slots.index(best)]) - 1
    rest = "the other time gets" if len(slots) == 2 else "the other times share"
    days = (
        "almost every day"
        if odds[best] > 0.95
        else f"about {odds[best]:.0%} of the days, and {rest} the rest until it is sure"
    )
    return (
        f"⏰ Best publish time so far: {best}, reaching {abs(gain):.0%} "
        f"{'more' if gain >= 0 else 'fewer'} people in a video's first day than your times on "
        f"average ({fit.videos[best]} videos). It gets {days}."
    )
