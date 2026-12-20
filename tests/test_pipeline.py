import re
from datetime import timedelta
from pathlib import Path

import pytest

from autopilot import pipeline as module
from autopilot.broll import Shot
from autopilot.cli import build_parser
from autopilot.errors import ProviderError
from autopilot.llm.base import LLMClient
from autopilot.models import Graphic, JobStatus, Word, YouTubeInfo, now_utc
from autopilot.pipeline import Pipeline
from autopilot.state import State
from autopilot.voice.base import VoiceTrack
from conftest import METADATA, NARRATION, FakeProvider, narration


class FakeVoice:
    def __init__(self, *durations):
        self.durations = list(durations) or [40.0]

    def synthesize(self, segments, dest: Path, job_id=None):
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"wav")
        seconds = self.durations.pop(0) if len(self.durations) > 1 else self.durations[0]
        return VoiceTrack(dest, seconds)


@pytest.fixture
def make_pipeline(config, state, llm, bot, monkeypatch):
    """The real pipeline, with speech recognition and FFmpeg replaced."""

    def hear(path, settings, cache, job_id=None):
        spoken = next(j for j in state.jobs if j.id == job_id).script.full_text.split()
        step = 40 / len(spoken)
        return [Word(word=w, start=i * step, end=(i + 1) * step) for i, w in enumerate(spoken)]

    def fake_render(plan, job_id=None):
        plan.output.write_bytes(b"mp4")
        return plan.output

    def fake_clips(job, durations, *args):
        (config.output_dir / job.id).mkdir(parents=True, exist_ok=True)
        return [Shot(Path("clip.mp4"), "clip")] * len(durations)

    monkeypatch.setattr(module, "transcribe", hear)
    monkeypatch.setattr(module, "render", fake_render)
    monkeypatch.setattr(module, "gather_shots", fake_clips)

    def make(voice=None, client=llm, chat=bot):
        return Pipeline(config, state, client, voice or FakeVoice(), chat)

    return make


def test_produce_fills_the_queue_two_at_a_time(make_pipeline, state, bot):
    assert [len(make_pipeline().produce()) for _ in range(3)] == [2, 1, 0]
    jobs = state.with_status(JobStatus.IN_REVIEW)
    assert len(jobs) == 3 and len(bot.videos) == 3
    assert len({job.topic.title for job in jobs}) == 3
    assert len({job.format_id for job in jobs}) == 3
    assert all(
        job.telegram_message_id == 99 and job.cuts[-1] == pytest.approx(40.15, abs=0.02)
        for job in jobs
    )


def test_facts_are_stamped_on_pictures_but_not_on_graphics(make_pipeline, make_job, monkeypatch):
    plans = []

    def keep(plan, job_id=None):
        plans.append(plan)
        return plan.output

    monkeypatch.setattr(module, "render", keep)
    words = [Word(word="a", start=n, end=n + 0.5) for n in range(18)]
    job = make_job(JobStatus.VOICED, words=words, cuts=[0, 3, 6, 9, 12, 15, 18])
    for index in (0, 1, 2):
        job.script.lines[index].label = "NO ALARM"
    job.script.lines[2].graphic = Graphic(kind="number", value="5 GB", title="Free")
    pipe = make_pipeline()
    voice = pipe.config.output_dir / "voice.wav"
    voice.parent.mkdir(parents=True, exist_ok=True)
    voice.write_bytes(b"wav")
    job.voice_path = str(voice.relative_to(pipe.config.root))
    pipe.render_video(job)
    (plan,) = plans
    # Not on the opening, which has the hook, and not over a graphic. Scene 5 has its own label.
    assert [(stamp.start, stamp.end) for stamp in plan.stamps] == [(3.45, 6), (15.45, 18)]
    assert all(stamp.card.exists() for stamp in plan.stamps) and plan.effects.exists()


def test_scheduled_videos_count_as_queued(make_pipeline, make_job):
    for hours in (5, 10, 15):
        info = YouTubeInfo(publish_at=now_utc() + timedelta(hours=hours))
        make_job(JobStatus.UPLOADED, youtube=info)
    assert make_pipeline().produce() == []


def test_dry_run_scripts_use_different_formats(make_pipeline, state, bot):
    jobs = [make_pipeline().produce("script", 1)[0] for _ in range(3)]
    assert len({job.id for job in jobs}) == 3 and len({job.format_id for job in jobs}) == 3
    assert all(job.status == JobStatus.SCRIPTED for job in jobs)
    assert not bot.videos


