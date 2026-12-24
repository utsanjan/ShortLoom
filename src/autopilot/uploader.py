"""Send approved videos out: to YouTube, or back to me with ready-to-paste metadata."""

from __future__ import annotations

import json
import logging
import shutil
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from autopilot import github, meta, youtube
from autopilot.config import Config, upload_mode
from autopilot.cover import make_cover
from autopilot.errors import AutopilotError, ProviderError, QuotaExceeded
from autopilot.models import JobStatus, VideoJob, now_utc
from autopilot.review_bot import record_failure, shrink_for_telegram
from autopilot.schedule import local_label, publish_time
from autopilot.state import State
from autopilot.telegram import Telegram
from autopilot.utils.logging import for_job
from autopilot.utils.retry import RetryableError, with_retry

log = logging.getLogger(__name__)

QUOTA_REASONS = {"quotaExceeded", "dailyLimitExceeded", "uploadLimitExceeded"}
CHUNK = 8 * 1024 * 1024


def build_body(job: VideoJob, config: Config, publish_at: datetime) -> dict:
    assert job.metadata
    settings = config.settings.youtube
    status: dict[str, Any] = {
        "privacyStatus": settings.privacy_on_upload,
        "selfDeclaredMadeForKids": settings.made_for_kids,
        # No AI label: YouTube asks for one only for realistic people, events or places that
        # aren't real, and for AI music, which ShortLoom never makes (docs/CLAUDE.md).
        "containsSyntheticMedia": False,
    }
    if settings.use_publish_at:
        status["publishAt"] = publish_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "snippet": {
            "title": job.metadata.title,
            "description": job.metadata.description,
            "tags": job.metadata.tags,
            "categoryId": str(config.channel.channel.category_id),
            "defaultLanguage": config.channel.channel.language,
        },
        "status": status,
    }


def next_quota_reset(now: datetime) -> datetime:
    """YouTube quotas reset at midnight Pacific time."""
    zone = ZoneInfo("America/Los_Angeles")
    tomorrow = now.astimezone(zone).date() + timedelta(days=1)
    return datetime.combine(tomorrow, time(), zone).astimezone(UTC)


def _error_reason(exc: Any) -> str:
    try:
        return json.loads(exc.content)["error"]["errors"][0]["reason"]
    except (ValueError, KeyError, IndexError, TypeError):
        return ""


def _once(call: Any, what: str) -> Any:
    """Run a Google API call once, translating its errors."""
    from googleapiclient.errors import HttpError

    try:
        return call()
    except HttpError as exc:
        reason = _error_reason(exc)
        if reason in QUOTA_REASONS:
            raise QuotaExceeded(f"YouTube quota used up ({reason})") from exc
        if exc.resp.status >= 500 or exc.resp.status == 429:
            raise RetryableError(f"HTTP {exc.resp.status} {reason}") from exc
        raise ProviderError(f"{what} failed: {reason or exc.reason}") from exc
    except OSError as exc:  # dropped connections and timeouts
        raise RetryableError(str(exc)) from exc


def _guard(call: Any, what: str, job_id: str) -> Any:
    """Run a Google API call with retries, translating its errors."""
    return with_retry(lambda: _once(call, what), what=what, job_id=job_id, attempts=5)


def find_existing(api: Any, title: str, job_id: str) -> str | None:
    """Look for this video among the latest uploads, in case a run died after uploading it."""
    channels = _guard(
        lambda: api.channels().list(part="contentDetails", mine=True).execute(),
        "YouTube channel lookup",
        job_id,
    )
    if not channels.get("items"):
        raise ProviderError("This Google account has no YouTube channel")
    playlist = channels["items"][0]["contentDetails"]["relatedPlaylists"]["uploads"]
    try:
        items = _guard(
            lambda: (
                api.playlistItems()
                .list(part="snippet", playlistId=playlist, maxResults=10)
                .execute()
            ),
            "YouTube recent uploads",
            job_id,
        )
    except QuotaExceeded:
        raise
    except ProviderError:
        return None  # the uploads playlist doesn't exist until the first upload
    for item in items.get("items", []):
        if item["snippet"]["title"] == title:
            return item["snippet"]["resourceId"]["videoId"]
    return None


def upload_video(api: Any, video: Path, body: dict, job_id: str) -> str:
    from googleapiclient.http import MediaFileUpload

    if existing := find_existing(api, body["snippet"]["title"], job_id):
        for_job(log, job_id).warning("Already on YouTube as %s; not uploading again", existing)
        return existing
    media = MediaFileUpload(str(video), mimetype="video/mp4", resumable=True, chunksize=CHUNK)
    insert = api.videos().insert(part="snippet,status", body=body, media_body=media)
    response = None
    while response is None:  # each retry resumes from the last chunk YouTube confirmed
        _, response = _guard(insert.next_chunk, "YouTube upload", job_id)
    return response["id"]


