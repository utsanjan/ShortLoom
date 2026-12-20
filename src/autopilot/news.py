"""Find news stories, trace each to its original source, and ask me for a take."""

from __future__ import annotations

import calendar
import html
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import feedparser
from pydantic import BaseModel, Field

from autopilot.config import Config, NewsSettings, NewsSource
from autopilot.errors import AutopilotError, LLMError
from autopilot.facts import unsupported_numbers
from autopilot.llm.base import JSONGenerator, bullets, load_prompt
from autopilot.models import NewsItem, NewsStory, StoryStatus, now_utc
from autopilot.state import State
from autopilot.telegram import Buttons, Telegram
from autopilot.topics import rejection_reason
from autopilot.utils.retry import request
from autopilot.utils.similarity import max_similarity
from autopilot.web import HEADERS, Page, domain, on_domain, read_page

log = logging.getLogger(__name__)

HN_API = "https://hacker-news.firebaseio.com/v0"
HN_STORIES = 40
PER_SOURCE = 25
MAX_HEADLINES = 80
SUMMARY_WORDS = 35
SOURCE_WORDS = 1200  # how much of the original the script writer sees
EXCERPT_WORDS = 600
MIN_SOURCE_WORDS = 80  # less than this is a login wall or an error page
MAX_LINKS = 14
REMEMBER = timedelta(days=14)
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


def parse_feed(source: NewsSource, body: bytes) -> list[NewsItem]:
    items = []
    for entry in feedparser.parse(body).entries:
        when = entry.get("published_parsed") or entry.get("updated_parsed")
        if not (when and entry.get("title") and entry.get("link", "").startswith("http")):
            continue
        items.append(
            NewsItem(
                source=source.name,
                title=_clean(entry.title, 40),
                url=entry.link,
                summary=_clean(entry.get("summary", ""), SUMMARY_WORDS),
                published=datetime.fromtimestamp(calendar.timegm(when), UTC),
            )
        )
    return items


def _hacker_news(source: NewsSource) -> list[NewsItem]:
    def get(path: str):
        return request("GET", f"{HN_API}/{path}.json", what=source.name, attempts=2).json()

    ids = get("topstories")[:HN_STORIES]
    with ThreadPoolExecutor(8) as pool:
        posts = list(pool.map(lambda post_id: get(f"item/{post_id}"), ids))
    return [
        NewsItem(
            source=source.name,
            title=_clean(post["title"], 40),
            url=post["url"],
            published=datetime.fromtimestamp(post["time"], UTC),
        )
        for post in posts
        if post and post.get("url") and post.get("score", 0) >= source.min_points
    ]


def _fetch(source: NewsSource) -> list[NewsItem]:
    try:
        if source.type == "hackernews":
            return _hacker_news(source)
        response = request("GET", source.url, what=source.name, attempts=2, headers=HEADERS)
        return parse_feed(source, response.content)
    except (AutopilotError, ValueError, KeyError, TypeError) as exc:
        log.warning("Skipping news source %s: %s", source.name, exc)
        return []


def collect(settings: NewsSettings, now: datetime | None = None) -> list[NewsItem]:
    """Recent headlines, newest first. One broken source doesn't stop the others."""
    cutoff = (now or now_utc()) - timedelta(hours=settings.max_age_hours)
    with ThreadPoolExecutor(6) as pool:
        batches = list(pool.map(_fetch, settings.sources))
    if settings.sources and not any(batches):
        raise AutopilotError("None of the news sources could be read")
    items: dict[str, NewsItem] = {}
    for batch in batches:
        recent = sorted((i for i in batch if i.published >= cutoff), key=lambda i: i.published)
        for item in recent[-PER_SOURCE:]:
            items.setdefault(item.url, item)
    return sorted(items.values(), key=lambda i: i.published, reverse=True)[:MAX_HEADLINES]


# Answers expected from the LLM


class StoryPick(BaseModel):
    ids: list[int] = Field(min_length=1)
    headline: str = Field(min_length=8, max_length=140)
    relevance: int = Field(ge=0, le=10)
    why: str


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


def card_text(story: NewsStory) -> str:
    seen = ", ".join(dict.fromkeys(item.source for item in story.items))
    lines = [f"📰 {story.headline}"]
    if story.status == StoryStatus.WAITING:
        lines += ["", story.summary, "", f"Why it matters: {story.why}", ""]
        lines += [f"{number}. {take}" for number, take in enumerate(story.takes, 1)]
        lines += ["", f"Source ({story.publisher}): {story.source_url}"]
        lines += [f"Seen on {seen}: {story.items[0].url}", ""]
        lines.append("Tap the take you agree with, or reply to this message with your own.")
    else:
        lines += ["", f"Why it matters: {story.why}", "", f"Seen on {seen}:"]
        lines += [item.url for item in story.items[:3]]
        lines += ["", "I couldn't get enough from an original source."]
        lines.append("Reply to this message with a link to one, or choose below.")
    return "\n".join(lines)


