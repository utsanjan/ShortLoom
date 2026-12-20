import base64
import io
from types import SimpleNamespace

import pytest
from PIL import Image

from autopilot import broll, illustrate
from autopilot.errors import ConfigError, ProviderError
from autopilot.models import JobStatus
from autopilot.utils.logging import redact


@pytest.fixture
def keys(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "account-123")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "token-456")


def answer(data) -> SimpleNamespace:
    return SimpleNamespace(json=lambda: data)


def test_it_is_optional_but_needs_both_values(monkeypatch, keys):
    assert illustrate.enabled()
    monkeypatch.delenv("CLOUDFLARE_API_TOKEN")
    with pytest.raises(ConfigError, match="CLOUDFLARE_API_TOKEN"):
        illustrate.enabled()
    monkeypatch.delenv("CLOUDFLARE_ACCOUNT_ID")
    assert not illustrate.enabled() and illustrate.check() == "off (optional)"


def test_a_picture_is_requested_and_saved(monkeypatch, keys, tmp_path):
    buffer = io.BytesIO()
    Image.new("RGB", (90, 160), "teal").save(buffer, "JPEG")
    sent = {}

    def fake(method, url, *, headers, files, **kwargs):
        sent.update(url=url, headers=headers, files=files)
        return answer({"result": {"image": base64.b64encode(buffer.getvalue()).decode()}})

    monkeypatch.setattr(illustrate, "request", fake)
    saved = illustrate.illustrate("server room", tmp_path / "a" / "x.png")
    assert Image.open(saved).size == (90, 160)
    assert (
        "server room" in sent["files"]["prompt"][1] and "not a photo" in sent["files"]["prompt"][1]
    )
    assert sent["headers"] == {"Authorization": "Bearer token-456"}
    assert redact(sent["url"] + "token-456").count("[CLOUDFLARE_") == 2


@pytest.mark.parametrize(
    "bad", [{}, {"result": None}, {"result": {"image": "bm90IGEgcGljdHVyZQ=="}}]
)
def test_a_useless_answer_is_an_error(monkeypatch, keys, tmp_path, bad):
    monkeypatch.setattr(illustrate, "request", lambda *a, **k: answer(bad))
    with pytest.raises(illustrate.IllustrationError):
        illustrate.illustrate("server room", tmp_path / "x.png")


def test_the_model_is_checked(monkeypatch, keys):
    found = [{"name": illustrate.MODEL}]
    monkeypatch.setattr(illustrate, "request", lambda *a, **k: answer({"result": found}))
    assert illustrate.check() == "working"
    found.clear()
    with pytest.raises(ConfigError, match="no longer offered"):
        illustrate.check()


def test_scenes_without_footage_are_illustrated_until_it_fails(
    config, state, make_job, monkeypatch
):
    """Coverr first, then a picture. After a failure, the rest get a simpler search."""
    job = make_job(JobStatus.VOICED, voice_mode="own")
    queries = [scene.broll_query for scene in job.script.lines]
    clip = broll.Clip("coverr_1", "u", 1080, 1920, 9)
    asked, drawn = [], []

    def find(query, *args):
        asked.append(query)
        return clip if query == queries[0] else None

    def draw(subject, dest, job_id):
        if len(drawn) == 2:
            raise ProviderError("HTTP 429")
        drawn.append(subject)
        return dest

    monkeypatch.setenv("COVERR_API_KEY", "key")
    monkeypatch.setattr(broll, "find_clip", find)
    monkeypatch.setattr(broll, "enabled", lambda: True)
    monkeypatch.setattr(broll, "illustrate", draw)
    monkeypatch.setattr(broll, "download", lambda *a, **k: None)
    monkeypatch.setattr(broll, "run_ffmpeg", lambda *a, **k: None)
    simpler = [f"simple {n}" for n in range(len(queries) - 3)]
    monkeypatch.setattr(broll, "_simpler_queries", lambda scenes, *a: simpler[: len(scenes)])
    style = config.channel.visual_styles[0]
    font = config.assets_dir / "fonts" / f"{style.font}.ttf"
    assert not job.synthetic
    broll.gather_clips(job, [3.0] * len(queries), style, font, config, state, None)
    assert drawn == queries[1:3] and asked == queries + simpler
    assert job.clips == ["coverr_1"] and job.illustrations == 2 and job.synthetic
