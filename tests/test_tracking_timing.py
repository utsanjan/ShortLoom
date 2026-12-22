import math
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from autopilot import meta, timing, tracking, youtube
from autopilot.analytics import summary_text
from autopilot.config import Schedule
from autopilot.models import (
    JobStatus,
    Performance,
    Snapshot,
    SocialPost,
    VideoStats,
    YouTubeInfo,
)
from autopilot.schedule import next_free_slot, upcoming_slot
from autopilot.state import State
from autopilot.tracking import lift, take_snapshots

INDIA = ZoneInfo("Asia/Kolkata")
LIVE = datetime(2026, 12, 21, 13, 30, tzinfo=UTC)
TWO_TIMES = Schedule(publish_slots=["12:30", "19:00"], max_videos_per_day=1)


@pytest.fixture
def keys(monkeypatch):
    for name in ("YOUTUBE_REFRESH_TOKEN", "META_PAGE_ID", "META_PAGE_TOKEN", "META_IG_USER_ID"):
        monkeypatch.setenv(name, "set")


@pytest.fixture
def video(make_job):
    """A published video with one day's views on YouTube, at a given local time."""

    def make(day: date, slot: str = "19:00", views: int = 100, **platforms: int):
        at = datetime.combine(day, time.fromisoformat(slot), INDIA).astimezone(UTC)
        counts = {"youtube": views, **platforms}
        shots = [
            Snapshot(platform=name, age="1d", taken_at=at + timedelta(days=1), views=count)
            for name, count in counts.items()
        ]
        info = YouTubeInfo(video_id=f"v{day.isoformat()}", publish_at=at, uploaded_at=at)
        return make_job(JobStatus.PUBLISHED, youtube=info, snapshots=shots)

    return make


def test_numbers_are_saved_once_at_each_age(config, state, bot, make_job, keys, monkeypatch):
    social = {
        "instagram": SocialPost(id="ig1", live_at=LIVE + timedelta(minutes=10)),
        "facebook": SocialPost(id="fb1", live_at=LIVE),
    }
    info = YouTubeInfo(video_id="yt1", publish_at=LIVE, uploaded_at=LIVE - timedelta(days=2))
    job = make_job(JobStatus.PUBLISHED, youtube=info, social=social)
    asked = []

    def counts(name, numbers):
        def read(key, job_id=None):
            asked.append(name)
            return numbers if name != "youtube" else {"yt1": numbers}

        return read

    monkeypatch.setattr(tracking.youtube, "statistics", counts("youtube", {"views": 35}))
    instagram = {"views": 25, "reach": 9, "shares": 1, "saved": 2, "reels_skip_rate": 38.5}
    monkeypatch.setattr(tracking.meta, "instagram_insights", counts("instagram", instagram))
    monkeypatch.setattr(tracking.meta, "facebook_numbers", counts("facebook", {"views": 180}))

    assert take_snapshots(config, state, bot, LIVE + timedelta(hours=2)) == 0  # too young
    # Instagram went live 10 minutes later, so it isn't 3 hours old yet.
    assert take_snapshots(config, state, bot, LIVE + timedelta(hours=3, minutes=5)) == 2
    assert take_snapshots(config, state, bot, LIVE + timedelta(hours=3, minutes=20)) == 1
    assert take_snapshots(config, state, bot, LIVE + timedelta(hours=4)) == 0  # already saved
    assert take_snapshots(config, state, bot, LIVE + timedelta(days=1, hours=1)) == 3
    # A week's numbers taken days late would flatter the video, so they are skipped.
    assert take_snapshots(config, state, bot, LIVE + timedelta(days=11)) == 0
    assert asked == ["youtube", "facebook", "instagram", "youtube", "facebook", "instagram"]
    saved = State(state.dir).job(job.id)
    assert [(s.platform, s.age) for s in saved.snapshots] == [
        ("youtube", "3h"), ("facebook", "3h"), ("instagram", "3h"),
        ("youtube", "1d"), ("facebook", "1d"), ("instagram", "1d"),
    ]  # fmt: skip
    reel = tracking.snapshot(saved, "instagram", "1d")
    assert (reel.views, reel.reach, reel.shares, reel.saves, reel.skip_rate) == (25, 9, 1, 2, 38.5)
    assert tracking.snapshot(saved, "facebook", "1d").views == 180


