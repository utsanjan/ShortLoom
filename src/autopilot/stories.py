"""Find true stories, get the facts from a source I can check, and ask me for a take."""

from __future__ import annotations

import calendar
import html
import logging
import math
import random
import re
import time
from collections.abc import Set
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

import feedparser
from pydantic import BaseModel, Field

from autopilot.config import Config, StorySettings, StorySource
from autopilot.errors import AutopilotError, LLMError
from autopilot.facts import unsupported_numbers
from autopilot.llm.base import JSONGenerator, bullets, load_prompt
from autopilot.models import JobStatus, Story, StoryItem, StoryStatus, VideoJob, now_utc
from autopilot.state import State
from autopilot.telegram import Buttons, Telegram
from autopilot.topics import rejection_reason
from autopilot.tracking import lift
from autopilot.utils.retry import request
from autopilot.utils.similarity import max_similarity
from autopilot.web import HEADERS, WIKIPEDIA, Page, domain, on_domain, read_page, wikipedia

log = logging.getLogger(__name__)

HN_API = "https://hacker-news.firebaseio.com/v0"
HN_STORIES = 40
PER_SOURCE = 25
MAX_HEADLINES = 120
SUMMARY_WORDS = 35
# Wikipedia soon asks for a pause, so each run reads a few categories and a sample of articles.
WIKI_CATEGORIES = 3
WIKI_ARTICLES = 40
WIKI_AT_ONCE = 20  # the most introductions in one answer
WIKI_WORDS = 55
WIKI_MIN_LENGTH = 6000  # shorter articles don't hold a whole story
JUSTICE_API = "https://www.justice.gov/api/v1/press_releases.json"  # public domain
JUSTICE_SEARCHES = 2  # per run
JUSTICE_PAGE = 50  # the most it gives at once
JUSTICE_CASES = 10  # per run. Most are routine fraud, so they shouldn't crowd out the rest
JUSTICE_WORDS = 110  # the first lines only say who was sentenced, not what they did
JUSTICE_PAUSE = 10  # seconds between requests, which its robots.txt asks for
# Only closed cases: they have an ending, and nobody is called guilty too early.
CLOSED_CASE = re.compile(r"\b(sentenced|convicted|guilty|prison|imprisonment)\b", re.IGNORECASE)
SOURCE_WORDS = 1200  # how much of the original the script writer sees
EXCERPT_WORDS = 600
MIN_SOURCE_WORDS = 80  # less than this is a login wall or an error page
MIN_FOR_RECORD = 6  # videos measured against the usual before the picker hears how they did
MAX_LINKS = 14
SAME_EVENT = 0.6
NOT_SOURCES = frozenset(
    "x.com twitter.com facebook.com instagram.com linkedin.com reddit.com youtube.com youtu.be "
    "threads.net threads.com bsky.app t.me wa.me whatsapp.com pinterest.com tiktok.com t.co "
    "docs.google.com news.ycombinator.com archive.li archive.ph archive.is virustotal.com".split()
)


# Collecting headlines


def _clean(text: str, limit: int) -> str:
    words = html.unescape(re.sub(r"<[^>]+>", " ", text)).split()
    return " ".join(words[:limit]) + ("…" if len(words) > limit else "")


def parse_feed(source: StorySource, body: bytes) -> list[StoryItem]:
    items = []
    for entry in feedparser.parse(body).entries:
        when = entry.get("published_parsed") or entry.get("updated_parsed")
        if not (when and entry.get("title") and entry.get("link", "").startswith("http")):
            continue
        items.append(
            StoryItem(
                source=source.name,
                title=_clean(entry.title, 40),
                url=entry.link,
                summary=_clean(entry.get("summary", ""), SUMMARY_WORDS),
                published=datetime.fromtimestamp(calendar.timegm(when), UTC),
            )
        )
    return items


def _hacker_news(source: StorySource) -> list[StoryItem]:
    def get(path: str):
        return request("GET", f"{HN_API}/{path}.json", what=source.name, attempts=2).json()

    ids = get("topstories")[:HN_STORIES]
    with ThreadPoolExecutor(8) as pool:
        posts = list(pool.map(lambda post_id: get(f"item/{post_id}"), ids))
    return [
        StoryItem(
            source=source.name,
            title=_clean(post["title"], 40),
            url=post["url"],
            published=datetime.fromtimestamp(post["time"], UTC),
        )
        for post in posts
        if post and post.get("url") and post.get("score", 0) >= source.min_points
    ]


