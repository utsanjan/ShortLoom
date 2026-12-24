import itertools
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from googleapiclient.errors import HttpError

from autopilot import analytics, uploader, youtube
from autopilot.analytics import biggest_drop, score, summary_text
from autopilot.config import Channel, Schedule
from autopilot.errors import ConfigError, ProviderError, QuotaExceeded
from autopilot.models import JobStatus, SocialPost, YouTubeInfo, now_utc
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


def test_help_explains_every_command(review, bot):
    from autopilot.review_bot import COMMANDS, HELP

    for name in ("help", "start", "nonsense"):
        review.apply(Action("command", name))
        assert bot.messages[-1] == HELP
    assert bot.commands == COMMANDS
    for name, _ in COMMANDS:
        assert f"/{name}" in HELP
    assert len(HELP) < 4096  # one Telegram message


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
    typed = {"message": {"chat": {"id": 42}, "text": "/auto approve"}}
    review.apply(parse_update(typed, "42"))
    saved = State(state.dir).bot
    assert saved.auto_approve and not saved.auto and "Auto-approve is ON" in bot.messages[-1]
    review.apply(Action("command", "status"))
    assert "✅ Auto-approve" in bot.messages[-1]
    review.apply(parse_update(press, "42"))  # full autopilot replaces it
    saved = State(state.dir).bot
    assert saved.auto and not saved.auto_approve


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
    assert "Altered or synthetic" not in bot.videos[0][1]
    assert bot.messages[0] == job.metadata.title
    assert not (config.output_dir / job.id).exists()


def test_manual_link_is_attached_for_stats(config, state, bot, approved, review):
    job = approved()
    uploader.upload_due(config, state, bot)
    review.apply(Action("video_link", "abcdefghijk"))
    assert job.youtube.video_id == "abcdefghijk"


def test_api_mode_schedules_without_an_ai_label(config, state, bot, approved, monkeypatch):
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
    assert first["containsSyntheticMedia"] is second["containsSyntheticMedia"] is False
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


# Making the bot easy to use


def story(**changes):
    from autopilot.models import Story, StoryItem, StoryStatus

    item = StoryItem(source="Wikipedia", title="A", url="https://example.com/a")
    values = {
        "headline": "The bank that ignored the warning", "items": [item], "takes": ["One", "Two"],
        "status": StoryStatus.WAITING, "source_text": "text", "source_url": item.url,
        "publisher": "Wikipedia", "message_id": 7,
    }  # fmt: skip
    return Story(**{**values, **changes})


def test_story_buttons_carry_the_takes():
    from autopilot.stories import card_buttons, take_label

    long = "The bank saw the warning three weeks early and chose to do nothing about it at all"
    rows = card_buttons(story(takes=["Short take", long]), [])
    assert rows[0] == [("1. Short take", f"take:{rows[0][0][1].split(':')[1]}:1")]
    assert rows[1][0][0].startswith("2. The bank") and rows[1][0][0].endswith("…")
    assert len(take_label(2, long)) <= 63 and rows[-1][0][0] == "⏭ Skip"


def test_keyboard_buttons_are_commands(review, bot):
    for label, command in (("📊 Status", "status"), ("🎬 Make one", "next"), ("📖 Help", "help")):
        action = parse_update(say(label), "42")
        assert (action.kind, action.value) == ("command", command)
    review.apply(Action("command", "help"))
    assert bot.sent[-1]["keyboard"][0] == ["📊 Status", "🎬 Make one"]


