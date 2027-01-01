import re
from datetime import timedelta
from pathlib import Path

import pytest

from autopilot import pipeline as module
from autopilot.broll import Shot
from autopilot.cli import build_parser
from autopilot.config import MusicSource
from autopilot.errors import ProviderError
from autopilot.llm.base import LLMClient
from autopilot.models import (
    Graphic,
    JobStatus,
    Story,
    StoryItem,
    StoryStatus,
    Word,
    YouTubeInfo,
    now_utc,
)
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
    assert all(set(job.shots) == {"clip"} for job in jobs)  # the cover looks for pictures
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


class SlurringVoice(FakeVoice):
    """The voice with feeling, garbling the script, with Kokoro standing by."""

    def __init__(self, failed=""):
        super().__init__()
        self.backup, self.failed = FakeVoice(), failed

    def synthesize(self, segments, dest, job_id=None):
        track = super().synthesize(segments, dest, job_id)
        dest.write_bytes(b"slurred")
        return track


@pytest.mark.parametrize("failed", ["", "not enough memory"])
def test_kokoro_reads_a_script_the_ai_voice_garbled(
    make_pipeline, config, bot, monkeypatch, failed
):
    clear = module.transcribe

    def hear(path, *args):
        words = clear(path, *args)
        return words[: len(words) // 2] if path.read_bytes() == b"slurred" else words

    monkeypatch.setattr(module, "transcribe", hear)
    job = make_pipeline(SlurringVoice(failed)).produce(count=1)[0]
    # Once the voice with feeling has failed, Kokoro read the script already.
    voice = (config.root / job.voice_path).read_bytes()
    assert job.status == JobStatus.IN_REVIEW and voice == (b"slurred" if failed else b"wav")
    reason = "failed: not enough memory" if failed else "read only 67% of the script"
    assert reason in job.voice_note
    assert any(f"🗣 Plain voice in this one. {job.voice_note}." in text for text in bot.messages)


class OwnVoice(FakeVoice):
    """A copy of my own voice. It reads a garbled script again, with no other voice to step in."""

    owner, backup, failed = True, None, ""

    def __init__(self, *readings):
        super().__init__()
        self.readings = list(readings)  # how each reading comes out

    def synthesize(self, segments, dest, job_id=None):
        track = super().synthesize(segments, dest, job_id)
        dest.write_bytes(self.readings.pop(0))
        return track


@pytest.mark.parametrize("second", [b"wav", b"slurred"])
def test_my_voice_reads_a_garbled_script_again(make_pipeline, config, monkeypatch, second):
    clear = module.transcribe

    def hear(path, *args):
        words = clear(path, *args)
        return words[: len(words) // 2] if path.read_bytes() == b"slurred" else words

    monkeypatch.setattr(module, "transcribe", hear)
    voice = OwnVoice(b"slurred", second)
    job = make_pipeline(voice).produce(count=1)[0]
    assert voice.readings == [] and (config.root / job.voice_path).read_bytes() == second
    assert job.status == JobStatus.IN_REVIEW and not job.voice_note
    if second == b"wav":
        assert not job.voice_warning and not job.warnings
    else:  # then it waits for me, even with /auto on
        assert "Your voice read only 67% of the script right" in job.voice_warning
        assert job.warnings == [job.voice_warning]


class DoubtfulVoice(OwnVoice):
    """My own voice, with words Whisper couldn't be sure of after every take."""

    doubts = ["Huawei", "Agents"]


def test_auto_approve_holds_words_said_wrong(make_pipeline, state):
    state.bot.auto_approve = True
    job = make_pipeline(DoubtfulVoice(b"wav")).produce(count=1)[0]
    assert job.status == JobStatus.IN_REVIEW and not job.approved and not job.self_fixes
    assert job.voice_warning == (
        'These words may be said wrong: "Huawei", "Agents". Listen to them first.'
    )
    assert job.warnings == [job.voice_warning]


def test_full_autopilot_remakes_a_video_with_warnings_then_publishes_it(make_pipeline, state, bot):
    state.bot.auto = True
    voice = DoubtfulVoice(b"wav", b"wav")
    job = make_pipeline(voice).produce(count=1)[0]
    assert voice.readings == []  # read twice: the remake tried to clear the doubts
    assert job.self_fixes == 1 and '"Huawei", "Agents"' in job.fix
    assert job.status == JobStatus.APPROVED and job.approved and job.warnings
    assert "goes out anyway" in bot.messages[-1] and "Going live by itself" in bot.videos[-1][1]


def test_a_remake_needs_time_left_in_the_run(make_pipeline, state, monkeypatch):
    state.bot.auto = True
    pipeline = make_pipeline(DoubtfulVoice(b"wav"))
    pipeline.started -= module.REMAKE_UNTIL + 1
    job = pipeline.produce(count=1)[0]
    assert job.status == JobStatus.APPROVED and not job.self_fixes


def test_three_failures_stop_the_job(make_pipeline, state, bot):
    provider = FakeProvider(VideoMetadata=ProviderError("service down"))
    pipeline = make_pipeline(client=LLMClient([provider]))
    job = pipeline.produce(count=1)[0]
    assert (job.status, job.attempts) == (JobStatus.VOICED, 1)
    pipeline.run_job(job)
    pipeline.run_job(job)
    assert job.status == JobStatus.FAILED and "couldn't make" in bot.messages[-1]
    assert "free AI models" in bot.messages[-1]  # what went wrong, in plain words
    assert bot.sent[-1]["buttons"] == [[("🔁 Try again", f"retry:{job.id}")]]
    assert any("try 1 of 3" in text for _, text, _ in bot.edits)  # shown on the progress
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
    assert parser.parse_args(["voice-clip", "me.m4a"]).recording == "me.m4a"
    assert parser.parse_args(["voice-clip", "--off"]).off


def test_automatic_mode_approves_by_itself(make_pipeline, state, bot):
    state.bot.auto = True
    jobs = make_pipeline().produce()
    assert [job.status for job in jobs] == [JobStatus.APPROVED] * 2
    assert all(job.approved for job in jobs) and "Going live by itself" in bot.videos[0][1]
    # What is approved fills the queue, so it doesn't make videos without end.
    make_pipeline().produce()
    assert make_pipeline().produce() == []


def test_auto_approve_holds_a_video_with_a_warning(make_pipeline, state, bot, make_job, config):
    state.bot.auto_approve = True
    video = config.output_dir / "v.mp4"
    video.parent.mkdir(parents=True, exist_ok=True)
    video.write_bytes(b"mp4")
    job = make_job(
        JobStatus.RENDERED, video_path="output/v.mp4", cuts=[0, 30], warnings=["Not in the source"]
    )
    pipeline = make_pipeline()
    pipeline.run_job(job)
    assert job.status == JobStatus.IN_REVIEW and not job.approved
    assert "waits for you" in bot.messages[-1] and "If approved" in bot.videos[0][1]
    assert pipeline.queued() == 0  # the next videos go ahead
    state.bot.auto_approve = False
    assert pipeline.queued() == 1


def test_auto_approve_publishes_by_itself(make_pipeline, state, bot):
    state.bot.auto_approve = True
    jobs = make_pipeline().produce()
    assert jobs and all(job.status == JobStatus.APPROVED and job.approved for job in jobs)
    assert "Going live by itself" in bot.videos[0][1]


def test_auto_approve_leaves_the_takes_to_me(make_pipeline, state, config):
    config.settings.stories.enabled = True
    item = StoryItem(source="Wikipedia", title="A", url="https://example.com/a")
    state.stories.append(
        Story(
            headline="A story about a worm", items=[item], takes=["One"],
            status=StoryStatus.WAITING, source_text="text", source_url=item.url,
            publisher="Wikipedia",
        )
    )  # fmt: skip
    state.bot.auto_approve = True
    assert make_pipeline().new_job() is None
    assert state.stories[0].status == StoryStatus.WAITING


def test_automatic_mode_chooses_the_oldest_story(make_pipeline, state, config):
    config.settings.stories.enabled = True
    item = StoryItem(source="Wikipedia", title="A", url="https://example.com/a")
    for name in ("First story about a worm", "Second tale of a heist"):
        state.stories.append(
            Story(
                headline=name, items=[item], takes=["One", "Two"], status=StoryStatus.WAITING,
                source_text="text", source_url=item.url, publisher="Wikipedia",
            )
        )  # fmt: skip
    pipeline = make_pipeline()
    assert pipeline.new_job() is None  # off: I still have to choose
    state.bot.auto = True
    job = pipeline.new_job()
    assert job.topic.title == "First story about a worm" and job.topic.angle in ("One", "Two")
    assert [s.status for s in state.stories] == [StoryStatus.USED, StoryStatus.WAITING]


def test_listed_music_is_downloaded_once_and_credited(
    make_pipeline, config, make_job, monkeypatch, llm
):
    calls = []

    def fake(url, dest, **kwargs):
        calls.append(url)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"mp3")

    monkeypatch.setattr(module, "download", fake)
    source = MusicSource(credit="Artist (a.com)", url="https://a.com/{title}.mp3", tracks=["A B"])
    config.settings.audio.music = [source]
    job, pipeline = make_job(JobStatus.VOICED), make_pipeline()
    assert pipeline._pick_music(job) == pipeline._pick_music(job)
    assert calls == ["https://a.com/A%20B.mp3"]
    assert job.music_credit == "Music: “A B” Artist (a.com)"
    assert job.music_credit in module.write_metadata(job, config, llm).description


def test_music_is_credited_by_name_wherever_it_comes_from(make_pipeline, config, make_job, state):
    config.settings.audio.music = [
        MusicSource(credit="Artist", url="https://a.com/{title}.mp3", tracks=["A B"])
    ]
    folder = config.assets_dir / "music"
    folder.mkdir()
    (folder / "a b.mp3").write_bytes(b"mp3")
    job = make_job(JobStatus.VOICED)
    assert make_pipeline()._pick_music(job).parent == folder  # no download
    assert job.music_credit == "Music: “A B” Artist"
    (folder / "a b.mp3").rename(folder / "Mine.mp3")
    config.settings.audio.music = []
    make_pipeline()._pick_music(job)
    assert job.music == "Mine.mp3" and job.music_credit == ""


def test_a_failed_music_download_does_not_stop_the_video(
    make_pipeline, config, make_job, monkeypatch
):
    def fail(*args, **kwargs):
        raise ProviderError("down")

    monkeypatch.setattr(module, "download", fail)
    config.settings.audio.music = [
        MusicSource(credit="Artist", url="https://a.com/{title}.mp3", tracks=["A"])
    ]
    job = make_job(JobStatus.VOICED)
    assert make_pipeline()._pick_music(job) is None and job.music_credit == ""


def test_one_message_shows_how_far_a_video_is(make_pipeline, bot):
    make_pipeline().produce(count=1)
    assert bot.messages[0].startswith("🎬 Making") and "⏳ Writing the script" in bot.messages[0]
    stages = [text for _, text, _ in bot.edits]
    assert any("✅ Writing the script\n⏳ Recording the voice" in text for text in stages)
    assert stages[-1].endswith("Done. It's below 👇")
