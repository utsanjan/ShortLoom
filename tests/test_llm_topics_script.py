import copy
import random

import pytest

from autopilot import topics
from autopilot.errors import ProviderError
from autopilot.llm.base import LLMClient
from autopilot.metadata import metadata_problems, write_metadata
from autopilot.models import Idea, JobStatus, Performance, Topic, VideoMetadata, VideoStats
from autopilot.scriptwriter import (
    ScriptDraft,
    choose_format_and_style,
    script_problems,
    write_script,
)
from autopilot.utils import retry
from autopilot.utils.similarity import max_similarity
from conftest import METADATA, OPINION, SCRIPT, FakeProvider


def draft(**changes) -> ScriptDraft:
    return ScriptDraft.model_validate({**copy.deepcopy(SCRIPT), **changes})


def test_bad_json_is_retried_with_feedback():
    provider = FakeProvider(VideoMetadata=["not json", {"title": "x"}, METADATA])
    LLMClient([provider]).generate_json("p", VideoMetadata)
    assert len(provider.prompts) == 3
    assert "description: Field required" in provider.prompts[2]


def test_fenced_json_is_accepted():
    import json

    provider = FakeProvider(VideoMetadata="```json\n" + json.dumps(METADATA) + "\n```")
    assert LLMClient([provider]).generate_json("p", VideoMetadata).title == METADATA["title"]


def test_fallback_provider_is_used():
    broken = FakeProvider(VideoMetadata=ProviderError("down"))
    backup = FakeProvider()
    LLMClient([broken, backup]).generate_json("p", VideoMetadata)
    assert len(backup.prompts) == 1
    with pytest.raises(ProviderError, match="down"):
        LLMClient([broken]).generate_json("p", VideoMetadata)


class Response:
    def __init__(self, status, text="", headers=None):
        self.status_code, self.text, self.headers = status, text, headers or {}
        self.ok = status < 400


def test_http_retries_only_temporary_errors(monkeypatch):
    replies = [Response(503), Response(429, headers={"Retry-After": "1"}), Response(200)]
    monkeypatch.setattr(retry.requests, "request", lambda *a, **k: replies.pop(0))
    assert retry.request("GET", "http://x", what="x").status_code == 200
    replies[:] = [Response(401, "bad key"), Response(200)]
    with pytest.raises(ProviderError, match="401"):
        retry.request("GET", "http://x", what="x")
    assert len(replies) == 1


@pytest.mark.parametrize(
    ("title", "past"),
    [
        ("5 Python list tricks", "Five Python List Tricks!"),
        ("Why Python lists aren't arrays", "Python lists aren't arrays"),
    ],
)
def test_near_duplicates_score_high(title, past):
    assert max_similarity(title, ["How git rebase works", past]) > 0.82


def test_different_topics_score_low():
    assert max_similarity("How zip stops early", ["How git rebase works"]) < 0.3
    assert max_similarity("Anything", []) == 0


def test_inbox_comes_first_and_duplicates_are_reported(config, state, llm, provider):
    state.used_topics = ["Why lists aren't arrays"]
    state.ideas = [Idea(text="why lists aren't arrays"), Idea(text="dict order is guaranteed")]
    topic, skipped = topics.pick_topic(config, state, llm)
    assert (topic.source, topic.title) == ("inbox", "dict order is guaranteed")
    assert state.ideas[0].status == "skipped" and "too close" in skipped[0]
    topics.mark_used(topic, state)
    assert state.ideas[1].status == "used"
    assert not provider.prompts


def test_generated_topics_skip_used_and_banned(config, state):
    answer = {
        "topics": [
            {"title": "Why list copies share data", "angle": "used before"},
            {"title": "Best stock picks with pandas", "angle": "banned"},
            *({"title": f"Fresh topic number {n}", "angle": "new one"} for n in range(11, 14)),
        ]
    }
    state.used_topics = ["Why list copies share data"]
    topic, _ = topics.pick_topic(config, state, LLMClient([FakeProvider(TopicList=answer)]))
    assert topic.title == "Fresh topic number 11"


def test_top_performers_steer_about_40_percent(config, state):
    state.performance = Performance(
        videos=[
            VideoStats(job_id="a", video_id="b", title="Star video", format_id="f",
                       views=100, avg_view_pct=80)
        ]
    )  # fmt: skip
    answer = {
        "topics": [
            {"title": f"Topic variant {n}", "angle": "some angle", "based_on_top_performer": n < 3}
            for n in range(6)
        ]
    }
    provider = FakeProvider(TopicList=answer)
    rng = random.Random(1)
    picks = [
        topics.pick_topic(config, state, LLMClient([provider]), rng)[0].source for _ in range(200)
    ]
    assert "Star video" in provider.prompts[0]
    assert 0.3 < picks.count("analytics") / 200 < 0.5


