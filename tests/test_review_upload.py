import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from googleapiclient.errors import HttpError

from autopilot import uploader, youtube
from autopilot.analytics import score, summary_text
from autopilot.config import Schedule
from autopilot.errors import ConfigError, QuotaExceeded
from autopilot.models import JobStatus, YouTubeInfo, now_utc
from autopilot.review_bot import Action, ReviewBot, parse_update
from autopilot.schedule import next_free_slot
from autopilot.state import State


def press(data, chat=42, update_id=1):
    message = {"chat": {"id": chat}}
    return {
        "update_id": update_id,
        "callback_query": {"id": "cb", "data": data, "message": message},
    }


def say(text="", chat=42, update_id=1, **extra):
    return {"update_id": update_id, "message": {"chat": {"id": chat}, "text": text, **extra}}


@pytest.mark.parametrize(
    ("update", "kind", "value"),
    [
        (press("approve:ab"), "approve", "ab"),
        (press("regen:ab"), "regen", "ab"),
        (press("title:ab"), "title", "ab"),
        (say("Idea:  lists are weird "), "idea", "lists are weird"),
        (say("/status@my_bot"), "command", "status"),
        (say("A new title"), "text", "A new title"),
        (say("https://youtube.com/shorts/abcdefghijk?si=1"), "video_link", "abcdefghijk"),
        (say("https://youtu.be/abcdefghijk"), "video_link", "abcdefghijk"),
        (say(voice={"file_id": "v1"}), "voice", "v1"),
    ],
)
def test_parse_update(update, kind, value):
    action = parse_update(update, "42")
    assert (action.kind, action.value) == (kind, value)


def test_other_chats_and_unknown_buttons_are_ignored():
    for update in (press("approve:ab", chat=7), say("idea: x", chat=7), press("drop:ab"), {}):
        assert parse_update(update, "42") is None


@pytest.fixture
def review(config, state, bot):
    return ReviewBot(config, state, bot)


def test_approval_is_saved_and_offset_moves_on(review, state, bot, make_job):
    job = make_job(JobStatus.IN_REVIEW)
    bot.updates = [press(f"approve:{job.id}", update_id=10)]
    review.poll()
    saved = State(state.dir)
    assert saved.job(job.id).status == JobStatus.APPROVED and saved.job(job.id).approved
    assert saved.bot.offset == 11
    assert review.poll() == 0


def test_foreign_chat_cannot_approve(review, state, bot, make_job):
    job = make_job(JobStatus.IN_REVIEW)
    bot.updates = [press(f"approve:{job.id}", chat=666)]
    review.poll()
    assert state.job(job.id).status == JobStatus.IN_REVIEW
    assert state.bot.offset == 2


def test_old_buttons_do_nothing(review, state, make_job):
    job = make_job(JobStatus.REJECTED)
    review.apply(Action("approve", job.id))
    review.apply(Action("approve", "missing"))
    assert state.job(job.id).status == JobStatus.REJECTED


def test_edit_title(review, state, bot, make_job):
    job = make_job(JobStatus.IN_REVIEW)
    long = "x" * 71
    bot.updates = [
        press(f"title:{job.id}", update_id=1),
        say(long, update_id=2),
        say("Better title", update_id=3),
        say("Just chatting", update_id=4),
    ]
    review.poll()
    assert state.job(job.id).metadata.title == "Better title"
    assert "71 characters" in bot.messages[1]
    assert state.job(job.id).status == JobStatus.IN_REVIEW


def test_one_bad_update_does_not_block_the_rest(review, state, bot, monkeypatch):
    monkeypatch.setattr(review, "_command", lambda name: 1 / 0)
    bot.updates = [say("/status", update_id=1), say("idea: still works", update_id=2)]
    review.poll()
    assert state.ideas[0].text == "still works"


def test_voice_goes_to_the_oldest_waiting_job(review, state, make_job):
    first = make_job(JobStatus.SCRIPTED, voice_mode="own")
    second = make_job(JobStatus.SCRIPTED, voice_mode="own")
    review.apply(Action("voice", "file1"))
    assert (first.voice_file_id, second.voice_file_id) == ("file1", None)


