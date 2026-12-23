import copy
import random

import pytest

from autopilot import topics
from autopilot.errors import LLMError, ProviderError
from autopilot.llm.base import LLMClient, build_client
from autopilot.metadata import metadata_problems, write_metadata
from autopilot.models import (
    Idea,
    JobStatus,
    Performance,
    Story,
    Topic,
    VideoMetadata,
    VideoStats,
)
from autopilot.scriptwriter import (
    Narration,
    _usable_label,
    choose_format_and_style,
    script_problems,
    write_script,
)
from autopilot.utils import retry
from autopilot.utils.similarity import max_similarity
from conftest import (
    METADATA,
    NARRATION,
    OPINION,
    SCRIPT,
    STORYBOARD,
    FakeProvider,
    narration,
)


def draft(**changes) -> Narration:
    return Narration.model_validate(narration(**changes))


def test_bad_json_is_retried_with_feedback():
    provider = FakeProvider(VideoMetadata=["not json", {"title": "x"}, METADATA])
    LLMClient([provider]).generate_json("p", VideoMetadata)
    assert len(provider.prompts) == 3
    assert "description: Field required" in provider.prompts[2]


def test_fenced_json_is_accepted():
    import json

    provider = FakeProvider(VideoMetadata="```json\n" + json.dumps(METADATA) + "\n```")
    assert LLMClient([provider]).generate_json("p", VideoMetadata).title == METADATA["title"]


def test_hyphens_and_spaces_the_fonts_lack_are_replaced():
    from autopilot.llm.base import extract_json

    assert extract_json('{"a": "read\u2011only 62\u202f%"}') == '{"a": "read-only 62 %"}'
    assert extract_json(r'{"a": "read\u2011only 62\u202F%"}') == '{"a": "read-only 62 %"}'


def test_broken_json_from_groq_is_asked_for_again(monkeypatch):
    from autopilot.llm import groq

    monkeypatch.setenv("GROQ_API_KEY", "key")
    failure = "Groq failed: HTTP 400: "

    def fail(*args, **kwargs):
        raise ProviderError(failure)

    monkeypatch.setattr(groq, "request", fail)
    with pytest.raises(ProviderError):
        groq.GroqProvider("m").complete("p")
    failure += '{"error":{"code":"json_validate_failed"}}'
    assert groq.GroqProvider("m").complete("p") == ""


def test_the_next_model_takes_over():
    broken = FakeProvider(VideoMetadata=ProviderError("down"))
    backup = FakeProvider()
    LLMClient([broken, backup]).generate_json("p", VideoMetadata)
    assert len(backup.prompts) == 1
    with pytest.raises(ProviderError, match="down"):
        LLMClient([broken]).generate_json("p", VideoMetadata)


def test_a_model_without_free_requests_left_is_not_asked_again():
    limit = "HTTP 429: Generate content requests per day limit exceeded on Free Tier."
    spent = FakeProvider(VideoMetadata=ProviderError(limit))
    busy = FakeProvider(VideoMetadata=ProviderError("HTTP 503: high demand"))
    backup = FakeProvider()
    spent.name, busy.name = "spent", "busy"
    client = LLMClient([spent, busy, backup])
    for _ in range(2):
        client.generate_json("p", VideoMetadata)
    assert [len(p.prompts) for p in (spent, busy, backup)] == [1, 2, 2]


def test_the_best_model_is_saved_for_writing(config):
    client = build_client(config.settings.llm)
    names = [choice.model for choice in config.settings.llm.models]
    assert [p.name for p in client.providers] == [*names[1:], names[0]]
    assert [p.name for p in client.writers] == names[:3]


def test_only_good_models_write_and_busy_ones_are_asked_again(monkeypatch):
    from autopilot.llm import base

    waits = []
    monkeypatch.setattr(base.time, "sleep", waits.append)
    best = FakeProvider(VideoMetadata=[ProviderError("HTTP 503"), METADATA])
    second, helper = FakeProvider(), FakeProvider()
    best.name, second.name = "best", "second"
    client = LLMClient([best, second, helper], [best, second])
    client.generate_json("p", VideoMetadata, writing=True)
    assert len(best.prompts) == 2 and waits == [20] and not second.prompts
    best.answers["VideoMetadata"] = ProviderError("ConnectionError")
    client.generate_json("p", VideoMetadata, writing=True)
    assert (len(best.prompts), len(second.prompts)) == (3, 1)  # only a busy one is worth a wait
    for provider in (best, second):
        provider.answers["VideoMetadata"] = ProviderError("HTTP 429: limit per day exceeded")
    with pytest.raises(LLMError, match="per day"):
        client.generate_json("p", VideoMetadata, writing=True)
    assert waits == [20] and not helper.prompts  # no use in waiting for tomorrow
    with pytest.raises(LLMError, match="used up for today"):
        client.generate_json("p", VideoMetadata, writing=True)


class Response:
    def __init__(self, status, text="", headers=None):
        self.status_code, self.text, self.headers = status, text, headers or {}
        self.ok = status < 400


