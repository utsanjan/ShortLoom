from __future__ import annotations

import json
import shutil
import threading
from pathlib import Path

import pytest
import yaml

from autopilot import broll
from autopilot.config import ChannelConfig, Config, load_settings
from autopilot.errors import ProviderError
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
        {"text": "Beginners write b equals a and think they made a copy. They didn't.",
         "broll_query": "typing laptop night", "label": None},
        {"text": "Both names point at the same list. Change one, and both change.",
         "broll_query": "twin mirrors", "label": None},
        {"text": "Append the number 4 to b, then print a. The 4 is there.",
         "broll_query": "computer screen closeup", "label": None},
        {"text": "I think tutorials should teach copying on day one, before loops.",
         "broll_query": "teacher whiteboard", "label": None},
        {"text": "The fix is tiny. Write a dot copy, and you really have two lists.",
         "broll_query": "repair tools desk", "label": "FIX"},
    ],
    "cta": "Open your last project and look for one of these.",
    "take_line": 4,
    "take_source": OPINION,
    "cluster": "python basics",
}  # fmt: skip


def narration(script: dict = SCRIPT, **changes) -> dict:
    """A script's words, the way a model returns them."""
    fields = {name: script[name] for name in ("hook", "cta", "take_line", "take_source", "cluster")}
    lines = [line["text"] for line in script["lines"]]
    thoughts = {"plan": "Follow the list.", "openings": lines[:3]}
    return {**thoughts, "lines": lines, **fields, **changes}


def storyboard(script: dict = SCRIPT) -> dict:
    """A script's pictures, the way a model returns them."""
    scenes = [{name: line[name] for name in line if name != "text"} for line in script["lines"]]
    return {"scenes": scenes}


NARRATION, STORYBOARD = narration(), storyboard()
METADATA = {
    "title": "Why your Python list copy isn't a copy",
    "description": "b = a doesn't copy a list.\nHere is the fix.",
    "tags": [f"python tag {n}" for n in range(9)],
    "hashtags": ["#shorts", "#python", "#coding"],
    "comment": "Would you have noticed both lists changing?",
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
        self.answers = {
            "Narration": NARRATION, "Storyboard": STORYBOARD, "FactCheck": {"doubts": []},
            "VideoMetadata": METADATA, "TopicList": TOPICS,
        }  # fmt: skip
        self.answers.update(answers)
        self.prompts: list[str] = []

    def complete(self, prompt: str, *, job_id: str | None = None) -> str:
        self.prompts.append(prompt)
        schema = json.loads(prompt.rsplit("schema:\n", 1)[1].split("\n\nYour previous")[0])
        answer = self.answers[schema["title"]]
        if isinstance(answer, list):  # an error at the end of the list stays
            stays = len(answer) == 1 and isinstance(answer[0], Exception)
            answer = answer[0] if stays else answer.pop(0)
        if answer is NARRATION:  # a real model is told not to reuse a closing line
            answer = {**NARRATION, "cta": f"{NARRATION['cta']} Take {len(self.prompts)}."}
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
        self.sent: list[dict] = []
        self.video_buttons: list[object] = []
        self.edits: list[tuple] = []
        self.buttons: dict[int, object] = {}

    def send_message(self, text, buttons=None, *, keyboard=None, reply_to=None):
        self.messages.append(text)
        sent = {"text": text, "buttons": buttons, "keyboard": keyboard, "reply_to": reply_to}
        self.sent.append(sent)
        return 1

    def edit_message(self, message_id, text, buttons=None):
        self.edits.append((message_id, text, buttons))

    def send_video(self, path, caption, buttons=None):
        self.videos.append((path, caption))
        self.video_buttons.append(buttons)
        return 99

    def get_updates(self, offset):
        return [u for u in self.updates if u["update_id"] >= offset]

    def answer_callback(self, callback_id, text):
        pass

    def set_buttons(self, message_id, buttons):
        self.buttons[message_id] = buttons

    def set_commands(self, commands):
        self.commands = commands


class Studio:
    """Runs `gather_shots` with searching, drawing and rendering replaced by notes."""

    def __init__(self, config, state):
        self.config, self.state = config, state
        self.found: dict[str, broll.Clip] = {}  # what a search finds
        self.simpler: list[str] = []  # the searches suggested for scenes that found nothing
        self.pictures = 99  # how many can be drawn before the allowance is used up
        self.searched: list[str] = []
        self.drawn: list[str] = []
        self.framings: list[str] = []
        self.motions: list[tuple] = []  # the dot's start and end, and whether the hook is up
        self._lock = threading.Lock()  # pictures are asked for in parallel

    def find_clip(self, query, seconds, avoid, provider, *args):
        self.searched.append(query)
        return self.found.get(query)

    def illustrate(self, subject, dest, job_id, framing=""):
        with self._lock:
            if len(self.drawn) >= self.pictures:
                raise ProviderError("HTTP 429")
            self.drawn.append(subject)
            self.framings.append(framing)
        return dest

    def render_motion(self, name, dest, seconds, style, video, start, end, hook_until, job_id):
        self.motions.append((start, end, hook_until > 0))
        return (float(len(self.motions)), 0.0)

    def shoot(self, job) -> list[str]:
        style = self.config.channel.visual_styles[0]
        font = self.config.assets_dir / "fonts" / f"{style.font}.ttf"
        lengths = [3.0] * len(job.script.lines)
        shots = broll.gather_shots(job, lengths, style, font, self.config, self.state, None)
        return [shot.kind for shot in shots]


@pytest.fixture
def studio(config, state, monkeypatch) -> Studio:
    """Footage and drawing are both available, but searches find nothing until told to."""
    studio = Studio(config, state)
    monkeypatch.setenv("COVERR_API_KEY", "test-key")
    monkeypatch.setattr(broll, "enabled", lambda: True)
    for name in ("find_clip", "illustrate", "render_motion"):
        monkeypatch.setattr(broll, name, getattr(studio, name))
    monkeypatch.setattr(broll, "_simpler_queries", lambda scenes, *a: studio.simpler[: len(scenes)])
    monkeypatch.setattr(broll, "measure_tone", lambda source: broll.Tone(0, 255, 1))
    for name in ("download", "run_ffmpeg", "render_graphic", "render_drawing"):
        monkeypatch.setattr(broll, name, lambda *a, **k: None)
    return studio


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
    settings.stories.enabled = False  # the story tests turn it on
    settings.audio.music = []  # these would be downloaded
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
                "format_id": "the_trick",
                "style_id": "ink",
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
