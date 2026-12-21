"""Telegram review: send previews, read my button presses, and collect ideas."""

from __future__ import annotations

import logging
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from autopilot.config import Config
from autopilot.metadata import MAX_TITLE
from autopilot.models import (
    Idea,
    JobStatus,
    MusicTrack,
    Story,
    StoryStatus,
    VideoJob,
    now_utc,
)
from autopilot.render import build_shrink_args
from autopilot.schedule import local_label, publish_time
from autopilot.state import State
from autopilot.stories import article_to_use
from autopilot.telegram import MAX_UPLOAD, Buttons, Telegram
from autopilot.utils.ffmpeg import run_ffmpeg
from autopilot.utils.logging import redact

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
MAX_TELEGRAM_DOWNLOAD = 20_000_000
YOUTUBE_LINK = re.compile(
    r"(?:youtube\.com/(?:shorts/|watch\?(?:\S*&)?v=)|youtu\.be/)([\w-]{11})(?![\w-])"
)

Kind = Literal[
    "approve", "regen", "title", "reject",
    "command", "idea", "voice", "music", "video_link", "text",
    "take", "skipstory", "usearticle", "auto",
]  # fmt: skip
BUTTON_KINDS = ("approve", "regen", "title", "reject")
STORY_KINDS = ("take", "skipstory", "usearticle")


@dataclass(frozen=True)
class Action:
    kind: Kind
    value: str = ""  # job id, command name, text or file id
    callback_id: str = ""
    extra: str = ""
    unique_id: str = ""
    reply_to: int | None = None  # the message I replied to


def review_buttons(job_id: str) -> Buttons:
    return [
        [("✅ Approve", f"approve:{job_id}"), ("🔁 Regenerate", f"regen:{job_id}")],
        [("✏️ Edit title", f"title:{job_id}"), ("❌ Reject", f"reject:{job_id}")],
    ]


def parse_update(update: dict, chat_id: str) -> Action | None:
    """Turn a Telegram update into an action. Anything not from my chat is ignored."""
    if query := update.get("callback_query"):
        chat = (query.get("message") or {}).get("chat") or {}
        kind, _, job_id = query.get("data", "").partition(":")
        if str(chat.get("id")) != str(chat_id) or kind not in (*BUTTON_KINDS, *STORY_KINDS, "auto"):
            return None
        return Action(kind, job_id, callback_id=query["id"])  # type: ignore[arg-type]

    message = update.get("message") or {}
    if str((message.get("chat") or {}).get("id")) != str(chat_id):
        return None
    if voice := message.get("voice"):
        return Action("voice", voice["file_id"])
    if audio := message.get("audio"):
        too_big = audio.get("file_size", 0) > MAX_TELEGRAM_DOWNLOAD
        title = audio.get("title") or audio.get("file_name") or "track"
        return Action(
            "music", "" if too_big else audio["file_id"], extra=title,
            unique_id=audio["file_unique_id"],
        )  # fmt: skip
    text = (message.get("text") or "").strip()
    if not text:
        return None
    if text.startswith("/"):
        name, *rest = text[1:].split() or [""]
        return Action("command", name.split("@")[0].lower(), extra=" ".join(rest).lower())
    if match := re.match(r"idea\s*:\s*(.*)", text, re.IGNORECASE | re.DOTALL):
        return Action("idea", match.group(1).strip())
    if match := YOUTUBE_LINK.search(text):
        return Action("video_link", match.group(1))
    reply_to = (message.get("reply_to_message") or {}).get("message_id")
    return Action("text", text, reply_to=reply_to)


def record_failure(job: VideoJob, exc: Exception, state: State, bot: Telegram | None) -> None:
    """Count a failed attempt. After the third, give up and tell me."""
    job.attempts += 1
    job.error = redact(str(exc)).splitlines()[0][:300] if str(exc) else type(exc).__name__
    if job.attempts < MAX_ATTEMPTS:
        state.save_job(job)
        return
    state.save_job(job, JobStatus.FAILED)
    if bot:
        bot.send_message(f"⚠️ Job {job.id} (“{job.topic.title}”) failed: {job.error}")