def test_status_reads_like_a_sentence(review, state, bot, make_job):
    from autopilot.models import StoryStatus

    live = now_utc() + timedelta(days=1)
    make_job(JobStatus.UPLOADED, youtube=YouTubeInfo(video_id="v", publish_at=live))
    make_job(JobStatus.IN_REVIEW)
    make_job(JobStatus.FAILED, error="No model gave a usable answer. quota")
    state.stories.append(story())
    review.apply(Action("command", "status"))
    text = bot.messages[-1]
    assert text.startswith("▶️ Running · ✋ You approve") and "📅 Going live" in text
    assert "👀 Approve or reject:" in text and "1 story waits for a take" in text
    assert "❌ Gave up on" in text and "free AI models" in text
    assert "IN_REVIEW" not in text and "📭" not in text
    assert bot.sent[-1]["buttons"][0][0] == ("🎬 Make one now", "menu:next")
    review.apply(parse_update(press("menu:pause"), "42"))
    assert state.bot.paused and "Paused" in bot.messages[-1]
    state.stories[0].status = StoryStatus.SKIPPED
    for job in list(state.jobs):
        state.save_job(job, JobStatus.REJECTED)
    review.apply(Action("command", "status"))
    assert "📭 Nothing is lined up for" in bot.messages[-1]


def test_undo_puts_an_approval_back_in_review(review, state, bot, make_job):
    job = make_job(JobStatus.IN_REVIEW)
    review.apply(Action("approve", job.id, callback_id="c"))
    assert bot.sent[-1]["buttons"] == [[("↩️ Undo", f"cancel:{job.id}")]]
    tap = press(f"cancel:{job.id}")
    tap["callback_query"]["message"]["message_id"] = 5
    review.apply(parse_update(tap, "42"))
    assert job.status == JobStatus.IN_REVIEW and not job.approved
    assert "back in review" in bot.messages[-1] and bot.buttons[5] is None
    assert bot.sent[-1]["buttons"][0][0][1] == f"approve:{job.id}"


def test_cancel_takes_a_scheduled_video_down(config, state, bot, review, make_job, monkeypatch):
    from autopilot import meta
    from autopilot.models import SocialPost

    monkeypatch.setenv("UPLOAD_MODE", "api")
    deleted = []
    monkeypatch.setattr(youtube, "delete_video", lambda video_id: deleted.append(video_id))
    monkeypatch.setattr(meta, "delete_post", lambda post_id, job_id: deleted.append(post_id))
    soon = now_utc() + timedelta(hours=3)
    job = make_job(
        JobStatus.UPLOADED,
        youtube=YouTubeInfo(video_id="yt1", publish_at=soon),
        social={"facebook": SocialPost(id="fb1", url="https://facebook.com/reel/fb1")},
    )
    review.apply(Action("cancel", job.id, callback_id="c"))
    assert job.cancel_requested and job.status == JobStatus.UPLOADED
    state.bot.paused = True  # cancelling still works
    uploader.upload_due(config, state, bot)
    assert deleted == ["yt1", "fb1"] and job.status == JobStatus.REJECTED
    assert "won't go live anywhere" in bot.messages[-1]


def test_a_cancel_youtube_refuses_says_what_to_do(
    config, state, bot, review, make_job, monkeypatch
):
    from autopilot.errors import ProviderError

    monkeypatch.setenv("UPLOAD_MODE", "api")

    def refuse(video_id):
        raise ProviderError("your YouTube sign-in can't delete videos yet")

    monkeypatch.setattr(youtube, "delete_video", refuse)
    soon = now_utc() + timedelta(hours=3)
    job = make_job(JobStatus.UPLOADED, youtube=YouTubeInfo(video_id="yt1", publish_at=soon))
    review.apply(Action("cancel", job.id, callback_id="c"))
    uploader.upload_due(config, state, bot)
    assert job.status == JobStatus.REJECTED
    assert "studio.youtube.com/video/yt1" in bot.messages[-1]


def test_a_live_video_cant_be_cancelled(review, bot, make_job):
    past = now_utc() - timedelta(hours=1)
    job = make_job(JobStatus.PUBLISHED, youtube=YouTubeInfo(video_id="yt1", publish_at=past))
    review.apply(Action("cancel", job.id, callback_id="c"))
    assert job.status == JobStatus.PUBLISHED and not job.cancel_requested
    assert "already live" in bot.messages[-1] and "studio.youtube.com" in bot.messages[-1]


