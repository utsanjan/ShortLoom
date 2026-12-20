"""Pick the next topic: my ideas first, then a mix of proven themes and new ones."""

from __future__ import annotations

import logging
import random

from pydantic import BaseModel, Field

from autopilot.config import Config
from autopilot.errors import AutopilotError
from autopilot.llm.base import JSONGenerator, bullets, load_prompt
from autopilot.models import StoryStatus, Topic
from autopilot.state import State
from autopilot.utils.similarity import content_tokens, max_similarity

log = logging.getLogger(__name__)

CANDIDATES = 15
PERFORMER_SHARE = 0.4
TOP_PERFORMERS = 3
USED_IN_PROMPT = 60


class TopicCandidate(BaseModel):
    title: str = Field(min_length=5, max_length=120)
    angle: str = Field(min_length=5)
    based_on_top_performer: bool = False


class TopicList(BaseModel):
    topics: list[TopicCandidate] = Field(min_length=5)


def is_banned(text: str, banned: list[str]) -> bool:
    """True when every significant word of a banned phrase appears in the text."""
    tokens = set(content_tokens(text))
    return any((phrase := set(content_tokens(item))) and phrase <= tokens for item in banned)


def rejection_reason(title: str, angle: str, config: Config, state: State) -> str | None:
    if is_banned(f"{title} {angle}", config.channel.persona.banned_topics):
        return "it matches a banned topic"
    similarity = max_similarity(title, state.used_topics)
    if similarity > config.settings.dedupe.similarity_threshold:
        return f"it is too close to a past topic (similarity {similarity:.2f})"
    return None


def _from_inbox(config: Config, state: State, skipped: list[str]) -> Topic | None:
    for idea in state.ideas:
        if idea.status != "new":
            continue
        title = idea.text if len(idea.text) <= 100 else idea.text[:97].rsplit(" ", 1)[0] + "..."
        if reason := rejection_reason(title, idea.text, config, state):
            idea.status = "skipped"
            state.save_ideas()
            skipped.append(f"Skipped your idea “{title}”: {reason}.")
            continue
        return Topic(title=title, angle=idea.text, source="inbox", source_idea_id=idea.id)
    return None


def _from_stories(state: State) -> Topic | None:
    """The oldest story I've picked a take for."""
    ready = state.stories_with(StoryStatus.READY)
    if not ready:
        return None
    return Topic(title=ready[0].headline, angle=ready[0].take, source="story", story_id=ready[0].id)


def _generate(config: Config, state: State, llm: JSONGenerator, rng: random.Random) -> Topic:
    channel = config.channel.channel
    top = [video.title for video in state.performance.videos[:TOP_PERFORMERS] if video.score > 0]
    if top:
        instructions = (
            f"Make exactly {round(CANDIDATES * PERFORMER_SHARE)} of them close in theme to these "
            "best performers, with a new angle, and set based_on_top_performer to true for those. "
            f"The rest must be new territory.\n{bullets(top)}"
        )
    else:
        instructions = "Cover a wide spread of subjects. Set based_on_top_performer to false."
    prompt = load_prompt(
        config.root,
        "topic",
        channel=channel.name,
        niche=channel.niche,
        audience=channel.audience,
        tone=config.channel.persona.tone,
        count=CANDIDATES,
        performer_instructions=instructions,
        banned=bullets(config.channel.persona.banned_topics),
        used=bullets(state.used_topics[-USED_IN_PROMPT:]),
    )

    def usable(answer: TopicList) -> list[TopicCandidate]:
        return [c for c in answer.topics if not rejection_reason(c.title, c.angle, config, state)]

    answer = llm.generate_json(
        prompt,
        TopicList,
        check=lambda a: [] if usable(a) else ["every topic was banned or already covered"],
    )
    candidates = usable(answer)
    prefer_proven = bool(top) and rng.random() < PERFORMER_SHARE
    matching = [c for c in candidates if c.based_on_top_performer == prefer_proven]
    chosen = (matching or candidates)[0]
    from_analytics = bool(top) and chosen.based_on_top_performer
    return Topic(
        title=chosen.title,
        angle=chosen.angle,
        source="analytics" if from_analytics else "generated",
    )


def pick_topic(
    config: Config,
    state: State,
    llm: JSONGenerator,
    rng: random.Random | None = None,
) -> tuple[Topic | None, list[str]]:
    """Return the topic, plus messages for me about any ideas that were skipped.

    With stories on, there is no topic until I pick one: the LLM would mix up the facts.
    """
    skipped: list[str] = []
    topic = _from_inbox(config, state, skipped)
    if topic is None and config.settings.stories.enabled:
        topic = _from_stories(state)
        if topic is None:
            return None, skipped
    if topic is None:
        topic = _generate(config, state, llm, rng or random.Random())
    if not topic.title.strip():
        raise AutopilotError("The chosen topic has no title")
    log.info("Picked topic %r (%s)", topic.title, topic.source)
    return topic, skipped


def mark_used(topic: Topic, state: State) -> None:
    state.add_used_topic(topic.title)
    for idea in state.ideas:
        if idea.id == topic.source_idea_id:
            idea.status = "used"
            state.save_ideas()
    if story := state.story(topic.story_id):
        story.status = StoryStatus.USED
        state.save_stories()
