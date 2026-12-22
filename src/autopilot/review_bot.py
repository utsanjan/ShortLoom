"""Telegram review: send previews, read my button presses, and collect ideas."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

from autopilot.config import Config
from autopilot.errors import AutopilotError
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
from autopilot.schedule import local_label, next_free_slot, publish_time, taken_slots
from autopilot.state import State
from autopilot.stories import article_to_use
from autopilot.telegram import MAX_UPLOAD, Buttons, Keyboard, Telegram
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
    "take", "skipstory", "usearticle", "auto", "cancel", "retry", "menu",
]  # fmt: skip
BUTTON_KINDS = ("approve", "regen", "title", "reject")
STORY_KINDS = ("take", "skipstory", "usearticle")
OTHER_TAPS = ("auto", "cancel", "retry", "menu")
# Shown in Telegram's "/" menu. /help explains the rest.
COMMANDS = [
    ("help", "How to use me"),
    ("status", "What's coming up, and what waits for you"),
    ("stories", "Stories waiting for a take"),
    ("auto", "Full autopilot, auto-approve or off"),
    ("next", "Make a video now"),
    ("pause", "Stop making and uploading"),
    ("resume", "Start again"),
]
# Stays under the text box, so nothing has to be typed. A tap sends its label as a message.
KEYBOARD: Keyboard = [["📊 Status", "🎬 Make one"], ["🤖 Mode", "📖 Help"]]
KEYBOARD_COMMANDS = {
    "📊 Status": "status",
    "🎬 Make one": "next",
    "🤖 Mode": "auto",
    "📖 Help": "help",
}
NUDGE_EVERY = timedelta(hours=20)
RECENT = timedelta(days=7)  # /status leaves out older failures
PROGRESS = [
    ("script", "Writing the script"),
    ("voice", "Recording the voice"),
    ("render", "Editing the video"),
    ("review", "Sending it to you"),
]
GONE = r"artifact .* has expired|video file is gone|rendered video file is missing"
# What went wrong, in plain words, and what to do. The first match wins.
HINTS = [
    (
        r"sign-in failed|invalid_grant|refresh token",
        "The YouTube sign-in stopped working. On your Mac, run scripts/get_youtube_token.py "
        "and put the new token in .env and in GitHub secrets.",
    ),
    (
        r"No model gave a usable answer",
        "None of the free AI models gave a usable answer. Usually they're out of requests for "
        "today. They refill within a day, and I'll try again on the next run.",
    ),
    (
        r"quota|rate.?limit|429|RESOURCE_EXHAUSTED",
        "A free service is out of requests for now. It refills within a day, and I'll try "
        "again on the next run.",
    ),
    (
        GONE,
        "The video file is gone: GitHub keeps them for 14 days. Tap 🔁 Try again to make it again.",
    ),
    (
        r"No speech was recognized|recording",
        "The voice didn't come out right. Tap 🔁 Try again to record it again.",
    ),
    (
        r"Your voice couldn't be made",
        "Your voice couldn't be made this time, so the video waits for the next run. If it keeps "
        'failing, look at the "Install the voice with feeling" step of Produce videos on '
        "GitHub, or run python -m autopilot voice-clip --off to use the narrator for now.",
    ),
    (
        r"No free publish slot",
        "Every publish time in the next 90 days is taken. Add times to publish_slots in "
        "channel.yaml.",
    ),
    (
        r"Meta|Instagram|Facebook|OAuthException",
        "Instagram or Facebook refused the post. Run python -m autopilot check on your Mac. If "
        "the token stopped working, run scripts/get_meta_token.py again.",
    ),
    (
        r"timed? ?out|Connection|HTTP 5\d\d|temporarily",
        "A service didn't answer in time. That usually fixes itself: tap 🔁 Try again.",
    ),
]

HELP = """📖 How to use me

The buttons under the text box do the common things: 📊 Status, 🎬 Make one, 🤖 Mode and 📖 Help.

STORIES
Twice a day I send you true stories. Each button is one take on the story.
• Tap the take you agree with, and I make the video with it.
• Or reply to the story with your own take, in a full sentence.
• Reply with a link to use another source. ⏭ Skip drops the story.
Stories you don't answer are dropped after a few days. /stories lists the open ones.