def card_buttons(story: NewsStory, avoid: list[str]) -> Buttons:
    skip = ("⏭ Skip", f"skipstory:{story.id}")
    if story.status == StoryStatus.WAITING:
        takes = [
            (f"Take {number}", f"take:{story.id}:{number}")
            for number in range(1, len(story.takes) + 1)
        ]
        return [takes, [skip]]
    if article_to_use(story, avoid):
        return [[("📄 Use the article itself", f"usearticle:{story.id}"), skip]]
    return [[skip]]


def article_to_use(story: NewsStory, avoid: list[str]) -> NewsItem | None:
    return next((item for item in story.items if not on_domain(item.url, avoid)), None)


class Scout:
    def __init__(self, config: Config, state: State, llm: JSONGenerator, bot: Telegram | None):
        self.config = config
        self.settings = config.settings.news
        self.state = state
        self.llm = llm
        self.bot = bot

    def run(self, queue_full: bool = False) -> list[NewsStory]:
        """Send me cards until enough stories are waiting. Returns the stories sent."""
        self._expire()
        resolving = self.state.stories_with(StoryStatus.RESOLVING)
        for story in resolving:
            self._read_source(story, story.source_url or "", respect_robots=False)
        open_stories = self.state.stories_with(
            StoryStatus.WAITING, StoryStatus.NEEDS_SOURCE, StoryStatus.READY
        )
        wanted = self.settings.stories_per_run - len(open_stories) - len(resolving)
        found = self._find(wanted) if wanted > 0 and not queue_full else []
        stories = resolving + found
        readable = [story for story in stories if story.source_text]
        try:
            self._add_angles(readable)
        except LLMError as exc:
            # Hand these to me. Otherwise one difficult story would block every later run.
            log.warning("No takes for %d stories: %s", len(readable), exc)
            for story in readable:
                story.status, story.source_text = StoryStatus.NEEDS_SOURCE, ""
        for story in stories:
            self._send(story)
        return stories

    def _expire(self) -> None:
        cutoff = now_utc() - timedelta(hours=self.settings.max_age_hours)
        for story in self.state.stories_with(StoryStatus.WAITING, StoryStatus.NEEDS_SOURCE):
            if story.created_at < cutoff:
                story.status = StoryStatus.EXPIRED
                self.state.save_stories()
                if self.bot and story.message_id:
                    self.bot.set_buttons(story.message_id, None)

    def _send(self, story: NewsStory) -> None:
        if self.bot:
            buttons = card_buttons(story, self.settings.avoid_domains)
            story.message_id = self.bot.send_message(card_text(story), buttons)
        if story not in self.state.stories:
            self.state.stories.append(story)
        self.state.save_stories()

    # Step 1: which stories matter to the audience

    def _find(self, wanted: int) -> list[NewsStory]:
        items = collect(self.settings)
        log.info("Collected %d recent headlines", len(items))
        if not items:
            return []
        past = [s for s in self.state.stories if now_utc() - s.created_at < REMEMBER]
        covered = [story.headline for story in past]
        seen_urls = {item.url for story in past for item in story.items}
        items = [item for item in items if item.url not in seen_urls]
        if not items:
            return []
        channel = self.config.channel.channel
        now = now_utc()

        def line(number: int, item: NewsItem) -> str:
            hours = (now - item.published).total_seconds() / 3600
            detail = f" — {item.summary}" if item.summary else ""
            return f"[{number}] ({item.source}, {hours:.0f}h ago) {item.title}{detail}"

        def check(answer: StoryPicks) -> list[str]:
            valid = range(1, len(items) + 1)
            wrong = [i for pick in answer.stories for i in pick.ids if i not in valid]
            return [f"there are no headlines numbered {wrong}"] if wrong else []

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
                headlines="\n".join(line(n, item) for n, item in enumerate(items, 1)),
            ),
            StoryPicks,
            check=check,
        )
        stories: list[NewsStory] = []
        for pick in sorted(answer.stories, key=lambda p: -p.relevance):
            titles = covered + [story.headline for story in stories]
            if (
                pick.relevance < self.settings.min_relevance
                or rejection_reason(pick.headline, pick.why, self.config, self.state)
                or max_similarity(pick.headline, titles) > SAME_EVENT
            ):
                continue
            related = [items[i - 1] for i in dict.fromkeys(pick.ids)]
            stories.append(NewsStory(headline=pick.headline, why=pick.why, items=related))
        stories = stories[:wanted]
        if stories:
            self._trace(stories)
        return stories

    # Step 2: where the story came from

    def _links(self, story: NewsStory) -> list[tuple[str, str]]:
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

    def _trace(self, stories: list[NewsStory]) -> None:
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

    def _read_source(self, story: NewsStory, url: str, respect_robots: bool = True) -> None:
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

    def _add_angles(self, stories: list[NewsStory]) -> None:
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
