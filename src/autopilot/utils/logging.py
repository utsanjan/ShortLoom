"""JSON-lines logging that never writes a secret."""

from __future__ import annotations

import json
import logging
import os
import sys
import traceback
from datetime import UTC, datetime
from pathlib import Path

SECRET_VARS = (
    "GEMINI_API_KEY",
    "GROQ_API_KEY",
    "COVERR_API_KEY",
    "PIXABAY_API_KEY",
    "CLOUDFLARE_ACCOUNT_ID",
    "CLOUDFLARE_API_TOKEN",
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_RELAY_KEY",
    "GITHUB_DISPATCH_TOKEN",
    "META_PAGE_TOKEN",
    "META_APP_SECRET",
    "META_USER_TOKEN",
    "YOUTUBE_CLIENT_SECRET",
    "YOUTUBE_REFRESH_TOKEN",
    "GITHUB_TOKEN",
    "AUTOPILOT_KEY",
)


def redact(text: str) -> str:
    """Remove secret values. Some APIs put the key in the URL, so it reaches error messages."""
    for name in SECRET_VARS:
        value = os.environ.get(name, "")
        if len(value) >= 6:
            text = text.replace(value, f"[{name}]")
    return text


def in_public_ci() -> bool:
    """Actions logs of a public repo are readable by anyone."""
    return bool(os.environ.get("GITHUB_ACTIONS"))


def _public_message(record: logging.LogRecord) -> str:
    """The message with titles, scripts and other text values left out."""

    def mask(value: object) -> object:
        if isinstance(value, int | float) or getattr(value, "public", False):
            return value
        return f"[{type(value).__name__} hidden]"

    if isinstance(record.args, tuple) and record.args:
        return str(record.msg) % tuple(mask(value) for value in record.args)
    return str(record.msg)


def _public_trace(record: logging.LogRecord) -> list[str]:
    kind, _, trace = record.exc_info or (None, None, None)
    frames = [f"{Path(f.filename).name}:{f.lineno}" for f in traceback.extract_tb(trace)]
    return [kind.__name__ if kind else "", *frames]


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        public = in_public_ci()
        entry = {
            "time": datetime.now(UTC).isoformat(timespec="seconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": _public_message(record) if public else record.getMessage(),
        }
        if job_id := getattr(record, "job_id", None):
            entry["job_id"] = job_id
        if record.exc_info:
            entry["exception"] = (
                _public_trace(record) if public else self.formatException(record.exc_info)
            )
        return redact(json.dumps(entry, ensure_ascii=False))


def setup_logging(verbose: bool = False) -> None:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(level=logging.WARNING, handlers=[handler], force=True)
    logging.getLogger("autopilot").setLevel(logging.DEBUG if verbose else logging.INFO)


def for_job(logger: logging.Logger, job_id: str | None) -> logging.LoggerAdapter:
    return logging.LoggerAdapter(logger, {"job_id": job_id})
