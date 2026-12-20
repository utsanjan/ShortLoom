"""Retry with exponential backoff, and an HTTP helper built on it."""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

import requests

from autopilot.errors import ProviderError
from autopilot.utils.logging import for_job, redact

log = logging.getLogger(__name__)
T = TypeVar("T")

RETRY_STATUSES = {408, 429, 500, 502, 503, 504}
MAX_WAIT = 60.0


class RetryableError(Exception):
    public = True

    def __init__(self, message: str, wait: float | None = None):
        super().__init__(message)
        self.wait = wait


def with_retry(
    func: Callable[[], T],
    *,
    what: str,
    attempts: int = 4,
    base_delay: float = 1.5,
    job_id: str | None = None,
    sleep: Callable[[float], None] | None = None,
) -> T:
    """Call `func`, retrying only when it raises RetryableError."""
    sleep = sleep or time.sleep
    logger = for_job(log, job_id)
    for attempt in range(1, attempts + 1):
        try:
            return func()
        except RetryableError as exc:
            logger.warning(f"{what} failed (attempt %d/%d): %s", attempt, attempts, exc)
            if attempt == attempts:
                raise ProviderError(redact(f"{what} failed: {exc}")) from exc
            # A server's own estimate can be too short, so the waits still grow.
            delay = max(exc.wait or 0, base_delay * 2 ** (attempt - 1))
            sleep(min(delay, MAX_WAIT) + random.uniform(0, 0.5))
    raise AssertionError("unreachable")


def _retry_after(response: requests.Response) -> float | None:
    try:
        return float(response.headers["Retry-After"])
    except (KeyError, ValueError):
        return None


def request(
    method: str,
    url: str,
    *,
    what: str,
    job_id: str | None = None,
    attempts: int = 4,
    timeout: float = 60,
    **kwargs: Any,
) -> requests.Response:
    """HTTP request that retries network errors, 429 and 5xx. Other 4xx fail at once."""

    def call() -> requests.Response:
        try:
            response = requests.request(method, url, timeout=timeout, **kwargs)
        except (requests.ConnectionError, requests.Timeout) as exc:
            raise RetryableError(type(exc).__name__) from exc  # the full text has the URL
        if response.status_code in RETRY_STATUSES:
            raise RetryableError(
                f"HTTP {response.status_code}: {response.text[:600]}", _retry_after(response)
            )
        if not response.ok:
            detail = redact(response.text[:300])
            for_job(log, job_id).error(f"{what}: HTTP %d: %s", response.status_code, detail)
            raise ProviderError(f"{what} failed: HTTP {response.status_code}: {detail}")
        return response

    return with_retry(call, what=what, attempts=attempts, job_id=job_id)


def download(url: str, dest: Path, *, what: str, job_id: str | None = None, **kwargs: Any) -> Path:
    """Stream a file to disk. `dest` only appears once the download is complete."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_name(dest.name + ".part")

    def call() -> Path:
        try:
            with (
                request(
                    "GET", url, what=what, job_id=job_id, attempts=1, stream=True, **kwargs
                ) as response,
                partial.open("wb") as handle,
            ):
                for chunk in response.iter_content(1 << 20):
                    handle.write(chunk)
        except (requests.RequestException, ProviderError) as exc:
            partial.unlink(missing_ok=True)
            raise RetryableError(redact(str(exc))) from exc
        partial.replace(dest)
        return dest

    return with_retry(call, what=what, job_id=job_id, attempts=3)
