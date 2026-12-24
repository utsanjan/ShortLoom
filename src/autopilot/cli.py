"""Command line: python -m autopilot <command>."""

from __future__ import annotations

import argparse
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

from autopilot import config as cfg
from autopilot import github, illustrate, meta, sealing, youtube
from autopilot.analytics import run_analytics
from autopilot.errors import AutopilotError, ConfigError
from autopilot.inbox import with_lessons
from autopilot.llm.base import build_client
from autopilot.models import JobStatus, StoryStatus
from autopilot.pipeline import STAGES, Pipeline
from autopilot.render import MUSIC_TYPES
from autopilot.review_bot import ReviewBot, explain, nudge
from autopilot.state import State
from autopilot.stories import Scout, card_text, collect
from autopilot.telegram import Telegram
from autopilot.tracking import take_snapshots
from autopilot.uploader import comment_due, cover_due, locate_video, playlist_due, upload_due
from autopilot.utils.ffmpeg import find_ffmpeg, run_ffmpeg
from autopilot.utils.logging import in_public_ci, redact, setup_logging
from autopilot.voice.chatterbox_tts import ChatterboxVoice
from autopilot.voice.kokoro_tts import KokoroVoice


def _telegram(dry_run: bool) -> Telegram | None:
    """A dry run works without a bot."""
    try:
        return Telegram.from_env(dry_run)
    except ConfigError:
        if dry_run:
            return None
        raise


def _pipeline(config: cfg.Config, state: State, dry_run: bool) -> Pipeline:
    config = with_lessons(config, state.bot.lessons)  # what my messages taught it
    return Pipeline(
        config,
        state,
        build_client(config.settings.llm),
        ChatterboxVoice(
            KokoroVoice(
                config.channel.persona.kokoro_voice,
                config.cache_dir,
                config.settings.audio.voice_speed,
                config.channel.persona.pronounce,
            ),
            config.cache_dir,
            config.settings.whisper,
            config.root / cfg.VOICE_CLIP,
            config.channel.persona.pronounce,
            config.settings.audio,
        ),
        _telegram(dry_run),
    )


def _state(config: cfg.Config, read_only: bool = False) -> State:
    return State(config.root / "state", read_only)


