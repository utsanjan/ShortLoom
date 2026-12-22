"""Title, description, tags and hashtags."""

from __future__ import annotations

import re

from autopilot.config import Config
from autopilot.facts import unsupported_numbers
from autopilot.llm.base import JSONGenerator, load_prompt
from autopilot.models import Story, VideoJob, VideoMetadata

MAX_TITLE = 70
MAX_TAG_CHARS = 450  # YouTube allows 500, counting separators and quotes
COMMENT_WORDS = (4, 18)


def metadata_problems(meta: VideoMetadata) -> list[str]:
    problems = []
    if not 1 <= len(meta.title.strip()) <= MAX_TITLE:
        problems.append(f"title has {len(meta.title)} characters; the limit is {MAX_TITLE}")
    if re.search(r"[<>]", meta.title + meta.description):
        problems.append("title and description must not contain < or >")
    if not 8 <= len(meta.tags) <= 15:
        problems.append(f"there are {len(meta.tags)} tags; it needs 8 to 15")
    if len(meta.hashtags) != 3:
        problems.append(f"there are {len(meta.hashtags)} hashtags; it needs exactly 3")
    if any(not re.fullmatch(r"#\w+", tag) for tag in meta.hashtags):
        problems.append('each hashtag must be one word starting with "#"')
    if "#shorts" not in {tag.lower() for tag in meta.hashtags}:
        problems.append("one hashtag must be #shorts")
    comment = meta.comment.strip()
    if not COMMENT_WORDS[0] <= len(comment.split()) <= COMMENT_WORDS[1]:
        problems.append(f"comment has {len(comment.split())} words; it needs 4 to 18")
    if not comment.endswith("?"):
        problems.append("comment must be one question, ending with a question mark")
    if re.search(r"[<>#@]|https?://|\b(?:like|subscribe|follow)\b", comment, re.IGNORECASE):
        problems.append("comment must not ask for likes or follows, tag anyone or link anywhere")
    return problems


def _limit_tags(tags: list[str]) -> list[str]:
    kept, used = [], 0
    for tag in dict.fromkeys(re.sub(r"[#<>,\"]", "", t).strip() for t in tags):
        used += len(tag) + 3
        if tag and used <= MAX_TAG_CHARS:
            kept.append(tag)
    return kept


def write_metadata(
    job: VideoJob, config: Config, llm: JSONGenerator, story: Story | None = None
) -> VideoMetadata:
    assert job.script
    script = job.script.full_text

    def check(meta: VideoMetadata) -> list[str]:
        problems = metadata_problems(meta)
        if story:
            known = f"{script} {story.source_text}"
            extra = unsupported_numbers(f"{meta.title} {meta.description} {meta.comment}", known)
            problems += [f"{number} is not in the script or its source" for number in extra]
        return problems

    channel = config.channel.channel
    meta = llm.generate_json(
        load_prompt(
            config.root,
            "metadata",
            channel=channel.name,
            niche=channel.niche,
            audience=channel.audience,
            script=script,
        ),
        VideoMetadata,
        check=check,
        job_id=job.id,
    )
    notes = []  # credits only: nothing says how the voice or pictures were made (docs/CLAUDE.md)
    # Coverr's free API asks for this credit, with a link, on every video
    if any(clip.startswith("coverr_") for clip in job.clips):
        notes.append("Videos by Coverr (coverr.co): https://coverr.co")
    if any(clip.startswith("pixabay_") for clip in job.clips):
        notes.append("Videos from Pixabay: https://pixabay.com")
    sources = []
    if story and story.source_url:
        sources.append(f"Source: {story.publisher}, {story.source_url}")
        if story.items[0].url != story.source_url:
            sources.append(f"Seen on {story.items[0].source}: {story.items[0].url}")
    parts = [
        meta.description.strip(),
        "\n".join(sources),
        job.music_credit,
        " ".join(notes),
        " ".join(meta.hashtags),
    ]
    return VideoMetadata(
        title=meta.title.strip(),
        description="\n\n".join(part for part in parts if part),
        tags=_limit_tags(meta.tags),
        hashtags=meta.hashtags,
        comment=meta.comment.strip(),
    )