def test_http_retries_only_temporary_errors(monkeypatch):
    replies = [Response(503), Response(429, headers={"Retry-After": "1"}), Response(200)]
    monkeypatch.setattr(retry.requests, "request", lambda *a, **k: replies.pop(0))
    assert retry.request("GET", "http://x", what="x").status_code == 200
    waits = []
    monkeypatch.setattr(retry.time, "sleep", waits.append)
    replies[:] = [Response(429, headers={"Retry-After": "2"}) for _ in range(3)] + [Response(200)]
    retry.request("GET", "http://x", what="x")
    assert waits == [pytest.approx(expected, abs=0.6) for expected in (2.2, 3.2, 6.2)]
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
        ({"lines": NARRATION["lines"][:5]}, "5 lines"),
        ({"take_source": "Something else entirely"}, "copied exactly"),
        ({"take_line": 0}, "does not express the take"),
        ({"take_line": 9}, "not a valid line"),
        ({"cta": "Like and subscribe for more."}, "likes or subscriptions"),
        ({"cta": "Studies show this works."}, "unsupported claim"),
        ({"cta": "As a doctor, I approve."}, "professional persona"),
        ({"cta": "word " * 80}, "it needs 65 to 110"),
        ({"cta": "word " * 15}, "cta has 15 words"),
        ({"cta": "Ninety-two of them."}, "'Ninety-two' as digits"),
        ({"cta": "It hit three hundred thousand of them."}, "'three hundred' as digits"),
        ({"lines": ["So it is."] * 6}, "6 lines start"),
        ({"cta": "They exploited a vulnerability in its firewall."}, "exploited, firewall, vuln"),
        ({"cta": "Stay tuned for part two."}, "filler 'Stay tuned'"),
        ({"lines": ["word " * 15] * 6}, "split it"),
    ],
)
def test_bad_scripts_are_rejected(changes, expected):
    assert any(expected in problem for problem in script_problems(draft(**changes), [OPINION]))


def test_long_spoken_hook_and_repeated_cta():
    opening = "This is a very long opening sentence that keeps on going and going. Stop."
    lines = [opening, *NARRATION["lines"][1:]]
    problems = script_problems(draft(lines=lines), [OPINION], [SCRIPT["cta"]])
    assert any("first spoken sentence" in p for p in problems)
    assert any("repeats a recent one" in p for p in problems)


def test_my_idea_counts_as_a_take(config, state, make_job, provider, llm):
    idea = Idea(text="copying lists is confusing")
    state.ideas = [idea]
    job = make_job(
        JobStatus.IDEA, script=None, topic=Topic(title="x", source="inbox", source_idea_id=idea.id)
    )
    assert write_script(job, config, state, llm).word_count >= 65
    assert "- copying lists is confusing" in provider.prompts[0]


def test_the_draft_is_edited_once_and_kept_if_the_edit_fails(config, state, make_job):
    lines = [NARRATION["lines"][0], "Beginners write b equals a", *NARRATION["lines"][2:]]
    edited = narration(hook="Sharper hook", lines=lines)
    job = make_job(JobStatus.IDEA, script=None)
    provider = FakeProvider(Narration=[NARRATION, edited])
    script = write_script(job, config, state, LLMClient([provider]))
    assert script.hook == "Sharper hook"
    assert script.lines[1].text == "Beginners write b equals a."
    draft_prompt, edit_prompt, board_prompt = provider.prompts
    assert "strict editor" not in draft_prompt
    assert "strict editor" in edit_prompt and SCRIPT["hook"] in edit_prompt
    assert "2. Beginners write b equals a\n" in board_prompt  # pictures are for the final words
    provider = FakeProvider(Narration=[NARRATION, ProviderError("down")])
    assert write_script(job, config, state, LLMClient([provider])).hook == SCRIPT["hook"]


def test_every_line_gets_its_own_picture(config, state, make_job):
    job = make_job(JobStatus.IDEA, script=None)
    scenes = copy.deepcopy(STORYBOARD["scenes"])
    scenes[1]["label"], scenes[2]["label"] = "9000 COPIES", "b AND a"
    scenes[3] |= {"visual": " a crow with a key ", "motion": "Lock"}
    provider = FakeProvider(Storyboard=[{"scenes": scenes[:5]}, {"scenes": scenes}])
    script = write_script(job, config, state, LLMClient([provider]))
    assert "there are 5 scenes; give exactly 6" in provider.prompts[-1]
    labels = [scene.label for scene in script.lines]
    assert labels == ["MISTAKE", None, "b AND a", None, None, "FIX"]  # 9000 isn't in the script
    assert (script.lines[3].visual, script.lines[3].motion) == ("a crow with a key", "lock")


@pytest.mark.parametrize(
    ("label", "kept"),
    [("75 cents", True), ("No alarm", True), ("Superuser access", False), ("80 cents", False)],
)
def test_stamps_are_plain_and_true(label, kept):
    assert (_usable_label(f" {label} ", "It cost 75 cents.") == label) == kept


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
    assert "swiped away" not in provider.prompts[0]  # no retention curves yet
    videos[2].drop_scene, videos[2].drop_pct = 3, 31
    videos[4].ig_views, videos[4].ig_watch_pct = 50, 70  # and 70% on Instagram
    provider.prompts.clear()
    write_script(new, config, state, llm)
    prompt = provider.prompts[0]
    assert "- 75% watched: Opening 4." in prompt  # YouTube and Instagram together
    lines = make_job(JobStatus.PUBLISHED).script.lines
    expected = f"in common:\n- 31% of viewers left during: {lines[3].text}"
    assert expected in prompt