def cmd_check(args: argparse.Namespace) -> int:
    cfg.load_environment()
    settings: cfg.Settings | None = None
    channel: cfg.ChannelConfig | None = None

    def check_channel() -> str:
        nonlocal channel
        channel = cfg.load_channel()
        return channel.channel.name

    def check_settings() -> str:
        nonlocal settings
        settings = cfg.load_settings()
        if channel:
            cfg.require_takes(channel, settings)
        return "valid"

    def check_llms() -> str:
        """One broken model is fine, since the next one takes over. But say so."""
        if settings is None:
            raise ConfigError("settings.yaml has to be valid first")
        working, broken = [], []
        for provider in build_client(settings.llm).providers:
            try:
                provider.check()
                working.append(provider.name)
            except AutopilotError as exc:
                broken.append(f"{provider.name}: {exc}")
        if broken:
            raise ConfigError("; ".join(broken))
        return ", ".join(working)

    def check_footage(provider: str) -> str:
        from autopilot import broll

        cfg.require_env(broll.PROVIDERS[provider])
        if provider == "pixabay":
            with tempfile.TemporaryDirectory() as empty:  # a cached answer would hide a bad key
                found = broll.search_pixabay("laptop", Path(empty))
        else:
            found = broll.search_coverr("laptop", portrait=False)
        if not found:
            raise ConfigError("the key works, but a test search found nothing")
        return "working"

    def check_fonts() -> str:
        styles = channel.visual_styles if channel else []
        folder = cfg.ROOT / "assets" / "fonts"
        names = {name for s in styles for name in (s.font, s.title_font)}
        missing = {name for name in names if not (folder / f"{name}.ttf").exists()}
        if missing:
            raise ConfigError(f"missing from assets/fonts: {', '.join(sorted(missing))}")
        return "found"

    def check_voice() -> str:
        from importlib.util import find_spec

        installed = bool(find_spec("torch") and find_spec("chatterbox"))
        if (cfg.ROOT / cfg.VOICE_CLIP).exists():
            if not installed:
                raise ConfigError("your own voice needs the voice with feeling: see docs/SETUP.md")
            return f"your own, copied from {cfg.VOICE_CLIP}"
        if installed:
            return "with feeling (Chatterbox Turbo), with Kokoro as the backup"
        return "plain (Kokoro). For the voice with feeling, see step 1 of docs/SETUP.md"

    def check_stories() -> str:
        if settings is None:
            raise ConfigError("settings.yaml has to be valid first")
        if not settings.stories.enabled:
            return "off"
        found = {item.source for item in collect(settings.stories)}
        if quiet := [s.name for s in settings.stories.sources if s.name not in found]:
            raise ConfigError(f"nothing recent from {', '.join(quiet)}")
        return f"{len(found)} sources working"

    def check_music() -> str:
        folder = cfg.ROOT / "assets" / "music"
        local = sum(p.suffix.lower() in MUSIC_TYPES for p in folder.glob("*"))
        sent = len(State(cfg.ROOT / "state").bot.music)
        listed = sum(len(s.tracks) for s in settings.audio.music) if settings else 0
        if not local + sent + listed:
            raise ConfigError("no tracks in settings.yaml or assets/music, or sent to the bot")
        return f"{listed} listed in settings.yaml, {local} local, {sent} sent to the bot"

    def check_upload() -> str:
        mode = cfg.upload_mode()
        if mode == "manual" and not cfg.env("YOUTUBE_REFRESH_TOKEN"):
            return "manual mode (weekly stats stay off until you add the YouTube keys)"
        return f"{mode} mode, {youtube.check()}"

    def check_meta() -> str:
        if not (cfg.env("META_PAGE_ID") and cfg.env("META_PAGE_TOKEN")):
            return "off (no META_* keys; see docs/SETUP.md)"
        return meta.check()

    checks: list[tuple[str, Callable[[], str]]] = [
        ("channel.yaml", check_channel),
        ("settings.yaml", check_settings),
        ("FFmpeg", find_ffmpeg),
        ("Fonts", check_fonts),
        ("Voice", check_voice),
        ("Stories", check_stories),
        ("Music", check_music),
        ("Writing models", check_llms),
        ("Coverr", lambda: check_footage("coverr")),
        ("Pixabay", lambda: check_footage("pixabay")),
        ("Cloudflare", illustrate.check),
        ("Telegram", lambda: Telegram.from_env().check()),
        ("YouTube", check_upload),
        ("Instagram, FB", check_meta),
    ]
    failed = 0
    for name, run in checks:
        try:
            mark, detail = "✅", run()
        except Exception as exc:  # one broken check must not hide the others
            failed += 1
            mark, detail = "❌", str(exc) or type(exc).__name__
        print(f"{mark} {name:<15} {redact(' '.join(detail.split()))[:220]}")
    print(
        "\nEverything is ready." if not failed else f"\n{failed} of {len(checks)} need attention."
    )
    return 1 if failed else 0


CLIP_SECONDS = 15  # the AI copies a voice from its first 10 seconds or so


def cmd_cover_logo(args: argparse.Namespace) -> int:
    from PIL import Image

    cfg.load_environment(cfg.ROOT)
    logo = cfg.ROOT / cfg.COVER_LOGO
    image = Image.open(Path(args.image).expanduser())
    if image.mode != "RGBA" or image.getextrema()[3][0] == 255:
        raise ConfigError("The logo needs a transparent background: give a PNG with one.")
    logo.parent.mkdir(parents=True, exist_ok=True)
    image.save(logo)
    sealed = sealing.seal(cfg.ROOT, cfg.COVER_LOGO).relative_to(cfg.ROOT)
    print("Reel covers show this logo now, in the corner the news posts use.")
    print(f"Commit {sealed}, which only your AUTOPILOT_KEY opens, so GitHub uses it too.")
    return 0


def cmd_voice_clip(args: argparse.Namespace) -> int:
    import soundfile

    cfg.load_environment(cfg.ROOT)
    clip = cfg.ROOT / cfg.VOICE_CLIP
    if args.off:
        clip.unlink(missing_ok=True)
        sealing.sealed_clip(cfg.ROOT).unlink(missing_ok=True)
        print(f"The narrator reads the videos again. Commit the deletion of {cfg.VOICE_CLIP}.enc.")
        return 0
    if not args.recording:
        raise ConfigError("Give the recording: python -m autopilot voice-clip <file>")
    clip.parent.mkdir(parents=True, exist_ok=True)
    trimmed = ["-t", str(CLIP_SECONDS), "-ac", "1", "-ar", "24000"]
    run_ffmpeg(["-i", str(Path(args.recording).expanduser()), *trimmed, str(clip)])
    seconds = soundfile.info(str(clip)).duration
    if seconds < 6:
        clip.unlink()
        raise ConfigError(f"The recording is {seconds:.0f} s long. Record 10 to 15 seconds.")
    sealed = sealing.seal_voice(cfg.ROOT).relative_to(cfg.ROOT)
    print(f"The videos speak in your voice now, from {seconds:.0f} s of recording.")
    print(f"Commit {sealed}, which only your AUTOPILOT_KEY opens, so GitHub uses it too.")
    return 0


