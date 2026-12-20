"""Write and validate the script, and choose the format and visual style."""

from __future__ import annotations

import random
import re
from difflib import SequenceMatcher

from pydantic import BaseModel

from autopilot.config import Config
from autopilot.llm.base import JSONGenerator, bullets, load_prompt
from autopilot.models import Idea, Scene, Script, VideoJob
from autopilot.state import State
from autopilot.utils.similarity import content_tokens

MIN_WORDS, MAX_WORDS = 90, 150
WORDS_PER_SECOND = 2.7
RECENT_CTAS = 5

UNVERIFIABLE = re.compile(
    r"\b(studies|research|science|experts?|scientists) (show|prove|say|suggest)s?\b"
    r"|\d\s*(%|percent) of (all )?(people|users|developers|students|viewers|adults|beginners)",
    re.IGNORECASE,
)
FAKE_EXPERT = re.compile(
    r"\bas an? (\w+ )?(doctor|physician|lawyer|attorney|financial advis[eo]r|therapist)\b"
    r"|\bI'?a?m an? (\w+ )?(doctor|physician|lawyer|attorney|financial advis[eo]r|therapist)\b",
    re.IGNORECASE,
)
BEGGING = re.compile(
    r"\b(like (and|&) subscribe|smash (that|the)|hit (that|the) (like|bell))", re.I
)


class SceneDraft(BaseModel):
    text: str
    broll_query: str
    label: str | None = None


class ScriptDraft(BaseModel):
    hook: str
    lines: list[SceneDraft]
    cta: str
    take_line: int
    take_source: str
    cluster: str


def _words(text: str) -> int:
    return len(text.split())


def _first_sentence(text: str) -> str:
    return re.split(r"(?<=[.!?])\s", text.strip(), maxsplit=1)[0]


def _take_problems(draft: ScriptDraft, takes: list[str]) -> list[str]:
    def closeness(take: str) -> float:
        return SequenceMatcher(None, take.lower(), draft.take_source.lower()).ratio()

    source = max(takes, key=closeness)
    if closeness(source) < 0.8:
        return ["take_source must be copied exactly from the owner's takes"]
    if not 0 <= draft.take_line < len(draft.lines):
        return ["take_line is not a valid scene index"]
    line = set(content_tokens(draft.lines[draft.take_line].text))
    if not line & set(content_tokens(source)):
        return [f"scene {draft.take_line} does not express the take: {source!r}"]
    return []


def script_problems(
    draft: ScriptDraft,
    takes: list[str],
    recent_ctas: list[str] = (),  # type: ignore[assignment]
    word_range: tuple[int, int] = (MIN_WORDS, MAX_WORDS),
) -> list[str]:
    problems = []
    spoken = " ".join([*(line.text for line in draft.lines), draft.cta])
    total, (low, high) = _words(spoken), word_range
    if not low <= total <= high:
        problems.append(f"the script has {total} words; it needs {low} to {high}")
    if not 1 <= _words(draft.hook) <= 8:
        problems.append(f"hook has {_words(draft.hook)} words; the limit is 8")
    if not 4 <= len(draft.lines) <= 8:
        problems.append(f"there are {len(draft.lines)} scenes; it needs 4 to 8")
    if not draft.cta.strip():
        problems.append("cta is empty")
    if draft.lines and (count := _words(_first_sentence(draft.lines[0].text))) > 12:
        problems.append(f"the first spoken sentence has {count} words; the limit is 12")
    for index, line in enumerate(draft.lines):
        if not line.text.strip():
            problems.append(f"scene {index} has no text")
        if not 1 <= _words(line.broll_query) <= 5:
            problems.append(f"scene {index}: broll_query must be 2 to 4 words")
        if line.label and _words(line.label) > 4:
            problems.append(f"scene {index}: label must be at most 3 words")
    everything = f"{draft.hook} {spoken}"
    if match := UNVERIFIABLE.search(everything):
        problems.append(f"remove the unsupported claim {match.group(0)!r}")
    if match := FAKE_EXPERT.search(everything):
        problems.append(f"remove the professional persona {match.group(0)!r}")
    if BEGGING.search(everything):
        problems.append("don't ask for likes or subscriptions")
    if draft.cta.strip().lower() in {cta.strip().lower() for cta in recent_ctas}:
        problems.append("cta repeats a recent one; write a different one")
    return problems + _take_problems(draft, takes)