def test_upload_notice_offers_cancel(config, state, bot, approved, monkeypatch):
    monkeypatch.setenv("UPLOAD_MODE", "api")
    monkeypatch.setattr(youtube, "data_api", lambda: None)
    monkeypatch.setattr(uploader, "upload_video", lambda api, video, body, job_id: "yt9")
    job = approved()
    uploader.upload_due(config, state, bot)
    assert bot.sent[-1]["buttons"] == [[("🗑 Cancel", f"cancel:{job.id}")]]


def test_try_again_restarts_a_failed_video(review, state, bot, make_job):
    job = make_job(JobStatus.FAILED, error="timed out", attempts=3)
    review.apply(Action("retry", job.id, callback_id="c"))
    assert job.status == JobStatus.SCRIPTED and job.attempts == 0 and job.error is None
    assert state.bot.produce_requested and "Trying" in bot.messages[-1]
    review.apply(Action("retry", job.id, callback_id="c"))
    assert "isn't failed anymore" in bot.messages[-1]


def test_try_again_remakes_a_video_whose_file_is_gone(review, make_job):
    job = make_job(JobStatus.FAILED, approved=True, error="The rendered video file is missing")
    review.apply(Action("retry", job.id, callback_id="c"))
    assert not job.approved and job.status != JobStatus.APPROVED


@pytest.mark.parametrize(
    ("error", "words"),
    [
        ("YouTube sign-in failed (invalid_grant)", "get_youtube_token.py"),
        ("No model gave a usable answer. x", "free AI models"),
        ("The video file is gone: artifact v-1 has expired", "14 days"),
        ("Meta video_reels: OAuthException", "get_meta_token.py"),
        ("Read timed out", "didn't answer in time"),
        ("Something nobody expected", "Try again"),
    ],
)
def test_errors_come_with_what_to_do(error, words):
    from autopilot.review_bot import explain

    assert words in explain(error) and error in explain(error)


def test_stories_points_at_each_open_card(review, state, bot):
    state.stories.append(story(created_at=now_utc() - timedelta(days=3)))
    review.apply(Action("command", "stories"))
    assert bot.sent[-1]["reply_to"] == 7 and "dropped in 2 days" in bot.messages[-1]
    state.stories.clear()
    review.apply(Action("command", "stories"))
    assert "No story is waiting" in bot.messages[-1]


def test_a_reminder_when_nothing_is_lined_up(config, state, bot, make_job):
    from autopilot.review_bot import nudge

    state.stories.append(story())
    assert nudge(config, state, bot, queued=1) is False  # something is lined up
    assert nudge(config, state, bot, queued=0) is True
    assert "Nothing is lined up" in bot.messages[-1] and bot.sent[-1]["reply_to"] == 7
    assert nudge(config, state, bot, queued=0) is False  # once a day
    state.bot.nudged_at = now_utc() - timedelta(days=1)
    state.bot.auto = True
    assert nudge(config, state, bot, queued=0) is False  # autopilot picks by itself


def test_take_buttons_skip_the_opener():
    from autopilot.stories import take_label

    assert take_label(1, "I think that the bank knew") == "1. The bank knew"
    assert take_label(2, "In my view, nobody checked") == "2. Nobody checked"
    assert take_label(3, "Banks never learn") == "3. Banks never learn"


def test_the_scene_that_lost_viewers_fastest_is_found():
    cuts = [0, 2, 5, 8, 10]
    # Everyone stays to 40% of the video, then a third leave by 50%, then it levels off.
    curve = [(x / 100, 1.0 if x <= 40 else 0.67 if x <= 50 else 0.6) for x in range(1, 101)]
    assert biggest_drop(curve, cuts) == (1, 33.0)  # scene 2, from 2 s to 5 s, lost 33 points
    assert biggest_drop([], cuts) is None
    assert biggest_drop([(x / 100, 1.0) for x in range(1, 101)], cuts) is None  # nobody left


