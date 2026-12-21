import base64
import io
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from autopilot import broll, illustrate
from autopilot.config import VideoSettings
from autopilot.errors import ConfigError
from autopilot.models import JobStatus
from autopilot.utils.ffmpeg import FFmpegError
from autopilot.utils.logging import redact

ACCENT = (25, 188, 156)  # #19BC9C
SMALL = VideoSettings(width=270, height=480, fps=10)


@pytest.fixture
def keys(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "account-123")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "token-456")


def answer(data) -> SimpleNamespace:
    return SimpleNamespace(json=lambda: data)


def drawing(background="black") -> Image.Image:
    """What the model sends: white and red on black."""
    image = Image.new("RGB", (128, 228), background)
    image.paste("white", (30, 60, 60, 160))
    image.paste((215, 25, 30), (70, 60, 100, 160))
    return image


def encoded(image: Image.Image) -> dict:
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return {"result": {"image": base64.b64encode(buffer.getvalue()).decode()}}


def test_it_is_optional_but_needs_both_values(monkeypatch, keys):
    assert illustrate.enabled()
    monkeypatch.delenv("CLOUDFLARE_API_TOKEN")
    with pytest.raises(ConfigError, match="CLOUDFLARE_API_TOKEN"):
        illustrate.enabled()
    monkeypatch.delenv("CLOUDFLARE_ACCOUNT_ID")
    assert not illustrate.enabled() and illustrate.check() == "off (optional)"


def test_a_picture_is_requested_and_saved(monkeypatch, keys, tmp_path):
    sent = {}

    def fake(method, url, *, headers, files, **kwargs):
        sent.update(url=url, headers=headers, files=files)
        return answer(encoded(drawing()))

    monkeypatch.setattr(illustrate, "request", fake)
    saved = illustrate.illustrate("a crow with a key. ", tmp_path / "a" / "x.png")
    assert Image.open(saved).size == (128, 228)
    prompt = sent["files"]["prompt"][1]
    assert "illustration of a crow with a key. Strictly" in prompt and "not a photo" in prompt
    assert sent["headers"] == {"Authorization": "Bearer token-456"}
    assert redact(sent["url"] + "token-456").count("[CLOUDFLARE_") == 2


@pytest.mark.parametrize(
    "bad", [{}, {"result": None}, {"result": {"image": "bm90IGEgcGljdHVyZQ=="}}]
)
def test_a_useless_answer_is_an_error(monkeypatch, keys, tmp_path, bad):
    monkeypatch.setattr(illustrate, "request", lambda *a, **k: answer(bad))
    with pytest.raises(illustrate.IllustrationError):
        illustrate.illustrate("server room", tmp_path / "x.png")


def test_a_drawing_must_be_on_black(monkeypatch, keys, tmp_path):
    for background in ("white", (90, 90, 100)):
        picture = encoded(drawing(background))
        monkeypatch.setattr(illustrate, "request", lambda *a, p=picture, **k: answer(p))
        with pytest.raises(illustrate.IllustrationError, match="black background"):
            illustrate.illustrate("server room", tmp_path / "x.png")
    assert not (tmp_path / "x.png").exists()


def test_a_printed_border_is_cut_off():
    framed = drawing()
    for box in ((3, 3, 125, 5), (3, 223, 125, 225), (3, 3, 5, 225), (123, 3, 125, 225)):
        framed.paste("white", box)
    inside = illustrate._without_border(framed)
    assert inside.width < 128 and np.asarray(inside)[:, :3].max() == 0
    assert illustrate._without_border(drawing()).size == (128, 228)


def test_a_drawing_is_split_into_white_and_accent(tmp_path):
    drawing().save(tmp_path / "a.png")
    white, accent = illustrate.separate(tmp_path / "a.png", 256, 456)
    assert white.shape == accent.shape == (456, 256)
    assert white[220, 90] == 1 and accent[220, 90] == 0
    assert white[220, 170] == 0 and accent[220, 170] == 1
    assert white[:100].max() == accent[:100].max() == 0


def frames(path, hook_until=0.0, zooms=()) -> list[np.ndarray]:
    found = illustrate.drawing_frames(
        path, 1.5, SMALL, "#19BC9C", list(zooms), hook_until=hook_until
    )
    return [np.frombuffer(frame, np.uint8).reshape(480, 270, 3) for frame in found]


def test_a_drawing_appears_in_black_white_and_the_accent(tmp_path):
    drawing().save(tmp_path / "a.png")
    shown = frames(tmp_path / "a.png")
    assert len(shown) == 15 and shown[0].max() == 0  # it draws itself
    last = shown[-1].reshape(-1, 3).astype(int)
    for color, share in (((0, 0, 0), 0.6), ((255, 255, 255), 0.08), (ACCENT, 0.08)):
        assert (np.abs(last - color).max(axis=1) <= 2).mean() > share
    assert (shown[-1] != shown[-3]).any()  # the lines shimmer


