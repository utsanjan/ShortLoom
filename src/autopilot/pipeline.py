"""Run jobs through the pipeline. Each step saves, so a crashed run picks up where it stopped."""

from __future__ import annotations

import logging
import random
import time
from pathlib import Path
from typing import Literal
from urllib.parse import quote

from autopilot import topics
from autopilot.broll import gather_shots
from autopilot.captions import build_ass
from autopilot.cards import stamp_card, title_card
from autopilot.config import Config, VisualStyle, env
from autopilot.effects import plan_sounds, snap_times, write_sounds
from autopilot.errors import AutopilotError
from autopilot.llm.base import JSONGenerator
from autopilot.metadata import write_metadata
from autopilot.models import JobStatus, Story, StoryStatus, VideoJob, now_utc
from autopilot.render import (
    HOOK_SECONDS,
    MUSIC_TYPES,
    TAIL,
    THUMBNAIL_AT,
    RenderPlan,
    Stamp,
    frame_align,
    render,
    space_cuts,
)
from autopilot.review_bot import record_failure, restart_failed, send_for_review, show_progress
from autopilot.scriptwriter import (
    choose_format_and_style,
    resize_script,
    story_warnings,
    write_script,
)
from autopilot.state import State
from autopilot.telegram import Telegram
from autopilot.transcribe import align, match_ratio, scene_boundaries, transcribe
from autopilot.utils.ffmpeg import run_ffmpeg
from autopilot.utils.logging import for_job, redact
from autopilot.utils.retry import download
from autopilot.voice.base import SpeechSynthesizer, VoiceTrack
from autopilot.voice.own_voice import clean_recording

log = logging.getLogger(__name__)

Stage = Literal["script", "voice", "render", "review"]
STAGES: tuple[Stage, ...] = ("script", "voice", "render", "review")
DONE_AFTER = {  # the status a job has once a stage is finished
    "script": JobStatus.SCRIPTED,
    "voice": JobStatus.VOICED,
    "render": JobStatus.RENDERED,
    "review": JobStatus.IN_REVIEW,
}
IN_PROGRESS = (
    JobStatus.REGENERATE,
    JobStatus.IDEA,
    JobStatus.SCRIPTED,
    JobStatus.VOICED,
    JobStatus.RENDERED,
)
MAX_PER_RUN = 2
# Full autopilot remakes a video with warnings once, to clear them, then publishes it either way.
SELF_FIXES = 1
# A video takes up to about 30 minutes; produce.yml stops at 90. Past these, a run does no more.
REMAKE_UNTIL = 40 * 60  # seconds into the run: the last moment to start a remake
START_UNTIL = 50 * 60  # ... and to start a new video
MAX_RESIZES = 2
STAMP_AFTER = 0.45  # seconds into a scene, once its picture is there
OFF_SCRIPT = 0.6  # below this match, my recording doesn't follow the script
AI_DRIFT = 0.8  # below this match, the AI voice with feeling garbled the script