def test_instagram_and_drops_join_the_weekly_stats(make_job):
    job = make_job(JobStatus.PUBLISHED, youtube=YouTubeInfo(video_id="v0"), cuts=[0, 10, 20, 30])
    rows = {"v0": {"views": 1000, "averageViewPercentage": 60}}
    instagram = {job.id: {"views": 1000, "ig_reels_avg_watch_time": 24000, "saved": 7}}
    performance = score([job], rows, instagram, {job.id: (1, 22.0)})
    video = performance.videos[0]
    assert video.ig_watch_pct == 80 and video.ig_saves == 7  # 24 of 30 seconds
    assert video.watched == 70 and video.score == 1400
    text = summary_text(performance)
    assert "Instagram 1,000 views, 80% watched" in text
    assert "22% of viewers left in scene 2" in text


def test_instagram_numbers_wait_for_the_permission(make_job, state, bot, monkeypatch):
    job = make_job(JobStatus.PUBLISHED)
    job.social["instagram"] = SocialPost(id="reel")

    def refuse(media_id, job_id=None):
        raise ProviderError('HTTP 403: {"error":{"message":"(#10) permission","code":10}}')

    monkeypatch.setattr(analytics.meta, "instagram_insights", refuse)
    for _ in range(2):
        assert analytics.instagram_rows(state, bot, [job]) == {}
    assert sum("instagram_manage_insights" in m for m in bot.messages) == 1


@pytest.fixture
def commenting(monkeypatch):
    monkeypatch.setenv("UPLOAD_MODE", "api")
    posted = []

    def post(video_id, text):
        posted.append((video_id, text))
        return f"comment-{video_id}"

    monkeypatch.setattr(youtube, "post_comment", post)
    return posted


def test_the_question_goes_under_the_video_once_it_is_public(
    make_job, config, state, bot, commenting
):
    info = YouTubeInfo(video_id="soon", publish_at=now_utc() - timedelta(minutes=2))
    early = make_job(JobStatus.PUBLISHED, youtube=info)
    info = YouTubeInfo(video_id="live", publish_at=now_utc() - timedelta(minutes=30))
    job = make_job(JobStatus.PUBLISHED, youtube=info)
    assert uploader.comment_due(config, state, bot) == 1
    assert commenting == [("live", job.metadata.comment)]
    assert state.job(job.id).youtube.comment_id == "comment-live"
    assert not state.job(early.id).youtube.comment_id  # not public long enough yet
    assert uploader.comment_due(config, state, bot) == 0  # once
    config.settings.share.comments = False
    later = now_utc() + timedelta(minutes=10)
    assert uploader.comment_due(config, state, bot, later) == 0


def test_a_failing_youtube_comment_is_told_once(make_job, config, state, bot, monkeypatch):
    monkeypatch.setenv("UPLOAD_MODE", "api")

    def fail(video_id, text):
        raise ProviderError("YouTube: commentsDisabled")

    monkeypatch.setattr(youtube, "post_comment", fail)
    for _ in range(2):
        info = YouTubeInfo(video_id="v", publish_at=now_utc() - timedelta(minutes=30))
        job = make_job(JobStatus.PUBLISHED, youtube=info)
        for _ in range(uploader.COMMENT_TRIES + 1):
            uploader.comment_due(config, state, bot)
        assert state.job(job.id).youtube.comment_attempts == uploader.COMMENT_TRIES
    assert sum("Couldn't comment on YouTube" in m for m in bot.messages) == 1