def send_for_review(
    job: VideoJob, video: Path, config: Config, state: State, bot: Telegram, auto: bool = False
) -> None:
    """Send the finished video. With `auto`, it's only a notice: it goes out without a tap."""
    assert job.script and job.metadata
    preview = shrink_for_telegram(video, job)
    slot = publish_time(job, config, state, now_utc())
    caption = (
        f"{job.metadata.title}\n\n"
        f"Format: {job.format_id}\n"
        f"{'🤖 Going live by itself' if auto else 'If approved now, live'}: "
        f"{local_label(slot, config.channel.schedule)}"
    )
    notes = [f"📝 {job.topic.title}", job.script.full_text]
    if story := state.story(job.topic.story_id):
        notes.append(f"Check it against {story.publisher}: {story.source_url}")
    notes += [f"⚠️ {warning}" for warning in job.warnings]
    if state.bot.auto and not auto:
        notes.append("🤖 Automatic mode is on, but this one waits for you because of the warning.")
    bot.send_message("\n\n".join(notes))
    job.telegram_message_id = bot.send_video(
        preview, caption, None if auto else review_buttons(job.id)
    )


def shrink_for_telegram(video: Path, job: VideoJob) -> Path:
    if video.stat().st_size <= MAX_UPLOAD:
        return video
    small = video.with_name(f"{video.stem}_small.mp4")
    run_ffmpeg(build_shrink_args(video, small, job.cuts[-1], MAX_UPLOAD), job_id=job.id)
    return small