def test_one_platform_failing_leaves_the_others(config, state, bot, make_job, keys, monkeypatch):
    from autopilot.errors import ProviderError

    social = {"facebook": SocialPost(id="fb1", live_at=LIVE)}
    make_job(JobStatus.PUBLISHED, youtube=YouTubeInfo(video_id="yt1", publish_at=LIVE),
             social=social)  # fmt: skip

    def fail(ids):
        raise ProviderError("YouTube statistics: quota")

    monkeypatch.setattr(tracking.youtube, "statistics", fail)
    monkeypatch.setattr(tracking.meta, "facebook_numbers", lambda video, job_id: {"views": 9})
    assert take_snapshots(config, state, bot, LIVE + timedelta(hours=3)) == 1
    monkeypatch.setattr(tracking.youtube, "statistics", lambda ids: {"yt1": {"views": 4}})
    assert take_snapshots(config, state, bot, LIVE + timedelta(hours=3, minutes=15)) == 1


def test_a_missing_instagram_permission_is_told_once(config, state, bot, make_job, keys,
                                                     monkeypatch):  # fmt: skip
    from autopilot.errors import ProviderError

    social = {"instagram": SocialPost(id="ig1", live_at=LIVE)}
    make_job(JobStatus.PUBLISHED, social=social)

    def refuse(media, job_id):
        raise ProviderError('Meta insights: {"code": 10, "message": "no permission"}')

    monkeypatch.setattr(tracking.meta, "instagram_insights", refuse)
    for minutes in (0, 15, 30):
        take_snapshots(config, state, bot, LIVE + timedelta(hours=3, minutes=minutes))
    assert len(bot.messages) == 1 and "instagram_manage_insights" in bot.messages[0]


def test_lift_compares_a_video_with_the_usual_at_its_age(video):
    first, second, third = (video(date(2026, 12, n), views=10) for n in (1, 2, 3))
    assert lift(first, [first, second, third]) is None  # two others are too few for a usual
    star = video(date(2026, 12, 4), views=43)
    jobs = [first, second, third, star]
    assert lift(star, jobs) == pytest.approx(math.log(44 / 11))
    assert lift(first, jobs) == pytest.approx(0)  # the usual of 10, 10 and 43 is 10
    far = video(date(2027, 3, 1), views=10)  # months later, the usual of then counts
    assert lift(far, [*jobs, far]) is None
    # On several platforms, the ratios are averaged in logs.
    both = video(date(2026, 12, 5), views=43, facebook=50)
    others = [video(date(2026, 12, n), views=10, facebook=50) for n in (6, 7, 8)]
    assert lift(both, [*others, both]) == pytest.approx(math.log(44 / 11) / 2)


def test_a_video_far_above_the_usual_is_told_once(config, state, bot, make_job, keys,
                                                  monkeypatch):  # fmt: skip
    for n in range(3):  # the usual: 40 views after 3 hours, 90 after a day
        at = LIVE - timedelta(days=10 - n)
        shots = [Snapshot(platform="youtube", age=age, taken_at=at, views=views)
                 for age, views in (("3h", 40), ("1d", 90))]  # fmt: skip
        make_job(JobStatus.PUBLISHED, youtube=YouTubeInfo(video_id=f"old{n}", publish_at=at),
                 snapshots=shots)  # fmt: skip
    monkeypatch.setattr(tracking.meta, "platforms", lambda config: [])
    views = {"views": 520}
    monkeypatch.setattr(tracking.youtube, "statistics", lambda ids: {"new": views})
    job = make_job(JobStatus.PUBLISHED, youtube=YouTubeInfo(video_id="new", publish_at=LIVE))
    take_snapshots(config, state, bot, LIVE + timedelta(hours=3))
    assert bot.messages == [
        f"🚀 “{job.metadata.title}” is taking off on YouTube: 520 views in 3 hours, 13 times "
        "your usual.\nReply to its comments while it spreads: replies count as engagement, and "
        "a conversation keeps it in people's feeds."
    ]
    views["views"] = 5000
    take_snapshots(config, state, bot, LIVE + timedelta(days=1))
    assert len(bot.messages) == 1 and State(state.dir).job(job.id).takeoff_told