def _wikipedia(source: StorySource, seen: Set[str]) -> list[StoryItem]:
    """Random articles I haven't been offered yet, each with its introduction."""
    titles: set[str] = set()
    for category in random.sample(source.categories, min(WIKI_CATEGORIES, len(source.categories))):
        found = wikipedia(
            list="categorymembers", cmtitle=f"Category:{category}", cmtype="page", cmlimit=500
        )
        titles |= {page["title"] for page in found.get("categorymembers", [])}
    fresh = sorted(
        title
        for title in titles
        if _article_url(title) not in seen and not title.startswith(("List of", "Category:"))
    )
    chosen = random.sample(fresh, min(WIKI_ARTICLES, len(fresh)))
    items = []
    for start in range(0, len(chosen), WIKI_AT_ONCE):
        found = wikipedia(
            titles="|".join(chosen[start : start + WIKI_AT_ONCE]),
            prop="extracts|info", exintro=1, explaintext=1, exlimit=WIKI_AT_ONCE,
        )  # fmt: skip
        for page in found.get("pages", []):
            if page.get("length", 0) < WIKI_MIN_LENGTH or not page.get("extract"):
                continue
            items.append(
                StoryItem(
                    source=source.name,
                    title=page["title"],
                    url=_article_url(page["title"]),
                    summary=_clean(page["extract"], WIKI_WORDS),
                )
            )
    return items


def _justice(source: StorySource, seen: Set[str]) -> list[StoryItem]:
    """Closed cases from a random page of the US Justice Department's press releases."""

    def get(search: str, page: int) -> dict:
        return request(
            "GET",
            JUSTICE_API,
            what=source.name,
            attempts=2,
            headers=HEADERS,
            params={
                "parameters[title]": search, "fields": "title,url,body",
                "pagesize": JUSTICE_PAGE, "page": page,
            },
        ).json()  # fmt: skip

    items: dict[str, StoryItem] = {}
    searches = random.sample(source.searches, min(JUSTICE_SEARCHES, len(source.searches)))
    for number, search in enumerate(searches):
        if number:
            time.sleep(JUSTICE_PAUSE)
        found = get(search, 0)
        last = (int(found["metadata"]["resultset"]["count"]) - 1) // JUSTICE_PAGE
        if last > 0 and (page := random.randint(0, last)):
            time.sleep(JUSTICE_PAUSE)
            found = get(search, page)
        for release in found["results"]:
            title, url = _clean(release["title"], 40), release["url"]
            if CLOSED_CASE.search(title) and url not in seen:
                summary = _clean(release.get("body") or "", JUSTICE_WORDS)
                items[url] = StoryItem(source=source.name, title=title, url=url, summary=summary)
    return random.sample(list(items.values()), min(JUSTICE_CASES, len(items)))


def _article_url(title: str) -> str:
    return f"https://en.{WIKIPEDIA}/wiki/{quote(title.replace(' ', '_'), safe='(),:')}"


def _fetch(source: StorySource, seen: Set[str] = frozenset()) -> list[StoryItem]:
    try:
        if source.type == "wikipedia":
            return _wikipedia(source, seen)
        if source.type == "justice":
            return _justice(source, seen)
        if source.type == "hackernews":
            return _hacker_news(source)
        response = request("GET", source.url, what=source.name, attempts=2, headers=HEADERS)
        return parse_feed(source, response.content)
    except (AutopilotError, ValueError, KeyError, TypeError) as exc:
        log.warning("Skipping story source %s: %s", source.name, exc)
        return []


def collect(settings: StorySettings, seen: Set[str] = frozenset()) -> list[StoryItem]:
    """Articles, then recent headlines, without the `seen` links.

    One broken source doesn't stop the others.
    """
    cutoff = now_utc() - timedelta(hours=settings.max_age_hours)
    with ThreadPoolExecutor(6) as pool:
        batches = list(pool.map(lambda source: _fetch(source, seen), settings.sources))
    if settings.sources and not any(batches):
        raise AutopilotError("None of the story sources could be read")
    articles: dict[str, StoryItem] = {}
    headlines: dict[str, StoryItem] = {}
    for batch in batches:
        articles |= {item.url: item for item in batch if not item.published}
        recent = [item for item in batch if item.published and item.published >= cutoff]
        for item in sorted(recent, key=_newest_first)[:PER_SOURCE]:
            headlines.setdefault(item.url, item)
    found = [*articles.values(), *sorted(headlines.values(), key=_newest_first)]
    return [item for item in found if item.url not in seen][:MAX_HEADLINES]


def _newest_first(item: StoryItem) -> float:
    return -item.published.timestamp() if item.published else 0


# Answers expected from the LLM