class ReviewBot:
    def __init__(self, config: Config, state: State, bot: Telegram):
        self.config = config
        self.state = state
        self.bot = bot

    def poll(self) -> int:
        """Handle everything that arrived since the last run."""
        updates = self.bot.get_updates(self.state.bot.offset)
        for update in updates:
            action = parse_update(update, self.bot.chat_id)
            try:
                if action:
                    self.apply(action)
            except Exception:
                # Skip it, or the same update would break every later run.
                log.exception("Could not handle a Telegram update")
            self.state.bot.offset = update["update_id"] + 1
            self.state.save_bot()
        log.info("Handled %d Telegram updates", len(updates))
        return len(updates)

    def apply(self, action: Action) -> None:
        if action.kind in BUTTON_KINDS:
            self._button(action)
        elif action.kind in STORY_KINDS:
            self._story_button(action)
        elif action.kind == "command":
            self._command(action.value, action.extra)
        else:
            getattr(self, f"_{action.kind}")(action)

    # Buttons

    def _button(self, action: Action) -> None:
        job = self.state.job(action.value)
        if job is None or job.status != JobStatus.IN_REVIEW:
            status = job.status if job else "unknown"
            self.bot.answer_callback(action.callback_id, f"No longer in review ({status})")
            # The relay already showed the tap as done, so say what really happened.
            self.bot.send_message(f"That video is no longer waiting for review ({status}).")
            return
        title = job.metadata.title if job.metadata else job.topic.title
        if action.kind == "title":
            self.state.bot.awaiting_title_for = job.id
            self.state.save_bot()
            self.bot.answer_callback(action.callback_id, "Send the new title")
            self.bot.send_message(
                f"Send me the new title for “{title}” (up to {MAX_TITLE} characters)."
            )
            return
        if action.kind == "approve":
            job.approved, job.attempts, job.error = True, 0, None
            status, reply = JobStatus.APPROVED, f"✅ Approved: {title}"
        elif action.kind == "regen":
            status = JobStatus.REGENERATE
            reply = f"🔁 The next run will redo this in a different format: {title}"
        else:
            status, reply = JobStatus.REJECTED, f"❌ Rejected: {title}"
        self.state.save_job(job, status)
        if self.state.bot.awaiting_title_for == job.id:
            self.state.bot.awaiting_title_for = None
        self.bot.answer_callback(action.callback_id, reply)
        if job.telegram_message_id:
            self.bot.set_buttons(job.telegram_message_id, None)
        self.bot.send_message(reply)

    def _auto(self, action: Action) -> None:
        """The button under /auto."""
        self.bot.answer_callback(action.callback_id, f"Automatic mode: {action.value}")
        self._set_auto(action.value)

    def _set_auto(self, choice: str) -> None:
        bot_state = self.state.bot
        if choice in ("on", "off"):
            bot_state.auto = choice == "on"
            self.state.save_bot()
        limit = self.config.channel.schedule.max_videos_per_day
        if bot_state.auto:
            text = (
                f"🤖 Automatic mode is ON. I pick the stories and takes, and publish up to {limit} "
                "a day without asking. You still get each video here. One with a ⚠️ warning "
                "waits for your tap, and so do videos you were already sent."
            )
            if bot_state.paused:
                text += "\n⏸ Everything is paused, so nothing happens until /resume."
            button = ("✋ Turn off", "auto:off")
        else:
            text = (
                "✋ Automatic mode is OFF. New videos wait for your approval. "
                "Ones already approved or scheduled still go out."
            )
            button = ("🤖 Turn on", "auto:on")
        self.bot.send_message(text, [[button]])

    # Stories

    def _story_button(self, action: Action) -> None:
        story_id, _, number = action.value.partition(":")
        story = self.state.story(story_id)
        if story is None or story.status not in (StoryStatus.WAITING, StoryStatus.NEEDS_SOURCE):
            self.bot.answer_callback(action.callback_id, "That story is closed")
            self.bot.send_message("That story is already closed, so the tap changed nothing.")
            return
        if action.kind == "skipstory":
            self._close_card(story, StoryStatus.SKIPPED)
            self.bot.answer_callback(action.callback_id, "Skipped")
        elif action.kind == "take":
            if not (number.isdigit() and 1 <= int(number) <= len(story.takes)):
                return
            self.bot.answer_callback(action.callback_id, f"Take {number}")
            self._choose_take(story, story.takes[int(number) - 1])
        elif item := article_to_use(story, self.config.settings.stories.avoid_domains):
            self.bot.answer_callback(action.callback_id, "Using the article")
            self._use_source(story, item.url, item.source)

    def _close_card(self, story: Story, status: StoryStatus) -> None:
        story.status = status
        self.state.save_stories()
        if story.message_id:
            self.bot.set_buttons(story.message_id, None)

    def _request_run(self) -> None:
        if not self.state.bot.paused:
            self.state.bot.produce_requested = True
            self.state.save_bot()

    def _choose_take(self, story: Story, take: str) -> None:
        story.take = take
        self._close_card(story, StoryStatus.READY)
        self._request_run()
        self.bot.send_message(f"🎬 Next up: {story.headline}\nYour take: {take}")

    def _use_source(self, story: Story, url: str, publisher: str = "") -> None:
        story.source_url, story.publisher = url, publisher
        self._close_card(story, StoryStatus.RESOLVING)
        self._request_run()
        self.bot.send_message(f"🔎 I'll read that and send you takes for: {story.headline}")

    def _story_reply(self, story: Story, text: str) -> None:
        if link := re.search(r"https?://[^\s<>]+", text):
            self._use_source(story, link.group(0))
        elif story.status == StoryStatus.NEEDS_SOURCE:
            self.bot.send_message("I need a source first. Reply to the story with a link to one.")
        elif len(text.split()) < 3:
            self.bot.send_message("Give me a full sentence, so the script can use it.")
        else:
            self._choose_take(story, " ".join(text.split()))

    # Messages

    def _text(self, action: Action) -> None:
        for story in self.state.stories_with(StoryStatus.WAITING, StoryStatus.NEEDS_SOURCE):
            if action.reply_to and story.message_id == action.reply_to:
                self._story_reply(story, action.value)
                return
        job = self.state.job(self.state.bot.awaiting_title_for or "")
        if job is None or job.metadata is None or job.status != JobStatus.IN_REVIEW:
            self.state.bot.awaiting_title_for = None
            self.bot.send_message(
                "I didn't understand that. Start a message with “idea:” to save a topic, "
                "reply to a story card, or use /status, /auto, /pause, /resume or /next."
            )
            return
        title = " ".join(action.value.split())
        if len(title) > MAX_TITLE or re.search(r"[<>]", title):
            self.bot.send_message(
                f"That title has {len(title)} characters. Use at most {MAX_TITLE}, without < or >."
            )
            return
        job.metadata.title = title
        self.state.bot.awaiting_title_for = None
        self.state.save_job(job)
        self.bot.send_message(
            f"✏️ New title: {title}\nApprove it here, or on the video above.",
            review_buttons(job.id),
        )

    def _idea(self, action: Action) -> None:
        if not action.value:
            self.bot.send_message("That idea was empty. Try “idea: why lists aren't arrays”.")
            return
        self.state.ideas.append(Idea(text=action.value))
        self.state.save_ideas()
        waiting = sum(idea.status == "new" for idea in self.state.ideas)
        self.bot.send_message(f"💡 Saved. Ideas waiting: {waiting}.")

    def _voice(self, action: Action) -> None:
        waiting = [
            job
            for job in self.state.with_status(JobStatus.SCRIPTED)
            if job.voice_mode == "own" and not job.voice_file_id
        ]
        if not waiting:
            self.bot.send_message("No video is waiting for your voice right now.")
            return
        waiting[0].voice_file_id = action.value
        self.state.save_job(waiting[0])
        self.bot.send_message(f"🎙 Got it. I'll use this for “{waiting[0].topic.title}”.")

    def _music(self, action: Action) -> None:
        if not action.value:
            self.bot.send_message("That track is over 20 MB, the most a bot can download.")
            return
        library = self.state.bot.music
        if all(track.unique_id != action.unique_id for track in library):
            library.append(
                MusicTrack(file_id=action.value, unique_id=action.unique_id, title=action.extra)
            )
            self.state.save_bot()
        self.bot.send_message(f"🎵 Music library: {len(library)} tracks.")

    def _video_link(self, action: Action) -> None:
        """In manual mode, my link tells the pipeline which video to fetch stats for."""
        if any(job.youtube.video_id == action.value for job in self.state.jobs):
            self.bot.send_message("I already have that link.")
            return
        unlinked = [
            job
            for job in self.state.with_status(JobStatus.UPLOADED, JobStatus.PUBLISHED)
            if not job.youtube.video_id
        ]
        if not unlinked:
            self.bot.send_message("No uploaded video is missing a link.")
            return
        job = unlinked[0]
        job.youtube.video_id = action.value
        self.state.save_job(job)
        title = job.metadata.title if job.metadata else job.topic.title
        self.bot.send_message(f"🔗 Linked to “{title}”. I'll track its stats.")

    # Commands

    def _command(self, name: str, extra: str = "") -> None:
        bot_state = self.state.bot
        if name == "status":
            self.bot.send_message(self.status_text())
        elif name in ("pause", "resume"):
            bot_state.paused = name == "pause"
            self.bot.send_message(
                "⏸ Paused. Nothing is produced or uploaded until /resume."
                if bot_state.paused
                else "▶️ Running again."
            )
        elif name == "auto":
            self._set_auto(extra)
        elif name == "next":
            bot_state.produce_requested = True
            self.bot.send_message("🎬 I'll make one now. It usually takes 10 to 20 minutes.")
        else:
            self.bot.send_message(
                "Commands: /status, /auto, /pause, /resume, /next.\n"
                "Start a message with “idea:” to save a topic. Send an audio file to add music."
            )
        self.state.save_bot()

    def status_text(self) -> str:
        counts = Counter(job.status for job in self.state.jobs)
        lines = ["⏸ Paused" if self.state.bot.paused else "▶️ Running"]
        lines.append(f"🤖 Automatic mode: {'on' if self.state.bot.auto else 'off'}")
        lines += [f"{status}: {counts[status]}" for status in JobStatus if counts[status]]
        scheduled = [
            job
            for job in self.state.with_status(JobStatus.UPLOADED)
            if job.youtube.publish_at and job.youtube.publish_at > now_utc()
        ]
        for job in sorted(scheduled, key=lambda j: j.youtube.publish_at or now_utc()):
            when = local_label(job.youtube.publish_at, self.config.channel.schedule)  # type: ignore[arg-type]
            lines.append(f"• {when}: {job.metadata.title if job.metadata else job.topic.title}")
        if choices := self.state.stories_with(StoryStatus.WAITING, StoryStatus.NEEDS_SOURCE):
            lines.append(f"Stories waiting for you: {len(choices)}")
        for job in self.state.with_status(*JobStatus):
            if job.error:
                lines.append(f"⚠️ {job.id}: {job.error}")
        lines.append(f"Ideas waiting: {sum(i.status == 'new' for i in self.state.ideas)}")
        return "\n".join(lines)