def cmd_produce(args: argparse.Namespace) -> int:
    config = cfg.load_config()
    state = _state(config)
    state.compact()
    pipeline = _pipeline(config, state, args.dry_run)
    stop = args.stop_after or ("render" if args.dry_run else "review")
    if args.dry_run and stop == "review":
        raise ConfigError("--dry-run never sends to Telegram; use --stop-after render or earlier")
    count = args.count or (1 if args.dry_run else None)
    if stop == "review":
        pipeline.send_word_samples()
    open_stories = state.stories_with(StoryStatus.WAITING, StoryStatus.READY)
    stories_on = config.settings.stories.enabled and stop == "review" and not state.bot.paused
    if state.bot.auto and stories_on and not open_stories:
        _scout(pipeline)  # nobody has to choose, so a new story can be used right away
    try:
        jobs = pipeline.produce(stop, count)
    except AutopilotError as exc:
        if pipeline.bot:
            pipeline.bot.send_message(
                f"⚠️ Couldn't start a new video.\n\n{explain(redact(str(exc))[:300])}"
            )
        raise
    for job in jobs:
        title = "" if in_public_ci() else job.topic.title
        print(f"{job.id}  {job.status:<10} {job.format_id:<15} {title}".rstrip())
        if job.error:
            print("          Failed. Send /status to the bot for details.")
            if not in_public_ci():
                print(f"          {job.error}")
        if stop == "script" and job.script:
            print(job.script.model_dump_json(indent=2))
        elif args.dry_run and job.video_path:
            print(f"          {job.video_path}")
    if not jobs:
        print("Nothing to produce.")
    if config.settings.stories.enabled and stop == "review" and not pipeline.state.bot.paused:
        _scout(pipeline)
        try:
            nudge(config, pipeline.state, pipeline.bot, pipeline.queued())
        except AutopilotError as exc:  # only a reminder
            print(f"Could not send the reminder: {type(exc).__name__}")
    return 1 if any(job.error for job in jobs) else 0


def _scout(pipeline: Pipeline) -> None:
    """Offer new stories. A problem here must not fail the videos that were just made."""
    full = pipeline.queued() >= pipeline.config.channel.schedule.produce_ahead
    scout = Scout(pipeline.config, pipeline.state, pipeline.llm, pipeline.bot)
    try:
        print(f"Sent {len(scout.run(queue_full=full))} stories for you to choose from.")
    except AutopilotError as exc:
        print("Could not look for stories.")
        if pipeline.bot:
            pipeline.bot.send_message(
                f"⚠️ Couldn't look for stories.\n\n{explain(redact(str(exc))[:300])}"
            )


def cmd_stories(args: argparse.Namespace) -> int:
    if args.list:
        items = collect(cfg.load_settings().stories)
        for item in items:
            when = f"{item.published:%d %b %H:%M}" if item.published else ""
            print(f"{item.source:<18} {when:<13} {item.title}")
        print(f"\n{len(items)} possible stories")
        return 0
    config = cfg.load_config()
    bot = None if args.dry_run else Telegram.from_env()
    state = _state(config, read_only=args.dry_run)
    for story in Scout(config, state, build_client(config.settings.llm), bot).run():
        print(f"{story.id}  {story.status}" if in_public_ci() else f"{card_text(story)}\n")
    return 0


def cmd_new_key(args: argparse.Namespace) -> int:
    print(sealing.new_key())
    return 0


def cmd_unseal(args: argparse.Namespace) -> int:
    sealing.unseal(cfg.ROOT)
    return 0


def cmd_seal(args: argparse.Namespace) -> int:
    changed = sealing.seal_state(cfg.ROOT)
    videos = sealing.seal_videos(cfg.ROOT)
    print(f"State {'changed' if changed else 'is unchanged'}; encrypted {videos} videos.")
    return 0