def test_interrupted_job_resumes_without_repeating_work(make_pipeline, state, provider):
    job = make_pipeline().produce("voice", 1)[0]
    prompts = len(provider.prompts)
    resumed = State(state.dir)
    assert resumed.job(job.id).status == JobStatus.VOICED
    assert make_pipeline().produce(count=1) == [job]
    assert job.status == JobStatus.IN_REVIEW
    assert len(provider.prompts) == prompts + 1  # only the metadata


def test_lost_files_rewind_the_job(make_pipeline, config):
    pipeline = make_pipeline()
    job = pipeline.produce("render", 1)[0]
    for path in (job.video_path, job.voice_path):
        (config.root / path).unlink()
    pipeline.run_job(job)
    assert job.status == JobStatus.IN_REVIEW and (config.root / job.video_path).exists()


def test_regenerate_changes_the_format(make_pipeline, state, make_job):
    job = make_job(JobStatus.REGENERATE, format_id="the_trick", telegram_message_id=5)
    make_pipeline().produce(count=1)
    assert job.status == JobStatus.IN_REVIEW and job.format_id != "the_trick"


def test_voice_length_is_corrected(make_pipeline):
    lines = [re.split("[.,]", line)[0] for line in NARRATION["lines"]]
    shorter = narration(lines=lines, cta="Check yours.")
    provider = FakeProvider(Narration=[NARRATION, NARRATION, shorter])  # draft, edit, resize
    pipeline = make_pipeline(FakeVoice(80, 40), LLMClient([provider]))
    job = pipeline.produce("voice", 1)[0]
    assert job.status == JobStatus.VOICED and job.script.cta == "Check yours."
    assert "Shorten this existing script" in provider.prompts[-2]  # then its pictures


def test_voice_length_gives_up_after_two_rewrites(make_pipeline, monkeypatch):
    rewrites = []

    def resize(job, *args):
        rewrites.append(1)
        return job.script

    monkeypatch.setattr(module, "resize_script", resize)
    job = make_pipeline(FakeVoice(80)).produce("voice", 1)[0]
    assert job.status == JobStatus.SCRIPTED and len(rewrites) == 2
    assert "after two rewrites" in job.error


def test_three_failures_stop_the_job(make_pipeline, state, bot):
    provider = FakeProvider(VideoMetadata=ProviderError("service down"))
    pipeline = make_pipeline(client=LLMClient([provider]))
    job = pipeline.produce(count=1)[0]
    assert (job.status, job.attempts) == (JobStatus.VOICED, 1)
    pipeline.run_job(job)
    pipeline.run_job(job)
    assert job.status == JobStatus.FAILED and job.id in bot.messages[-1]
    provider.answers["VideoMetadata"] = METADATA
    pipeline.retry_failed(job)
    pipeline.run_job(job)
    assert job.status == JobStatus.IN_REVIEW and job.error is None


def test_own_voice_waits_for_my_recording(make_pipeline, config, state, bot, monkeypatch):
    config.channel.persona.voice_mode = "own"
    pipeline = make_pipeline()
    job = pipeline.produce(count=1)[0]
    assert pipeline.waiting_for_me(job) and "record this" in bot.messages[-1]
    assert pipeline.queued() == 1

    job.voice_file_id = "voice1"
    bot.download_file = lambda file_id, dest: dest

    def clean(source, dest, job_id=None):
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"wav")
        return VoiceTrack(dest, 40.0)

    monkeypatch.setattr(module, "clean_recording", clean)
    pipeline.run_job(job)
    assert job.status == JobStatus.IN_REVIEW


def test_pause_stops_production_but_next_overrides_it(make_pipeline, state):
    state.bot.paused = True
    assert make_pipeline().produce() == []
    state.bot.produce_requested = True
    assert len(make_pipeline().produce()) >= 1
    assert not state.bot.produce_requested


def test_cli_knows_every_command():
    parser = build_parser()
    for command in ("check", "produce", "review", "upload-due", "analytics"):
        assert parser.parse_args([command, "--dry-run"]).dry_run
    assert parser.parse_args(["run-job", "ab"]).id == "ab"
    assert parser.parse_args(["render-only", "ab"]).id == "ab"
