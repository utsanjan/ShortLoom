"""YouTube credentials and API clients."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from autopilot.config import require_env
from autopilot.errors import ProviderError

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
]
# Lets 🗑 Cancel delete a scheduled upload, and lets ShortLoom comment and fill a playlist, which
# SCOPES can't. Older sign-ins lack it, so it's asked for only then.
DELETE_SCOPE = "https://www.googleapis.com/auth/youtube.force-ssl"
SIGN_IN_SCOPES = [*SCOPES, DELETE_SCOPE]


def _client(name: str, version: str, scopes: list[str] = SCOPES) -> Any:
    from google.auth.exceptions import GoogleAuthError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    client_id, secret, refresh_token = require_env(
        "YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN"
    )
    credentials = Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=client_id,
        client_secret=secret,
        scopes=scopes,
    )
    try:
        credentials.refresh(Request())
    except GoogleAuthError as exc:
        raise ProviderError(
            f"YouTube sign-in failed ({exc}). Run scripts/get_youtube_token.py again, and make "
            "sure the OAuth consent screen is set to “In production”."
        ) from exc
    return build(name, version, credentials=credentials, cache_discovery=False)


def data_api() -> Any:
    return _client("youtube", "v3")


def analytics_api() -> Any:
    return _client("youtubeAnalytics", "v2")


def playlist_api() -> Any:
    """A client that may make playlists and add videos to them."""
    try:
        return _client("youtube", "v3", [DELETE_SCOPE])
    except ProviderError as exc:
        raise ProviderError(
            "your YouTube sign-in can't manage playlists yet. Run scripts/get_youtube_token.py "
            "again and save the new YOUTUBE_REFRESH_TOKEN"
        ) from exc


def delete_video(video_id: str) -> None:
    """Take down an upload. A video that is already gone counts as done."""
    from googleapiclient.errors import HttpError

    try:
        api = _client("youtube", "v3", [DELETE_SCOPE])
    except ProviderError as exc:
        raise ProviderError(
            "your YouTube sign-in can't delete videos yet. Run scripts/get_youtube_token.py "
            "again and save the new YOUTUBE_REFRESH_TOKEN, so Cancel works next time"
        ) from exc
    try:
        api.videos().delete(id=video_id).execute()
    except HttpError as exc:
        if exc.resp.status != 404:
            raise ProviderError(f"YouTube: {exc.reason}") from exc


def post_comment(video_id: str, text: str) -> str:
    """A comment from the channel itself, under one of its videos."""
    from googleapiclient.errors import HttpError

    try:
        api = _client("youtube", "v3", [DELETE_SCOPE])
    except ProviderError as exc:
        raise ProviderError(
            "your YouTube sign-in can't comment yet. Run scripts/get_youtube_token.py again and "
            "save the new YOUTUBE_REFRESH_TOKEN"
        ) from exc
    comment = {"snippet": {"textOriginal": text}}
    body = {"snippet": {"videoId": video_id, "topLevelComment": comment}}
    try:
        return api.commentThreads().insert(part="snippet", body=body).execute()["id"]
    except HttpError as exc:
        raise ProviderError(f"YouTube: {exc.reason}") from exc


def set_thumbnail(video_id: str, image: Path) -> None:
    """Make the cover a video's thumbnail. YouTube takes it for Shorts too since November 2026,
    once the video is processed, and only on channels that are verified."""
    from googleapiclient.errors import HttpError
    from googleapiclient.http import MediaFileUpload

    media = MediaFileUpload(str(image), mimetype="image/jpeg")
    try:
        data_api().thumbnails().set(videoId=video_id, media_body=media).execute()
    except HttpError as exc:
        if exc.resp.status == 403:
            raise ProviderError(
                "YouTube allows custom thumbnails only on verified channels. Verify yours with a "
                "phone number at youtube.com/verify, and the next run sets it"
            ) from exc
        raise ProviderError(f"YouTube thumbnail: {exc.reason}") from exc


def statistics(video_ids: list[str]) -> dict[str, dict[str, float]]:
    """Each video's public counts right now: views, likes and comments. Unlike YouTube Analytics,
    they don't lag by days. One unit of quota per 50 videos."""
    from googleapiclient.errors import HttpError

    api, found = data_api(), {}
    for start in range(0, len(video_ids), 50):
        batch = video_ids[start : start + 50]
        try:
            answer = api.videos().list(part="statistics", id=",".join(batch)).execute(num_retries=3)
        except HttpError as exc:
            raise ProviderError(f"YouTube statistics: {exc.reason}") from exc
        for item in answer.get("items", []):
            counts = item.get("statistics", {})
            found[item["id"]] = {
                name: float(counts.get(key, 0))
                for name, key in (("views", "viewCount"), ("likes", "likeCount"),
                                  ("comments", "commentCount"))
            }  # fmt: skip
    return found


def check() -> str:
    from googleapiclient.errors import HttpError

    try:
        items = data_api().channels().list(part="snippet", mine=True).execute().get("items", [])
    except HttpError as exc:
        raise ProviderError(f"YouTube: {exc.reason}") from exc
    if not items:
        raise ProviderError("this Google account has no YouTube channel")
    return f"channel “{items[0]['snippet']['title']}”"
