import copy
import json
import logging
from datetime import UTC, datetime, timedelta

import pytest

from autopilot import news, sealing, web
from autopilot.config import NewsSource
from autopilot.errors import AutopilotError, ConfigError, LLMError, ProviderError
from autopilot.facts import copied_phrase, unsupported_names, unsupported_numbers
from autopilot.llm.base import LLMClient
from autopilot.metadata import write_metadata
from autopilot.models import JobStatus, NewsItem, NewsStory, StoryStatus, Topic, now_utc
from autopilot.news import Scout, card_buttons, card_text, parse_feed
from autopilot.review_bot import ReviewBot, parse_update
from autopilot.schedule import publish_time
from autopilot.scriptwriter import ScriptDraft, news_problems, news_warnings, write_script
from autopilot.state import State
from autopilot.topics import mark_used, pick_topic
from autopilot.utils.logging import JsonFormatter
from autopilot.web import Page
from conftest import METADATA, SCRIPT, FakeProvider

SOURCE = "Konami confirmed that 2,240,000 accounts were exposed in December. " + "detail " * 90
TAKES = ["Change your password today.", "Delete accounts you never use.", "Stop reusing passwords."]


def item(title="Konami breach hits players", url="https://www.medianama.com/a", hours=3):
    published = now_utc() - timedelta(hours=hours)
    return NewsItem(source="MediaNama", title=title, url=url, published=published)


def make_story(**changes) -> NewsStory:
    values = {
        "headline": "Konami says player accounts leaked",
        "why": "You may have an account",
        "items": [item()],
        "source_url": "https://konami.com/notice",
        "publisher": "Konami",
        "source_text": SOURCE,
        "summary": "Konami says accounts were exposed.",
        "takes": TAKES,
        "status": StoryStatus.WAITING,
        "message_id": 7,
    }
    return NewsStory(**{**values, **changes})


# Facts


def test_numbers_must_be_in_the_source():
    assert unsupported_numbers("2240000 accounts, 3 tips", SOURCE) == []
    assert unsupported_numbers("5000 accounts", SOURCE) == ["5000"]
    assert unsupported_numbers("a 5% rise for ₹9", SOURCE) == ["5", "9"]
    assert unsupported_numbers(f"in {now_utc().year}", SOURCE) == []


def test_names_and_copied_wording():
    text = "Today Konami spoke. Then Sony and India replied."
    assert unsupported_names(text, SOURCE) == ["Sony"]
    long = "one two three four five six seven eight nine"
    assert (
        copied_phrase(f"He said: {long}.", [long.upper()])
        == "one two three four five six seven eight"
    )
    assert copied_phrase("one two three four five six seven", [long]) is None


def test_news_scripts_are_checked_against_the_source():
    data = copy.deepcopy(SCRIPT)
    assert news_problems(ScriptDraft.model_validate(data), make_story()) == []
    data["lines"][1]["text"] = "Over 9000 people were hit."
    data["lines"][2]["text"] = "Konami confirmed that 2,240,000 accounts were exposed in December."
    problems = news_problems(ScriptDraft.model_validate(data), make_story())
    assert "9000 is not in the source" in problems[0] and "copied" in problems[1]


# Reading the web


def test_private_addresses_are_refused(monkeypatch):
    for address in ("127.0.0.1", "10.0.0.5", "169.254.169.254"):
        answer = [(2, 1, 6, "", (address, 443))]
        monkeypatch.setattr(web.socket, "getaddrinfo", lambda *a, answer=answer, **k: answer)
        with pytest.raises(ProviderError, match="not a public site"):
            web.check_public("https://sneaky.example")
    with pytest.raises(ProviderError, match="Not a web link"):
        web.check_public("file:///etc/passwd")


def test_domains():
    assert web.on_domain("https://www.theverge.com/x", ["theverge.com"])
    assert web.on_domain("https://blog.wired.com/x", ["wired.com"])
    assert not web.on_domain("https://nottheverge.com", ["theverge.com"])


def test_page_text_and_links():
    body = "<p>" + "Konami published a notice about player accounts today. " * 12
    html = f'<html><body><article>{body}<a href="/n/1">the notice</a>.</p></article></body></html>'
    page = web.parse_html(html, "https://konami.com/x")
    assert "Konami published" in page.text
    assert ("the notice", "https://konami.com/n/1") in page.links