def test_an_ordinary_video_is_not_called_a_takeoff(config, state, bot, make_job, keys,
                                                   monkeypatch):  # fmt: skip
    for n in range(3):  # a usual of 10 views: 3 times that is still too few to tell me
        at = LIVE - timedelta(days=10 - n)
        shot = Snapshot(platform="youtube", age="3h", taken_at=at, views=10)
        make_job(JobStatus.PUBLISHED, youtube=YouTubeInfo(video_id=f"old{n}", publish_at=at),
                 snapshots=[shot])  # fmt: skip
    monkeypatch.setattr(tracking.meta, "platforms", lambda config: [])
    monkeypatch.setattr(tracking.youtube, "statistics", lambda ids: {"new": {"views": 150}})
    make_job(JobStatus.PUBLISHED, youtube=YouTubeInfo(video_id="new", publish_at=LIVE))
    take_snapshots(config, state, bot, LIVE + timedelta(hours=3))
    assert bot.messages == []


def test_youtube_counts_are_read_fifty_at_a_time(monkeypatch):
    asked = []

    class Request:
        def __init__(self, ids):
            self.ids = ids

        def execute(self, num_retries=0):
            stats = {"viewCount": "7", "likeCount": "1"}
            return {"items": [{"id": v, "statistics": stats} for v in self.ids]}

    class Videos:
        def list(self, part, id):
            asked.append(id.split(","))
            return Request(id.split(","))

    class Api:
        def videos(self):
            return Videos()

    monkeypatch.setattr(youtube, "data_api", lambda: Api())
    found = youtube.statistics([f"v{n}" for n in range(60)])
    assert [len(ids) for ids in asked] == [50, 10]
    assert found["v59"] == {"views": 7, "likes": 1, "comments": 0}


def test_facebook_counts_need_no_insights_permission(monkeypatch):
    asked = {}

    def graph(method, path, job_id, **kwargs):
        asked.update(path=path, **kwargs)
        return {"views": 180, "likes": {"data": [], "summary": {"total_count": 3}},
                "comments": {"summary": {"total_count": 1}}, "id": "fb1"}  # fmt: skip

    monkeypatch.setattr(meta, "_graph", graph)
    assert meta.facebook_numbers("fb1") == {"views": 180, "likes": 3, "comments": 1}
    assert asked["path"] == "fb1" and "insights" not in asked["params"]["fields"]


def test_one_time_a_day_leaves_nothing_to_learn(state):
    one = Schedule(publish_slots=["19:00"], max_videos_per_day=1)
    assert timing.ranking(state, one) is None and timing.summary(state, one) == ""
    two = Schedule(publish_slots=["12:30", "19:00"], max_videos_per_day=2)
    assert timing.ranking(state, two) is None  # both are used every day


def test_each_day_has_one_order_that_every_run_agrees_on(state):
    order = timing.ranking(state, TWO_TIMES)
    days = [date(2027, 1, 1) + timedelta(days=n) for n in range(100)]
    firsts = [order(day)[0] for day in days]
    assert firsts == [timing.ranking(state, TWO_TIMES)(day)[0] for day in days]
    assert all(sorted(order(day)) == ["12:30", "19:00"] for day in days)
    # Nothing is known yet, so both times are tried about as often.
    assert 30 <= firsts.count("19:00") <= 70


def test_the_time_that_reaches_more_people_gets_most_days(state, video):
    for n in range(24):
        slot = "19:00" if n % 2 else "12:30"
        views = (300 if slot == "19:00" else 100) * (1 + n % 3)
        video(date(2026, 11, 1) + timedelta(days=n), slot, views)
    order = timing.ranking(state, TWO_TIMES)
    firsts = [order(date(2027, 1, 1) + timedelta(days=n))[0] for n in range(200)]
    assert firsts.count("19:00") >= 180
    morning = datetime(2027, 1, 5, 2, 0, tzinfo=UTC)  # 07:30 in India
    slot = upcoming_slot(state, TWO_TIMES, morning)
    assert slot.astimezone(INDIA).strftime("%H:%M") == order(date(2027, 1, 5))[0]
    text = timing.summary(state, TWO_TIMES)
    assert text.startswith("⏰ Best publish time so far: 19:00, reaching ")
    assert "% more people in a video's first day than your times on average" in text
    assert text.endswith("(12 videos). It gets almost every day.")