VIDEOS
While a video is being made, one message shows how far along it is.
When it's done, it comes with four buttons:
• ✅ Approve: it goes out at your next publish time.
• 🔁 Regenerate: the next run makes it again in another format.
• ✏️ Edit title: then send me the new title.
• ❌ Reject: it's dropped.
Check it against the source link first.
Changed your mind? ↩️ Undo puts an approved video back in review.
🗑 Cancel takes down a scheduled one before it goes live.
If a video fails, I tell you why and what to do, with a 🔁 Try again button.

COMMANDS
/status: what's coming up, and what waits for you
/stories: the stories waiting for a take
/auto: choose a mode
  /auto on: full autopilot. I pick the takes and publish by myself.
  /auto approve: you pick the takes, finished videos go out by themselves.
  /auto off: you pick and approve everything.
/next: make a video now
/pause, /resume: stop or restart making and uploading
/help: this guide

MESSAGES
• idea: your topic. I make it before the stories.
• An audio file of up to 20 MB: added to the music.
• A voice note: used as the voiceover, if your voice mode is "own".
• A YouTube link: in manual mode, links your upload to its stats.

A video with ⚠️ always waits for your tap, even with automatic mode on."""

# /auto's modes and the buttons that switch to them.
AUTO_BUTTONS = {"on": "🤖 Full autopilot", "approve": "✅ Auto-approve", "off": "✋ Turn off"}
AUTO_LABELS = {"on": "full autopilot", "approve": "auto-approve", "off": "off"}


@dataclass(frozen=True)
class Action:
    kind: Kind
    value: str = ""  # job id, command name, text or file id
    callback_id: str = ""
    extra: str = ""
    unique_id: str = ""
    reply_to: int | None = None  # the message I replied to
    message_id: int | None = None  # the message whose button I tapped


def review_buttons(job_id: str) -> Buttons:
    return [
        [("✅ Approve", f"approve:{job_id}"), ("🔁 Regenerate", f"regen:{job_id}")],
        [("✏️ Edit title", f"title:{job_id}"), ("❌ Reject", f"reject:{job_id}")],
    ]


def parse_update(update: dict, chat_id: str) -> Action | None:
    """Turn a Telegram update into an action. Anything not from my chat is ignored."""
    if query := update.get("callback_query"):
        message = query.get("message") or {}
        chat = message.get("chat") or {}
        kind, _, job_id = query.get("data", "").partition(":")
        known = (*BUTTON_KINDS, *STORY_KINDS, *OTHER_TAPS)
        if str(chat.get("id")) != str(chat_id) or kind not in known:
            return None
        return Action(
            kind,
            job_id,
            callback_id=query["id"],
            message_id=message.get("message_id"),  # type: ignore[arg-type]
        )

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
    if text in KEYBOARD_COMMANDS:
        return Action("command", KEYBOARD_COMMANDS[text])
    if text.startswith("/"):
        name, *rest = text[1:].split() or [""]
        return Action("command", name.split("@")[0].lower(), extra=" ".join(rest).lower())
    if match := re.match(r"idea\s*:\s*(.*)", text, re.IGNORECASE | re.DOTALL):
        return Action("idea", match.group(1).strip())
    if match := YOUTUBE_LINK.search(text):
        return Action("video_link", match.group(1))
    reply_to = (message.get("reply_to_message") or {}).get("message_id")
    return Action("text", text, reply_to=reply_to)


def hint(error: str) -> str:
    """What to do about an error, in plain words."""
    for pattern, advice in HINTS:
        if re.search(pattern, error, re.IGNORECASE):
            return advice
    return "Tap 🔁 Try again. If it fails the same way, run python -m autopilot check on your Mac."


def explain(error: str) -> str:
    return f"{hint(error)}\n\nDetails: {error}"


def title_of(job: VideoJob) -> str:
    return job.metadata.title if job.metadata else job.topic.title


def record_failure(job: VideoJob, exc: Exception, state: State, bot: Telegram | None) -> None:
    """Count a failed attempt. After the third, give up and tell me."""
    job.attempts += 1
    job.error = redact(str(exc)).splitlines()[0][:300] if str(exc) else type(exc).__name__
    if job.attempts < MAX_ATTEMPTS:
        state.save_job(job)
        if bot and job.progress_message_id:
            bot.edit_message(
                job.progress_message_id,
                f"⚠️ “{title_of(job)}” hit a problem. I'll try again on the next run "
                f"(try {job.attempts} of {MAX_ATTEMPTS}).\n\n{explain(job.error)}",
            )
        return
    state.save_job(job, JobStatus.FAILED)
    if bot:
        bot.send_message(
            f"❌ I couldn't make “{title_of(job)}” after {MAX_ATTEMPTS} tries.\n\n"
            f"{explain(job.error)}",
            [[("🔁 Try again", f"retry:{job.id}")]],
        )


def restart_failed(job: VideoJob, state: State) -> None:
    """Put a failed job back at the last step it finished."""
    if job.approved:
        status = JobStatus.APPROVED
    elif job.metadata and job.video_path:
        status = JobStatus.RENDERED
    elif job.words:
        status = JobStatus.VOICED
    else:
        status = JobStatus.SCRIPTED if job.script else JobStatus.IDEA
    job.attempts, job.error = 0, None
    state.save_job(job, status)


def show_progress(job: VideoJob, stage: str, bot: Telegram | None, state: State) -> None:
    """Keep one message up to date while a video is made, so a long wait doesn't look dead."""
    if bot is None or bot.dry_run:
        return
    names = [name for name, _ in PROGRESS]
    now = names.index(stage) if stage in names else len(names)
    lines = [f"🎬 Making “{job.topic.title}”"]
    for index, (_, label) in enumerate(PROGRESS):
        mark = "✅" if index < now else "⏳" if index == now else "▫️"
        lines.append(f"{mark} {label}")
    if now == len(names):
        lines.append("Done. It's below 👇")
    text = "\n".join(lines)
    if job.progress_message_id:
        bot.edit_message(job.progress_message_id, text)
        return
    try:
        job.progress_message_id = bot.send_message(text)
        state.save_job(job)
    except AutopilotError as exc:  # only a progress note
        log.warning("Could not send the progress message: %s", exc)