# Feeds


def test_feed_parsing_drops_undated_entries():
    body = b"""<rss version="2.0"><channel>
    <item><title>A &amp; B</title><link>https://a.com/1</link>
      <description><![CDATA[<p>Some <b>text</b></p>]]></description>
      <pubDate>Sun, 20 Dec 2026 04:00:00 GMT</pubDate></item>
    <item><title>No date</title><link>https://a.com/2</link></item></channel></rss>"""
    (entry,) = parse_feed(NewsSource(name="A", url="https://a.com/feed"), body)
    assert (entry.title, entry.summary) == ("A & B", "Some text")
    assert entry.published == datetime(2026, 12, 20, 4, tzinfo=UTC)


def test_old_headlines_are_dropped_and_one_bad_feed_is_tolerated(config, monkeypatch):
    feeds = {"MediaNama": [item(hours=2), item(url="https://m.com/old", hours=80)]}
    monkeypatch.setattr(news, "_fetch", lambda source: feeds.get(source.name, []))
    assert [i.url for i in news.collect(config.settings.news)] == ["https://www.medianama.com/a"]
    feeds.clear()
    with pytest.raises(AutopilotError, match="None of the news sources"):
        news.collect(config.settings.news)


# Scouting

PICKS = {
    "stories": [
        {"ids": [1], "headline": "Konami says player accounts leaked", "relevance": 9,
         "why": "Yours may be one"},
        {"ids": [2], "headline": "A chip firm changes its board", "relevance": 2,
         "why": "Industry only"},
    ]
}  # fmt: skip
CHOICES = {"choices": [{"story": 1, "link": 1, "publisher": "Konami"}]}
ANGLES = {
    "stories": [{"story": 1, "summary": "Konami says accounts were exposed.", "takes": TAKES}]
}
PAGES = {
    "https://www.medianama.com/a": Page(
        "https://www.medianama.com/a",
        "article",
        [("Konami's notice", "https://konami.com/notice"), ("tweet", "https://x.com/k/1")],
    ),
    "https://konami.com/notice": Page("https://konami.com/notice", SOURCE),
}


@pytest.fixture
def scout(config, state, bot, monkeypatch):
    config.settings.news.enabled = True
    headlines = [item(), item("Chip board changes", "https://www.medianama.com/b")]
    monkeypatch.setattr(news, "collect", lambda settings: headlines)

    def read(url, *, respect_robots=True):
        if url not in PAGES:
            raise ProviderError("gone")
        return PAGES[url]

    monkeypatch.setattr(news, "read_page", read)

    def make(**answers):
        replies = {"StoryPicks": PICKS, "SourceChoices": CHOICES, "AnglesList": ANGLES, **answers}
        provider = FakeProvider(**replies)
        return Scout(config, state, LLMClient([provider]), bot), provider

    return make


def test_story_is_traced_to_its_source_and_offered(scout, state, bot):
    scouting, provider = scout(StoryPicks=[PICKS, {"stories": []}])
    (story,) = scouting.run()
    assert (story.status, story.publisher) == (StoryStatus.WAITING, "Konami")
    assert story.source_url == "https://konami.com/notice"
    assert "x.com" not in provider.prompts[1]
    assert all(take in bot.messages[0] for take in TAKES)
    assert State(state.dir).stories[0].message_id == 1
    # The same event isn't offered twice.
    assert scouting.run() == []
    assert "- Konami says player accounts leaked" in provider.prompts[-1]


def test_story_without_a_source_waits_for_me(scout, bot):
    none = {"choices": [{"story": 1, "link": None, "publisher": ""}]}
    (story,) = scout(SourceChoices=none)[0].run()
    assert story.status == StoryStatus.NEEDS_SOURCE
    assert "couldn't get enough from an original source" in bot.messages[0]


def test_full_queue_and_open_stories_stop_the_search(scout, state):
    scouting, provider = scout()
    assert scouting.run(queue_full=True) == []
    state.stories = [make_story() for _ in range(3)]
    assert scouting.run() == [] and not provider.prompts


def test_old_stories_expire(scout, state):
    state.stories = [make_story(created_at=now_utc() - timedelta(hours=60))]
    scout()[0].run(queue_full=True)
    assert state.stories[0].status == StoryStatus.EXPIRED


