import base64
import copy
import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from autopilot import sealing, stories, web
from autopilot.config import StorySource
from autopilot.errors import AutopilotError, ConfigError, LLMError, ProviderError
from autopilot.facts import (
    all_numbers_known,
    copied_phrase,
    unsupported_names,
    unsupported_numbers,
)
from autopilot.llm.base import LLMClient
from autopilot.metadata import write_metadata
from autopilot.models import (
    Graphic,
    JobStatus,
    Snapshot,
    Story,
    StoryItem,
    StoryStatus,
    Topic,
    YouTubeInfo,
    now_utc,
)
from autopilot.review_bot import ReviewBot, parse_update
from autopilot.schedule import publish_time
from autopilot.scriptwriter import (
    NOT_CHECKED,
    Narration,
    source_problems,
    story_warnings,
    write_script,
)
from autopilot.state import State
from autopilot.stories import Scout, card_buttons, card_text, parse_feed
from autopilot.topics import mark_used, pick_topic
from autopilot.utils.logging import JsonFormatter
from autopilot.web import Page
from conftest import METADATA, NARRATION, FakeProvider, narration

SOURCE = "Konami confirmed that 2,240,000 accounts were exposed in December. " + "detail " * 90
TAKES = ["Change your password today.", "Delete accounts you never use.", "Stop reusing passwords."]


def item(title="Konami breach hits players", url="https://www.medianama.com/a", hours=3):
    published = now_utc() - timedelta(hours=hours)
    return StoryItem(source="MediaNama", title=title, url=url, published=published)


def make_story(**changes) -> Story:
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
    return Story(**{**values, **changes})


# Facts


def test_numbers_must_be_in_the_source():
    assert unsupported_numbers("2240000 accounts, 3 tips", SOURCE) == []
    assert unsupported_numbers("5000 accounts", SOURCE) == ["5000"]
    assert unsupported_numbers("a 5% rise for ₹9", SOURCE) == ["5", "9"]
    assert unsupported_numbers(f"in {now_utc().year}", SOURCE) == []


def test_numbers_spelled_out_in_the_source_count():
    source = "Fifty terminals, nine seconds, twenty-five calls, three hundred thousand computers."
    assert unsupported_numbers("50 and 25, then 300,000", source) == []
    assert unsupported_numbers("51 of 30,000", source) == ["51", "30000"]
    assert all_numbers_known("9 seconds", source) and not all_numbers_known("8 seconds", source)
    assert all_numbers_known("250", "two hundred and fifty") and all_numbers_known(
        "100", "a hundred"
    )


def test_names_and_copied_wording():
    text = "Today Konami spoke. Then Sony and India replied."
    assert unsupported_names(text, SOURCE) == ["Sony"]
    long = "one two three four five six seven eight nine"
    assert (
        copied_phrase(f"He said: {long}.", [long.upper()])
        == "one two three four five six seven eight"
    )
    assert copied_phrase("one two three four five six seven", [long]) is None


def test_scripts_are_checked_against_the_source():
    def problems(*changed: str, source: str = SOURCE) -> list[str]:
        lines = [NARRATION["lines"][0], *changed, *NARRATION["lines"][len(changed) + 1 :]]
        draft = Narration.model_validate(narration(lines=lines))
        return source_problems(draft, make_story(source_text=source))

    assert problems() == []
    copied = "Konami confirmed that 2,240,000 accounts were exposed in December."
    first, second = problems("Over 9000 people were hit.", copied)
    assert "9000 is not in the source" in first and "copied" in second
    claim = "Online posts claim you have to pay."
    assert "doesn't report 'Online posts'" in problems(claim)[0]
    assert problems(claim, source=SOURCE + "It said online posts were wrong.") == []
    assert "replace 'tomorrow'" in problems("Accounts close tomorrow.")[0]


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


def test_unproven_claims_are_flagged_for_me(make_job):
    script = make_job(JobStatus.SCRIPTED).script
    story = make_story(source_text="Two men allegedly moved the money.")
    (warning,) = [w for w in story_warnings(script, story) if "alleged" in w]
    assert "states nothing unproven" in warning
    script.lines[0].text = "Two men allegedly moved the money."
    assert not any("unproven" in w for w in story_warnings(script, story))


# Feeds


