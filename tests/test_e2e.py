"""Real voice, real speech recognition and real FFmpeg. Run with: pytest -m e2e"""

import re
import shutil
import subprocess

import numpy as np
import pytest
from PIL import Image

from autopilot import broll
from autopilot.errors import ProviderError
from autopilot.llm.base import LLMClient
from autopilot.models import JobStatus, Story, StoryItem, StoryStatus, now_utc
from autopilot.pipeline import Pipeline
from autopilot.utils.ffmpeg import find_ffmpeg, run_ffmpeg
from autopilot.voice.kokoro_tts import KokoroVoice
from conftest import OPINION, REPO, SCRIPT, FakeProvider, narration, storyboard

pytestmark = pytest.mark.e2e


class Lenient(LLMClient):
    """Skips the content checks, so the script can be short."""

    def generate_json(self, prompt, schema, *, check=None, job_id=None, **options):
        return super().generate_json(prompt, schema, job_id=job_id)


def test_renders_a_real_video(config, state, bot, monkeypatch):
    (config.root / "cache").symlink_to(REPO / "cache")
    config.settings.video.min_seconds = 5
    music = config.assets_dir / "music"
    music.mkdir()
    run_ffmpeg(["-f", "lavfi", "-i", "sine=frequency=220:duration=4", str(music / "tone.wav")])

    # One landscape "stock" clip and one drawing. The last scene finds neither.
    source = config.root / "stock.mp4"
    run_ffmpeg(["-f", "lavfi", "-i", "testsrc2=s=1280x720:r=24:d=8", str(source)])
    stock = broll.Clip("coverr_test", "http://stock", 1280, 720, 8)
    monkeypatch.setenv("COVERR_API_KEY", "test-key")
    monkeypatch.setattr(
        broll, "find_clip", lambda q, s, avoid, *a: stock if "typing" in q else None
    )
    monkeypatch.setattr(broll, "download", lambda url, dest, **k: shutil.copy(source, dest))
    monkeypatch.setattr(broll, "_simpler_queries", lambda *a: [])
    opening = SCRIPT["lines"][0]["broll_query"]

    def picture(subject, dest, job_id, framing=""):
        if subject != opening:
            raise ProviderError("HTTP 429")
        image = Image.new("RGB", (512, 912))
        image.paste("white", (100, 300, 250, 700))
        image.paste("red", (260, 300, 410, 700))
        image.save(dest)
        return dest

    monkeypatch.setattr(broll, "enabled", lambda: True)
    monkeypatch.setattr(broll, "illustrate", picture)
    (REPO / "cache" / "broll").mkdir(parents=True, exist_ok=True)

    story = Story(
        headline="Copying lists",
        items=[StoryItem(source="A", title="t", url="https://a.com", published=now_utc())],
        publisher="Python docs",
        source_url="https://docs.python.org",
        source_text="lists " * 90,
        take=OPINION,
        status=StoryStatus.READY,
    )
    state.stories = [story]
    config.settings.stories.enabled = True
    items = [{"label": "Two names"}, {"label": "One list"}]
    graphic = {"kind": "list", "title": "What really happens", "items": items}
    lines = [
        SCRIPT["lines"][0],
        {**SCRIPT["lines"][1], "label": "NO COPY"},
        {**SCRIPT["lines"][2], "label": "HIDDEN", "graphic": graphic},
        SCRIPT["lines"][3],
    ]
    short = {**SCRIPT, "lines": lines, "take_line": 0}
    llm = Lenient([FakeProvider(Narration=narration(short), Storyboard=storyboard(short))])
    try:
        job = Pipeline(
            config, state, llm, KokoroVoice("am_michael", config.cache_dir), bot
        ).produce(count=1)[0]
    finally:
        (REPO / "cache" / "broll" / "coverr_test.mp4").unlink(missing_ok=True)

    assert job.status == JobStatus.IN_REVIEW, job.error
    assert story.status == StoryStatus.USED and "Python docs" in job.metadata.description
    assert job.clips == ["coverr_test"] and job.illustrations == 1
    assert "AI illustrations" in job.metadata.description
    folder = config.output_dir / job.id
    assert "Source: Python docs" in (folder / "captions.ass").read_text()
    assert [card.name for card in folder.glob("stamp_*.png")] == ["stamp_01.png"]

    video = config.root / job.video_path
    probe = subprocess.run([find_ffmpeg(), "-i", str(video)], capture_output=True, text=True).stderr
    assert "1080x1920" in probe and "30 fps" in probe and "aac" in probe
    assert "yuv420p(tv, bt709" in probe  # or players would show a different accent color
    h, m, s = re.search(r"Duration: (\d+):(\d+):([\d.]+)", probe).groups()
    assert int(h) * 3600 + int(m) * 60 + float(s) == pytest.approx(job.cuts[-1], abs=0.1)
    loudness = subprocess.run(
        [find_ffmpeg(), "-i", str(video), "-af", "ebur128", "-f", "null", "-"],
        capture_output=True, text=True,
    ).stderr  # fmt: skip
    level = float(re.findall(r"I:\s+(-?[\d.]+) LUFS", loudness)[-1])
    assert -16.5 < level < -12.5

    # The strip behind the captions, and the drawing, must be exactly the accent color.
    at = str(job.words[1].start + 0.1)
    still = config.root / "still.png"
    run_ffmpeg(["-ss", at, "-i", str(video), "-frames:v", "1", str(still)])
    pixels = np.asarray(Image.open(still).convert("RGB")).astype(int)
    teal = np.abs(pixels - (25, 188, 156)).max(axis=2) <= 6
    assert teal[340:410].sum() > 3000 and teal[900:1400].sum() > 20000
