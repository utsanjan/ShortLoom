import json
from types import SimpleNamespace

import pytest

from autopilot import inbox
from autopilot.inbox import Link, with_lessons
from autopilot.llm.base import LLMClient
from autopilot.models import JobStatus, Lesson, StoryStatus
from autopilot.pipeline import Pipeline
from autopilot.review_bot import ReviewBot, parse_update
from autopilot.scriptwriter import _owner_notes
from autopilot.voice.base import VoiceTrack


def say(text, update_id=1, **extra):
    return {"update_id": update_id, "message": {"chat": {"id": 42}, "text": text, **extra}}


def press(data, update_id=1):
    return {
        "update_id": update_id,
        "callback_query": {"id": "cb", "data": data, "message": {"chat": {"id": 42}}},
    }


@pytest.fixture
def review(config, state, bot, provider):
    return ReviewBot(config, state, bot, LLMClient([provider]))


def send(review, bot, *updates):
    bot.updates = list(updates)
    review.poll()


def undo_of(bot) -> str:
    return bot.sent[-1]["buttons"][0][0][1]


def test_a_word_said_wrong_is_respelled_in_every_later_video(review, state, bot, provider, config):
    provider.answers["Understood"] = {"kind": "word", "word": "Huawei", "sound": "Wah-way"}
    send(review, bot, say("Huawei sounds wrong, say it like Wah-way"))
    assert "“Huawei” like “Wah-way”" in bot.messages[-1] and undo_of(bot).startswith("unlearn:")
    learned = with_lessons(config, state.bot.lessons)
    assert learned.channel.persona.pronounce["Huawei"] == "Wah-way"
    assert config.channel.persona.pronounce == {}  # the config itself is left alone


def test_a_word_must_come_from_my_message(review, state, bot, provider):
    provider.answers["Understood"] = [
        {"kind": "word", "word": "Nokia", "sound": "Nokeea"},  # not in the message: asked again
        {"kind": "word", "word": "Huawei", "sound": "Wah-way"},
    ]
    send(review, bot, say("you keep saying Huawei wrong"))
    assert [lesson.word for lesson in state.bot.lessons] == ["Huawei"]


@pytest.mark.parametrize(
    ("setting", "value", "learned"),
    [
        ("voice_pitch", -5, -1),  # never past what still sounds like me
        ("music_volume_db", -16, -16),
        ("voice_shape", 0, False),
    ],
)
def test_settings_move_only_within_their_limits(
    review, state, bot, provider, config, setting, value, learned
):
    provider.answers["Understood"] = {"kind": "setting", "setting": setting, "value": value}
    send(review, bot, say("change it"))
    tune = inbox.TUNABLE[setting]
    assert tune.value(with_lessons(config, state.bot.lessons)) == learned
    assert "was" in bot.messages[-1]


def test_a_setting_that_isnt_tunable_is_asked_again(review, state, bot, provider):
    provider.answers["Understood"] = [
        {"kind": "setting", "setting": "loudnorm_target", "value": -10},
        {"kind": "code", "reply": "You want louder videos."},
    ]
    send(review, bot, say("make everything louder"))
    assert not state.bot.lessons and bot.messages[-1].startswith("You want louder videos.\n🛠")


def test_a_wish_reaches_every_later_script_and_storyboard(review, state, bot, provider, make_job):
    provider.answers["Understood"] = {"kind": "note", "text": "Use more maps."}
    send(review, bot, say("i want more maps in the videos"))
    notes = _owner_notes(state, make_job(JobStatus.IDEA))
    assert "standing wishes" in notes and "Use more maps." in notes


def test_a_topic_becomes_an_idea_and_undo_drops_it(review, state, bot, provider):
    provider.answers["Understood"] = {"kind": "topic", "text": "The Jamtara phishing gang"}
    send(review, bot, say("do a story on the jamtara gang"))
    assert [idea.text for idea in state.ideas] == ["The Jamtara phishing gang"]
    send(review, bot, press(undo_of(bot), update_id=2))
    assert state.ideas[0].status == "skipped" and not state.bot.lessons
    assert bot.messages[-1].startswith("↩️ Undone")


