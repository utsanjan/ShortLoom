"""GitHub Actions: fetch rendered videos from artifacts, and start the produce workflow."""

from __future__ import annotations

import zipfile
from pathlib import Path

from autopilot.config import env, require_env
from autopilot.errors import ProviderError
from autopilot.sealing import decrypt
from autopilot.utils.retry import download, request

API = "https://api.github.com"


def _headers() -> dict[str, str]:
    token = require_env("GITHUB_TOKEN")[0]
    return {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}


def can_use_api() -> bool:
    return bool(env("GITHUB_TOKEN") and env("GITHUB_REPOSITORY"))


def fetch_from_artifact(artifact: str, file_name: str, dest: Path, job_id: str) -> Path:
    """Download and decrypt one video."""
    repo = require_env("GITHUB_REPOSITORY")[0]
    response = request(
        "GET",
        f"{API}/repos/{repo}/actions/artifacts",
        what="GitHub artifact list",
        job_id=job_id,
        headers=_headers(),
        params={"name": artifact},
    )
    live = [item for item in response.json()["artifacts"] if not item["expired"]]
    if not live:
        raise ProviderError(f"The video file is gone: artifact {artifact} has expired")
    archive = dest.with_suffix(".zip")
    download(
        live[0]["archive_download_url"], archive, what="GitHub artifact", job_id=job_id,
        headers=_headers(), timeout=300,
    )  # fmt: skip
    try:
        with zipfile.ZipFile(archive) as bundle:
            # The folder layout inside depends on how many files the artifact holds.
            member = next((n for n in bundle.namelist() if Path(n).name == file_name), None)
            if member is None:
                raise ProviderError(f"Artifact {artifact} has no {file_name}")
            dest.write_bytes(decrypt(bundle.read(member)))
    finally:
        archive.unlink(missing_ok=True)
    return dest


def start_produce_workflow() -> None:
    repo = require_env("GITHUB_REPOSITORY")[0]
    request(
        "POST",
        f"{API}/repos/{repo}/actions/workflows/produce.yml/dispatches",
        what="Start produce workflow",
        headers=_headers(),
        json={"ref": env("GITHUB_REF_NAME") or "main"},
    )