def test_a_time_keeps_its_lead_once_it_gets_most_days(state, video):
    """Against a plain usual, the lead would melt away, as the usual becomes that time."""
    for n in range(56):
        if n < 14:  # two weeks of trying both, then 19:00 on six days of seven
            slot = "19:00" if n % 2 else "12:30"
        else:
            slot = "12:30" if n % 7 == 0 else "19:00"
        growth = 1.05 ** (n // 7)  # and the channel grows every week
        video(
            date(2026, 11, 1) + timedelta(days=n),
            slot,
            round(100 * growth * (1.3 if slot == "19:00" else 1)),
        )
    fit = timing.effects(state, TWO_TIMES)
    assert fit.mean[1] - fit.mean[0] == pytest.approx(math.log(1.3), abs=0.05)
    assert fit.videos == {"12:30": 13, "19:00": 43}


def test_one_viral_video_does_not_decide_the_time(state, video):
    for n in range(6):
        slot = "19:00" if n % 2 else "12:30"
        views = 10_000 if n == 1 else 100  # one lucky video at 19:00
        video(date(2026, 11, 1) + timedelta(days=n), slot, views)
    order = timing.ranking(state, TWO_TIMES)
    firsts = [order(date(2027, 1, 1) + timedelta(days=n))[0] for n in range(200)]
    assert firsts.count("12:30") >= 60  # the other time is still tried often
    assert timing.summary(state, TWO_TIMES).endswith("too few to tell.")


def test_the_order_decides_which_time_a_day_gets():
    now = datetime(2026, 12, 20, 2, 0, tzinfo=UTC)  # 07:30 in India
    later_first = next_free_slot(TWO_TIMES, [], now, lambda day: ["19:00", "12:30"])
    assert later_first == datetime(2026, 12, 20, 13, 30, tzinfo=UTC)
    # Once the day's best time has passed, the day's next time is taken.
    noon = datetime(2026, 12, 20, 8, 0, tzinfo=UTC)  # 13:30 in India
    assert next_free_slot(TWO_TIMES, [], noon, lambda day: ["12:30", "19:00"]) == later_first


def test_who_stayed_combines_youtube_and_instagram():
    stats = VideoStats(job_id="a", video_id="b", title="t", format_id="f", views=100,
                       engaged_views=80, ig_views=300, ig_skip_rate=40)  # fmt: skip
    assert stats.stayed == pytest.approx((100 * 80 + 300 * 60) / 400)
    assert VideoStats(job_id="a", video_id="b", title="t", format_id="f").stayed is None


def test_the_weekly_message_says_what_was_learned():
    videos = [
        VideoStats(job_id="a", video_id="a", title="Paperclip heist", format_id="f", views=100,
                   engaged_views=80, avg_view_pct=70, shares=4, ig_views=10, ig_shares=8),
        VideoStats(job_id="b", video_id="b", title="Printer scam", format_id="f", views=100,
                   engaged_views=50, avg_view_pct=60),
    ]  # fmt: skip
    text = summary_text(Performance(videos=videos), ["Usual first day: YouTube 30 views", ""])
    assert "Strongest opening: 80% stayed past the first seconds of “Paperclip heist”" in text
    assert "Most shared: “Paperclip heist”, 12 shares" in text
    assert "\n\nUsual first day: YouTube 30 views\n" in text


def test_the_usual_first_day_on_each_platform(video):
    jobs = [video(date(2026, 12, n), views=10 * n, instagram=5) for n in (1, 2, 3)]
    assert tracking.usual_text(jobs) == "Usual first day: YouTube 20, Instagram 5 views"
    assert tracking.usual_text(jobs[:2]) == ""
