"""Messages I send the bot in my own words: it works out what I mean, and learns it.

A word said wrong, a change to how videos sound, a lasting wish for the scripts and pictures, a
topic, a link to a video like the ones I want or to an article to tell, or a fix for a video in
review. What it learns are `Lesson`s in the bot's encrypted state, so nothing private reaches the
public repo, and every one can be undone. Settings only move within `TUNABLE`, and nothing here
can turn off a safety rule: those are in the code, not in what a message can change.
"""

from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass
from typing import Literal
from urllib.parse import quote

from pydantic import Field

from autopilot.config import Config
from autopilot.errors import AutopilotError
from autopilot.llm.base import JSONGenerator, load_prompt
from autopilot.models import Lesson, NoNulls, VideoJob
from autopilot.web import _get, domain, on_domain

LINK = re.compile(r"https?://[^\s<>]+")
VIDEO_SITES = (
    "youtube.com", "youtu.be", "instagram.com", "tiktok.com", "facebook.com", "fb.watch",
    "x.com", "twitter.com",
)  # fmt: skip
MAX_LESSONS = 100  # the oldest are forgotten after this
SAID = 120  # characters of my message kept with a lesson


@dataclass(frozen=True)
class Tunable:
    section: Literal["audio", "video"]
    field: str
    low: float
    high: float
    about: str  # for the model and for me

    def value(self, config: Config) -> float | bool:
        return getattr(getattr(config.settings, self.section), self.field)

    def clamp(self, value: float, config: Config) -> float | bool:
        if isinstance(self.value(config), bool):
            return value >= 0.5
        return round(min(max(value, self.low), self.high), 2)


# What a message may change, and how far. Past these, the voice stops sounding like me or a
# video stops working, so the limits hold however a message is worded.
TUNABLE = {
    "voice_pitch": Tunable("audio", "voice_pitch", -1, 0, "semitones lower; 0 is as recorded"),
    "voice_speed": Tunable("audio", "voice_speed", 1.0, 1.3, "how fast the voice reads"),
    "voice_shape": Tunable(
        "audio", "voice_shape", 0, 1,
        "1: a brisker hook, a pause before the payoff and a slower ending; 0: one even pace",
    ),
    "voice_polish": Tunable("audio", "voice_polish", 0, 1, "1: clearer on phone speakers"),
    "sound_effects": Tunable("audio", "sound_effects", 0, 1, "1: whooshes, pops and a riser"),
    "effects_volume_db": Tunable("audio", "effects_volume_db", -24, -8, "effects loudness, dB"),
    "music_volume_db": Tunable("audio", "music_volume_db", -30, -12, "music loudness, dB"),
    "max_seconds": Tunable("video", "max_seconds", 30, 60, "the longest a video may be, seconds"),
}  # fmt: skip


class Understood(NoNulls):
    kind: Literal["word", "setting", "note", "topic", "source", "fix", "code", "chat", "unclear"]
    word: str = ""
    sound: str = ""
    setting: str = ""
    value: float | None = None
    text: str = Field("", max_length=400)
    reply: str = Field("", max_length=300)


@dataclass(frozen=True)
class Link:
    url: str
    video: bool  # a video on a social site, rather than an article
    title: str = ""
    about: str = ""  # its description, when the site shows one

    @property
    def seen(self) -> bool:
        return bool(self.title or self.about)


def read_link(url: str) -> Link:
    """What a link shows, as far as a bot may see it. Instagram usually shows nothing."""
    video = on_domain(url, VIDEO_SITES)
    try:
        if on_domain(url, ["youtube.com", "youtu.be"]):
            _, _, body = _get(
                f"https://www.youtube.com/oembed?format=json&url={quote(url, safe='')}"
            )
            data = json.loads(body)
            return Link(url, True, data.get("title", ""), f"by {data.get('author_name', '')}")
        _, _, body = _get(url)
    except (AutopilotError, ValueError):
        return Link(url, video)
    page = body.decode("utf-8", "replace")

    def meta(name: str) -> str:
        found = re.search(
            rf'<meta[^>]+(?:property|name)=["\'](?:og:)?{name}["\'][^>]+content=["\']([^"\']*)',
            page, re.IGNORECASE,
        )  # fmt: skip
        return " ".join(html.unescape(found.group(1)).split()) if found else ""

    title = meta("title")
    if not title and (found := re.search(r"<title[^>]*>([^<]*)", page, re.IGNORECASE)):
        title = " ".join(html.unescape(found.group(1)).split())
    if re.search(r"\b(log ?in|sign up)\b", title, re.IGNORECASE):
        title = ""  # a login wall, not the post
    return Link(url, video, title[:200], meta("description")[:500])


