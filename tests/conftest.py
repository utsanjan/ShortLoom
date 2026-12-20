from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
import yaml

from autopilot.config import ChannelConfig, Config, load_settings
from autopilot.llm.base import LLMClient
from autopilot.models import Scene, Script, Topic, VideoJob, VideoMetadata
from autopilot.state import State
from autopilot.utils import retry

REPO = Path(__file__).resolve().parents[1]
OPINION = "Tutorials should teach copying on day one"

SCRIPT = {
    "hook": "Your list copy is fake",
    "lines": [
        {"text": "Your Python list is lying to you.", "broll_query": "confused student laptop",
         "label": "MISTAKE"},
        {"text": "Most beginners write b equals a and think they made a copy. They didn't.",
         "broll_query": "typing laptop night", "label": None},
        {"text": "Both names point at the same list. Change one, and the other changes too.",
         "broll_query": "twin mirrors", "label": None},
        {"text": "Try it. Append the number 4 to b, then print a. Surprise: the 4 is in there.",
         "broll_query": "computer screen closeup", "label": None},
        {"text": "I think tutorials should teach this on day one, before loops, because copying "
                 "causes so many weird bugs.",
         "broll_query": "teacher whiteboard", "label": None},
        {"text": "The fix is tiny. Write a dot copy, with brackets, and now you really have two "
                 "lists.",
         "broll_query": "repair tools desk", "label": "FIX"},
    ],
    "cta": "Open your last project and look for one of these.",
    "take_line": 4,
    "take_source": OPINION,
    "cluster": "python basics",
}  # fmt: skip
METADATA = {
    "title": "Why your Python list copy isn't a copy",
    "description": "b = a doesn't copy a list.\nHere is the fix.",
    "tags": [f"python tag {n}" for n in range(9)],
    "hashtags": ["#shorts", "#python", "#coding"],
}
TOPIC_TITLES = [
    "Why list copies share data", "The mutable default argument trap", "How zip stops early",
    "Reading tracebacks from the bottom", "Enumerate beats range len", "F-strings can debug",
]  # fmt: skip
TOPICS = {"topics": [{"title": t, "angle": f"Show {t} in code"} for t in TOPIC_TITLES]}


class FakeProvider:
    """Answers by the schema asked for. Each answer can be a value or a list to step through."""

    name = "fake"

    def __init__(self, **answers):
        self.answers = {"ScriptDraft": SCRIPT, "VideoMetadata": METADATA, "TopicList": TOPICS}
        self.answers.update(answers)
        self.prompts: list[str] = []

    def complete(self, prompt: str, *, job_id: str | None = None) -> str:
        self.prompts.append(prompt)
        schema = json.loads(prompt.rsplit("schema:\n", 1)[1].split("\n\nYour previous")[0])
        answer = self.answers[schema["title"]]
        if isinstance(answer, list):
            answer = answer.pop(0)
        if answer is SCRIPT:  # a real model is told not to reuse a closing line
            answer = {**SCRIPT, "cta": f"{SCRIPT['cta']} Take {len(self.prompts)}."}
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, str) else json.dumps(answer)


class FakeBot:
    chat_id = "42"
    dry_run = False

    def __init__(self):
        self.messages: list[str] = []
        self.videos: list[tuple[Path, str]] = []
        self.updates: list[dict] = []

    def send_message(self, text, buttons=None):
        self.messages.append(text)
        return 1

    def send_video(self, path, caption, buttons=None):
        self.videos.append((path, caption))
        return 99

    def get_updates(self, offset):
        return [u for u in self.updates if u["update_id"] >= offset]

    def answer_callback(self, callback_id, text):
        pass

    def set_buttons(self, message_id, buttons):
        pass


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    """No real keys, no waiting, and no network."""
    from autopilot.utils.logging import SECRET_VARS

    for name in (
        *SECRET_VARS,
        "UPLOAD_MODE",
        "GITHUB_REPOSITORY",
        "GITHUB_RUN_ID",
        "GITHUB_ACTIONS",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(retry.time, "sleep", lambda seconds: None)

    def no_network(*args, **kwargs):
        raise AssertionError(f"Unmocked network call: {args}")

    monkeypatch.setattr(retry.requests, "request", no_network)


@pytest.fixture
def channel_data() -> dict:
    data = yaml.safe_load((REPO / "config" / "channel.example.yaml").read_text())
    data["channel"].update(name="Test", niche="Python tips", audience="students")
    data["persona"].update(tone="blunt", opinions=[OPINION, "Type hints are worth it"])
    return data


@pytest.fixture
def config(tmp_path, channel_data) -> Config:
    shutil.copytree(REPO / "prompts", tmp_path / "prompts")
    shutil.copytree(REPO / "assets" / "fonts", tmp_path / "assets" / "fonts")
    settings = load_settings(REPO)
    settings.news.enabled = False  # the news tests turn it on
    return Config(
        channel=ChannelConfig.model_validate(channel_data), settings=settings, root=tmp_path
    )


@pytest.fixture
def state(config) -> State:
    return State(config.root / "state")


@pytest.fixture
def provider() -> FakeProvider:
    return FakeProvider()


@pytest.fixture
def llm(provider) -> LLMClient:
    return LLMClient([provider])


@pytest.fixture
def bot() -> FakeBot:
    return FakeBot()


@pytest.fixture
def make_job(state):
    def make(status, **fields) -> VideoJob:
        job = VideoJob(
            **{
                "format_id": "what_it_means",
                "style_id": "bold_yellow",
                "topic": Topic(title="Copying lists"),
                "script": Script(
                    hook=SCRIPT["hook"],
                    lines=[
                        Scene(**{k: line[k] for k in ("text", "broll_query", "label")})
                        for line in SCRIPT["lines"]
                    ],
                    cta=SCRIPT["cta"],
                    cluster="python basics",
                ),
                "metadata": VideoMetadata(**METADATA),
                **fields,
            }
        )
        state.save_job(job, status)
        return job

    return make