def _find_playlist(api: Any, title: str) -> str | None:
    """The channel's own playlist with exactly this title. 1 unit of quota for every 50."""
    page = None
    while True:
        request = api.playlists().list(part="snippet", mine=True, maxResults=50, pageToken=page)
        answer = request.execute()
        for item in answer.get("items", []):
            if item["snippet"]["title"] == title:
                return item["id"]
        if not (page := answer.get("nextPageToken")):
            return None


def find_or_make_playlist(api: Any, title: str, description: str) -> str:
    """The id of the channel's playlist with this title, made public if there's none (50 units).
    One try, so a failed call never makes a second playlist: the next run looks again first."""
    if found := _once(lambda: _find_playlist(api, title), "YouTube playlist"):
        return found
    body = {
        "snippet": {"title": title, "description": description},
        "status": {"privacyStatus": "public"},  # YouTube makes it private otherwise
    }
    request = api.playlists().insert(part="snippet,status", body=body)
    return _once(request.execute, "YouTube playlist")["id"]


def _already_in(api: Any, playlist_id: str, video_id: str) -> bool:
    """Whether an earlier try added it after all, its answer lost (1 unit)."""
    request = api.playlistItems().list(part="id", playlistId=playlist_id, videoId=video_id)
    return bool(request.execute().get("items"))


def put_first(api: Any, playlist_id: str, video_id: str, check: bool = False) -> bool:
    """Add the video at the top of a playlist, newest first (50 units). One try, so it's never
    added twice; with check, it looks first whether an earlier try did. False if the playlist is
    gone."""
    from googleapiclient.errors import HttpError

    item = {"playlistId": playlist_id, "resourceId": {"kind": "youtube#video", "videoId": video_id}}

    def insert(snippet: dict) -> None:
        api.playlistItems().insert(part="snippet", body={"snippet": snippet}).execute()

    def attempt() -> bool:
        try:
            if check and _already_in(api, playlist_id, video_id):
                return True
            insert({**item, "position": 0})
        except HttpError as exc:
            if _error_reason(exc) == "playlistNotFound":
                return False
            if _error_reason(exc) != "manualSortRequired":
                raise
            insert(item)  # it's sorted by date or popularity, so YouTube picks the place
        return True

    return _once(attempt, "YouTube playlist")


def _description(config: Config) -> str:
    """One sentence for a new playlist: the channel's niche."""
    niche = config.channel.channel.niche.strip()
    sentence = niche[:1].upper() + niche[1:]
    return sentence if sentence.endswith((".", "!", "?")) else f"{sentence}."


def _fill_playlist(api: Any, title: str, job: VideoJob, config: Config, state: State) -> None:
    assert job.youtube.video_id
    video, known = job.youtube.video_id, state.bot.playlists.get(title)
    check = job.youtube.playlist_attempts > 0
    if known and put_first(api, known, video, check):
        return
    # None is remembered yet, or it was deleted: look for one with this title, or make it, once.
    state.bot.playlists[title] = find_or_make_playlist(api, title, _description(config))
    state.save_bot()
    if not put_first(api, state.bot.playlists[title], video, check):
        raise ProviderError("YouTube can't find the playlist")


PLAYLIST_TRIES = 3
RETRY_AFTER = timedelta(minutes=10)  # so a failure isn't tried again in the same run


def add_to_playlist(job: VideoJob, config: Config, state: State, bot: Telegram) -> bool:
    """Put an upload first in the playlist named in channel.yaml, if there is one: about 50 of the
    10,000 units of quota a day. The upload stands whatever happens; a failure is tried again on
    the next runs, and I'm told once if it keeps failing. True if it's in."""
    info, title = job.youtube, config.channel.channel.playlist.strip()
    if (
        not (title and info.video_id)
        or info.in_playlist
        or info.playlist_attempts >= PLAYLIST_TRIES
    ):
        return False
    signed_in = False
    try:
        api = youtube.playlist_api()
        signed_in = True
        _fill_playlist(api, title, job, config, state)
    except Exception as exc:  # the upload is saved, and the next ones must still go out
        for_job(log, job.id).warning("Couldn't add it to the YouTube playlist: %s", exc)
        info.playlist_attempts += 1
        state.save_job(job)
        # A sign-in without the permission needs the owner now; other failures may pass
        if not signed_in or info.playlist_attempts >= PLAYLIST_TRIES:
            text = (
                f"⚠️ A new video is uploaded, but I couldn't add it to your YouTube playlist: {exc}"
            )
            meta.tell_once(state, bot, "youtube_playlist", text)
        return False
    info.in_playlist = True
    state.save_job(job)
    meta.solved(state, "youtube_playlist")
    return True


