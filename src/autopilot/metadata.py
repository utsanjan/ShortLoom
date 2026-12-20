"""Title, description, tags and hashtags."""

from __future__ import annotations

import re

from autopilot.config import Config
from autopilot.llm.base import JSONGenerator, load_prompt
from autopilot.models import VideoJob, VideoMetadata

MAX_TITLE = 70
MAX_TAG_CHARS = 450  # YouTube allows 500, counting separators and quotes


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
    return problems


def _limit_tags(tags: list[str]) -> list[str]:
    kept, used = [], 0
    for tag in dict.fromkeys(re.sub(r"[#<>,\"]", "", t).strip() for t in tags):
        used += len(tag) + 3
        if tag and used <= MAX_TAG_CHARS:
            kept.append(tag)
    return kept


def write_metadata(job: VideoJob, config: Config, llm: JSONGenerator) -> VideoMetadata:
    assert job.script
    channel = config.channel.channel
    meta = llm.generate_json(
        load_prompt(
            config.root,
            "metadata",
            channel=channel.name,
            niche=channel.niche,
            audience=channel.audience,
            script=job.script.full_text,
        ),
        VideoMetadata,
        check=metadata_problems,
        job_id=job.id,
    )
    sources = {"pexels": "Pexels", "pixabay": "Pixabay"}
    credits = sorted({sources[clip.split("_")[0]] for clip in job.clips})
    notes = []
    if job.voice_mode == "ai":
        notes.append("AI voice used.")
    if credits:
        notes.append(f"Stock footage: {' and '.join(credits)}.")
    parts = [meta.description.strip(), " ".join(notes), " ".join(meta.hashtags)]
    return VideoMetadata(
        title=meta.title.strip(),
        description="\n\n".join(part for part in parts if part),
        tags=_limit_tags(meta.tags),
        hashtags=meta.hashtags,
    )