class StoryPick(BaseModel):
    ids: list[int] = Field(min_length=1)
    headline: str = Field(min_length=8, max_length=140)
    interest: int = Field(ge=0, le=10)
    why: str
    fits: list[str] = []  # formats with only_for that suit it


class StoryPicks(BaseModel):
    stories: list[StoryPick]


class SourceChoice(BaseModel):
    story: int
    link: int | None
    publisher: str


class SourceChoices(BaseModel):
    choices: list[SourceChoice]


class Angles(BaseModel):
    story: int
    summary: str = Field(min_length=20)
    takes: list[str] = Field(min_length=2, max_length=3)


class AnglesList(BaseModel):
    stories: list[Angles]


# Telegram cards


def track_record(state: State) -> str:
    """The stories that did best and worst against the channel's usual reach, in their first
    week, or their first day while the week isn't over, so the picker learns what spreads here."""
    jobs = state.with_status(JobStatus.UPLOADED, JobStatus.PUBLISHED)
    rated = sorted(
        ((value, job) for job in jobs if (value := lift(job, jobs, ("7d", "1d"))) is not None),
        key=lambda pair: -pair[0],
    )
    if len(rated) < MIN_FOR_RECORD:
        return ""

    def line(value: float, job: VideoJob) -> str:
        story = state.story(job.topic.story_id)
        about = story.headline if story else job.topic.title
        return f"{math.exp(value):.1f}× the usual reach: {about}"

    return (
        "How earlier stories did on this channel, against its usual reach. Lean toward the kinds "
        "of story that did best, without repeating their events.\n"
        f"Best:\n{bullets([line(*pair) for pair in rated[:3]])}\n"
        f"Weakest:\n{bullets([line(*pair) for pair in rated[-3:]])}\n\n"
    )


def card_text(story: Story) -> str:
    seen = ", ".join(dict.fromkeys(item.source for item in story.items))
    lines = [f"🕵️ {story.headline}"]
    if story.status == StoryStatus.WAITING:
        lines += ["", story.summary, "", f"Why people would stop: {story.why}", ""]
        lines += [f"{number}. {take}" for number, take in enumerate(story.takes, 1)]
        lines += ["", f"Source ({story.publisher}): {story.source_url}"]
        if story.items[0].url != story.source_url:
            lines.append(f"Seen on {seen}: {story.items[0].url}")
        lines += ["", "Tap the take you agree with, or reply to this message with your own."]
    else:
        lines += ["", f"Why people would stop: {story.why}", "", f"Seen on {seen}:"]
        lines += [item.url for item in story.items[:3]]
        lines += ["", "I couldn't get enough from an original source."]
        lines.append("Reply to this message with a link to one, or choose below.")
    return "\n".join(lines)


TAKE_LABEL = 60  # phones cut longer button labels off anyway
# Takes are opinions, so most start like this. On a short button, those words crowd out the point.
OPENER = re.compile(
    r"^(?:I (?:really |honestly )?(?:think|believe|feel|reckon|suspect)(?: that)?|"
    r"In my (?:view|opinion)|To me|Honestly|Personally)[,:]?\s+",
    re.IGNORECASE,
)


def take_label(number: int, take: str) -> str:
    text = " ".join(take.split())
    if (short := OPENER.sub("", text)) != text and short:
        text = short[0].upper() + short[1:]
    if len(text) > TAKE_LABEL:
        text = text[: TAKE_LABEL - 1].rsplit(" ", 1)[0] + "…"
    return f"{number}. {text}"


def card_buttons(story: Story, avoid: list[str]) -> Buttons:
    """One button per take, labeled with its words, so there's nothing to match up."""
    skip = ("⏭ Skip", f"skipstory:{story.id}")
    if story.status == StoryStatus.WAITING:
        takes = [
            [(take_label(number, take), f"take:{story.id}:{number}")]
            for number, take in enumerate(story.takes, 1)
        ]
        return [*takes, [skip]]
    if article_to_use(story, avoid):
        return [[("📄 Use the article itself", f"usearticle:{story.id}"), skip]]
    return [[skip]]


def article_to_use(story: Story, avoid: list[str]) -> StoryItem | None:
    return next((item for item in story.items if not on_domain(item.url, avoid)), None)