def test_valid_script_passes():
    assert script_problems(draft(), [OPINION]) == []


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"hook": "one two three four five six seven eight nine"}, "hook has 9"),
        ({"lines": SCRIPT["lines"][:5]}, "5 scenes"),
        ({"take_source": "Something else entirely"}, "copied exactly"),
        ({"take_line": 0}, "does not express the take"),
        ({"take_line": 9}, "not a valid scene"),
        ({"cta": "Like and subscribe for more."}, "likes or subscriptions"),
        ({"cta": "Studies show this works."}, "unsupported claim"),
        ({"cta": "As a doctor, I approve."}, "professional persona"),
        ({"cta": "word " * 80}, "it needs 75 to 120"),
        ({"cta": "word " * 15}, "cta has 15 words"),
        ({"cta": "Stay tuned for part two."}, "filler 'Stay tuned'"),
        ({"lines": [{"text": "word " * 19, "broll_query": "desk"}] * 6}, "split it"),
    ],
)
def test_bad_scripts_are_rejected(changes, expected):
    assert any(expected in problem for problem in script_problems(draft(**changes), [OPINION]))


def test_long_spoken_hook_and_repeated_cta():
    lines = copy.deepcopy(SCRIPT["lines"])
    lines[0]["text"] = "This is a very long opening sentence that keeps on going and going. Stop."
    problems = script_problems(draft(lines=lines), [OPINION], [SCRIPT["cta"]])
    assert any("first spoken sentence" in p for p in problems)
    assert any("repeats a recent one" in p for p in problems)


def test_my_idea_counts_as_a_take(config, state, make_job, provider, llm):
    idea = Idea(text="copying lists is confusing")
    state.ideas = [idea]
    job = make_job(
        JobStatus.IDEA, script=None, topic=Topic(title="x", source="inbox", source_idea_id=idea.id)
    )
    assert write_script(job, config, state, llm).word_count >= 90
    assert "- copying lists is confusing" in provider.prompts[0]


def test_the_draft_is_edited_once_and_kept_if_the_edit_fails(config, state, make_job):
    edited = {**copy.deepcopy(SCRIPT), "hook": "Sharper hook"}
    job = make_job(JobStatus.IDEA, script=None)
    provider = FakeProvider(ScriptDraft=[SCRIPT, edited])
    assert write_script(job, config, state, LLMClient([provider])).hook == "Sharper hook"
    assert "strict editor" in provider.prompts[1] and SCRIPT["hook"] in provider.prompts[1]
    assert "strict editor" not in provider.prompts[0]
    provider = FakeProvider(ScriptDraft=[SCRIPT, ProviderError("down")])
    assert write_script(job, config, state, LLMClient([provider])).hook == SCRIPT["hook"]


def test_past_retention_reaches_the_prompt(config, state, make_job, llm, provider):
    videos = []
    for number in range(6):
        job = make_job(JobStatus.PUBLISHED)
        job.script.lines[0].text = f"Opening {number}. More."
        videos.append(
            VideoStats(job_id=job.id, video_id=str(number), title="t", format_id="f",
                       views=50, avg_view_pct=40 + 10 * number)
        )  # fmt: skip
    new = make_job(JobStatus.IDEA, script=None)
    state.performance = Performance(videos=videos[:5])
    write_script(new, config, state, llm)
    assert "Best openings" not in provider.prompts[0]  # too few to learn from
    state.performance = Performance(videos=videos)
    provider.prompts.clear()
    write_script(new, config, state, llm)
    assert "Best openings:\n- 90% watched: Opening 5.\n" in provider.prompts[0]
    assert "- 40% watched: Opening 0." in provider.prompts[0]


def test_formats_and_styles_rotate(config, state, make_job):
    seen = []
    for _ in range(8):
        format_id, style_id = choose_format_and_style(config, state)
        make_job(JobStatus.IDEA, format_id=format_id, style_id=style_id)
        seen.append((format_id, style_id))
    formats = [f for f, _ in seen]
    assert len(set(formats[:4])) == 4 and formats[:4] == formats[4:]
    assert all(a[1] != b[1] for a, b in zip(seen, seen[1:], strict=False))
    assert choose_format_and_style(config, state, exclude_format=formats[4])[0] != formats[4]


def test_metadata_rules_and_disclosure(config, make_job, llm):
    bad = VideoMetadata(title="x" * 71, description="<b>", tags=["a"], hashtags=["#a b"])
    assert len(metadata_problems(bad)) == 6
    meta = write_metadata(make_job(JobStatus.VOICED, clips=["coverr_1"]), config, llm)
    assert "AI voice used. Videos by Coverr (coverr.co): https://coverr.co" in meta.description
    assert "Pixabay" not in meta.description
    other = write_metadata(make_job(JobStatus.VOICED, clips=["pixabay_1"]), config, llm)
    assert "Videos from Pixabay: https://pixabay.com" in other.description
    assert "Coverr" not in other.description
    assert meta.description.endswith("#shorts #python #coding")
    own = write_metadata(make_job(JobStatus.VOICED, voice_mode="own"), config, llm)
    assert "AI voice" not in own.description
