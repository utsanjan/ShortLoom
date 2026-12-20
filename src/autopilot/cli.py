"""Command line: python -m autopilot <command>."""

from __future__ import annotations

import argparse
import importlib
import sys
from collections.abc import Callable

from autopilot import config as cfg
from autopilot import github, youtube
from autopilot.analytics import run_analytics
from autopilot.errors import AutopilotError, ConfigError
from autopilot.llm.base import build_client
from autopilot.models import JobStatus
from autopilot.pipeline import STAGES, Pipeline
from autopilot.render import MUSIC_TYPES
from autopilot.review_bot import ReviewBot
from autopilot.state import State
from autopilot.telegram import Telegram
from autopilot.uploader import upload_due
from autopilot.utils.ffmpeg import find_ffmpeg
from autopilot.utils.logging import redact, setup_logging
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
    return Pipeline(
        config,
        state,
        build_client(config.settings.llm),
        KokoroVoice(config.channel.persona.kokoro_voice, config.cache_dir),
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
        return "valid"

    def check_llm(which: str) -> str:
        if settings is None:
            raise ConfigError("settings.yaml has to be valid first")
        choice = getattr(settings.llm, which)
        module = importlib.import_module(f"autopilot.llm.{choice.provider}")
        provider = getattr(module, f"{choice.provider.capitalize()}Provider")(choice.model)
        return provider.check()

    def check_footage(name: str) -> str:
        from autopilot.broll import SEARCHES

        key, search = SEARCHES[name]
        cfg.require_env(key)
        if not search("city", True):
            raise ConfigError("the key works but the test search found nothing")
        return "search works"

    def check_fonts() -> str:
        styles = channel.visual_styles if channel else []
        folder = cfg.ROOT / "assets" / "fonts"
        missing = {s.font for s in styles if not (folder / f"{s.font}.ttf").exists()}
        if missing:
            raise ConfigError(f"missing from assets/fonts: {', '.join(sorted(missing))}")
        return "found"

    def check_music() -> str:
        folder = cfg.ROOT / "assets" / "music"
        local = sum(p.suffix.lower() in MUSIC_TYPES for p in folder.glob("*"))
        sent = len(State(cfg.ROOT / "state").bot.music)
        if not local + sent:
            raise ConfigError("no tracks in assets/music, and none sent to the bot")
        return f"{local} local, {sent} sent to the bot"

    def check_upload() -> str:
        mode = cfg.upload_mode()
        if mode == "manual" and not cfg.env("YOUTUBE_REFRESH_TOKEN"):
            return "manual mode (weekly stats stay off until you add the YouTube keys)"
        return f"{mode} mode, {youtube.check()}"

    checks: list[tuple[str, Callable[[], str]]] = [
        ("channel.yaml", check_channel),
        ("settings.yaml", check_settings),
        ("FFmpeg", find_ffmpeg),
        ("Fonts", check_fonts),
        ("Music", check_music),
        ("LLM (primary)", lambda: check_llm("primary")),
        ("LLM (fallback)", lambda: check_llm("fallback")),
        ("Pexels", lambda: check_footage("pexels")),
        ("Pixabay", lambda: check_footage("pixabay")),
        ("Telegram", lambda: Telegram.from_env().check()),
        ("YouTube", check_upload),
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


def cmd_produce(args: argparse.Namespace) -> int:
    config = cfg.load_config()
    pipeline = _pipeline(config, _state(config), args.dry_run)
    stop = args.stop_after or ("render" if args.dry_run else "review")
    if args.dry_run and stop == "review":
        raise ConfigError("--dry-run never sends to Telegram; use --stop-after render or earlier")
    count = args.count or (1 if args.dry_run else None)
    try:
        jobs = pipeline.produce(stop, count)
    except AutopilotError as exc:
        if pipeline.bot:
            pipeline.bot.send_message(f"⚠️ Couldn't start a new video: {redact(str(exc))[:300]}")
        raise
    for job in jobs:
        print(f"{job.id}  {job.status:<10} {job.format_id:<15} {job.topic.title}")
        if job.error:
            print(f"          {job.error}")
        if stop == "script" and job.script:
            print(job.script.model_dump_json(indent=2))
        elif args.dry_run and job.video_path:
            print(f"          {job.video_path}")
    if not jobs:
        print("Nothing to produce.")
    return 1 if any(job.error for job in jobs) else 0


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
    done = upload_due(config, state, Telegram.from_env(args.dry_run), args.dry_run)
    print(f"Sent out {done} videos.")
    return 0


def cmd_analytics(args: argparse.Namespace) -> int:
    config = cfg.load_config()
    performance = run_analytics(
        _state(config, read_only=args.dry_run), Telegram.from_env(args.dry_run)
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
    print(f"{job.id}  {job.status}  {job.error or ''}".rstrip())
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
    add("review", cmd_review, "read Telegram button presses and messages")
    add("upload-due", cmd_upload_due, "send out approved videos")
    add("analytics", cmd_analytics, "pull stats and send the weekly summary")
    add("run-job", cmd_run_job, "resume one job, or retry a failed one").add_argument("id")
    add("render-only", cmd_render_only, "render one job again").add_argument("id")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    setup_logging(args.verbose)
    try:
        return args.func(args)
    except AutopilotError as exc:
        print(f"Error: {redact(str(exc))}", file=sys.stderr)
        return 1