class Pipeline:
    def __init__(
        self,
        config: Config,
        state: State,
        llm: JSONGenerator,
        voice: SpeechSynthesizer,
        bot: Telegram | None,
        rng: random.Random | None = None,
    ):
        self.config = config
        self.state = state
        self.llm = llm
        self.voice = voice
        self.bot = bot
        self.rng = rng or random.Random()
        self.started = time.monotonic()

    # Choosing work

    def waiting_for_me(self, job: VideoJob) -> bool:
        return (
            job.status == JobStatus.SCRIPTED
            and job.voice_mode == "own"
            and job.voice_requested
            and not job.voice_file_id
        )

    def queued(self) -> int:
        """Videos I've yet to review or that haven't gone live, including ones awaiting my voice."""
        now = now_utc()
        return sum(
            job.status == JobStatus.APPROVED
            # When videos approve themselves, one that waits for me must not stop the next ones.
            or (job.status == JobStatus.IN_REVIEW and not self.state.bot.skips_review)
            or self.waiting_for_me(job)
            or (
                job.status == JobStatus.UPLOADED
                and job.youtube.publish_at is not None
                and job.youtube.publish_at > now
            )
            for job in self.state.jobs
        )

    def send_word_samples(self) -> None:
        """Let me hear each word I taught it in a message, the way the videos will say it now."""
        waiting = [lesson for lesson in self.state.bot.lessons if lesson.kind == "word"]
        waiting = [lesson for lesson in waiting if not lesson.sampled]
        if not waiting or self.bot is None or getattr(self.bot, "dry_run", False):
            return
        folder = self.config.output_dir / "samples"
        folder.mkdir(parents=True, exist_ok=True)
        for lesson in waiting:
            line = f"{lesson.word}. This is how I say {lesson.word} now."
            spoken, sent = folder / f"{lesson.id}.wav", folder / f"{lesson.id}.m4a"
            try:
                track = self.voice.synthesize([line], spoken, f"word-{lesson.id}")
                run_ffmpeg(["-i", str(track.path), "-c:a", "aac", "-b:a", "96k", str(sent)])
                self.bot.send_audio(
                    sent,
                    f"🗣 “{lesson.word}”, said like “{lesson.sound}”. Still wrong? Tell me how "
                    "it should sound.",
                    [[("↩️ Undo", f"unlearn:{lesson.id}")]],
                )
            except Exception as exc:  # the videos matter more: try again next run
                log.warning("Could not send how a word sounds: %s", redact(str(exc)))
                continue
            finally:
                spoken.unlink(missing_ok=True)
                sent.unlink(missing_ok=True)
            lesson.sampled = True
        self.state.save_bot()

    def produce(self, stop_after: Stage = "review", count: int | None = None) -> list[VideoJob]:
        """Finish interrupted jobs first, then start new ones until enough are queued."""
        requested = self.state.bot.produce_requested and stop_after == "review"
        if self.state.bot.paused and not requested and count is None:
            log.info("Paused; nothing produced")
            return []
        if requested:
            self.state.bot.produce_requested = False
            self.state.save_bot()
        limit = count or MAX_PER_RUN
        order = {status: index for index, status in enumerate(IN_PROGRESS)}
        unfinished = [
            job
            for job in self.state.with_status(*IN_PROGRESS)
            if not self.waiting_for_me(job)
            and (stop_after == "review" or order[job.status] < order[DONE_AFTER[stop_after]])
        ]
        handled = []
        for job in unfinished[:limit]:
            self.run_job(job, stop_after)
            handled.append(job)
        while len(handled) < limit:
            enough = self.queued() >= self.config.channel.schedule.produce_ahead
            if count is None and enough and not (requested and not handled):
                break
            if handled and self._elapsed() > START_UNTIL:
                log.info("No time left in this run for another video")
                break
            job = self.new_job()
            if job is None:
                log.info("No story is ready; waiting for a choice on Telegram")
                break
            self.run_job(job, stop_after)
            handled.append(job)
        return handled

    def new_job(self) -> VideoJob | None:
        """Start a job, or return None when I still have to pick a story."""
        topic, skipped = topics.pick_topic(self.config, self.state, self.llm, self.rng)
        for message in skipped:
            log.info(message)
            if self.bot:
                self.bot.send_message(message)
        if topic is None and self.state.bot.auto and self._choose_story():
            topic, _ = topics.pick_topic(self.config, self.state, self.llm, self.rng)
        if topic is None:
            return None
        format_id, style_id = choose_format_and_style(
            self.config, self.state, self.rng, story=self.state.story(topic.story_id)
        )
        job = VideoJob(
            topic=topic,
            format_id=format_id,
            style_id=style_id,
            voice_mode=self.config.channel.persona.voice_mode,
        )
        self.state.save_job(job)
        topics.mark_used(topic, self.state)
        return job

    def _choose_story(self) -> bool:
        """With /auto on, take the story that has waited longest, with any of its takes."""
        waiting = [s for s in self.state.stories_with(StoryStatus.WAITING) if s.takes]
        if not waiting:
            return False
        story = waiting[0]
        story.take, story.status = self.rng.choice(story.takes), StoryStatus.READY
        self.state.save_stories()
        if self.bot and story.message_id:
            try:
                self.bot.set_buttons(story.message_id, None)
            except AutopilotError as exc:  # the card only looks open
                log.warning("Could not close a story card: %s", exc)
        return True

    # Running one job

    def run_job(self, job: VideoJob, stop_after: Stage = "review") -> None:
        """Advance a job as far as `stop_after`. Failures are recorded, not raised."""
        logger = for_job(log, job.id)
        try:
            if job.status == JobStatus.REGENERATE:
                self._reset_for_regeneration(job)
            self._rewind_if_files_are_missing(job)
            for stage in STAGES[: STAGES.index(stop_after) + 1]:
                if job.status != self._status_before(stage):
                    continue
                logger.info("Starting stage: %s", stage)
                if stop_after == "review":
                    show_progress(job, stage, self.bot, self.state)
                if not getattr(self, f"_{stage}")(job):
                    return  # waiting for my recording
                approved = stage == "review" and job.approved
                self.state.save_job(job, JobStatus.APPROVED if approved else DONE_AFTER[stage])
                if stage == "review":
                    show_progress(job, "done", self.bot, self.state)
                if stage == "render" and self._remake_to_fix(job):
                    self.run_job(job, stop_after)
                    return
        except Exception as exc:
            logger.exception("Job failed")
            record_failure(job, exc, self.state, self.bot)

    def _elapsed(self) -> float:
        return time.monotonic() - self.started

    def _remake_to_fix(self, job: VideoJob) -> bool:
        """On full autopilot nobody reads the warnings, so it tries once to clear them itself."""
        if not (self.state.bot.auto and job.warnings and job.self_fixes < SELF_FIXES):
            return False
        if self._elapsed() > REMAKE_UNTIL:
            return False
        for_job(log, job.id).info("Remaking it to clear %d warnings", len(job.warnings))
        problems = "; ".join(job.warnings)
        job.fix = (
            f"{job.fix}\nA check of the last version found these problems. Fix each one: "
            f"{problems}. State nothing as fact that the source doesn't, leave out names the "
            "source doesn't give, and put a plainer word in place of any the voice may say wrong."
        ).strip()
        job.self_fixes += 1
        self._reset_for_regeneration(job)
        return True

    @staticmethod
    def _status_before(stage: Stage) -> JobStatus:
        index = STAGES.index(stage)
        return JobStatus.IDEA if index == 0 else DONE_AFTER[STAGES[index - 1]]

    def _reset_for_regeneration(self, job: VideoJob) -> None:
        """🔁 Regenerate makes it in another format; a fix I sent keeps the format and makes it."""
        if not job.fix:
            job.format_id, job.style_id = choose_format_and_style(
                self.config,
                self.state,
                self.rng,
                exclude_format=job.format_id,
                story=self.state.story(job.topic.story_id),
            )
        fresh = VideoJob(
            id=job.id, created_at=job.created_at, topic=job.topic, format_id=job.format_id,
            style_id=job.style_id, voice_mode=self.config.channel.persona.voice_mode, fix=job.fix,
            self_fixes=job.self_fixes,
        )  # fmt: skip
        for name in VideoJob.model_fields:
            setattr(job, name, getattr(fresh, name))
        self.state.save_job(job)

    def _rewind_if_files_are_missing(self, job: VideoJob) -> None:
        """CI runners start empty, so a resumed job may have lost its files."""
        if job.status == JobStatus.RENDERED and not self._exists(job.video_path):
            job.status = JobStatus.VOICED
        if job.status == JobStatus.VOICED and not (job.words and self._exists(job.voice_path)):
            job.status = JobStatus.SCRIPTED

    def retry_failed(self, job: VideoJob) -> None:
        """Put a failed job back at the last step it finished."""
        restart_failed(job, self.state)

    def _exists(self, relative: str | None) -> bool:
        return bool(relative) and (self.config.root / relative).exists()

    def _folder(self, job: VideoJob) -> Path:
        return self.config.output_dir / job.id

    def _relative(self, path: Path) -> str:
        return str(path.relative_to(self.config.root))

    # Stages. Each returns False when the job has to wait for me.

    def _script(self, job: VideoJob) -> bool:
        job.script = write_script(job, self.config, self.state, self.llm)
        return True

    def _story(self, job: VideoJob) -> Story | None:
        return self.state.story(job.topic.story_id)

    def _voice(self, job: VideoJob) -> bool:
        assert job.script
        if job.voice_mode == "own":
            track = self._own_voice(job)
            if track is None:
                return False
        else:
            track = self._ai_voice(job)
        script_words = job.script.full_text.split()
        heard = transcribe(track.path, self.config.settings.whisper, self.config.cache_dir, job.id)
        ratio = match_ratio(script_words, heard)
        if job.voice_mode != "own":
            failed = getattr(self.voice, "failed", "")
            job.voice_note = f"The voice with feeling failed: {failed}" if failed else ""
            job.voice_warning = ""
            mine, backup = getattr(self.voice, "owner", False), getattr(self.voice, "backup", None)
            # It can slur or skip words. Then the plain voice reads the script instead, or, in
            # place of your own voice, it reads it again with new takes.
            if not failed and ratio < AI_DRIFT and (mine or backup is not None):
                logger = for_job(log, job.id)
                logger.warning("The voice matches only %.0f%% of the script", ratio * 100)
                if mine:
                    track = self.voice.synthesize(job.script.segments, track.path, job.id)
                else:
                    job.voice_note = f"The voice with feeling read only {ratio:.0%} of the script"
                    track = backup.synthesize(job.script.segments, track.path, job.id)
                heard = transcribe(
                    track.path, self.config.settings.whisper, self.config.cache_dir, job.id
                )
                ratio = match_ratio(script_words, heard)
                if mine and ratio < AI_DRIFT:
                    job.voice_warning = (
                        f"Your voice read only {ratio:.0%} of the script right. Listen to it first."
                    )
            doubts = getattr(self.voice, "doubts", [])
            if doubts and not job.voice_note:  # the voice with feeling read it, not the plain one
                # It may have said these wrong: a warning, like a doubt about the facts.
                words = ", ".join(f'"{word}"' for word in doubts)
                note = f"These words may be said wrong: {words}. Listen to them first."
                job.voice_warning = f"{job.voice_warning} {note}".strip()
        if not heard:
            raise AutopilotError("No speech was recognized in the voice track")
        aligned = align(script_words, heard, track.duration)
        if ratio < OFF_SCRIPT:
            for_job(log, job.id).warning("Voice matches only %.0f%% of the script", ratio * 100)
        # If I went off script, caption what I said instead of what was written.
        off_script = job.voice_mode == "own" and ratio < OFF_SCRIPT
        job.words = heard if off_script else aligned
        total = min(track.duration + TAIL, self.config.settings.video.max_seconds)
        cuts = space_cuts(scene_boundaries(job.script.segments, aligned, total))
        job.cuts = frame_align(cuts, self.config.settings.video.fps)
        job.voice_path = self._relative(track.path)
        return True

    def _duration_ok(self, seconds: float) -> bool:
        video = self.config.settings.video
        return video.min_seconds <= seconds <= video.max_seconds - TAIL

    def _ai_voice(self, job: VideoJob) -> VoiceTrack:
        dest = self._folder(job) / "voice.wav"
        for attempt in range(MAX_RESIZES + 1):
            assert job.script
            track = self.voice.synthesize(job.script.segments, dest, job.id)
            if self._duration_ok(track.duration):
                return track
            for_job(log, job.id).warning("Voice is %.1f s; out of range", track.duration)
            if attempt < MAX_RESIZES:
                job.script = resize_script(job, self.config, self.state, self.llm, track.duration)
                self.state.save_job(job)
        raise AutopilotError(f"The voiceover is still {track.duration:.0f} s after two rewrites")

    def _own_voice(self, job: VideoJob) -> VoiceTrack | None:
        assert job.script
        if self.bot is None:
            raise AutopilotError("voice_mode: own needs the Telegram bot")
        if not job.voice_file_id:
            self.bot.send_message(
                f"🎙 Please record this as one voice note:\n\n{job.script.full_text}"
            )
            job.voice_requested = not self.bot.dry_run
            self.state.save_job(job)
            return None
        source = self.bot.download_file(job.voice_file_id, self._folder(job) / "recording.ogg")
        track = clean_recording(source, self._folder(job) / "voice.wav", job.id)
        if self._duration_ok(track.duration):
            return track
        video = self.config.settings.video
        self.bot.send_message(
            f"That recording is {track.duration:.0f} s. It has to be {video.min_seconds:.0f} to "
            f"{video.max_seconds:.0f} s. Please send another one for “{job.topic.title}”."
        )
        job.voice_file_id, job.voice_requested = None, True
        self.state.save_job(job)
        return None

    def _render(self, job: VideoJob) -> bool:
        self.render_video(job)
        story = self._story(job)
        job.metadata = write_metadata(job, self.config, self.llm, story)
        warnings = story_warnings(job.script, story) if story and job.script else []
        job.warnings = [*warnings, job.voice_warning] if job.voice_warning else warnings
        return True

    def _review(self, job: VideoJob) -> bool:
        if self.bot is None:
            raise AutopilotError("Telegram is not configured")
        assert job.video_path
        # With auto-approve, a video with a warning still waits for me. Full autopilot tried to
        # fix it (_remake_to_fix), and publishes it anyway: I chose to never be asked.
        auto = self.state.bot.auto or (self.state.bot.skips_review and not job.warnings)
        video = self.config.root / job.video_path
        send_for_review(job, video, self.config, self.state, self.bot, auto)
        job.approved = auto
        return True

    # Rendering

    def _style(self, job: VideoJob) -> VisualStyle:
        styles = self.config.channel.visual_styles
        return next((style for style in styles if style.id == job.style_id), styles[0])

    def render_video(self, job: VideoJob) -> Path:
        if not (job.script and job.words and job.cuts and self._exists(job.voice_path)):
            raise AutopilotError(f"Job {job.id} has no voice track to render")
        story = self._story(job)
        config, style, folder = self.config, self._style(job), self._folder(job)
        fonts = config.assets_dir / "fonts"
        font = fonts / f"{style.font}.ttf"
        title_font = fonts / f"{style.title_font}.ttf"
        for path in (font, title_font):
            if not path.exists():
                raise AutopilotError(f"Font not found: {path}")
        video, scenes = config.settings.video, job.script.lines
        lengths = [end - start for start, end in zip(job.cuts, job.cuts[1:], strict=False)]
        snaps = [
            snap_times(job.words, start, end)
            for start, end in zip(job.cuts, job.cuts[1:], strict=False)
        ]
        shots = gather_shots(job, lengths, style, font, config, self.state, self.llm, snaps)
        job.shots = [shot.kind for shot in shots]
        stamps = []
        for index, scene in enumerate(scenes):
            start, end = job.cuts[index] + STAMP_AFTER, job.cuts[index + 1]
            if scene.label and not scene.graphic and index and end - start > 0.6:
                card = folder / f"stamp_{index:02}.png"
                stamp_card(scene.label, card, style, title_font, video)
                stamps.append(Stamp(card, start, end))
        effects = None
        if config.settings.audio.sound_effects:
            sounds = plan_sounds(
                [shot.kind for shot in shots], job.cuts, [stamp.start for stamp in stamps]
            )
            effects = write_sounds(sounds, job.cuts[-1], folder / "effects.wav")
        captions = folder / "captions.ass"
        credit = f"Source: {story.publisher}" if story else ""
        captions.write_text(
            build_ass(
                job.words, job.cuts[-1], style, font, video,
                credit=credit, credit_from=HOOK_SECONDS,
            ),
            encoding="utf-8",
        )  # fmt: skip
        hook = title_card(job.script.hook, folder / "hook.png", style, title_font, video)
        music = self._pick_music(job)
        logos = sorted((config.assets_dir / "brand").glob("*.png"))
        output = render(
            RenderPlan(
                clips=[shot.path for shot in shots],
                cuts=job.cuts,
                hook_card=hook,
                captions=captions,
                fonts_dir=fonts,
                voice=config.root / job.voice_path,  # type: ignore[operator]
                output=folder / f"{job.id}.mp4",
                video=config.settings.video,
                audio=config.settings.audio,
                stamps=stamps,
                music=music,
                effects=effects,
                watermark=logos[0] if logos else None,
            ),
            job.id,
        )
        job.video_path = self._relative(output)
        job.thumbnail_frame_s = THUMBNAIL_AT
        if run_id := env("GITHUB_RUN_ID"):
            job.artifact_name = f"videos-{run_id}-{env('GITHUB_RUN_ATTEMPT', '1')}"
        self.state.save_job(job)
        return output

    def _pick_music(self, job: VideoJob) -> Path | None:
        """A random track from settings, disk or Telegram, avoiding the previous video's."""
        audio = self.config.settings.audio
        folder = self.config.assets_dir / "music"
        local = {p.name: p for p in sorted(folder.glob("*")) if p.suffix.lower() in MUSIC_TYPES}
        remote = {track.unique_id: track for track in self.state.bot.music} if self.bot else {}
        have = {Path(name).stem.casefold() for name in local}
        listed = {
            f"{title}.mp3": source.url.replace("{title}", quote(title))
            for source in audio.music
            for title in source.tracks
            if title.casefold() not in have
        }
        names = [*local, *remote, *listed]
        job.music, job.music_credit = None, ""
        if not names:
            for_job(log, job.id).warning("The music library is empty; rendering without music")
            return None
        last = next(
            (j.music for j in reversed(self.state.jobs) if j.id != job.id and j.music), None
        )
        name = self.rng.choice([name for name in names if name != last] or names)
        cached = self.config.cache_dir / "music" / name
        if name in local:
            path = local[name]
        else:
            path = cached
            try:
                if not cached.exists() and name in remote:
                    assert self.bot
                    self.bot.download_file(remote[name].file_id, cached)
                elif not cached.exists():
                    download(listed[name], cached, what="Music download", job_id=job.id)
            except AutopilotError as exc:  # better without music than no video
                for_job(log, job.id).warning("Rendering without music: %s", exc)
                return None
        title = remote[name].title if name in remote else name
        title = title[: -len(Path(title).suffix)] if Path(title).suffix in MUSIC_TYPES else title
        if found := audio.music_source(title):
            source, exact = found
            job.music_credit = f"Music: “{exact}” {source.credit}"
        job.music = name
        return path