def test_an_article_becomes_a_story_to_read(review, state, bot, provider, monkeypatch):
    url = "https://news.example.com/heist"
    monkeypatch.setattr(inbox, "read_link", lambda found: Link(found, False, "The heist"))
    provider.answers["Understood"] = {"kind": "source"}
    send(review, bot, say(f"make this one {url}"))
    story = state.stories[-1]
    assert (story.status, story.source_url, story.headline) == (
        StoryStatus.RESOLVING, url, "The heist",
    )  # fmt: skip
    assert state.bot.produce_requested


def test_a_video_the_bot_cant_see_needs_a_line_about_it(review, state, bot, provider, monkeypatch):
    monkeypatch.setattr(inbox, "read_link", lambda found: Link(found, True))
    send(review, bot, say("https://www.instagram.com/reel/abc/"))
    assert "hides it from bots" in bot.messages[-1]
    assert not any('"title": "Understood"' in prompt for prompt in provider.prompts)


def test_a_video_link_inspires_a_topic(review, state, bot, provider, monkeypatch):
    monkeypatch.setattr(
        inbox, "read_link", lambda found: Link(found, True, "How a fake call centre worked")
    )
    provider.answers["Understood"] = {"kind": "topic", "text": "A fake call centre scam"}
    send(review, bot, say("more like this https://www.instagram.com/reel/abc/"))
    assert "How a fake call centre worked" in provider.prompts[-1]
    assert state.ideas[-1].text == "A fake call centre scam"


def test_a_youtube_link_with_words_is_inspiration_not_my_upload(state):
    plain = parse_update(say("https://youtu.be/abcdefghijk"), "42")
    worded = parse_update(say("like this https://youtu.be/abcdefghijk"), "42")
    assert (plain.extra, worded.extra) == ("", "like this https://youtu.be/abcdefghijk")


def test_a_reply_to_a_video_in_review_remakes_it_with_the_fix(
    review, state, bot, provider, make_job, config, llm
):
    job = make_job(JobStatus.IN_REVIEW, telegram_message_id=77)
    provider.answers["Understood"] = {"kind": "fix", "text": "Show a map in scene 2."}
    send(review, bot, say("the second scene needs a map", reply_to_message={"message_id": 77}))
    assert (job.status, job.fix) == (JobStatus.REGENERATE, "Show a map in scene 2.")
    assert bot.buttons[77] is None and state.bot.produce_requested
    style = job.format_id
    Pipeline(config, state, llm, SimpleNamespace(), bot)._reset_for_regeneration(job)
    assert (job.format_id, job.fix) == (style, "Show a map in scene 2.")  # same format, fixed
    assert "Show a map in scene 2." in _owner_notes(state, job)


def test_a_word_fix_on_a_video_in_review_remakes_its_voice(review, state, bot, provider, make_job):
    job = make_job(JobStatus.IN_REVIEW, telegram_message_id=77, voice_path="v.wav")
    provider.answers["Understood"] = {"kind": "word", "word": "hid", "sound": "hidd"}
    send(review, bot, say("hid sounds like hit", reply_to_message={"message_id": 77}))
    assert (job.status, job.voice_path) == (JobStatus.SCRIPTED, None)
    assert "remake the voice" in bot.messages[-1]


def test_a_fix_is_only_for_a_reply_to_a_video(review, state, bot, provider):
    provider.answers["Understood"] = [
        {"kind": "fix", "text": "Shorter."},
        {"kind": "note", "text": "Keep videos short."},
    ]
    send(review, bot, say("shorter please"))
    assert [lesson.kind for lesson in state.bot.lessons] == ["note"]


def test_when_the_ai_fails_i_am_told_kindly(review, state, bot, provider):
    from autopilot.errors import ProviderError

    provider.answers["Understood"] = [ProviderError("down")]
    send(review, bot, say("the ending is too fast"))
    assert "couldn't work that out" in bot.messages[-1] and not state.bot.lessons


def test_notes_lists_what_it_learned_and_forgets_one(review, state, bot):
    state.bot.lessons = [
        Lesson(kind="word", said="x", word="Huawei", sound="Wah-way"),
        Lesson(kind="note", said="y", note="Use more maps."),
    ]
    send(review, bot, say("/notes"))
    assert (
        "“Huawei” said like “Wah-way”" in bot.messages[-1] and "Use more maps." in bot.messages[-1]
    )
    forget = bot.sent[-1]["buttons"][0][1][1]
    send(review, bot, press(forget, update_id=2))
    assert [lesson.kind for lesson in state.bot.lessons] == ["word"]