class Scout:
    def __init__(self, config: Config, state: State, llm: JSONGenerator, bot: Telegram | None):
        self.config = config
        self.settings = config.settings.stories
        self.state = state
        self.llm = llm
        self.bot = bot

    def run(self, queue_full: bool = False) -> list[Story]:
        """Send me cards until enough stories are waiting. Returns the stories sent."""
        self._expire()
        auto = self.state.bot.auto
        if auto:  # full autopilot never waits for me to find a source
            for story in self.state.stories_with(StoryStatus.NEEDS_SOURCE):
                self._close(story, StoryStatus.SKIPPED)
        resolving = self.state.stories_with(StoryStatus.RESOLVING)
        for story in resolving:
            self._read_source(story, story.source_url or "", respect_robots=False)
        open_stories = self.state.stories_with(
            StoryStatus.WAITING, StoryStatus.NEEDS_SOURCE, StoryStatus.READY
        )
        wanted = self.settings.stories_per_run - len(open_stories) - len(resolving)
        found = self._find(wanted) if wanted > 0 and not queue_full else []
        stories = resolving + found
        if auto:  # what I'd do by hand: use the article itself when no original was found
            for story in stories:
                if not story.source_text and (
                    item := article_to_use(story, self.settings.avoid_domains)
                ):
                    story.publisher = story.publisher or item.source
                    self._read_source(story, item.url)
        readable = [story for story in stories if story.source_text]
        try:
            self._add_angles(readable)
        except LLMError as exc:
            # Hand these to me. Otherwise one difficult story would block every later run.
            log.warning("No takes for %d stories: %s", len(readable), exc)
            for story in readable:
                story.status, story.source_text = StoryStatus.NEEDS_SOURCE, ""
        if auto:
            for story in [story for story in stories if story.status == StoryStatus.NEEDS_SOURCE]:
                story.status = StoryStatus.SKIPPED
        for story in stories:
            self._send(story)
        return stories

    def _expire(self) -> None:
        cutoff = now_utc() - timedelta(days=self.settings.keep_days)
        for story in self.state.stories_with(StoryStatus.WAITING, StoryStatus.NEEDS_SOURCE):
            if story.created_at < cutoff:
                self._close(story, StoryStatus.EXPIRED)

    def _close(self, story: Story, status: StoryStatus) -> None:
        story.status = status
        self.state.save_stories()
        if self.bot and story.message_id:
            try:
                self.bot.set_buttons(story.message_id, None)
            except AutopilotError as exc:  # the card only looks open
                log.warning("Could not close a story card: %s", exc)

    def _send(self, story: Story) -> None:
        # On full autopilot it picks the take itself (Pipeline._choose_story): no card to answer.
        if self.bot and not self.state.bot.auto:
            buttons = card_buttons(story, self.settings.avoid_domains)
            story.message_id = self.bot.send_message(card_text(story), buttons)
        if story not in self.state.stories:
            self.state.stories.append(story)
        self.state.save_stories()

    # Step 1: which stories a stranger would stop for

    def _find(self, wanted: int) -> list[Story]:
        covered = [story.headline for story in self.state.stories]
        seen = {item.url for story in self.state.stories for item in story.items}
        items = collect(self.settings, seen)
        log.info("Collected %d possible stories", len(items))
        if not items:
            return []
        channel = self.config.channel.channel
        special = {f.id: f.only_for for f in self.config.channel.formats if f.only_for}
        now = now_utc()

        def line(number: int, item: StoryItem) -> str:
            about = item.source
            if item.published:
                about += f", {(now - item.published).total_seconds() / 3600:.0f}h ago"
            detail = f" — {item.summary}" if item.summary else ""
            return f"[{number}] ({about}) {item.title}{detail}"

        def check(answer: StoryPicks) -> list[str]:
            valid = range(1, len(items) + 1)
            wrong = [i for pick in answer.stories for i in pick.ids if i not in valid]
            return [f"there are no entries numbered {wrong}"] if wrong else []

        favor = channel.favor and (
            f" Add one point for {channel.favor}: they matter most to these viewers."
        )
        listed = "".join(f"\n  - {name}: {suits}" for name, suits in special.items())
        fits = listed and f"\n- fits: the ids of the formats below that suit it, or []:{listed}"
        answer = self.llm.generate_json(
            load_prompt(
                self.config.root,
                "story_pick",
                channel=channel.name,
                niche=channel.niche,
                audience=channel.audience,
                count=wanted + 2,
                banned=bullets(self.config.channel.persona.banned_topics),
                covered=bullets((covered + self.state.used_topics)[-40:]),
                record=track_record(self.state),
                favor=favor,
                fits=fits,
                entries="\n".join(line(n, item) for n, item in enumerate(items, 1)),
            ),
            StoryPicks,
            check=check,
        )
        stories: list[Story] = []
        for pick in sorted(answer.stories, key=lambda p: -p.interest):
            titles = covered + [story.headline for story in stories]
            if (
                pick.interest < self.settings.min_interest
                or rejection_reason(pick.headline, pick.why, self.config, self.state)
                or max_similarity(pick.headline, titles) > SAME_EVENT
            ):
                continue
            related = [items[i - 1] for i in dict.fromkeys(pick.ids)]
            formats = [name for name in dict.fromkeys(pick.fits) if name in special]
            stories.append(
                Story(headline=pick.headline, why=pick.why, formats=formats, items=related)
            )
        stories = stories[:wanted]
        if stories:
            self._trace(stories)
        return stories

    # Step 2: where the facts come from

    def _links(self, story: Story) -> list[tuple[str, str]]:
        """Candidate original sources: what the articles link to."""
        outlets = {domain(source.url) for source in self.settings.sources if source.url}
        outlets |= set(self.settings.avoid_domains) | NOT_SOURCES
        links: dict[str, str] = {}
        for item in story.items[:3]:
            if on_domain(item.url, self.settings.avoid_domains):
                continue
            if not on_domain(item.url, outlets):  # Hacker News often links straight to the original
                links.setdefault(item.url, item.title)
            try:
                page = read_page(item.url)
            except AutopilotError as exc:
                log.info("Could not read an article: %s", exc)
                continue
            for label, url in page.links:
                if not on_domain(url, outlets | {domain(item.url)}):
                    links.setdefault(url, label)
        return [(label, url) for url, label in list(links.items())[:MAX_LINKS]]

    def _trace(self, stories: list[Story]) -> None:
        """Wikipedia articles are their own source. Headlines are traced to the original one."""
        articles = [story for story in stories if not story.items[0].published]
        for story in articles:
            story.publisher = story.items[0].source
            self._read_source(story, story.items[0].url)
        stories = [story for story in stories if story not in articles]
        candidates = [self._links(story) for story in stories]
        if not any(candidates):
            return
        blocks = []
        for number, (story, links) in enumerate(zip(stories, candidates, strict=True), 1):
            listing = "\n".join(
                f"  [{n}] {label}: {url}" for n, (label, url) in enumerate(links, 1)
            )
            blocks.append(f"Story {number}: {story.headline}\n{listing or '  (no links)'}")

        def check(answer: SourceChoices) -> list[str]:
            return [
                f"story {c.story} has no link {c.link}"
                for c in answer.choices
                if not 1 <= c.story <= len(stories)
                or (c.link is not None and not 1 <= c.link <= len(candidates[c.story - 1]))
            ]

        prompt = load_prompt(self.config.root, "story_source", stories="\n\n".join(blocks))
        for choice in self.llm.generate_json(prompt, SourceChoices, check=check).choices:
            if choice.link is not None:
                story = stories[choice.story - 1]
                url = candidates[choice.story - 1][choice.link - 1][1]
                story.publisher = choice.publisher.strip()[:40]
                self._read_source(story, url)

    def _read_source(self, story: Story, url: str, respect_robots: bool = True) -> None:
        try:
            page = read_page(url, respect_robots=respect_robots)
        except AutopilotError as exc:
            log.info("Could not read a source: %s", exc)
            page = Page(url)
        words = page.text.split()
        if len(words) < MIN_SOURCE_WORDS:
            story.status, story.source_url, story.source_text = StoryStatus.NEEDS_SOURCE, None, ""
            return
        story.source_url = page.url
        story.source_text = " ".join(words[:SOURCE_WORDS])
        story.publisher = story.publisher or domain(page.url)

    # Step 3: takes for me to choose from

    def _add_angles(self, stories: list[Story]) -> None:
        if not stories:
            return
        blocks = [
            f"Story {number}: {story.headline}\nSource text from {story.publisher}:\n"
            + " ".join(story.source_text.split()[:EXCERPT_WORDS])
            for number, story in enumerate(stories, 1)
        ]

        def check(answer: AnglesList) -> list[str]:
            if sorted(a.story for a in answer.stories) != list(range(1, len(stories) + 1)):
                return [f"return each story from 1 to {len(stories)} exactly once"]
            return [
                f"story {a.story}: {number} is not in its source"
                for a in answer.stories
                for number in unsupported_numbers(
                    " ".join([a.summary, *a.takes]), stories[a.story - 1].source_text
                )
            ]

        channel = self.config.channel
        answer = self.llm.generate_json(
            load_prompt(
                self.config.root,
                "story_angles",
                channel=channel.channel.name,
                audience=channel.channel.audience,
                tone=channel.persona.tone,
                stories="\n\n".join(blocks),
            ),
            AnglesList,
            check=check,
        )
        for angles in answer.stories:
            story = stories[angles.story - 1]
            story.summary, story.takes = angles.summary, angles.takes
            story.status = StoryStatus.WAITING