def understand(
    message: str,
    config: Config,
    llm: JSONGenerator,
    link: Link | None = None,
    video: VideoJob | None = None,
    status: str = "",
) -> Understood:
    """What I meant, checked: a setting it may change, a word that was in my message."""
    settings = "\n".join(
        f"  - {name}: now {shown(tune.value(config))}, "
        f"from {tune.low:g} to {tune.high:g}: {tune.about}"
        for name, tune in TUNABLE.items()
    )
    context = ""
    if video is not None:
        title = video.metadata.title if video.metadata else video.topic.title
        context = (
            f"The message is a reply to the video “{title}”, which waits for the owner's review."
        )
    if link is not None:
        shows = f"“{link.title}” {link.about}".strip() if link.seen else "nothing the bot can read"
        context += (
            f"\nThe message has a link to a video on {domain(link.url)}, which shows: {shows}. "
            "If the owner wants a video like it, kind is topic: text names a true story, or "
            "the kind of true story, to tell from what the link shows and what the owner says."
            if link.video
            else f"\nThe message has a link to an article on {domain(link.url)}: {shows}. "
            "If the owner wants a video about it, kind is source."
        )
    if status:
        context += f"\nWhat is going on with the channel right now, for chat:\n{status}"
    prompt = load_prompt(
        config.root, "inbox", niche=config.channel.channel.niche, message=message,
        context=context.strip(), settings=settings,
    )  # fmt: skip

    def check(answer: Understood) -> list[str]:
        problems = []
        if answer.kind == "word":
            if not answer.word or answer.word.lower() not in message.lower():
                problems.append("word must be a word from the message, as written there")
            if not answer.sound or answer.sound.lower() == answer.word.lower():
                problems.append("sound must spell how the word should sound, differently")
        if answer.kind == "setting" and (answer.setting not in TUNABLE or answer.value is None):
            problems.append(f"setting must be one of {', '.join(TUNABLE)}, with a value")
        if answer.kind in ("note", "topic", "fix") and not answer.text.strip():
            problems.append(f"give text for a {answer.kind}")
        if answer.kind == "fix" and video is None:
            problems.append("fix is only for a reply to a video; use note or topic")
        if answer.kind == "source" and (link is None or link.video):
            problems.append("source is only for a link to an article")
        return problems

    return llm.generate_json(prompt, Understood, check=check)


def shown(value: float | bool) -> str:
    return str(int(value)) if isinstance(value, bool) else f"{value:g}"


def with_lessons(config: Config, lessons: list[Lesson]) -> Config:
    """The config as my messages changed it: words respelled, and settings moved within limits."""
    pronounce = dict(config.channel.persona.pronounce)
    changes: dict[str, dict[str, float | bool]] = {"audio": {}, "video": {}}
    for lesson in lessons:
        if lesson.kind == "word":
            pronounce[lesson.word] = lesson.sound
        elif lesson.kind == "setting" and lesson.value is not None and lesson.setting in TUNABLE:
            tune = TUNABLE[lesson.setting]
            changes[tune.section][tune.field] = tune.clamp(lesson.value, config)
    persona = config.channel.persona.model_copy(update={"pronounce": pronounce})
    channel = config.channel.model_copy(update={"persona": persona})
    settings = config.settings.model_copy(
        update={
            section: getattr(config.settings, section).model_copy(update=values)
            for section, values in changes.items()
        }
    )
    return config.model_copy(update={"channel": channel, "settings": settings})


def notes(lessons: list[Lesson]) -> list[str]:
    return [lesson.note for lesson in lessons if lesson.kind == "note"]


def describe(lesson: Lesson) -> str:
    """One line for /notes and for Undo."""
    if lesson.kind == "word":
        return f"🗣 “{lesson.word}” said like “{lesson.sound}”"
    if lesson.kind == "setting":
        value, tune = lesson.value or 0, TUNABLE.get(lesson.setting)
        switch = tune is not None and (tune.low, tune.high) == (0, 1)
        return (
            f"🎚 {lesson.setting}: {('on' if value >= 0.5 else 'off') if switch else f'{value:g}'}"
        )
    if lesson.kind == "note":
        return f"📝 {lesson.note}"
    if lesson.kind == "topic":
        return f"💡 {lesson.note}"
    return f"🔎 {lesson.note}"


def shorten(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= SAID else text[: SAID - 1].rstrip() + "…"
