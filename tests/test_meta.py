from datetime import timedelta

import pytest

from autopilot import meta
from autopilot.errors import AutopilotError, ProviderError
from autopilot.models import JobStatus, SocialPost, YouTubeInfo, now_utc


class FakeMeta:
    """Answers like Meta's Graph API and upload host, and records every request."""

    def __init__(self, status="FINISHED"):
        self.calls = []
        self.status = status
        self.refusals = 0  # uploads the upload host turns down, as it does with long videos
        self.refuse = {}  # a path ending, and the error Meta answers it with

    def __call__(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        path = url.split("/v27.0/")[-1]
        sent = kwargs.get("json") or {}
        for ending, error in self.refuse.items():
            story = sent.get("media_type") == "STORIES"
            if path.endswith(ending) and (ending != "/media" or story):  # stories only
                raise ProviderError(error)
        if path.endswith("video_reels") and kwargs.get("json", {}).get("upload_phase") == "start":
            body = {"video_id": "fbvid"}
        elif path.endswith("video_stories") and sent.get("upload_phase") == "start":
            body = {"video_id": "fbstory", "upload_url": "https://rupload.facebook.com/s/fbstory"}
        elif path.endswith("video_stories"):
            body = {"success": True, "post_id": "page_story"}
        elif path.endswith("/comments"):
            body = {"id": f"comment-{path.split('/')[0]}"}
        elif path.endswith("/photos"):
            body = {"id": "photo1"}
        elif path == "photo1" and method == "GET":
            body = {"images": [{"source": "https://cdn/small.jpg", "width": 320},
                               {"source": "https://cdn/cover.jpg", "width": 1080}]}  # fmt: skip
        elif path.endswith("/insights"):
            body = {"data": [
                {"name": "views", "values": [{"value": 1200}]},
                {"name": "reach", "total_value": {"value": 900}},
                {"name": "ig_reels_avg_watch_time", "values": [{"value": 15000}]},
            ]}  # fmt: skip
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


@pytest.fixture(autouse=True)
def teaser(monkeypatch, tmp_path):
    """The teaser is cut by FFmpeg, which test_teaser.py tests."""
    made = []

    def make(job, video, config):
        made.append(job.id)
        clip = tmp_path / f"{job.id}-teaser.mp4"
        clip.write_bytes(b"teaser bytes")
        return clip

    monkeypatch.setattr(meta, "make_teaser", make)
    return made


@pytest.fixture(autouse=True)
def cover(monkeypatch, tmp_path):
    """The cover is drawn by cover.py, which test_cover.py tests."""

    def make(job, video, config):
        image = tmp_path / f"{job.id}-cover.jpg"
        image.write_bytes(b"cover bytes")
        return image

    monkeypatch.setattr(meta, "make_cover", make)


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
    start, upload, finish, thumbnail = fake.calls
    assert thumbnail[1].endswith("fbvid/thumbnails")  # the designed cover, if Meta takes it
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
    assert create["share_to_feed"] is True  # the grid and followers' feeds, unless switched off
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


def test_instagram_feed_can_be_switched_off(fake, config, state, bot, scheduled):
    job, video = scheduled(-0.1)
    job.social["facebook"] = SocialPost(id="done")
    config.settings.share.instagram_feed = False
    assert meta.share_due(config, state, bot, lambda j, c: video) >= 1
    create = next(call[2]["json"] for call in fake.calls if call[1].endswith("/media"))
    assert create["share_to_feed"] is False


def live(job, *platforms, minutes=1):
    """The Reels on these platforms went live a few minutes ago."""
    for platform in platforms:
        job.social[platform] = SocialPost(
            id=f"{platform[:2]}reel", live_at=now_utc() - timedelta(minutes=minutes)
        )


def test_a_teaser_goes_to_each_story_once_the_reel_is_live(
    fake, config, state, bot, scheduled, teaser
):
    job, video = scheduled(-0.1)
    config.settings.share.comments = False
    live(job, "facebook", "instagram")
    assert meta.share_due(config, state, bot, lambda j, c: video) == 2
    create = next(c[2]["json"] for c in fake.calls if c[1].endswith("/media"))
    assert create == {"media_type": "STORIES", "upload_type": "resumable"}  # no caption
    fb_upload = next(c for c in fake.calls if c[1] == "https://rupload.facebook.com/s/fbstory")
    assert fb_upload[2]["data"] == b"teaser bytes"  # the teaser, not the whole Reel
    saved = state.job(job.id).social
    assert saved["facebook_story"].id == "page_story" and saved["instagram_story"].id == "igmedia"
    assert teaser == [job.id, job.id]
    assert any("Teaser in your Instagram story" in m for m in bot.messages)
    assert meta.share_due(config, state, bot, lambda j, c: video) == 0  # once


def test_no_story_before_the_reel_is_live_or_long_after(make_job):
    job = make_job(JobStatus.UPLOADED)
    now = now_utc()
    job.social["facebook"] = SocialPost(id="reel", live_at=now + timedelta(hours=2))
    assert not meta.story_due(job, "facebook", now)  # still scheduled
    assert meta.story_due(job, "facebook", now + timedelta(hours=3))
    assert not meta.story_due(job, "facebook", now + timedelta(hours=15))  # too old by then


def test_a_refused_story_is_told_once_and_tried_once_for_later_videos(
    fake, config, state, bot, scheduled
):
    config.settings.share.comments = False
    fake.refuse = {"/media": "Meta ig media failed: HTTP 400: stories need a business account"}
    first, video = scheduled(-0.1)
    live(first, "instagram")
    for _ in range(4):
        meta.share_due(config, state, bot, lambda j, c: video)
    assert state.job(first.id).social["instagram_story"].attempts == meta.MAX_ATTEMPTS
    told = [m for m in bot.messages if "Couldn't put the teaser" in m]
    assert len(told) == 1 and "Business accounts" in told[0]
    second, _ = scheduled(-0.1)
    live(second, "instagram")
    meta.share_due(config, state, bot, lambda j, c: video)
    assert state.job(second.id).social["instagram_story"].attempts == meta.MAX_ATTEMPTS  # one try
    assert sum("Couldn't put the teaser" in m for m in bot.messages) == 1
    fake.refuse = {}
    third, _ = scheduled(-0.1)
    live(third, "instagram")
    meta.share_due(config, state, bot, lambda j, c: video)
    assert state.job(third.id).social["instagram_story"].id and not state.bot.told  # works again


def test_the_question_is_posted_under_each_live_reel(fake, config, state, bot, scheduled):
    job, video = scheduled(-0.1)
    config.settings.share.stories = False
    live(job, "facebook", "instagram")
    meta.share_due(config, state, bot, lambda j, c: video)
    comments = [c for c in fake.calls if c[1].endswith("/comments")]
    assert [c[1].split("/")[-2] for c in comments] == ["fareel", "inreel"]
    assert all(c[2]["params"]["message"] == job.metadata.comment for c in comments)
    assert state.job(job.id).social["instagram"].comment_id == "comment-inreel"
    meta.share_due(config, state, bot, lambda j, c: video)
    assert sum(c[1].endswith("/comments") for c in fake.calls) == 2  # once each


def test_a_missing_comment_permission_is_explained_once(fake, config, state, bot, scheduled):
    config.settings.share.stories = False
    fake.refuse = {"/comments": 'HTTP 403: {"error":{"message":"(#10) Requires permission",'
                                '"code":10}}'}  # fmt: skip
    for _ in range(2):
        job, video = scheduled(-0.1)
        live(job, "instagram")
        meta.share_due(config, state, bot, lambda j, c, video=video: video)
        assert state.job(job.id).social["instagram"].comment_attempts == meta.MAX_ATTEMPTS
    told = [m for m in bot.messages if "instagram_manage_comments" in m]
    assert len(told) == 1 and "get_meta_token.py" in told[0]


@pytest.mark.parametrize(
    "error, missing",
    [
        ('HTTP 403: {"error":{"message":"(#10) Application does not have permission"}}', True),
        ('HTTP 400: {"error":{"code":200,"message":"Requires extended permission"}}', True),
        ('HTTP 400: {"error":{"code":100,"message":"Invalid parameter"}}', False),
        ("Meta comments failed: HTTP 500", False),
    ],
)
def test_missing_permissions_are_recognized(error, missing):
    assert meta.lacks_permission(ProviderError(error)) is missing


def test_instagram_insights_read_both_answer_shapes(fake):
    found = meta.instagram_insights("igmedia")
    assert found == {"views": 1200, "reach": 900, "ig_reels_avg_watch_time": 15000}
    assert fake.calls[0][2]["params"]["metric"] == ",".join(meta.IG_METRICS)


def test_the_reel_gets_the_designed_cover_through_a_hidden_photo(
    fake, config, state, bot, scheduled
):
    job, video = scheduled(-0.1)
    job.social["facebook"] = SocialPost(id="done")
    config.settings.share.stories = config.settings.share.comments = False
    assert meta.share_due(config, state, bot, lambda j, c: video) == 1
    upload = next(c for c in fake.calls if c[1].endswith("page/photos"))
    assert upload[2]["data"] == {"published": "false"}  # never shows on the Page
    create = next(c[2]["json"] for c in fake.calls if c[1].endswith("/media"))
    assert create["cover_url"] == "https://cdn/cover.jpg" and "thumb_offset" not in create
    publish = next(i for i, c in enumerate(fake.calls) if c[1].endswith("media_publish"))
    delete = next(i for i, c in enumerate(fake.calls) if c[0] == "DELETE")
    assert fake.calls[delete][1].endswith("/photo1") and delete > publish  # tidied up after


def test_without_a_cover_the_hook_frame_is_used(fake, config, state, bot, scheduled, monkeypatch):
    job, video = scheduled(-0.1)
    job.social["facebook"] = SocialPost(id="done")
    config.settings.share.stories = config.settings.share.comments = False

    def broken(job, video, config):
        raise AutopilotError("no frame")

    monkeypatch.setattr(meta, "make_cover", broken)
    meta.share_due(config, state, bot, lambda j, c: video)
    create = next(c[2]["json"] for c in fake.calls if c[1].endswith("/media"))
    assert create["thumb_offset"] == 800 and "cover_url" not in create
    assert state.job(job.id).social["instagram"].id == "igmedia"


def test_facebook_reels_get_the_cover_even_when_already_scheduled(
    fake, config, state, bot, scheduled
):
    job, video = scheduled(5)
    job.social["facebook"] = SocialPost(id="oldreel")  # scheduled before covers existed
    state.save_job(job)
    meta.share_due(config, state, bot, lambda j, c: video)
    assert any(c[1].endswith("oldreel/thumbnails") for c in fake.calls)
    assert state.job(job.id).social["facebook"].cover_set
    calls = len(fake.calls)
    meta.share_due(config, state, bot, lambda j, c: video)
    assert len(fake.calls) == calls  # once


def test_a_refused_facebook_cover_is_told_once(fake, config, state, bot, scheduled):
    job, video = scheduled(5)
    fake.refuse = {"/thumbnails": "Meta thumbnails failed: HTTP 400: not for reels"}
    assert meta.share_due(config, state, bot, lambda j, c: video) == 1  # posted anyway
    assert state.job(job.id).social["facebook"].id == "fbvid"
    for _ in range(meta.MAX_ATTEMPTS + 1):
        meta.share_due(config, state, bot, lambda j, c: video)
    assert state.job(job.id).social["facebook"].cover_attempts == meta.MAX_ATTEMPTS
    assert sum("didn't take the cover" in m for m in bot.messages) == 1