def test_feed_parsing_drops_undated_entries():
    body = b"""<rss version="2.0"><channel>
    <item><title>A &amp; B</title><link>https://a.com/1</link>
      <description><![CDATA[<p>Some <b>text</b></p>]]></description>
      <pubDate>Sun, 20 Dec 2026 04:00:00 GMT</pubDate></item>
    <item><title>No date</title><link>https://a.com/2</link></item></channel></rss>"""
    (entry,) = parse_feed(StorySource(name="A", url="https://a.com/feed"), body)
    assert (entry.title, entry.summary) == ("A & B", "Some text")
    assert entry.published == datetime(2026, 12, 20, 4, tzinfo=UTC)


def test_old_headlines_are_dropped_and_one_bad_feed_is_tolerated(config, monkeypatch):
    settings = config.settings.stories
    settings.sources = [StorySource(name=name, url="https://a.com/feed") for name in ("A", "B")]
    feeds = {"A": [item(hours=2), item(url="https://m.com/old", hours=80)]}
    monkeypatch.setattr(stories, "_fetch", lambda source, seen: feeds.get(source.name, []))
    assert [i.url for i in stories.collect(settings)] == ["https://www.medianama.com/a"]
    assert stories.collect(settings, {"https://www.medianama.com/a"}) == []
    feeds.clear()
    with pytest.raises(AutopilotError, match="None of the story sources"):
        stories.collect(settings)


# Wikipedia

TYPO = "https://en.wikipedia.org/wiki/Bangladesh_Bank_robbery"


def test_wikipedia_offers_unseen_articles_that_hold_a_story(config, monkeypatch):
    def page(title, length=20_000):
        return {"title": title, "length": length, "extract": f"{title} was real."}

    pages = [page("Bangladesh Bank robbery"), page("Samy (computer worm)")]
    pages += [page("Seen before"), page("Stub", length=900), page("List of hacks")]
    asked = []

    def answer(**params):
        asked.append(params)
        if params.get("list"):
            return {"categorymembers": [{"title": p["title"]} for p in pages]}
        wanted = params["titles"].split("|")
        return {"pages": [p for p in pages if p["title"] in wanted]}

    monkeypatch.setattr(stories, "wikipedia", answer)
    config.settings.stories.sources = config.settings.stories.sources[:1]
    seen = {"https://en.wikipedia.org/wiki/Seen_before"}
    found = stories.collect(config.settings.stories, seen)
    offered = {i.title: i for i in found}
    assert offered.keys() == {"Samy (computer worm)", "Bangladesh Bank robbery"}
    typo = offered["Bangladesh Bank robbery"]
    assert typo.url == TYPO and typo.published is None and typo.summary.endswith("was real.")
    assert len(asked) == stories.WIKI_CATEGORIES + 1  # it limits how often we may ask


def test_wikipedia_article_text_leaves_out_the_end_matter(monkeypatch):
    text = "A typo stopped it.\n\n\n== Aftermath ==\nOne arrest.\n\n== See also ==\nOther heists"
    asked = {}

    def answer(host, **params):
        asked.update(params, host=host)
        return {"pages": [{"extract": text}]}

    monkeypatch.setattr(web, "wikipedia", answer)
    page = web.read_page(TYPO.replace("en.", "en.m."))
    assert "Aftermath:\nOne arrest." in page.text and "Other heists" not in page.text
    assert (asked["host"], asked["titles"]) == ("en.wikipedia.org", "Bangladesh Bank robbery")


def test_justice_offers_closed_cases_from_a_random_page(monkeypatch):
    source = StorySource(name="US Justice Department", type="justice", searches=["hacker"])
    url = "https://www.justice.gov/opa/pr/"
    titles = ["Hacker Sentenced to 5 Years", "Hacker Charged", "Hacker Pleads Guilty"]
    asked, waits = [], []

    class Answer:
        def json(self):
            results = [
                {"title": t, "url": f"{url}{n}", "body": "<p>x</p>"} for n, t in enumerate(titles)
            ]
            return {"metadata": {"resultset": {"count": "145"}}, "results": results}

    def answer(*args, params, **kwargs):
        asked.append(params["page"])
        return Answer()

    monkeypatch.setattr(stories, "request", answer)
    monkeypatch.setattr(stories.time, "sleep", waits.append)
    monkeypatch.setattr(stories.random, "randint", lambda low, high: high)
    found = stories._fetch(source, {f"{url}2"})
    assert [(i.title, i.summary, i.published) for i in found] == [(titles[0], "x", None)]
    assert asked == [0, 2] and waits == [10]
    with pytest.raises(ValueError, match="needs at least one search"):
        StorySource(name="J", type="justice")