def test_youtube_gets_the_cover_once_the_video_is_processed(
    make_job, config, state, bot, monkeypatch, tmp_path
):
    monkeypatch.setenv("UPLOAD_MODE", "api")
    covers, set_on = tmp_path / "cover.jpg", []
    covers.write_bytes(b"cover")
    monkeypatch.setattr(uploader, "make_cover", lambda job, video, config: covers)
    monkeypatch.setattr(youtube, "set_thumbnail", lambda video_id, image: set_on.append(video_id))
    locate = lambda job, config: tmp_path / "v.mp4"  # noqa: E731
    now = now_utc()
    fresh = YouTubeInfo(video_id="fresh", uploaded_at=now, publish_at=now + timedelta(days=1))
    ready = YouTubeInfo(
        video_id="ready", uploaded_at=now - timedelta(hours=1), publish_at=now + timedelta(days=1)
    )  # already scheduled
    live = YouTubeInfo(video_id="live", publish_at=now - timedelta(days=1))  # already public
    old = YouTubeInfo(video_id="old", publish_at=now - timedelta(days=30))
    make_job(JobStatus.UPLOADED, youtube=fresh)
    job = make_job(JobStatus.UPLOADED, youtube=ready)
    make_job(JobStatus.PUBLISHED, youtube=live)
    make_job(JobStatus.PUBLISHED, youtube=old)
    assert uploader.cover_due(config, state, bot, locate) == 2
    assert sorted(set_on) == ["live", "ready"]  # not before processing, nor on old videos
    assert state.job(job.id).youtube.cover_set
    assert uploader.cover_due(config, state, bot, locate) == 0  # once


def test_an_unverified_channel_is_told_once(make_job, config, state, bot, monkeypatch, tmp_path):
    monkeypatch.setenv("UPLOAD_MODE", "api")
    monkeypatch.setattr(uploader, "make_cover", lambda job, video, config: tmp_path / "c.jpg")

    def refuse(video_id, image):
        raise ProviderError("YouTube allows custom thumbnails only on verified channels")

    monkeypatch.setattr(youtube, "set_thumbnail", refuse)
    for _ in range(2):
        info = YouTubeInfo(video_id="v", publish_at=now_utc() - timedelta(hours=1))
        job = make_job(JobStatus.PUBLISHED, youtube=info)
        for _ in range(uploader.COVER_TRIES + 1):
            uploader.cover_due(config, state, bot, lambda job, config: tmp_path / "v.mp4")
        assert state.job(job.id).youtube.cover_attempts == uploader.COVER_TRIES
    assert sum("verified channels" in m for m in bot.messages) == 1


QUOTA = {
    "playlists.list": 1,
    "playlists.insert": 50,
    "playlistItems.list": 1,
    "playlistItems.insert": 50,
}


class FakeYouTube:
    """A channel's playlists, answered the way YouTube's API client answers."""

    def __init__(self):
        self.lists: dict[str, dict] = {}  # id: title, videos and the body it was made with
        self.calls: list[str] = []
        self.by_date = False  # sorted by date or popularity, which refuses a position
        self.made = 0
        self.lose_answer: set[str] = set()  # calls that work once, but whose answer is lost

    @property
    def units(self) -> int:
        return sum(QUOTA[name] for name in self.calls)

    def playlists(self):
        return SimpleNamespace(list=self._list, insert=self._make)

    def playlistItems(self):
        return SimpleNamespace(insert=self._add, list=self._items)

    def _request(self, name, answer):
        def execute():
            self.calls.append(name)
            found = answer()
            if name in self.lose_answer:
                self.lose_answer.discard(name)
                raise http_error(503, "backendError")
            return found

        return SimpleNamespace(execute=execute)

    def _list(self, part, mine, maxResults, pageToken=None):
        def answer():  # two a page, so the tests turn pages
            start = int(pageToken or 0)
            titles = [(k, self.lists[k]["title"]) for k in list(self.lists)[start : start + 2]]
            page = {"items": [{"id": k, "snippet": {"title": t}} for k, t in titles]}
            if len(self.lists) > start + 2:
                page["nextPageToken"] = str(start + 2)
            return page

        return self._request("playlists.list", answer)

    def _make(self, part, body):
        def answer():
            self.made += 1
            self.lists[f"PL{self.made}"] = {"title": body["snippet"]["title"], "videos": [], **body}
            return {"id": f"PL{self.made}"}

        return self._request("playlists.insert", answer)

    def _add(self, part, body):
        def answer():
            snippet = body["snippet"]
            if snippet["playlistId"] not in self.lists:
                raise http_error(404, "playlistNotFound")
            if self.by_date and "position" in snippet:
                raise http_error(400, "manualSortRequired")
            videos = self.lists[snippet["playlistId"]]["videos"]
            videos.insert(snippet.get("position", len(videos)), snippet["resourceId"]["videoId"])
            return {"id": "item"}

        return self._request("playlistItems.insert", answer)

    def _items(self, part, playlistId, videoId):
        def answer():
            return {"items": [{"id": "item"}] * self.lists[playlistId]["videos"].count(videoId)}

        return self._request("playlistItems.list", answer)