def test_the_opening_drawing_is_there_at_once_and_waits_below_the_hook(tmp_path):
    drawing().save(tmp_path / "a.png")
    shown = frames(tmp_path / "a.png", hook_until=0.8)
    tops = [int(np.argmax(frame.max(axis=(1, 2)) > 200)) for frame in (shown[0], shown[-1])]
    assert shown[0].max() == 255 and tops[0] - tops[1] > 30


def test_snap_zooms_bring_a_drawing_closer(tmp_path):
    drawing().save(tmp_path / "a.png")
    plain = frames(tmp_path / "a.png")[-1]
    closer = frames(tmp_path / "a.png", zooms=[0.5])[-1]
    assert (closer.max(axis=2) > 100).sum() > 1.05 * (plain.max(axis=2) > 100).sum()


def test_the_model_is_checked(monkeypatch, keys):
    found = [{"name": illustrate.MODEL}]
    monkeypatch.setattr(illustrate, "request", lambda *a, **k: answer({"result": found}))
    assert illustrate.check() == "working"
    found.clear()
    with pytest.raises(ConfigError, match="no longer offered"):
        illustrate.check()


def test_drawings_stand_in_for_clips_that_are_not_found(studio, make_job):
    job = make_job(JobStatus.VOICED, voice_mode="own")
    scenes = job.script.lines
    scenes[0].visual = "a cloud squeezed by a clamp"
    queries = [scene.broll_query for scene in scenes]
    studio.found = {queries[1]: broll.Clip("coverr_1", "u", 1080, 1920, 9)}
    studio.simpler = ["simpler"]
    assert not job.synthetic
    kinds = studio.shoot(job)
    assert kinds == ["drawing", "clip", "drawing", "lines", "drawing", "drawing"]
    assert studio.searched == [queries[1], queries[4], "simpler"]
    assert sorted(studio.drawn) == sorted([scenes[0].visual, queries[2], queries[4], queries[5]])
    assert job.clips == ["coverr_1"] and job.illustrations == 4 and job.synthetic


def test_footage_stands_in_when_the_drawing_allowance_is_used_up(studio, make_job):
    job = make_job(JobStatus.VOICED)
    queries = [scene.broll_query for scene in job.script.lines]
    studio.pictures = 0
    studio.found = {
        query: broll.Clip(f"coverr_{n}", "u", 1080, 1920, 9) for n, query in enumerate(queries[:3])
    }
    assert studio.shoot(job) == ["clip", "clip", "clip", "lines", "lines", "lines"]
    assert job.illustrations == 0


def test_an_unreadable_clip_becomes_a_line_animation(studio, make_job, monkeypatch):
    def fail(source):
        raise FFmpegError("moov atom not found")

    job = make_job(JobStatus.VOICED)
    queries = [scene.broll_query for scene in job.script.lines]
    studio.found = {q: broll.Clip("coverr_1", "u", 1080, 1920, 9) for q in queries[1:2]}
    monkeypatch.setattr(broll, "measure_tone", fail)
    assert studio.shoot(job)[:2] == ["drawing", "lines"] and job.clips == []


def test_a_drawing_that_repeats_a_recent_video_shows_something_else(studio, make_job, state):

    make_job(JobStatus.PUBLISHED, drawings=["a hooded figure at a laptop"])
    job = make_job(JobStatus.VOICED)
    scenes = job.script.lines
    scenes[0].visual = "a cloud squeezed by a clamp"
    scenes[2].visual = "a hooded hacker typing on a laptop"  # what the last video drew
    kinds = studio.shoot(job)
    assert kinds[0] == "drawing" and kinds[2] != "drawing"
    assert scenes[2].visual not in studio.drawn
    assert job.drawings and "a hooded hacker typing on a laptop" not in job.drawings
    assert job.drawings[0] == "a cloud squeezed by a clamp"


def test_drawings_take_turns_with_their_framing(studio, make_job):
    from autopilot.illustrate import FRAMINGS

    job = make_job(JobStatus.VOICED)
    ideas = ["a crow with a key", "a sinking ship", "a burning letter", "a cracked mirror",
             "an empty throne", "a falling chandelier", "a frozen clock", "a torn map"]  # fmt: skip
    for scene, idea in zip(job.script.lines, ideas, strict=False):
        scene.visual = idea
    studio.shoot(job)
    by_subject = dict(zip(studio.drawn, studio.framings, strict=True))
    assert by_subject[job.script.lines[0].visual] == FRAMINGS[0]  # the opening stops the scroll
    assert len(set(studio.framings)) > 1


def test_the_framing_reaches_the_prompt(monkeypatch, keys, tmp_path):
    sent = {}

    def fake(method, url, *, headers, files, **kwargs):
        sent.update(files=files)
        return answer(encoded(drawing()))

    monkeypatch.setattr(illustrate, "request", fake)
    illustrate.illustrate("a crow", tmp_path / "x.png", framing="Seen from high above.")
    prompt = sent["files"]["prompt"][1]
    assert "Seen from high above. Keep black space above the subject" in prompt
