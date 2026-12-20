"""JSON-lines logging that never writes a secret."""

from __future__ import annotations

import json
import logging
import os
import sys
from datetime import UTC, datetime

SECRET_VARS = (
    "GEMINI_API_KEY",
    "GROQ_API_KEY",
    "PEXELS_API_KEY",
    "PIXABAY_API_KEY",
    "TELEGRAM_BOT_TOKEN",
    "YOUTUBE_CLIENT_SECRET",
    "YOUTUBE_REFRESH_TOKEN",
    "GITHUB_TOKEN",
)


def redact(text: str) -> str:
    """Remove secret values. Some APIs put the key in the URL, so it reaches error messages."""
    for name in SECRET_VARS:
        value = os.environ.get(name, "")
        if len(value) >= 6:
            text = text.replace(value, f"[{name}]")
    return text


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "time": datetime.now(UTC).isoformat(timespec="seconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if job_id := getattr(record, "job_id", None):
            entry["job_id"] = job_id
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return redact(json.dumps(entry, ensure_ascii=False))


def setup_logging(verbose: bool = False) -> None:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(level=logging.WARNING, handlers=[handler], force=True)
    logging.getLogger("autopilot").setLevel(logging.DEBUG if verbose else logging.INFO)


def for_job(logger: logging.Logger, job_id: str | None) -> logging.LoggerAdapter:
    return logging.LoggerAdapter(logger, {"job_id": job_id})