@pytest.fixture
def uploading(monkeypatch):
    """API mode, where uploads get the video ids yt1, yt2 and so on."""
    monkeypatch.setenv("UPLOAD_MODE", "api")
    monkeypatch.setattr(youtube, "data_api", lambda: None)
    ids = (f"yt{n}" for n in itertools.count(1))
    monkeypatch.setattr(uploader, "upload_video", lambda api, video, body, job_id: next(ids))


@pytest.fixture
def fake_youtube(config, uploading, monkeypatch) -> FakeYouTube:
    fake = FakeYouTube()
    monkeypatch.setattr(youtube, "playlist_api", lambda: fake)
    config.channel.channel.playlist = "Every story"
    return fake


def test_no_playlist_unless_one_is_named(config, state, bot, approved, uploading, monkeypatch):
    called = []
    monkeypatch.setattr(youtube, "playlist_api", lambda: called.append(1))
    assert Channel.model_fields["playlist"].default == config.channel.channel.playlist == ""
    approved()
    assert uploader.upload_due(config, state, bot) == 1
    assert not called and not state.bot.playlists and not state.bot.told


def test_new_videos_go_first_in_a_playlist_made_once(config, state, bot, approved, fake_youtube):
    approved()
    approved()
    assert uploader.upload_due(config, state, bot) == 2
    [(made, playlist)] = fake_youtube.lists.items()
    assert playlist["title"] == "Every story" and playlist["videos"] == ["yt2", "yt1"]
    assert playlist["status"] == {"privacyStatus": "public"}
    assert playlist["snippet"]["description"] == "Python tips."  # the niche, as a sentence
    assert State(state.dir).bot.playlists == {"Every story": made}
    approved()
    uploader.upload_due(config, state, bot)
    assert playlist["videos"] == ["yt3", "yt2", "yt1"]
    assert fake_youtube.calls.count("playlists.list") == 1  # remembered, never looked up again
    assert fake_youtube.units == 1 + 50 + 3 * 50
    assert not state.bot.told


def test_an_existing_playlist_with_that_title_is_used(config, state, bot, approved, fake_youtube):
    for key, title in [
        ("PLa", "Every story so far"),
        ("PLb", "every story"),
        ("PLc", "Every story"),
    ]:
        fake_youtube.lists[key] = {"title": title, "videos": []}
    approved()
    uploader.upload_due(config, state, bot)
    assert fake_youtube.lists["PLc"]["videos"] == ["yt1"]
    assert state.bot.playlists == {"Every story": "PLc"}
    # The second page held it, and nothing was made
    assert fake_youtube.calls == ["playlists.list", "playlists.list", "playlistItems.insert"]


def test_a_deleted_playlist_is_found_or_made_again_once(
    config, state, bot, approved, fake_youtube, monkeypatch
):
    state.bot.playlists["Every story"] = "PLgone"  # deleted on YouTube since
    approved()
    assert uploader.upload_due(config, state, bot) == 1
    made = state.bot.playlists["Every story"]
    assert fake_youtube.lists[made]["videos"] == ["yt1"] and not state.bot.told
    assert fake_youtube.calls == [
        "playlistItems.insert", "playlists.list", "playlists.insert", "playlistItems.insert"
    ]  # fmt: skip
    tried = []

    def lost(api, playlist_id, video_id, check=False):  # even the one found again is lost
        tried.append(playlist_id)
        return False

    monkeypatch.setattr(uploader, "put_first", lost)
    job = approved()
    assert uploader.upload_due(config, state, bot) == 1
    assert tried == [made, made]  # looked for once more, not forever
    assert state.job(job.id).youtube.playlist_attempts == 1 and not state.bot.told