def nudge(config: Config, state: State, bot: Telegram | None, queued: int) -> bool:
    """Remind me once a day when nothing is lined up and a story only needs my tap."""
    now = now_utc()
    if bot is None or state.bot.paused or state.bot.auto or queued:
        return False
    if state.bot.nudged_at and now - state.bot.nudged_at < NUDGE_EVERY:
        return False
    if state.stories_with(StoryStatus.READY, StoryStatus.RESOLVING):
        return False
    if state.with_status(JobStatus.IDEA, JobStatus.SCRIPTED, JobStatus.VOICED,
                         JobStatus.RENDERED, JobStatus.REGENERATE):  # fmt: skip
        return False
    waiting = [s for s in state.stories_with(StoryStatus.WAITING) if s.message_id]
    if not waiting:
        return False
    slot = next_free_slot(config.channel.schedule, taken_slots(state), now)
    bot.send_message(
        f"📭 Nothing is lined up for {local_label(slot, config.channel.schedule)}.\n"
        "Tap a take on this story, and the video will be ready in time 👇",
        reply_to=waiting[0].message_id,
    )
    state.bot.nudged_at = now
    state.save_bot()
    return True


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
    if job.voice_note:
        notes.append(f"🗣 Plain voice in this one. {job.voice_note.rstrip('.')}.")
    if state.bot.skips_review and not auto:
        notes.append("🤖 Videos go out by themselves now, but this one waits for you: see ⚠️.")
    bot.send_message("\n\n".join(notes))
    buttons = [[("🗑 Cancel", f"cancel:{job.id}")]] if auto else review_buttons(job.id)
    job.telegram_message_id = bot.send_video(preview, caption, buttons)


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
        elif action.kind == "menu":
            self.bot.answer_callback(action.callback_id, "One moment")
            self._command(action.value)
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
        undo = [[("↩️ Undo", f"cancel:{job.id}")]] if action.kind == "approve" else None
        self.bot.send_message(reply, undo)

    def _cancel(self, action: Action) -> None:
        """↩️ Undo on an approval, 🗑 Cancel on a scheduled upload: both stop it going out."""
        job = self.state.job(action.value)
        if job is None:
            self.bot.answer_callback(action.callback_id, "Not found")
            return
        title, now = title_of(job), now_utc()
        if action.message_id:
            self.bot.set_buttons(action.message_id, None)
        if job.status == JobStatus.APPROVED:
            job.approved = False
            self.state.save_job(job, JobStatus.IN_REVIEW)
            self.bot.answer_callback(action.callback_id, "Back in review")
            self.bot.send_message(
                f"↩️ Undone. “{title}” is back in review, and won't go out unless you approve it.",
                review_buttons(job.id),
            )
        elif job.cancel_requested or job.status == JobStatus.REJECTED:
            self.bot.answer_callback(action.callback_id, "Already cancelled")
            self.bot.send_message(f"“{title}” is already cancelled.")
        elif (
            job.status == JobStatus.UPLOADED
            and job.youtube.publish_at is not None
            and job.youtube.publish_at > now
        ):
            job.cancel_requested = True
            self.state.save_job(job)
            self.bot.answer_callback(action.callback_id, "Cancelling")
            self.bot.send_message(
                f"🗑 Cancelling “{title}”. It comes down in a minute, before it goes live."
            )
        else:
            self.bot.answer_callback(action.callback_id, "Too late to cancel")
            where = (
                f" Delete it in YouTube Studio: https://studio.youtube.com/video/"
                f"{job.youtube.video_id}/edit"
                if job.youtube.video_id
                else ""
            )
            self.bot.send_message(f"“{title}” is already live, so I can't take it back.{where}")

    def _retry(self, action: Action) -> None:
        job = self.state.job(action.value)
        if job is None or job.status != JobStatus.FAILED:
            self.bot.answer_callback(action.callback_id, "Nothing to retry")
            self.bot.send_message("That video isn't failed anymore, so there's nothing to retry.")
            return
        if re.search(GONE, job.error or "", re.IGNORECASE):
            job.approved = False  # the file has to be made again, and checked again
        restart_failed(job, self.state)
        self.bot.answer_callback(action.callback_id, "Trying again")
        if action.message_id:
            self.bot.set_buttons(action.message_id, None)
        if job.status == JobStatus.APPROVED:
            self.bot.send_message(f"🔁 Trying the upload of “{title_of(job)}” again.")
            return
        self.state.bot.produce_requested = True
        self.state.save_bot()
        self.bot.send_message(f"🔁 Trying “{title_of(job)}” again. I'll show you how it goes.")

    def _auto(self, action: Action) -> None:
        """The button under /auto."""
        self.bot.answer_callback(action.callback_id, f"Automatic mode: {action.value}")
        self._set_auto(action.value)

    def _set_auto(self, choice: str) -> None:
        """`on` is full autopilot, `approve` approves finished videos only, `off` asks for both."""
        bot_state = self.state.bot
        if choice in AUTO_BUTTONS:
            bot_state.auto = choice == "on"
            bot_state.auto_approve = choice == "approve"
            self.state.save_bot()
        limit = self.config.channel.schedule.max_videos_per_day
        held = (
            " You still get each video here. One with a ⚠️ warning waits for your tap, "
            "and so do videos you were already sent."
        )
        if bot_state.auto:
            text = (
                f"🤖 Automatic mode is ON. I pick the stories and takes, and publish up to {limit} "
                f"a day without asking.{held}"
            )
        elif bot_state.auto_approve:
            text = (
                "✅ Auto-approve is ON. You still pick a take for each story, but finished videos "
                f"go out at their publish time without your tap.{held}"
            )
        else:
            text = (
                "✋ Automatic mode is OFF. You pick the takes and approve each video. "
                "Ones already approved or scheduled still go out."
            )
        if bot_state.paused and bot_state.skips_review:
            text += "\n⏸ Everything is paused, so nothing happens until /resume."
        row = [
            (label, f"auto:{mode}")
            for mode, label in AUTO_BUTTONS.items()
            if mode != bot_state.auto_mode
        ]
        self.bot.send_message(text, [row])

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
                "reply to a story card, or send /help to see everything I can do."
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
            self.bot.send_message(self.status_text(), self.status_buttons())
        elif name == "stories":
            self._list_stories()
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
        else:  # /help, /start and anything I don't know
            self.bot.set_commands(COMMANDS)
            self.bot.send_message(HELP, keyboard=KEYBOARD)
        self.state.save_bot()

    def _list_stories(self) -> None:
        """Point at each open story card, so a tap on the quote jumps to it."""
        stories = self.state.stories_with(StoryStatus.WAITING, StoryStatus.NEEDS_SOURCE)
        if not stories:
            self.bot.send_message("No story is waiting for you. New ones come with the next run.")
            return
        keep = timedelta(days=self.config.settings.stories.keep_days)
        for story in stories:
            left = story.created_at + keep - now_utc()
            days = max(0, round(left / timedelta(days=1)))
            when = "today" if days == 0 else "tomorrow" if days == 1 else f"in {days} days"
            ask = "pick a take" if story.status == StoryStatus.WAITING else "send me a source"
            self.bot.send_message(
                f"📰 {story.headline}\nTo use it, {ask}. It's dropped {when}.",
                reply_to=story.message_id,
            )

    def status_buttons(self) -> Buttons:
        pause = ("▶️ Resume", "menu:resume") if self.state.bot.paused else ("⏸ Pause", "menu:pause")
        return [[("🎬 Make one now", "menu:next"), pause], [("🤖 Change mode", "menu:auto")]]

    def status_text(self) -> str:
        """What's coming up and what waits for me, in plain words."""
        state, schedule, now = self.state, self.config.channel.schedule, now_utc()
        mode = {"on": "🤖 Full autopilot", "approve": "✅ Auto-approve", "off": "✋ You approve"}
        lines = [f"{'⏸ Paused' if state.bot.paused else '▶️ Running'} · {mode[state.bot.auto_mode]}"]

        def when(moment: datetime) -> str:
            return local_label(moment, schedule)

        scheduled = sorted(
            (
                job
                for job in state.with_status(JobStatus.UPLOADED)
                if job.youtube.publish_at and job.youtube.publish_at > now
            ),
            key=lambda job: job.youtube.publish_at or now,
        )
        if scheduled:
            lines += ["", "📅 Going live"]
            lines += [f"• {when(job.youtube.publish_at)}: {title_of(job)}" for job in scheduled]  # type: ignore[arg-type]
        approved = state.with_status(JobStatus.APPROVED)
        lines += [f"✅ Approved, uploading soon: {title_of(job)}" for job in approved]

        waiting = [
            f"👀 Approve or reject: {title_of(job)}"
            for job in state.with_status(JobStatus.IN_REVIEW)
        ]
        waiting += [
            f"🎙 Send a voice note for: {title_of(job)}"
            for job in state.with_status(JobStatus.SCRIPTED)
            if job.voice_mode == "own" and job.voice_requested and not job.voice_file_id
        ]
        takes = state.stories_with(StoryStatus.WAITING, StoryStatus.NEEDS_SOURCE)
        if state.bot.auto:  # autopilot picks the takes itself
            takes = [story for story in takes if story.status == StoryStatus.NEEDS_SOURCE]
        if takes:
            wait = "story waits" if len(takes) == 1 else "stories wait"
            waiting.append(f"📰 {len(takes)} {wait} for a take: /stories")
        if waiting:
            lines += ["", "Waiting for you", *waiting]

        making = state.with_status(JobStatus.IDEA, JobStatus.SCRIPTED, JobStatus.VOICED,
                                   JobStatus.RENDERED, JobStatus.REGENERATE)  # fmt: skip
        making = [job for job in making if not (job.voice_requested and not job.voice_file_id)]
        ready = state.stories_with(StoryStatus.READY, StoryStatus.RESOLVING)
        if making or ready:
            lines += ["", "🎬 Being made"]
            lines += [f"• {title_of(job)}" for job in making]
            lines += [f"• {story.headline}" for story in ready]

        if not (scheduled or approved or making or ready or state.with_status(JobStatus.IN_REVIEW)):
            try:
                slot = next_free_slot(schedule, taken_slots(state), now)
                lines += ["", f"📭 Nothing is lined up for {when(slot)}."]
            except AutopilotError:
                pass

        problems = [
            job
            for job in state.jobs
            if job.error and now - job.created_at < RECENT and job.status != JobStatus.REJECTED
        ]
        if problems:
            lines += ["", "Problems"]
            for job in problems:
                icon = "❌ Gave up on" if job.status == JobStatus.FAILED else "⚠️ Retrying"
                lines.append(f"{icon} “{title_of(job)}”: {hint(job.error or '')}")
        if ideas := sum(idea.status == "new" for idea in state.ideas):
            lines += [
                "",
                f"💡 {ideas} saved {'idea' if ideas == 1 else 'ideas'} come before the stories.",
            ]
        return "\n".join(lines)
