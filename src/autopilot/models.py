"""Data model shared by every step of the pipeline."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field, model_validator


def now_utc() -> datetime:
    return datetime.now(UTC)


def short_id() -> str:
    return uuid.uuid4().hex[:8]


class JobStatus(StrEnum):
    IDEA = "IDEA"
    SCRIPTED = "SCRIPTED"
    VOICED = "VOICED"
    RENDERED = "RENDERED"
    IN_REVIEW = "IN_REVIEW"
    APPROVED = "APPROVED"
    UPLOADED = "UPLOADED"
    PUBLISHED = "PUBLISHED"
    REJECTED = "REJECTED"
    FAILED = "FAILED"
    REGENERATE = "REGENERATE"


class Topic(BaseModel):
    title: str
    angle: str = ""
    source: Literal["inbox", "generated", "analytics", "story"] = "generated"
    source_idea_id: str | None = None
    story_id: str | None = None


class NoNulls(BaseModel):
    """Models often write null for an empty field."""

    @model_validator(mode="before")
    @classmethod
    def _drop_nulls(cls, data: object) -> object:
        return {k: v for k, v in data.items() if v is not None} if isinstance(data, dict) else data


class GraphicItem(NoNulls):
    label: str
    detail: str = ""


class Graphic(NoNulls):
    """An animated graphic that replaces the footage in one scene."""

    kind: Literal["number", "compare", "list", "timeline", "quote"]
    title: str = ""
    value: str = ""  # the number or the quote
    items: list[GraphicItem] = []

    @property
    def text(self) -> str:
        parts = [self.title, self.value, *(f"{i.label}: {i.detail}" for i in self.items)]
        return ". ".join(part.strip(" :") for part in parts if part.strip(" :"))


class Scene(BaseModel):
    text: str
    broll_query: str
    visual: str = ""  # what an illustration of this scene shows
    motion: str = ""  # the line drawing that fits, from motion.py
    label: str | None = None  # short on-screen text, e.g. "1" or "MYTH"
    graphic: Graphic | None = None
    duration_hint: float = 0


class Script(BaseModel):
    hook: str
    lines: list[Scene]
    cta: str
    cluster: str = ""  # broad theme, used to group performance stats
    doubts: list[str] = []  # what the fact check couldn't confirm

    @property
    def segments(self) -> list[str]:
        """What is spoken, in order: one entry per scene, then the CTA."""
        return [*(scene.text for scene in self.lines), self.cta]

    @property
    def full_text(self) -> str:
        return " ".join(self.segments)

    @property
    def word_count(self) -> int:
        return len(self.full_text.split())


class Word(BaseModel):
    word: str
    start: float
    end: float


class VideoMetadata(BaseModel):
    title: str
    description: str
    tags: list[str]
    hashtags: list[str]


class YouTubeInfo(BaseModel):
    video_id: str | None = None
    publish_at: datetime | None = None
    uploaded_at: datetime | None = None


class SocialPost(BaseModel):
    """A Reel on Instagram or Facebook."""

    id: str | None = None
    url: str = ""
    posted_at: datetime | None = None
    live_at: datetime | None = None
    attempts: int = 0
    error: str | None = None


class VideoJob(BaseModel):
    id: str = Field(default_factory=short_id)
    created_at: datetime = Field(default_factory=now_utc)
    status: JobStatus = JobStatus.IDEA
    format_id: str
    style_id: str
    topic: Topic
    script: Script | None = None
    voice_mode: Literal["ai", "own"] = "ai"
    voice_file_id: str | None = None  # Telegram id of my own recording
    voice_requested: bool = False
    voice_path: str | None = None  # paths are relative to the repo root
    words: list[Word] = []
    cuts: list[float] = []  # scene boundaries in seconds, from 0 to the total length
    clips: list[str] = []  # b-roll ids, e.g. "coverr_123"
    illustrations: int = 0  # how many scenes show an AI picture
    drawings: list[str] = []  # what they showed, so the next videos draw something else
    music: str | None = None
    music_credit: str = ""
    video_path: str | None = None
    artifact_name: str | None = None
    thumbnail_frame_s: float | None = None
    metadata: VideoMetadata | None = None
    youtube: YouTubeInfo = YouTubeInfo()
    social: dict[str, SocialPost] = {}  # "instagram" and "facebook"
    telegram_message_id: int | None = None
    progress_message_id: int | None = None  # the message that shows how far along it is
    approved: bool = False
    cancel_requested: bool = False  # I tapped Cancel; upload-due takes it down
    warnings: list[str] = []  # things for me to check before approving
    attempts: int = 0
    error: str | None = None

    @property
    def synthetic(self) -> bool:
        """YouTube has to be told when the voice or the visuals are AI."""
        return self.voice_mode == "ai" or self.illustrations > 0


class Idea(BaseModel):
    id: str = Field(default_factory=short_id)
    text: str
    created_at: datetime = Field(default_factory=now_utc)
    status: Literal["new", "used", "skipped"] = "new"


class StoryItem(BaseModel):
    """One headline or article from one source."""

    source: str
    title: str
    url: str
    summary: str = ""
    published: datetime | None = None  # None: an article that doesn't get old


class StoryStatus(StrEnum):
    NEEDS_SOURCE = "NEEDS_SOURCE"  # no original source found; waiting for me
    RESOLVING = "RESOLVING"  # I chose a source; the next run reads it
    WAITING = "WAITING"  # waiting for me to pick a take
    READY = "READY"  # I picked a take; the next run makes the video
    USED = "USED"
    SKIPPED = "SKIPPED"
    EXPIRED = "EXPIRED"


class Story(BaseModel):
    id: str = Field(default_factory=short_id)
    created_at: datetime = Field(default_factory=now_utc)
    status: StoryStatus = StoryStatus.NEEDS_SOURCE
    headline: str
    why: str = ""
    items: list[StoryItem]
    source_url: str | None = None
    publisher: str = ""
    source_text: str = ""
    summary: str = ""
    takes: list[str] = []
    take: str = ""  # the one I chose, or my own
    message_id: int | None = None


class MusicTrack(BaseModel):
    file_id: str
    unique_id: str
    title: str


class BotState(BaseModel):
    offset: int = 0
    paused: bool = False
    auto: bool = False  # choose takes and publish without asking me
    auto_approve: bool = False  # I pick the takes, but finished videos go out without my tap
    awaiting_title_for: str | None = None
    produce_requested: bool = False
    uploads_blocked_until: datetime | None = None
    nudged_at: datetime | None = None  # when I was last reminded that nothing is lined up
    music: list[MusicTrack] = []

    @property
    def skips_review(self) -> bool:
        """Finished videos go out without my tap, unless they carry a warning."""
        return self.auto or self.auto_approve

    @property
    def auto_mode(self) -> str:
        return "on" if self.auto else "approve" if self.auto_approve else "off"


class VideoStats(BaseModel):
    job_id: str
    video_id: str
    title: str
    format_id: str
    cluster: str = ""
    views: int = 0
    avg_view_pct: float = 0
    likes: int = 0
    subs_gained: int = 0

    @property
    def score(self) -> float:
        return self.views * self.avg_view_pct / 100


class Performance(BaseModel):
    updated_at: datetime | None = None
    videos: list[VideoStats] = []  # best first
    by_format: dict[str, float] = {}
    by_cluster: dict[str, float] = {}