def test_a_playlist_sorted_by_date_takes_the_video_where_youtube_puts_it(
    config, state, bot, approved, fake_youtube
):
    fake_youtube.by_date = True
    approved()
    uploader.upload_due(config, state, bot)
    assert [p["videos"] for p in fake_youtube.lists.values()] == [["yt1"]]
    assert not state.bot.told


def test_a_playlist_problem_is_told_once_and_never_stops_an_upload(
    config, state, bot, approved, uploading, monkeypatch
):
    config.channel.channel.playlist = "Every story"

    def old_sign_in(name, version, scopes):
        raise ProviderError("YouTube sign-in failed (invalid_scope)")

    monkeypatch.setattr(youtube, "_client", old_sign_in)
    jobs = [approved(), approved()]
    assert uploader.upload_due(config, state, bot) == 2
    saved = State(state.dir)
    assert [saved.job(job.id).status for job in jobs] == [JobStatus.UPLOADED] * 2
    assert all(saved.job(job.id).youtube.video_id for job in jobs)  # the uploads stand
    told = [m for m in bot.messages if "playlist" in m]
    assert len(told) == 1 and "get_youtube_token.py" in told[0]
    approved()
    assert uploader.upload_due(config, state, bot) == 1
    assert sum("playlist" in m for m in bot.messages) == 1  # once, not for every video
    fake = FakeYouTube()
    monkeypatch.setattr(youtube, "_client", lambda name, version, scopes: fake)
    approved()
    uploader.upload_due(config, state, bot)
    assert fake.lists and not state.bot.told  # it works again, so a new problem would be told


def test_a_failed_addition_is_tried_on_later_runs_and_told_once(
    config, state, bot, approved, fake_youtube
):
    fake_youtube.lists["PL1"] = {"title": "Every story", "videos": []}
    fake_youtube.lose_answer = {"playlistItems.insert"}  # added, but the answer never came
    job = approved()
    assert uploader.upload_due(config, state, bot) == 1
    assert uploader.playlist_due(config, state, bot) == 0  # not again in the same run
    later = now_utc() + uploader.RETRY_AFTER
    assert uploader.playlist_due(config, state, bot, later) == 1
    assert fake_youtube.lists["PL1"]["videos"] == ["yt1"]  # looked first, so never added twice
    assert State(state.dir).job(job.id).youtube.in_playlist
    assert uploader.playlist_due(config, state, bot, later) == 0
    assert fake_youtube.calls.count("playlistItems.insert") == 1

    other = approved()
    fake_youtube.lists["PL1"]["videos"].clear()
    state.bot.playlists["Every story"] = "PL1"
    for _ in range(uploader.PLAYLIST_TRIES + 1):  # a lasting YouTube problem
        fake_youtube.lose_answer = {"playlistItems.list", "playlistItems.insert"}
        uploader.upload_due(config, state, bot)
        uploader.playlist_due(config, state, bot, now_utc() + uploader.RETRY_AFTER)
    assert state.job(other.id).youtube.playlist_attempts == uploader.PLAYLIST_TRIES
    assert sum("playlist" in m for m in bot.messages) == 1


def test_a_playlist_made_but_unanswered_is_found_not_made_again(
    config, state, bot, approved, fake_youtube
):
    fake_youtube.lose_answer = {"playlists.insert"}
    approved()
    uploader.upload_due(config, state, bot)
    uploader.playlist_due(config, state, bot, now_utc() + uploader.RETRY_AFTER)
    [playlist] = fake_youtube.lists.values()
    assert playlist["videos"] == ["yt1"] and fake_youtube.made == 1