def test_invented_numbers_in_takes_are_rejected(scout):
    bad = copy.deepcopy(ANGLES)
    bad["stories"][0]["takes"][0] = "90% of players should leave."
    scouting, provider = scout(AnglesList=bad)
    (story,) = scouting.run()
    assert "90 is not in its source" in provider.prompts[-1]
    assert story.status == StoryStatus.NEEDS_SOURCE and not story.takes


def test_restricted_sites_offer_no_article_button():
    story = make_story(status=StoryStatus.NEEDS_SOURCE, items=[item(url="https://www.wired.com/x")])
    assert len(card_buttons(story, ["wired.com"])[0]) == 1
    assert len(card_buttons(story, [])[0]) == 2
    assert "https://www.wired.com/x" in card_text(story)


# Choosing on Telegram


def tap(data, chat=42):
    message = {"chat": {"id": chat}}
    return {"update_id": 1, "callback_query": {"id": "c", "data": data, "message": message}}


def reply(text, to=7):
    message = {"chat": {"id": 42}, "text": text, "reply_to_message": {"message_id": to}}
    return {"update_id": 1, "message": message}


@pytest.fixture
def choose(config, state, bot):
    story = make_story()
    state.stories = [story]
    review = ReviewBot(config, state, bot)
    return story, lambda update: review.apply(parse_update(update, "42"))


def test_tapping_a_take(choose, state):
    story, act = choose
    assert parse_update(tap(f"take:{story.id}:1", chat=666), "42") is None
    act(tap(f"take:{story.id}:9"))
    assert story.status == StoryStatus.WAITING
    act(tap(f"take:{story.id}:2"))
    assert (story.status, story.take) == (StoryStatus.READY, TAKES[1])
    assert state.bot.produce_requested
    act(tap(f"skipstory:{story.id}"))
    assert story.status == StoryStatus.READY


def test_skipping(choose, state):
    story, act = choose
    act(tap(f"skipstory:{story.id}"))
    assert story.status == StoryStatus.SKIPPED and not state.bot.produce_requested


def test_replying_with_my_own_take_or_a_source(choose):
    story, act = choose
    act(reply("Konami should pay people back", to=999))
    assert story.status == StoryStatus.WAITING
    act(reply("see https://konami.com/other"))
    assert (story.status, story.source_url) == (StoryStatus.RESOLVING, "https://konami.com/other")
    story.status = StoryStatus.WAITING
    act(reply("Konami should pay people back"))
    assert (story.status, story.take) == (StoryStatus.READY, "Konami should pay people back")


def test_a_take_needs_a_source_first(choose, bot):
    story, act = choose
    story.status = StoryStatus.NEEDS_SOURCE
    act(reply("Konami should pay people back"))
    assert story.status == StoryStatus.NEEDS_SOURCE and "need a source" in bot.messages[-1]
    act(tap(f"usearticle:{story.id}"))
    assert story.status == StoryStatus.RESOLVING and story.publisher == "MediaNama"


def test_choosing_while_paused_does_not_start_a_run(choose, state):
    story, act = choose
    state.bot.paused = True
    act(tap(f"take:{story.id}:1"))
    assert story.status == StoryStatus.READY and not state.bot.produce_requested


# From story to video


def test_only_chosen_stories_become_videos(config, state, llm):
    config.settings.news.enabled = True
    state.stories = [make_story()]
    assert pick_topic(config, state, llm) == (None, [])
    state.stories[0].status, state.stories[0].take = StoryStatus.READY, TAKES[0]
    topic, _ = pick_topic(config, state, llm)
    assert (topic.source, topic.angle) == ("news", TAKES[0])
    mark_used(topic, state)
    assert state.stories[0].status == StoryStatus.USED


def test_news_script_and_metadata_use_the_source(config, state, make_job):
    take = "Tutorials should teach copying on day one"
    story = make_story(take=take, source_text=SOURCE + " 4")
    state.stories = [story]
    topic = Topic(title=story.headline, angle=take, source="news", story_id=story.id)
    job = make_job(JobStatus.IDEA, topic=topic, script=None)
    provider = FakeProvider()
    job.script = write_script(job, config, state, LLMClient([provider]))
    assert "<source>" in provider.prompts[0] and "Type hints" not in provider.prompts[0]
    assert "Python" in news_warnings(job.script, story)[0]
    meta = write_metadata(job, config, LLMClient([FakeProvider()]), story)
    assert "Source: Konami, https://konami.com/notice" in meta.description
    assert "Seen on MediaNama" in meta.description
    bad = {**METADATA, "title": "9000 accounts leaked"}
    with pytest.raises(LLMError, match="9000"):
        write_metadata(job, config, LLMClient([FakeProvider(VideoMetadata=bad)]), story)


