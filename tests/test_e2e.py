"""Real voice, real speech recognition and real FFmpeg. Run with: pytest -m e2e"""

import re
import shutil
import subprocess

import pytest

from autopilot import broll
from autopilot.llm.base import LLMClient
from autopilot.models import JobStatus, NewsItem, NewsStory, StoryStatus, now_utc
from autopilot.pipeline import Pipeline
from autopilot.utils.ffmpeg import find_ffmpeg, run_ffmpeg
from autopilot.voice.kokoro_tts import KokoroVoice
from conftest import OPINION, REPO, SCRIPT, FakeProvider

pytestmark = pytest.mark.e2e


class Lenient(LLMClient):
    """Skips the content checks, so the script can be short."""

    def generate_json(self, prompt, schema, *, check=None, job_id=None):
        return super().generate_json(prompt, schema, job_id=job_id)


@pytest.mark.parametrize("style", ["bold_yellow", "clean_white"])
def test_renders_a_real_video(config, state, bot, monkeypatch, style):
    (config.root / "cache").symlink_to(REPO / "cache")
    config.channel.visual_styles = [s for s in config.channel.visual_styles if s.id == style]
    config.settings.video.min_seconds = 5
    music = config.assets_dir / "music"
    music.mkdir()
    run_ffmpeg(["-f", "lavfi", "-i", "sine=frequency=220:duration=4", str(music / "tone.wav")])

    # One landscape "stock" clip. The other scenes find nothing and get a gradient.
    source = config.root / "stock.mp4"
    run_ffmpeg(["-f", "lavfi", "-i", "testsrc2=s=1280x720:r=24:d=8", str(source)])
    stock = broll.Clip("pexels_test", "http://stock", 1280, 720, 8)
    monkeypatch.setenv("PEXELS_API_KEY", "test-key")
    monkeypatch.setattr(
        broll, "find_clip", lambda q, s, avoid, *a: stock if "typing" in q else None
    )
    monkeypatch.setattr(broll, "download", lambda url, dest, **k: shutil.copy(source, dest))
    monkeypatch.setattr(broll, "_simpler_queries", lambda *a: [])
    (REPO / "cache" / "broll").mkdir(parents=True, exist_ok=True)

    story = NewsStory(
        headline="Copying lists",
        items=[NewsItem(source="A", title="t", url="https://a.com", published=now_utc())],
        publisher="Python docs",
        source_url="https://docs.python.org",
        source_text="lists " * 90,
        take=OPINION,
        status=StoryStatus.READY,
    )
    state.stories = [story]
    config.settings.news.enabled = True
    short = {**SCRIPT, "lines": SCRIPT["lines"][:3], "take_line": 0}
    llm = Lenient([FakeProvider(ScriptDraft=short)])
    try:
        job = Pipeline(
            config, state, llm, KokoroVoice("am_michael", config.cache_dir), bot
        ).produce(count=1)[0]
    finally:
        (REPO / "cache" / "broll" / "pexels_test.mp4").unlink(missing_ok=True)

    assert job.status == JobStatus.IN_REVIEW, job.error
    assert story.status == StoryStatus.USED and "Python docs" in job.metadata.description
    captions = (config.output_dir / job.id / "captions.ass").read_text()
    assert "Source: Python docs" in captions
    video = config.root / job.video_path
    probe = subprocess.run([find_ffmpeg(), "-i", str(video)], capture_output=True, text=True).stderr
    assert "1080x1920" in probe and "30 fps" in probe and "aac" in probe
    h, m, s = re.search(r"Duration: (\d+):(\d+):([\d.]+)", probe).groups()
    assert int(h) * 3600 + int(m) * 60 + float(s) == pytest.approx(job.cuts[-1], abs=0.1)
    loudness = subprocess.run(
        [find_ffmpeg(), "-i", str(video), "-af", "ebur128", "-f", "null", "-"],
        capture_output=True, text=True,
    ).stderr  # fmt: skip
    level = float(re.findall(r"I:\s+(-?[\d.]+) LUFS", loudness)[-1])
    assert -16.5 < level < -12.5