def test_wikipedia_is_asked_one_thing_at_a_time(monkeypatch):
    guard, busy, most = threading.Lock(), [0], [0]

    def answer(method, url, **kwargs):
        with guard:
            busy[0] += 1
            most[0] = max(most[0], busy[0])
        threading.Event().wait(0.03)  # room for another list to ask meanwhile
        with guard:
            busy[0] -= 1
        return SimpleNamespace(json=lambda: {"query": {}})

    monkeypatch.setattr(web, "request", answer)
    with ThreadPoolExecutor(3) as pool:
        list(pool.map(lambda _: web.wikipedia(list="categorymembers"), range(6)))
    assert most[0] == 1


def test_wikipedia_needs_a_category():
    with pytest.raises(ValueError, match="at least one category"):
        StorySource(name="W", type="wikipedia")


# Scouting

PICKS = {
    "stories": [
        {"ids": [1], "headline": "Konami says player accounts leaked", "interest": 9,
         "why": "Yours may be one"},
        {"ids": [2], "headline": "A chip firm changes its board", "interest": 2,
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
    config.settings.stories.enabled = True
    feed = StorySource(name="MediaNama", url="https://www.medianama.com/feed/")
    config.settings.stories.sources = [feed]
    headlines = [item(), item("Chip board changes", "https://www.medianama.com/b")]
    monkeypatch.setattr(
        stories, "collect", lambda settings, seen: [h for h in headlines if h.url not in seen]
    )

    def read(url, *, respect_robots=True):
        if url not in PAGES:
            raise ProviderError("gone")
        return PAGES[url]

    monkeypatch.setattr(stories, "read_page", read)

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


def test_an_article_is_its_own_source(scout, bot, monkeypatch):
    article = StoryItem(source="Wikipedia", title="Konami breach", url=TYPO)
    monkeypatch.setattr(stories, "collect", lambda settings, seen: [article])
    monkeypatch.setitem(PAGES, TYPO, Page(TYPO, SOURCE))
    scouting, provider = scout(StoryPicks={"stories": PICKS["stories"][:1]})
    (story,) = scouting.run()
    assert (story.status, story.publisher) == (StoryStatus.WAITING, "Wikipedia")
    assert story.source_url == TYPO and len(provider.prompts) == 2  # no need to trace it
    assert "(Wikipedia) Konami breach" in provider.prompts[0]
    assert bot.messages[0].count(TYPO) == 1  # not listed twice


def test_story_without_a_source_waits_for_me(scout, bot):
    none = {"choices": [{"story": 1, "link": None, "publisher": ""}]}
    (story,) = scout(SourceChoices=none)[0].run()
    assert story.status == StoryStatus.NEEDS_SOURCE
    assert "couldn't get enough from an original source" in bot.messages[0]


NO_SOURCE = {"choices": [{"story": 1, "link": None, "publisher": ""}]}


def test_full_autopilot_uses_the_article_and_sends_no_card(scout, state, bot, monkeypatch):
    state.bot.auto = True
    monkeypatch.setitem(PAGES, "https://www.medianama.com/a", Page(item().url, SOURCE))
    (story,) = scout(SourceChoices=NO_SOURCE)[0].run()
    assert story.status == StoryStatus.WAITING and story.takes == TAKES
    assert story.source_url == item().url and bot.messages == []


def test_full_autopilot_skips_a_story_it_has_no_source_for(scout, state, bot):
    state.bot.auto = True
    old = [item("An old one", "https://example.com/old")]
    waiting = make_story(
        headline="A bank loses its vault keys", status=StoryStatus.NEEDS_SOURCE, items=old
    )
    state.stories.append(waiting)
    (story,) = scout(SourceChoices=NO_SOURCE)[0].run()  # the article is too short to use
    assert story.status == waiting.status == StoryStatus.SKIPPED
    assert bot.messages == [] and bot.buttons[7] is None


def test_full_queue_and_open_stories_stop_the_search(scout, state):
    scouting, provider = scout()
    assert scouting.run(queue_full=True) == []
    state.stories = [make_story() for _ in range(3)]
    assert scouting.run() == [] and not provider.prompts


def test_the_picker_hears_which_stories_spread(scout, state, make_job):
    start = datetime(2026, 11, 1, 13, 30, tzinfo=UTC)
    for n, views in enumerate([10, 20, 30, 40, 50, 400]):
        story = make_story(headline=f"Story {n}", status=StoryStatus.USED,
                           items=[item(url=f"https://www.medianama.com/old{n}")])  # fmt: skip
        state.stories.append(story)
        at = start + timedelta(days=n)
        shot = Snapshot(platform="youtube", age="1d", taken_at=at, views=views)
        topic = Topic(title=f"t{n}", source="story", story_id=story.id)
        info = YouTubeInfo(video_id=f"v{n}", publish_at=at)
        make_job(JobStatus.PUBLISHED, topic=topic, youtube=info, snapshots=[shot])
    scouting, provider = scout()
    scouting.run()
    best, worst = provider.prompts[0].split("Best:\n")[1].split("Weakest:\n")
    assert best.startswith("- 12.9× the usual reach: Story 5\n")
    assert worst.split("\n\n")[0].endswith("- 0.3× the usual reach: Story 0")
    assert "\n\nAlready covered or offered" in provider.prompts[0]


def test_too_few_measured_videos_tell_the_picker_nothing(scout, state, make_job):
    scouting, provider = scout()
    scouting.run()
    assert "usual reach" not in provider.prompts[0]
    assert "\n\nAlready covered or offered" in provider.prompts[0]


def test_the_picker_favors_what_viewers_care_about_and_marks_kept_formats(scout, config):
    (kept,) = [f for f in config.channel.formats if f.only_for]
    config.channel.channel.favor = "stories set in Ruritania"
    fits = [kept.id, "the_heist", "the_pyramid", kept.id]  # for any story, unknown, repeated
    picks = {"stories": [{**PICKS["stories"][0], "fits": fits}]}
    scouting, provider = scout(StoryPicks=picks)
    (story,) = scouting.run()
    assert story.formats == [kept.id]
    prompt = provider.prompts[0]
    assert "enough. Add one point for stories set in Ruritania: they matter most" in prompt
    listed = f"stop\n- fits: the ids of the formats below that suit it, or []:\n  - {kept.id}: "
    assert listed in prompt and f"  - {kept.id}: {kept.only_for}\n\nSkip entries" in prompt


def test_without_kept_formats_or_favors_the_picker_hears_neither(scout, config):
    config.channel.formats = [f for f in config.channel.formats if not f.only_for]
    scouting, provider = scout()
    scouting.run()
    prompt = provider.prompts[0]
    assert "- fits:" not in prompt and "Add one point" not in prompt
    assert "is not enough.\n- why: one sentence on what makes people stop\n\nSkip" in prompt


def test_old_stories_expire(scout, state):
    state.stories = [make_story(created_at=now_utc() - timedelta(days=15))]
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
    config.settings.stories.enabled = True
    state.stories = [make_story()]
    assert pick_topic(config, state, llm) == (None, [])
    state.stories[0].status, state.stories[0].take = StoryStatus.READY, TAKES[0]
    topic, _ = pick_topic(config, state, llm)
    assert (topic.source, topic.angle) == ("story", TAKES[0])
    mark_used(topic, state)
    assert state.stories[0].status == StoryStatus.USED


def test_script_and_metadata_use_the_source(config, state, make_job):
    story, job = story_job(state, make_job)
    provider = FakeProvider()
    job.script = write_script(job, config, state, LLMClient([provider]))
    assert "<source>" in provider.prompts[0] and "Type hints" not in provider.prompts[0]
    assert "Python" in story_warnings(job.script, story)[0]
    meta = write_metadata(job, config, LLMClient([FakeProvider()]), story)
    assert "Source: Konami, https://konami.com/notice" in meta.description
    assert "Seen on MediaNama" in meta.description
    bad = {**METADATA, "title": "9000 accounts leaked"}
    with pytest.raises(LLMError, match="9000"):
        write_metadata(job, config, LLMClient([FakeProvider(VideoMetadata=bad)]), story)


def story_job(state, make_job, take="Tutorials should teach copying on day one"):
    story = make_story(take=take, source_text=SOURCE + " 4")
    state.stories = [story]
    topic = Topic(title=story.headline, angle=take, source="story", story_id=story.id)
    return story, make_job(JobStatus.IDEA, topic=topic, script=None)


def test_what_the_source_does_not_say_is_fixed(config, state, make_job):
    story, job = story_job(state, make_job)
    doubt = {"sentence": NARRATION["lines"][2], "problem": "The source says one name."}
    provider = FakeProvider(
        Narration=[NARRATION, NARRATION, narration(hook="Fixed hook")],
        FactCheck=[{"doubts": [doubt]}, {"doubts": []}],
    )
    script = write_script(job, config, state, LLMClient([provider]))
    assert script.hook == "Fixed hook" and script.doubts == []
    _, _, check, fix, recheck, board = provider.prompts
    assert story.source_text in check and NARRATION["lines"][2] in check
    assert "The source says one name." in fix and "[Fixed hook]" in recheck
    assert "<source>" in board


def test_a_fix_that_makes_things_worse_is_not_kept(config, state, make_job):
    _, job = story_job(state, make_job)
    doubt = {"sentence": "Both names.", "problem": "The source says one."}
    provider = FakeProvider(
        Narration=[NARRATION, *(narration(hook=hook) for hook in ("Edited", "Worse", "Fixed"))],
        FactCheck=[{"doubts": [doubt]}, {"doubts": [doubt, doubt]}, {"doubts": []}],
    )
    script = write_script(job, config, state, LLMClient([provider]))
    assert script.hook == "Fixed" and script.doubts == []
    second_fix = provider.prompts[5]
    assert '"Edited"' in second_fix and "Worse" not in second_fix


def test_doubts_that_remain_reach_me(config, state, make_job):
    story, job = story_job(state, make_job)
    doubts = {"doubts": [{"sentence": "Both names.", "problem": "The source says one."}]}
    provider = FakeProvider(
        Narration=[NARRATION, NARRATION, ProviderError("down")], FactCheck=[doubts, doubts]
    )
    script = write_script(job, config, state, LLMClient([provider]))
    assert story_warnings(script, story)[0] == '"Both names." The source says one.'
    provider = FakeProvider(FactCheck=ProviderError("down"))
    script = write_script(job, config, state, LLMClient([provider]))
    assert script.doubts == [NOT_CHECKED]


def test_the_first_word_of_a_graphic_is_not_taken_for_a_name(config, state, make_job):
    story, job = story_job(state, make_job)
    script = write_script(job, config, state, LLMClient([FakeProvider()]))
    before = story_warnings(script, story)
    for scene, title in zip(script.lines[1:3], ("Bogus records", "Phony secretary"), strict=True):
        scene.graphic = Graphic(kind="list", title=title, items=[{"label": "Seen"}] * 2)
    assert story_warnings(script, story) == before


def test_stories_can_go_out_soon_but_respect_the_daily_limit(config, state, make_job):
    schedule = config.channel.schedule
    schedule.publish_slots, schedule.max_videos_per_day = ["12:30", "19:00"], 2
    config.settings.stories.publish = "soon"
    now = datetime(2026, 12, 20, 9, 2, 30, tzinfo=UTC)
    job = make_job(JobStatus.APPROVED, topic=Topic(title="x", source="story"))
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


def test_the_watermark_comes_from_a_secret(sealed, monkeypatch):
    monkeypatch.setenv("WATERMARK_PNG", base64.b64encode(b"logo").decode())
    sealing.unseal(sealed)
    logo = sealed / "assets" / "brand" / "watermark.png"
    assert logo.read_bytes() == b"logo"
    logo.write_bytes(b"mine")  # a logo that's already there is kept
    sealing.unseal(sealed)
    assert logo.read_bytes() == b"mine"
    logo.unlink()
    monkeypatch.setenv("WATERMARK_PNG", "not base64!")
    with pytest.raises(ConfigError, match="WATERMARK_PNG"):
        sealing.unseal(sealed)


def test_my_voice_is_kept_encrypted(sealed):
    clip = sealed / "assets" / "voice" / "clip.wav"
    clip.parent.mkdir(parents=True)
    clip.write_bytes(b"my voice")
    assert b"voice" not in sealing.seal_voice(sealed).read_bytes()
    clip.unlink()
    sealing.unseal(sealed)
    assert clip.read_bytes() == b"my voice"
    clip.write_bytes(b"newer")  # a clip that's already there is kept
    sealing.unseal(sealed)
    assert clip.read_bytes() == b"newer"


def test_the_cover_logo_is_kept_encrypted(sealed):
    logo = sealed / "assets" / "cover" / "logo.png"
    logo.parent.mkdir(parents=True)
    logo.write_bytes(b"my logo")
    assert b"logo" not in sealing.seal(sealed, Path("assets") / "cover" / "logo.png").read_bytes()
    logo.unlink()
    sealing.unseal(sealed)
    assert logo.read_bytes() == b"my logo"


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


def test_short_month_names_are_not_unknown_names():
    assert unsupported_names("Apply by 28 Feb, then wait until Jun.", "by 28 February 2027") == []