def test_commands_and_music(review, state, bot):
    review.apply(Action("command", "pause"))
    assert State(state.dir).bot.paused
    review.apply(Action("command", "resume"))
    review.apply(Action("command", "next"))
    for _ in range(2):
        review.apply(Action("music", "f", extra="Song", unique_id="u"))
    saved = State(state.dir).bot
    assert not saved.paused and saved.produce_requested and len(saved.music) == 1


def test_automatic_mode_is_off_until_i_turn_it_on(review, state, bot):
    assert not state.bot.auto
    review.apply(Action("command", "auto"))
    assert not state.bot.auto and "OFF" in bot.messages[-1]
    press = {"callback_query": {"id": "1", "data": "auto:on", "message": {"chat": {"id": 42}}}}
    review.apply(parse_update(press, "42"))
    assert State(state.dir).bot.auto and "ON" in bot.messages[-1]
    assert parse_update(press, "7") is None  # not my chat
    typed = {"message": {"chat": {"id": 42}, "text": "/auto off"}}
    review.apply(parse_update(typed, "42"))
    assert not State(state.dir).bot.auto


SCHEDULE = Schedule(publish_slots=["12:30", "19:00"], max_videos_per_day=2)


def test_slots_are_converted_to_utc():
    now = datetime(2026, 12, 20, 2, 0, tzinfo=UTC)  # 07:30 in India
    first = next_free_slot(SCHEDULE, [], now)
    assert first == datetime(2026, 12, 20, 7, 0, tzinfo=UTC)
    second = next_free_slot(SCHEDULE, [first], now)
    assert second == datetime(2026, 12, 20, 13, 30, tzinfo=UTC)
    assert next_free_slot(SCHEDULE, [first, second], now).day == 21


def test_slots_need_lead_time_and_respect_the_daily_limit():
    now = datetime(2026, 12, 20, 6, 45, tzinfo=UTC)  # 15 minutes before 12:30 IST
    assert next_free_slot(SCHEDULE, [], now).hour == 13
    one_a_day = SCHEDULE.model_copy(update={"max_videos_per_day": 1})
    taken = [datetime(2026, 12, 20, 7, 0, tzinfo=UTC)]
    assert next_free_slot(one_a_day, taken, now) == datetime(2026, 12, 21, 7, 0, tzinfo=UTC)


@pytest.fixture
def approved(config, make_job):
    def make(**fields):
        job = make_job(JobStatus.APPROVED, approved=True, cuts=[0, 30], **fields)
        video = config.output_dir / job.id / f"{job.id}.mp4"
        video.parent.mkdir(parents=True)
        video.write_bytes(b"video")
        job.video_path = str(video.relative_to(config.root))
        return job

    return make


def test_manual_mode_sends_file_and_metadata(config, state, bot, approved):
    job = approved()
    assert uploader.upload_due(config, state, bot) == 1
    assert job.status == JobStatus.UPLOADED and job.youtube.publish_at
    assert "Altered or synthetic" in bot.videos[0][1]
    assert bot.messages[0] == job.metadata.title
    assert not (config.output_dir / job.id).exists()


def test_manual_link_is_attached_for_stats(config, state, bot, approved, review):
    job = approved()
    uploader.upload_due(config, state, bot)
    review.apply(Action("video_link", "abcdefghijk"))
    assert job.youtube.video_id == "abcdefghijk"


def test_api_mode_schedules_and_discloses(config, state, bot, approved, monkeypatch):
    monkeypatch.setenv("UPLOAD_MODE", "api")
    monkeypatch.setattr(youtube, "data_api", lambda: None)
    bodies = []

    def upload(api, video, body, job_id):
        bodies.append(body)
        return f"id{len(bodies)}"

    monkeypatch.setattr(uploader, "upload_video", upload)
    approved()
    approved(voice_mode="own")
    assert uploader.upload_due(config, state, bot) == 2
    first, second = (body["status"] for body in bodies)
    assert first["privacyStatus"] == "private" and first["selfDeclaredMadeForKids"] is False
    assert first["containsSyntheticMedia"] is True and second["containsSyntheticMedia"] is False
    assert first["publishAt"].endswith("Z") and first["publishAt"] != second["publishAt"]