def test_the_next_run_lets_me_hear_a_word(config, state, bot, llm, monkeypatch, tmp_path):
    state.bot.lessons = [Lesson(kind="word", said="x", word="Huawei", sound="Wah-way")]
    said, sent = [], []

    def synthesize(lines, dest, job_id=None):
        said.append(lines)
        dest.write_bytes(b"x")
        return VoiceTrack(dest, 1.0)

    bot.send_audio = lambda path, caption, buttons=None: sent.append(caption)
    monkeypatch.setattr("autopilot.pipeline.run_ffmpeg", lambda args, **_: None)
    pipeline = Pipeline(config, state, llm, SimpleNamespace(synthesize=synthesize), bot)
    pipeline.send_word_samples()
    pipeline.send_word_samples()  # once only
    assert said == [["Huawei. This is how I say Huawei now."]] and len(sent) == 1
    assert state.bot.lessons[0].sampled


def test_links_are_read_for_their_title_but_not_through_a_login_wall(monkeypatch):
    pages = {
        "https://news.example.com/a": '<meta property="og:title" content="Bank &amp; heist">'
        '<meta property="og:description" content="How it was done">',
        "https://www.instagram.com/reel/abc/": "<title>Log in • Instagram</title>",
    }
    monkeypatch.setattr(inbox, "_get", lambda url: (url, "text/html", pages[url].encode()))
    article = inbox.read_link("https://news.example.com/a")
    assert (article.video, article.title, article.about) == (
        False,
        "Bank & heist",
        "How it was done",
    )
    reel = inbox.read_link("https://www.instagram.com/reel/abc/")
    assert reel.video and not reel.seen


def test_youtube_links_are_read_through_oembed(monkeypatch):
    body = json.dumps({"title": "The heist", "author_name": "Someone"}).encode()
    asked = []
    monkeypatch.setattr(inbox, "_get", lambda url: asked.append(url) or (url, "json", body))
    link = inbox.read_link("https://youtu.be/abcdefghijk")
    assert link.title == "The heist" and "oembed" in asked[0]


def test_the_bot_chats_through_its_own_free_models_not_the_script_ones(config, monkeypatch):
    from autopilot.llm import github_models
    from autopilot.llm.base import build_client

    client = build_client(config.settings.llm, for_bot=True)
    assert [p.name for p in client.providers] == [
        "openai/gpt-4.1-mini", "deepseek/deepseek-v3-0324",
    ]  # fmt: skip
    sent = []
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setattr(
        github_models, "request",
        lambda method, url, **kw: sent.append((url, kw)) or SimpleNamespace(
            json=lambda: {"choices": [{"message": {"content": "{}"}}]}
        ),
    )  # fmt: skip
    assert client.providers[0].complete("hi") == "{}"
    url, kw = sent[0]
    assert (
        url.startswith("https://models.github.ai/") and kw["json"]["model"] == "openai/gpt-4.1-mini"
    )


def test_messages_open_with_a_line_from_my_editor(review, state, bot, provider):
    provider.answers["Chatter"] = {"reply": "On it, boss."}
    send(review, bot, say("/pause"))
    assert bot.messages[-1].startswith("On it, boss.\n⏸ Paused.")


def test_without_the_ai_messages_go_out_plainly_and_it_stops_asking(review, state, bot, provider):
    from autopilot.errors import ProviderError

    provider.answers["Chatter"] = [ProviderError("down")]
    send(review, bot, say("/pause"), say("/resume", update_id=2))
    assert bot.messages[-2].startswith("⏸ Paused.") and bot.messages[-1].startswith("▶️")
    assert sum('"title": "Chatter"' in prompt for prompt in provider.prompts) == 1


def test_hi_gets_a_reply(review, state, bot, provider):
    provider.answers["Understood"] = {"kind": "chat", "reply": "Hey! Two videos are lined up."}
    send(review, bot, say("Hi"))
    assert bot.messages[-1] == "Hey! Two videos are lined up." and not state.bot.lessons