def test_openings_are_judged_by_who_stayed_past_the_first_seconds(
    config, state, make_job, llm, provider
):
    videos = []
    for number in range(6):
        job = make_job(JobStatus.PUBLISHED)
        job.script.hook, job.script.lines[0].text = f"Hook {number}", f"Opening {number}. More."
        videos.append(
            VideoStats(job_id=job.id, video_id=str(number), title="t", format_id="f",
                       views=100, engaged_views=90 - 10 * number, avg_view_pct=40 + 10 * number)
        )  # fmt: skip
    state.performance = Performance(videos=videos)
    write_script(make_job(JobStatus.IDEA, script=None), config, state, llm)
    prompt = provider.prompts[0]
    first = (
        "Best openings:\n- 90% stayed past the first seconds: “Hook 0” on screen, then Opening 0."
    )
    assert first in prompt
    assert "- 40% stayed past the first seconds: “Hook 5” on screen, then Opening 5." in prompt
    assert "watched:" not in prompt


def test_formats_and_styles_rotate(config, state, make_job):
    ink = config.channel.visual_styles[0]
    assert choose_format_and_style(config, state)[1] == ink.id  # one style is enough
    config.channel.visual_styles.append(ink.model_copy(update={"id": "other"}))
    seen = []
    for _ in range(8):
        format_id, style_id = choose_format_and_style(config, state)
        make_job(JobStatus.IDEA, format_id=format_id, style_id=style_id)
        seen.append((format_id, style_id))
    formats = [f for f, _ in seen]
    assert len(set(formats[:4])) == 4 and formats[:4] == formats[4:]
    assert all(a[1] != b[1] for a, b in zip(seen, seen[1:], strict=False))
    assert choose_format_and_style(config, state, exclude_format=formats[4])[0] != formats[4]


def test_a_format_for_some_stories_goes_first_for_them_and_nowhere_else(config, state, make_job):
    (kept,) = [f.id for f in config.channel.formats if f.only_for]
    suited = Story(headline="A fake parcel call", formats=[kept], items=[])
    other = Story(headline="A spy in the embassy", items=[])
    for _ in range(10):
        format_id = choose_format_and_style(config, state, story=other)[0]
        assert format_id != kept
        make_job(JobStatus.IDEA, format_id=format_id)
    assert choose_format_and_style(config, state, story=suited)[0] == kept
    # Asking again for a new version, or right after it was used, gives another format.
    assert choose_format_and_style(config, state, exclude_format=kept, story=suited)[0] != kept
    make_job(JobStatus.IDEA, format_id=kept)
    assert choose_format_and_style(config, state, story=suited)[0] != kept


def test_metadata_rules_and_credits(config, make_job, llm):
    bad = VideoMetadata(title="x" * 71, description="<b>", tags=["a"], hashtags=["#a b"])
    assert len(metadata_problems(bad)) == 8  # the missing comment counts twice
    meta = write_metadata(make_job(JobStatus.VOICED, clips=["coverr_1"]), config, llm)
    assert "Videos by Coverr (coverr.co): https://coverr.co" in meta.description
    assert "AI" not in meta.description  # credits only, no labels
    assert meta.comment == "Would you have noticed both lists changing?"
    assert "Pixabay" not in meta.description
    other = write_metadata(make_job(JobStatus.VOICED, clips=["pixabay_1"]), config, llm)
    assert "Videos from Pixabay: https://pixabay.com" in other.description
    assert "Coverr" not in other.description
    assert meta.description.endswith("#shorts #python #coding")
    own = write_metadata(make_job(JobStatus.VOICED, voice_mode="own"), config, llm)
    assert "AI voice" not in own.description


def test_recent_drawings_reach_the_storyboard(config, state, make_job):
    make_job(JobStatus.PUBLISHED, drawings=["a crow flying off with a bank note"])
    job = make_job(JobStatus.IDEA, script=None)
    provider = FakeProvider()
    write_script(job, config, state, LLMClient([provider]))
    board = next(p for p in provider.prompts if "The last videos already drew these" in p)
    assert "- a crow flying off with a bank note" in board


@pytest.mark.parametrize(
    "comment, problem",
    [
        ("Would you have noticed both lists changing?", None),
        ("Would you notice?", "words"),
        ("You would have noticed both lists changing.", "question"),
        ("Would you subscribe after seeing both lists change?", "likes"),
        ("Would @someone have noticed both lists changing?", "tag"),
    ],
)
def test_the_comment_is_a_plain_question(comment, problem):
    meta = VideoMetadata(**{**METADATA, "comment": comment})
    problems = metadata_problems(meta)
    assert (problem in " ".join(problems)) if problem else not problems