def test_quota_error_keeps_the_job_and_waits(config, state, bot, approved, monkeypatch):
    monkeypatch.setenv("UPLOAD_MODE", "api")
    monkeypatch.setattr(youtube, "data_api", lambda: None)
    calls = []

    def upload(*args):
        calls.append(1)
        raise QuotaExceeded("full")

    monkeypatch.setattr(uploader, "upload_video", upload)
    job = approved()
    approved()
    assert uploader.upload_due(config, state, bot) == 0
    assert job.status == JobStatus.APPROVED and job.attempts == 0
    uploader.upload_due(config, state, bot)
    assert len(calls) == 1
    assert state.bot.uploads_blocked_until > now_utc()


def http_error(status, reason):
    content = json.dumps({"error": {"errors": [{"reason": reason}], "message": reason}}).encode()
    return HttpError(SimpleNamespace(status=status, reason=reason), content)


def test_google_errors_are_translated():
    def fail():
        raise http_error(403, "quotaExceeded")

    with pytest.raises(QuotaExceeded):
        uploader._guard(fail, "x", "j")
    replies = [http_error(503, "backendError"), None]

    def flaky():
        if error := replies.pop(0):
            raise error
        return "ok"

    assert uploader._guard(flaky, "x", "j") == "ok"


def test_unapproved_and_paused_jobs_are_never_sent(config, state, bot, approved, make_job):
    for status in (JobStatus.IN_REVIEW, JobStatus.RENDERED, JobStatus.REJECTED):
        make_job(status)
    assert uploader.upload_due(config, state, bot) == 0
    approved()
    state.bot.paused = True
    assert uploader.upload_due(config, state, bot) == 0
    assert not bot.videos


def test_missing_file_fails_after_three_tries(config, state, bot, make_job):
    job = make_job(JobStatus.APPROVED, approved=True)
    for _ in range(3):
        uploader.upload_due(config, state, bot)
    assert job.status == JobStatus.FAILED
    assert len(bot.messages) == 1 and "missing" in bot.messages[0]


def test_uploaded_becomes_published(state, make_job):
    info = YouTubeInfo(video_id="x", publish_at=now_utc() - timedelta(hours=1))
    job = make_job(JobStatus.UPLOADED, youtube=info)
    uploader.mark_published(state, now_utc())
    assert job.status == JobStatus.PUBLISHED


def test_analytics_scoring(make_job):
    jobs = [
        make_job(JobStatus.PUBLISHED, format_id=name, youtube=YouTubeInfo(video_id=f"v{n}"))
        for n, name in enumerate(["the_trick", "the_heist", "the_heist", "the_mistake"])
    ]
    rows = {
        "v0": {"views": 100, "averageViewPercentage": 50},
        "v1": {"views": 1000, "averageViewPercentage": 90},
        "v2": {"views": 500, "averageViewPercentage": 80},
    }
    performance = score(jobs, rows)
    assert [v.video_id for v in performance.videos] == ["v1", "v2", "v0", "v3"]
    assert performance.by_format == {"the_heist": 650, "the_trick": 50, "the_mistake": 0}
    text = summary_text(performance)
    assert "Best format: the_heist" in text and "Suggestion:" in text


def test_updates_come_from_the_relay_when_there_is_one(monkeypatch):
    from autopilot import telegram

    sent = {}

    class Answer:
        def json(self):
            return {"ok": True, "result": [{"update_id": 9}]}

    def fake(method, url, **kwargs):
        sent.update(url=url, **kwargs)
        return Answer()

    monkeypatch.setattr(telegram, "request", fake)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    monkeypatch.setenv("TELEGRAM_RELAY_URL", "https://relay.example/")
    with pytest.raises(ConfigError, match="TELEGRAM_RELAY_KEY"):
        telegram.Telegram.from_env()
    monkeypatch.setenv("TELEGRAM_RELAY_KEY", "key")
    assert telegram.Telegram.from_env().get_updates(5) == [{"update_id": 9}]
    assert sent["url"] == "https://relay.example/getUpdates" and sent["json"] == {"offset": 5}
    assert sent["headers"] == {"authorization": "Bearer key"}


def test_a_tap_on_a_closed_story_is_explained(review, bot):
    review.apply(Action("take", "nosuchstory:1", callback_id="c"))
    assert "already closed" in bot.messages[-1]