def playlist_due(config: Config, state: State, bot: Telegram, now: datetime | None = None) -> int:
    """Try again to add uploads that missed the playlist, from the run after their upload on.
    Returns how many went in."""
    now = now or now_utc()
    if upload_mode() != "api" or state.bot.paused:
        return 0
    done = 0
    for job in state.with_status(JobStatus.UPLOADED, JobStatus.PUBLISHED):
        info = job.youtube
        if not info.playlist_attempts or (
            info.uploaded_at and now < info.uploaded_at + RETRY_AFTER
        ):
            continue
        done += add_to_playlist(job, config, state, bot)
    return done


def locate_video(job: VideoJob, config: Config) -> Path:
    if job.video_path and (path := config.root / job.video_path).exists():
        return path
    if job.artifact_name and github.can_use_api():
        dest = config.output_dir / job.id / f"{job.id}.mp4"
        dest.parent.mkdir(parents=True, exist_ok=True)
        return github.fetch_from_artifact(job.artifact_name, f"{dest.name}.enc", dest, job.id)
    raise AutopilotError("The rendered video file is missing")


def _send_for_manual_upload(
    job: VideoJob, video: Path, slot: datetime, config: Config, bot: Telegram
) -> None:
    assert job.metadata
    when = local_label(slot, config.channel.schedule)
    bot.send_video(
        shrink_for_telegram(video, job),
        f"📤 Ready to upload. Suggested time: {when}.\n"
        "When it's up, send me its YouTube link so I can track its stats.",
    )
    # Separate messages, so each one can be copied with a single tap.
    bot.send_message(job.metadata.title)
    bot.send_message(job.metadata.description)
    bot.send_message(", ".join(job.metadata.tags))


COMMENT_AFTER = timedelta(minutes=5)  # YouTube takes a moment to make a scheduled video public
COMMENT_TRIES = 3


def comment_due(config: Config, state: State, bot: Telegram, now: datetime | None = None) -> int:
    """Post the question under each video that went public on YouTube. Returns how many."""
    now = now or now_utc()
    if upload_mode() != "api" or not config.settings.share.comments or state.bot.paused:
        return 0
    done = 0
    for job in state.with_status(JobStatus.PUBLISHED):
        info = job.youtube
        if not (info.video_id and info.publish_at and job.metadata and job.metadata.comment):
            continue
        if info.comment_id or info.comment_attempts >= COMMENT_TRIES:
            continue
        if not info.publish_at + COMMENT_AFTER <= now <= info.publish_at + timedelta(days=2):
            continue
        try:
            info.comment_id = youtube.post_comment(info.video_id, job.metadata.comment)
        except AutopilotError as exc:
            for_job(log, job.id).warning("YouTube comment failed: %s", exc)
            info.comment_attempts += 1
            state.save_job(job)
            if info.comment_attempts >= COMMENT_TRIES:
                text = f"⚠️ Couldn't comment on YouTube: {exc}"
                meta.tell_once(state, bot, "youtube_comment", text)
            continue
        state.save_job(job)
        meta.solved(state, "youtube_comment")
        done += 1
    return done


COVER_AFTER = timedelta(minutes=10)  # YouTube takes a thumbnail only once the video is processed
COVER_WINDOW = timedelta(days=7)  # covers are set on videos up to a week after they went live
COVER_TRIES = 3


def cover_due(
    config: Config, state: State, bot: Telegram, locate=None, now: datetime | None = None
) -> int:
    """Make the designed cover the thumbnail of each recent YouTube video. Returns how many."""
    now = now or now_utc()
    if upload_mode() != "api" or state.bot.paused:
        return 0
    locate = locate or locate_video
    done = 0
    for job in state.with_status(JobStatus.UPLOADED, JobStatus.PUBLISHED):
        info = job.youtube
        if not info.video_id or info.cover_set or info.cover_attempts >= COVER_TRIES:
            continue
        if info.uploaded_at and now < info.uploaded_at + COVER_AFTER:
            continue
        if info.publish_at and info.publish_at + COVER_WINDOW < now:
            continue
        try:
            youtube.set_thumbnail(info.video_id, make_cover(job, locate(job, config), config))
        except AutopilotError as exc:
            for_job(log, job.id).warning("YouTube cover failed: %s", exc)
            info.cover_attempts += 1
            state.save_job(job)
            if info.cover_attempts >= COVER_TRIES:
                meta.tell_once(
                    state, bot, "youtube_cover", f"⚠️ Couldn't set the cover on YouTube: {exc}"
                )
            continue
        info.cover_set = True
        state.save_job(job)
        meta.solved(state, "youtube_cover")
        done += 1
    return done


