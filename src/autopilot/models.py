"""Data model shared by every step of the pipeline."""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator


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
    # How sure Whisper is of it, 0 to 1. Only for checking a voice, so never saved.
    probability: float = Field(1.0, exclude=True)


# Descriptions saved before the owner chose never to label videos as AI still carry this note.
OLD_AI_NOTE = re.compile(r"(AI voice used|Some visuals are AI illustrations)\.[ \t]*\n?")


class VideoMetadata(BaseModel):
    title: str
    description: str
    tags: list[str]
    hashtags: list[str]
    comment: str = ""  # a question posted under the video once it's live

    @field_validator("description")
    @classmethod
    def _no_ai_note(cls, text: str) -> str:
        cleaned = OLD_AI_NOTE.sub("", text)
        return text if cleaned == text else re.sub(r"\n{3,}", "\n\n", cleaned).rstrip()


class YouTubeInfo(BaseModel):
    video_id: str | None = None
    publish_at: datetime | None = None
    uploaded_at: datetime | None = None
    comment_id: str | None = None
    comment_attempts: int = 0
    cover_set: bool = False  # the designed cover is its thumbnail
    cover_attempts: int = 0
    in_playlist: bool = False  # it's in the channel's playlist
    playlist_attempts: int = 0


class Snapshot(BaseModel):
    """A video's numbers on one platform at a set age, so videos are compared at the same age."""

    platform: Literal["youtube", "instagram", "facebook"]
    age: str  # a key of `tracking.AGES`: "3h", "1d" or "7d"
    taken_at: datetime
    views: int = 0
    likes: int = 0
    comments: int = 0
    shares: int | None = None  # Instagram only
    saves: int | None = None  # Instagram only
    reach: int | None = None  # Instagram only: the accounts that saw it
    skip_rate: float | None = None  # Instagram only: % of plays swiped away in the first seconds


class SocialPost(BaseModel):
    """A Reel on Instagram or Facebook, or the teaser in its story."""

    id: str | None = None
    url: str = ""
    posted_at: datetime | None = None
    live_at: datetime | None = None
    attempts: int = 0
    error: str | None = None
    comment_id: str | None = None
    comment_attempts: int = 0
    cover_set: bool = False  # Facebook only: the designed cover is its thumbnail
    cover_attempts: int = 0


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
    voice_note: str = ""  # why the plain voice read it, when the voice with feeling didn't
    voice_warning: str = ""  # my own voice came out unclear, so the video waits for me
    words: list[Word] = []
    cuts: list[float] = []  # scene boundaries in seconds, from 0 to the total length
    clips: list[str] = []  # b-roll ids, e.g. "coverr_123"
    illustrations: int = 0  # how many scenes show an AI picture
    shots: list[str] = []  # what each scene shows: "drawing", "clip", "graphic" or "lines"
    drawings: list[str] = []  # what they showed, so the next videos draw something else
    music: str | None = None
    music_credit: str = ""
    video_path: str | None = None
    artifact_name: str | None = None
    thumbnail_frame_s: float | None = None
    metadata: VideoMetadata | None = None
    youtube: YouTubeInfo = YouTubeInfo()
    social: dict[str, SocialPost] = {}  # "instagram" and "facebook"
    snapshots: list[Snapshot] = []  # its numbers on each platform at set ages (tracking.py)
    takeoff_told: bool = False  # I was told it is doing far better than usual
    telegram_message_id: int | None = None
    progress_message_id: int | None = None  # the message that shows how far along it is
    approved: bool = False
    cancel_requested: bool = False  # I tapped Cancel; upload-due takes it down
    warnings: list[str] = []  # things for me to check before approving
    fix: str = ""  # what I asked to change when I replied to its video; the redo fixes it
    self_fixes: int = 0  # full autopilot remade it this often to clear its warnings
    attempts: int = 0
    error: str | None = None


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
    formats: list[str] = []  # the formats with only_for that suit it, as the picker saw it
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


class Lesson(BaseModel):
    """Something I taught the bot in a message, used by every later video until I undo it."""

    id: str = Field(default_factory=short_id)
    at: datetime = Field(default_factory=now_utc)
    kind: Literal["word", "setting", "note", "topic", "source"]
    said: str  # my message, shortened, so /notes shows where it came from
    word: str = ""  # word: said wrong, and how it should sound
    sound: str = ""
    sampled: bool = False  # the next video run sent me how it sounds now
    setting: str = ""  # setting: one of inbox.TUNABLE, and its new value
    value: float | None = None
    note: str = ""  # note: a standing instruction for scripts and pictures
    idea_id: str = ""  # topic: the idea it added
    story_id: str = ""  # source: the story it added


class BotState(BaseModel):
    offset: int = 0
    paused: bool = False
    auto: bool = False  # choose takes and publish without asking me, warnings and all
    auto_approve: bool = False  # I pick the takes, but finished videos go out without my tap
    awaiting_title_for: str | None = None
    produce_requested: bool = False
    uploads_blocked_until: datetime | None = None
    nudged_at: datetime | None = None  # when I was last reminded that nothing is lined up
    told: list[str] = []  # problems I was already told about, so I hear each only once
    playlists: dict[str, str] = {}  # playlist ids by title, so uploads look each up only once
    music: list[MusicTrack] = []
    lessons: list[Lesson] = []  # what I taught it in messages (inbox.py)

    @property
    def skips_review(self) -> bool:
        """Finished videos go out by themselves; with auto_approve, only those without warnings."""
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
    engaged_views: int = 0  # views that lasted past the first seconds
    avg_view_pct: float = 0
    likes: int = 0
    shares: int = 0
    subs_gained: int = 0
    seconds: float = 0  # how long the video is
    # Where the most viewers left, after the opening: the scene's index, and the share who left.
    drop_scene: int | None = None
    drop_pct: float = 0
    ig_views: int = 0
    ig_reach: int = 0
    ig_saves: int = 0
    ig_shares: int = 0
    ig_watch_pct: float = 0  # average watch time as a share of the video
    ig_skip_rate: float | None = None  # % of Instagram plays swiped away in the first seconds

    @property
    def stayed(self) -> float | None:
        """The share of viewers who stayed past the first seconds, which only the opening decides,
        on YouTube and Instagram together."""
        parts = []
        if self.views and self.engaged_views:
            parts.append((self.views, min(100.0, 100 * self.engaged_views / self.views)))
        if self.ig_views and self.ig_skip_rate is not None:
            parts.append((self.ig_views, 100 - self.ig_skip_rate))
        if not parts:
            return None
        return sum(views * share for views, share in parts) / sum(views for views, _ in parts)

    @property
    def watched(self) -> float:
        """How much of the video people watched, on YouTube and Instagram together."""
        views = self.views + self.ig_views
        if not views:
            return 0
        return (self.views * self.avg_view_pct + self.ig_views * self.ig_watch_pct) / views

    @property
    def score(self) -> float:
        return (self.views * self.avg_view_pct + self.ig_views * self.ig_watch_pct) / 100


class Performance(BaseModel):
    updated_at: datetime | None = None
    videos: list[VideoStats] = []  # best first
    by_format: dict[str, float] = {}
    by_cluster: dict[str, float] = {}
