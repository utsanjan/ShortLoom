"""JSON state on disk. Every write is atomic, so a crash never leaves a half-written file."""

from __future__ import annotations

import json
import os
import tempfile
from datetime import timedelta
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter, ValidationError

from autopilot.errors import AutopilotError
from autopilot.models import (
    BotState,
    Idea,
    JobStatus,
    NewsStory,
    Performance,
    StoryStatus,
    VideoJob,
    now_utc,
)


def write_json_atomic(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    except BaseException:
        Path(temp_name).unlink(missing_ok=True)
        raise


class State:
    def __init__(self, directory: Path, read_only: bool = False):
        self.dir = directory
        self.read_only = read_only  # --dry-run for commands that only react to outside events
        self._jobs: dict[str, VideoJob] = {
            job.id: job for job in self._load("jobs.json", list[VideoJob], [])
        }
        self.used_topics: list[str] = self._load("used_topics.json", list[str], [])
        self.ideas: list[Idea] = self._load("ideas.json", list[Idea], [])
        self.stories: list[NewsStory] = self._load("news.json", list[NewsStory], [])
        self.bot: BotState = self._load("bot.json", BotState, BotState())
        self.performance: Performance = self._load("performance.json", Performance, Performance())

    def _load(self, name: str, kind: Any, default: Any) -> Any:
        path = self.dir / name
        if not path.exists():
            return default
        try:
            return TypeAdapter(kind).validate_json(path.read_bytes())
        except ValidationError as exc:
            raise AutopilotError(f"{path} is corrupt or out of date: {exc}") from exc

    def _save(self, name: str, value: Any) -> None:
        if not self.read_only:
            write_json_atomic(
                self.dir / name, TypeAdapter(type(value)).dump_python(value, mode="json")
            )

    @property
    def jobs(self) -> list[VideoJob]:
        """Oldest first."""
        return sorted(self._jobs.values(), key=lambda job: job.created_at)

    def job(self, job_id: str) -> VideoJob | None:
        return self._jobs.get(job_id)

    def with_status(self, *statuses: JobStatus) -> list[VideoJob]:
        return [job for job in self.jobs if job.status in statuses]

    def save_job(self, job: VideoJob, status: JobStatus | None = None) -> None:
        if status is not None:
            job.status = status
        self._jobs[job.id] = job
        self._save("jobs.json", [item.model_dump(mode="json") for item in self.jobs])

    def add_used_topic(self, title: str) -> None:
        self.used_topics.append(title)
        self._save("used_topics.json", self.used_topics)

    def save_ideas(self) -> None:
        self._save("ideas.json", [idea.model_dump(mode="json") for idea in self.ideas])

    def story(self, story_id: str | None) -> NewsStory | None:
        return next((story for story in self.stories if story.id == story_id), None)

    def stories_with(self, *statuses: StoryStatus) -> list[NewsStory]:
        return [story for story in self.stories if story.status in statuses]

    def save_stories(self) -> None:
        self._save("news.json", [story.model_dump(mode="json") for story in self.stories])

    def compact(self) -> None:
        """Drop bulky details that finished work no longer needs."""
        now = now_utc()
        for job in self.with_status(JobStatus.PUBLISHED, JobStatus.REJECTED):
            if job.words and now - job.created_at > timedelta(days=7):
                job.words = []
                self.save_job(job)
        active = (StoryStatus.READY, StoryStatus.RESOLVING, StoryStatus.WAITING)
        for story in self.stories:
            if story.source_text and story.status not in active:
                if now - story.created_at > timedelta(days=30):
                    story.source_text = ""
                    self.save_stories()

    def save_bot(self) -> None:
        self._save("bot.json", self.bot)

    def save_performance(self) -> None:
        self._save("performance.json", self.performance)