def test_news_is_published_soon_but_respects_the_daily_limit(config, state, make_job):
    now = datetime(2026, 12, 20, 9, 2, 30, tzinfo=UTC)
    job = make_job(JobStatus.APPROVED, topic=Topic(title="x", source="news"))
    soon = publish_time(job, config, state, now)
    assert soon == datetime(2026, 12, 20, 9, 35, tzinfo=UTC)
    for hour in (10, 11):
        done = make_job(JobStatus.UPLOADED)
        done.youtube.publish_at = datetime(2026, 12, 20, hour, tzinfo=UTC)
    assert publish_time(job, config, state, now).day == 21
    other = make_job(JobStatus.APPROVED)
    assert publish_time(other, config, state, now) == datetime(2026, 12, 21, 7, 0, tzinfo=UTC)


# Privacy


@pytest.fixture
def sealed(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOPILOT_KEY", sealing.new_key())
    (tmp_path / "config").mkdir()
    return tmp_path


def test_state_round_trip_is_encrypted(sealed, monkeypatch):
    monkeypatch.setenv("CHANNEL_YAML", "channel: {name: Secret}")
    sealing.unseal(sealed)
    assert "Secret" in (sealed / "config" / "channel.yaml").read_text()
    (sealed / "state" / "jobs.json").write_text('["my private script"]')
    assert sealing.seal_state(sealed) is True
    assert sealing.seal_state(sealed) is False
    bundle = sealed / "sealed" / sealing.BUNDLE
    assert b"private" not in bundle.read_bytes()
    (sealed / "state" / "jobs.json").unlink()
    sealing.unseal(sealed)
    assert json.loads((sealed / "state" / "jobs.json").read_text()) == ["my private script"]


def test_real_state_is_never_replaced_by_mistake(sealed, monkeypatch):
    sealing.unseal(sealed)
    (sealed / "state" / "jobs.json").write_text("[]")
    sealing.seal_state(sealed)
    before = (sealed / "sealed" / sealing.BUNDLE).read_bytes()
    (sealed / "state" / sealing.MARKER).unlink()
    with pytest.raises(ConfigError, match="never unsealed"):
        sealing.seal_state(sealed)
    monkeypatch.setenv("AUTOPILOT_KEY", sealing.new_key())
    with pytest.raises(ConfigError, match="does not match"):
        sealing.unseal(sealed)
    assert (sealed / "sealed" / sealing.BUNDLE).read_bytes() == before


def test_missing_key_stops_the_run(tmp_path, monkeypatch):
    monkeypatch.delenv("AUTOPILOT_KEY", raising=False)
    with pytest.raises(ConfigError, match="AUTOPILOT_KEY"):
        sealing.unseal(tmp_path)


def test_only_final_videos_are_encrypted(sealed):
    folder = sealed / "output" / "ab12"
    folder.mkdir(parents=True)
    (folder / "ab12.mp4").write_bytes(b"movie")
    (folder / "ab12_small.mp4").write_bytes(b"small")
    assert sealing.seal_videos(sealed) == 1
    assert sealing.decrypt((folder / "ab12.mp4.enc").read_bytes()) == b"movie"


def test_public_logs_hide_text(monkeypatch):
    log = logging.getLogger("t")

    def render(*args, exc=None):
        info = (type(exc), exc, None) if exc else None
        return JsonFormatter().format(log.makeRecord("t", 20, "f", 1, args[0], args[1:], info))

    assert "Secret title" in render("Picked %r (%d)", "Secret title", 3)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert "Secret" not in render("Picked %r (%d)", "Secret title", 3)
    assert "HTTP 503" in render("x: %s", ProviderError("HTTP 503"))
    assert "Secret" not in render("x: %s", LLMError("Secret line"), exc=LLMError("Secret line"))