def mark_published(state: State, now: datetime) -> None:
    for job in state.with_status(JobStatus.UPLOADED):
        if job.youtube.publish_at and job.youtube.publish_at <= now:
            state.save_job(job, JobStatus.PUBLISHED)


def cancel_requested(config: Config, state: State, bot: Telegram) -> int:
    """Take down the scheduled uploads I cancelled, before they go live."""
    done = 0
    for job in state.with_status(JobStatus.UPLOADED):
        if not job.cancel_requested:
            continue
        title = job.metadata.title if job.metadata else job.topic.title
        problems = []
        if job.youtube.video_id:
            try:
                if upload_mode() != "api":
                    raise AutopilotError("you uploaded it yourself")
                youtube.delete_video(job.youtube.video_id)
            except AutopilotError as exc:
                link = f"https://studio.youtube.com/video/{job.youtube.video_id}/edit"
                problems.append(f"Delete it on YouTube yourself ({exc}): {link}")
        facebook = job.social.get("facebook")
        if facebook and facebook.id:
            try:
                meta.delete_post(facebook.id, job.id)
            except AutopilotError as exc:
                problems.append(f"Delete it on Facebook yourself ({exc}): {facebook.url}")
        job.cancel_requested = False
        state.save_job(job, JobStatus.REJECTED)  # Instagram only posts what's still uploaded
        shutil.rmtree(config.output_dir / job.id, ignore_errors=True)
        done += 1
        if problems:
            text = f"⚠️ “{title}” is cancelled here, but it's still scheduled:\n" + "\n".join(
                f"• {problem}" for problem in problems
            )
        else:
            text = f"🗑 Cancelled. “{title}” won't go live anywhere."
        try:
            bot.send_message(text)
        except AutopilotError as exc:
            for_job(log, job.id).warning("Could not send the cancel notice: %s", exc)
    return done


def upload_due(config: Config, state: State, bot: Telegram, dry_run: bool = False) -> int:
    """Upload every approved video into the next open slot. Returns how many went out."""
    now = now_utc()
    if not dry_run:
        cancel_requested(config, state, bot)  # even when paused
    mark_published(state, now)
    approved = state.with_status(JobStatus.APPROVED)
    if not approved:
        return 0
    if state.bot.paused:
        log.info("Paused; %d approved videos are waiting", len(approved))
        return 0
    mode = upload_mode()
    blocked = state.bot.uploads_blocked_until
    if mode == "api" and blocked and now < blocked:
        log.info("YouTube quota is used up until %s", blocked.isoformat())
        return 0

    api, done = None, 0
    for job in approved:
        logger = for_job(log, job.id)
        try:
            slot = publish_time(job, config, state, now)
            if dry_run:
                logger.info("Dry run: would upload (%s) for %s", mode, slot.isoformat())
                continue
            video = locate_video(job, config)
            if mode == "api":
                api = api or youtube.data_api()
                body = build_body(job, config, slot)
                job.youtube.video_id = upload_video(api, video, body, job.id)
            else:
                _send_for_manual_upload(job, video, slot, config, bot)
        except QuotaExceeded as exc:
            logger.warning("%s; trying again after the reset", exc)
            state.bot.uploads_blocked_until = next_quota_reset(now)
            state.save_bot()
            break
        except AutopilotError as exc:
            logger.error("Upload failed: %s", exc)
            record_failure(job, exc, state, bot)
            continue
        job.youtube.publish_at, job.youtube.uploaded_at = slot, now_utc()
        job.attempts, job.error = 0, None
        state.save_job(job, JobStatus.UPLOADED)
        done += 1
        if not meta.platforms(config):  # otherwise Instagram still needs the file at publish time
            shutil.rmtree(config.output_dir / job.id, ignore_errors=True)
        if mode == "api":
            when = local_label(slot, config.channel.schedule)
            try:
                bot.send_message(
                    f"🚀 Uploaded, going live {when}\nhttps://youtube.com/shorts/{job.youtube.video_id}",
                    [[("🗑 Cancel", f"cancel:{job.id}")]],
                )
            except AutopilotError as exc:  # the upload itself is already done and saved
                logger.warning("Could not send the upload notice: %s", exc)
            add_to_playlist(job, config, state, bot)
    return done