def cmd_review(args: argparse.Namespace) -> int:
    config = cfg.load_config()
    state = _state(config, read_only=args.dry_run)
    handled = ReviewBot(config, state, Telegram.from_env(args.dry_run)).poll()
    print(f"Handled {handled} Telegram updates.")
    if state.bot.produce_requested and not args.dry_run and github.can_use_api():
        github.start_produce_workflow()
        print("Started the produce workflow.")
    return 0


def cmd_upload_due(args: argparse.Namespace) -> int:
    config = cfg.load_config()
    state = _state(config, read_only=args.dry_run)
    bot = Telegram.from_env(args.dry_run)
    done = upload_due(config, state, bot, args.dry_run)
    print(f"Sent out {done} videos.")
    if not args.dry_run:
        shared = meta.share_due(config, state, bot, locate_video)
        print(f"Made {shared} Instagram and Facebook posts.")
        print(f"Posted {comment_due(config, state, bot)} comments on YouTube.")
        print(f"Set {cover_due(config, state, bot)} covers on YouTube.")
        print(f"Added {playlist_due(config, state, bot)} videos to the YouTube playlist.")
        print(f"Saved {take_snapshots(config, state, bot)} snapshots of video numbers.")
    return 0


def cmd_analytics(args: argparse.Namespace) -> int:
    config = cfg.load_config()
    performance = run_analytics(
        _state(config, read_only=args.dry_run),
        Telegram.from_env(args.dry_run),
        config.channel.schedule,
    )
    print(f"Scored {len(performance.videos) if performance else 0} videos.")
    return 0


def _find_job(state: State, job_id: str):
    job = state.job(job_id)
    if job is None:
        raise ConfigError(f"There is no job {job_id}")
    return job


def cmd_run_job(args: argparse.Namespace) -> int:
    config = cfg.load_config()
    state = _state(config)
    job = _find_job(state, args.id)
    pipeline = _pipeline(config, state, args.dry_run)
    if job.status == JobStatus.FAILED:
        pipeline.retry_failed(job)
    pipeline.run_job(job, "render" if args.dry_run else "review")
    print(f"{job.id}  {job.status}  {'' if in_public_ci() else job.error or ''}".rstrip())
    return 1 if job.error else 0


def cmd_render_only(args: argparse.Namespace) -> int:
    config = cfg.load_config()
    state = _state(config)
    print(_pipeline(config, state, dry_run=True).render_video(_find_job(state, args.id)))
    return 0


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--dry-run", action="store_true", help="never send messages or upload")
    common.add_argument("--verbose", action="store_true", help="log more detail")
    parser = argparse.ArgumentParser(prog="autopilot", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    def add(name: str, func: Callable[[argparse.Namespace], int], help_text: str):
        command = commands.add_parser(name, parents=[common], help=help_text)
        command.set_defaults(func=func)
        return command

    add("check", cmd_check, "test the config, tools and every API key")
    produce = add("produce", cmd_produce, "make videos and send them for review")
    produce.add_argument("--stop-after", choices=STAGES, help="stop once this stage is done")
    produce.add_argument("--count", type=int, help="make exactly this many")
    stories = add("stories", cmd_stories, "look for true stories and send them to you")
    stories.add_argument("--list", action="store_true", help="only list what the sources have")
    add("new-key", cmd_new_key, "make an encryption key for AUTOPILOT_KEY")
    add("unseal", cmd_unseal, "CI only: decrypt the saved state")
    add("seal", cmd_seal, "CI only: encrypt the state and the videos")
    add("review", cmd_review, "read Telegram button presses and messages")
    add("upload-due", cmd_upload_due, "send out approved videos")
    add("analytics", cmd_analytics, "pull stats and send the weekly summary")
    add("run-job", cmd_run_job, "resume one job, or retry a failed one").add_argument("id")
    add("render-only", cmd_render_only, "render one job again").add_argument("id")
    add("cover-logo", cmd_cover_logo, "put your logo on the Reel covers").add_argument(
        "image", help="a PNG of the logo with the name, on a transparent background"
    )
    clip = add("voice-clip", cmd_voice_clip, "make the videos speak in your voice")
    clip.add_argument("recording", nargs="?", help="10 to 15 seconds of you telling a story")
    clip.add_argument("--off", action="store_true", help="let the narrator read again")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    setup_logging(args.verbose)
    try:
        return args.func(args)
    except AutopilotError as exc:
        hide = in_public_ci() and not exc.public
        message = f"{type(exc).__name__} (details hidden in public logs)" if hide else str(exc)
        print(f"Error: {redact(message)}", file=sys.stderr)
        return 1
