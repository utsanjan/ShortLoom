from datetime import timedelta

import pytest

from autopilot import meta
from autopilot.errors import ProviderError
from autopilot.models import JobStatus, SocialPost, YouTubeInfo, now_utc


class FakeMeta:
    """Answers like Meta's Graph API and upload host, and records every request."""

    def __init__(self, status="FINISHED"):
        self.calls = []
        self.status = status
        self.refusals = 0  # uploads the upload host turns down, as it does with long videos

    def __call__(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        path = url.split("/v27.0/")[-1]
        if path.endswith("video_reels") and kwargs.get("json", {}).get("upload_phase") == "start":
            body = {"video_id": "fbvid"}
        elif path.endswith("/media"):
            body = {"id": "container"}
        elif "rupload" in url and self.refusals:
            self.refusals -= 1
            raise ProviderError(
                'Meta video upload failed: HTTP 400: {"debug_info":{"retriable":false,'
                '"type":"ProcessingFailedError","message":"Request processing failed"}}'
            )
        elif "rupload" in url:
            body = {"success": True}
        elif path == "container":
            body = {"status_code": self.status, "status": "why"}
        elif path.endswith("media_publish"):
            body = {"id": "igmedia"}
        elif path == "igmedia":
            body = {"permalink": "https://www.instagram.com/reel/abc/"}
        else:
            body = {"success": True}
        return type("Answer", (), {"json": lambda self: body})()


@pytest.fixture
def fake(monkeypatch):
    fake = FakeMeta()
    monkeypatch.setattr(meta, "request", fake)
    monkeypatch.setenv("META_PAGE_ID", "page")
    monkeypatch.setenv("META_PAGE_TOKEN", "page-token")
    monkeypatch.setenv("META_IG_USER_ID", "ig")
    return fake


@pytest.fixture
def scheduled(make_job, config, tmp_path):
    def make(hours):
        video = tmp_path / "v.mp4"
        video.write_bytes(b"video bytes")
        info = YouTubeInfo(video_id="yt", publish_at=now_utc() + timedelta(hours=hours))
        return make_job(JobStatus.UPLOADED, youtube=info), video

    return make


def test_platforms_need_keys_and_can_be_switched_off(config, monkeypatch):
    assert meta.platforms(config) == []
    monkeypatch.setenv("META_PAGE_ID", "page")
    monkeypatch.setenv("META_PAGE_TOKEN", "token")
    assert meta.platforms(config) == ["facebook"]
    monkeypatch.setenv("META_IG_USER_ID", "ig")
    assert meta.platforms(config) == ["facebook", "instagram"]
    config.settings.share.facebook = False
    assert meta.platforms(config) == ["instagram"]


def test_facebook_is_scheduled_for_the_youtube_time(fake, config, state, bot, scheduled):
    job, video = scheduled(5)
    assert meta.share_due(config, state, bot, lambda j, c: video) == 1
    start, upload, finish = fake.calls
    assert start[2]["json"] == {"upload_phase": "start"}
    assert upload[1] == "https://rupload.facebook.com/video-upload/v27.0/fbvid"
    assert upload[2]["headers"]["file_size"] == str(len(b"video bytes"))
    assert upload[2]["headers"]["Authorization"] == "OAuth page-token"
    assert finish[2]["params"]["video_state"] == "SCHEDULED"
    assert finish[2]["params"]["scheduled_publish_time"] == int(job.youtube.publish_at.timestamp())
    assert "#reels" in finish[2]["params"]["description"]
    assert "#shorts" not in finish[2]["params"]["description"]
    assert job.social["facebook"].url == "https://www.facebook.com/reel/fbvid"
    assert "instagram" not in job.social  # not its time yet
    assert bot.messages[-1].startswith("📘 Scheduled on Facebook")
    assert meta.share_due(config, state, bot, lambda j, c: video) == 0  # done once


def test_instagram_publishes_when_the_time_has_come(fake, config, state, bot, scheduled):
    job, video = scheduled(-0.1)
    job.social["facebook"] = SocialPost(id="done")
    waits = []
    fake.status = "IN_PROGRESS"

    def sleep(seconds):
        waits.append(seconds)
        fake.status = "FINISHED"

    post = meta.post_instagram(video, meta.caption(job), job.id, sleep=sleep)
    create = fake.calls[0][2]["json"]
    assert create["media_type"] == "REELS" and create["upload_type"] == "resumable"
    assert create["share_to_feed"] is False  # the Reels tab only, unless asked otherwise
    assert fake.calls[1][1] == "https://rupload.facebook.com/ig-api-upload/v27.0/container"
    assert waits == [meta.POLL_SECONDS]
    assert post.id == "igmedia" and post.url == "https://www.instagram.com/reel/abc/"


def uploads(fake):
    return sum("rupload" in call[1] for call in fake.calls)


def test_a_refused_upload_that_finishes_anyway_is_published(fake, scheduled):
    job, video = scheduled(-0.1)
    fake.refusals = 1  # what happened to a 37 second reel: refused, but processed all the same
    post = meta.post_instagram(video, meta.caption(job), job.id, sleep=lambda s: None)
    assert uploads(fake) == 1
    assert post.id == "igmedia"


def test_a_refused_upload_that_never_finishes_is_sent_again(fake, scheduled):
    job, video = scheduled(-0.1)
    fake.refusals, fake.status = 1, "IN_PROGRESS"
    waits = []

    def sleep(seconds):
        waits.append(seconds)
        if uploads(fake) == 2:
            fake.status = "FINISHED"

    post = meta.post_instagram(video, meta.caption(job), job.id, sleep=sleep)
    assert uploads(fake) == 2 and post.id == "igmedia"
    assert len(waits) == meta.AFTER_REFUSAL + 1  # three minutes, then one wait for the second


def test_two_refused_uploads_give_up_with_the_reason(fake, scheduled):
    job, video = scheduled(-0.1)
    fake.refusals, fake.status = 2, "IN_PROGRESS"
    with pytest.raises(ProviderError, match="ProcessingFailedError"):
        meta.post_instagram(video, meta.caption(job), job.id, sleep=lambda s: None)
    assert uploads(fake) == 2
    assert not any(call[1].endswith("media_publish") for call in fake.calls)


def test_a_failing_platform_gives_up_after_three_tries(fake, config, state, bot, scheduled):
    job, video = scheduled(-0.1)
    job.social["facebook"] = SocialPost(id="done")
    fake.status = "ERROR"
    for _ in range(4):
        meta.share_due(config, state, bot, lambda j, c: video)
    post = state.job(job.id).social["instagram"]
    assert post.attempts == 3 and "couldn't process" in post.error
    assert sum("Couldn't post to Instagram" in m for m in bot.messages) == 1


def test_old_videos_and_pauses_are_left_alone(fake, config, state, bot, scheduled):
    job, video = scheduled(-60)
    assert not meta.due(job, "instagram", now_utc()) and not meta.due(job, "facebook", now_utc())
    scheduled(5)
    state.bot.paused = True
    assert meta.share_due(config, state, bot, lambda j, c: video) == 0 and not fake.calls


def test_a_rejected_upload_is_an_error(fake, monkeypatch, tmp_path):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x")
    fake_answer = {"debug_info": {"message": "unauthorized"}}
    monkeypatch.setattr(
        meta, "request", lambda *a, **k: type("A", (), {"json": lambda s: fake_answer})()
    )
    with pytest.raises(ProviderError, match="upload failed"):
        meta._upload("https://rupload.facebook.com/x", video, None)


def test_captions_fit_instagram(make_job):
    job = make_job(JobStatus.UPLOADED)
    job.metadata.description = "x" * 3000
    assert len(meta.caption(job)) == meta.MAX_CAPTION


def test_instagram_feed_can_be_switched_back_on(fake, config, state, bot, scheduled):
    job, video = scheduled(-0.1)
    job.social["facebook"] = SocialPost(id="done")
    config.settings.share.instagram_feed = True
    assert meta.share_due(config, state, bot, lambda j, c: video) == 1
    create = next(call[2]["json"] for call in fake.calls if call[1].endswith("/media"))
    assert create["share_to_feed"] is True