def choose_format_and_style(
    config: Config,
    state: State,
    rng: random.Random | None = None,
    exclude_format: str | None = None,
) -> tuple[str, str]:
    """Least recently used wins, so the previous job's format and style never repeat."""
    rng = rng or random.Random()
    history = list(reversed(state.jobs))

    def pick(options: list[str], recent: list[str], excluded: str | None) -> str:
        allowed = [o for o in options if o != excluded] or options
        age = {o: recent.index(o) if o in recent else len(recent) for o in allowed}
        oldest = max(age.values())
        return rng.choice([o for o in allowed if age[o] == oldest])

    format_id = pick(
        [f.id for f in config.channel.formats], [job.format_id for job in history], exclude_format
    )
    style_id = pick(
        [s.id for s in config.channel.visual_styles], [job.style_id for job in history], None
    )
    return format_id, style_id


def _takes(job: VideoJob, config: Config, ideas: list[Idea]) -> list[str]:
    own_idea = [idea.text for idea in ideas if idea.id == job.topic.source_idea_id]
    return own_idea + config.channel.persona.opinions


def write_script(
    job: VideoJob,
    config: Config,
    state: State,
    llm: JSONGenerator,
    word_range: tuple[int, int] = (MIN_WORDS, MAX_WORDS),
    extra: str = "",
) -> Script:
    channel, persona = config.channel.channel, config.channel.persona
    video_format = next(f for f in config.channel.formats if f.id == job.format_id)
    takes = _takes(job, config, state.ideas)
    recent = [j.script.cta for j in state.jobs if j.script and j.id != job.id][-RECENT_CTAS:]
    prompt = load_prompt(
        config.root,
        "script",
        channel=channel.name,
        niche=channel.niche,
        audience=channel.audience,
        tone=persona.tone,
        topic=job.topic.title,
        angle=job.topic.angle,
        format_id=video_format.id,
        format_description=video_format.description,
        min_words=word_range[0],
        max_words=word_range[1],
        takes=bullets(takes),
        recent_ctas=bullets(recent),
        extra=extra,
    )
    draft = llm.generate_json(
        prompt,
        ScriptDraft,
        check=lambda d: script_problems(d, takes, recent, word_range),
        job_id=job.id,
    )
    return Script(
        hook=draft.hook.strip(),
        lines=[
            Scene(
                text=line.text.strip(),
                broll_query=line.broll_query.strip(),
                label=(line.label or "").strip() or None,
                duration_hint=round(_words(line.text) / WORDS_PER_SECOND, 1),
            )
            for line in draft.lines
        ],
        cta=draft.cta.strip(),
        cluster=draft.cluster.strip().lower(),
    )


def resize_script(
    job: VideoJob, config: Config, state: State, llm: JSONGenerator, seconds: float
) -> Script:
    """Rewrite a script whose voiceover came out too long or too short."""
    assert job.script
    video = config.settings.video
    target_seconds = (video.min_seconds + video.max_seconds) / 2
    target = round(job.script.word_count * target_seconds / seconds)
    low = max(round(target * 0.88), 40)
    word_range = (low, max(round(target * 1.12), low + 10))
    verb = "Shorten" if seconds > target_seconds else "Lengthen"
    extra = (
        f"{verb} this existing script to about {target} words. Keep its idea and order.\n"
        f"{job.script.full_text}"
    )
    return write_script(job, config, state, llm, word_range, extra)
