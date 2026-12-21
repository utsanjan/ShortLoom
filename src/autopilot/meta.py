"""Share finished videos as Reels on Instagram and a Facebook Page, through Meta's Graph API.

One Page access token covers both: it posts to the Page, and to the Instagram professional
account linked to it ("Instagram API with Facebook Login"). Facebook Reels are scheduled for
the same time as the YouTube video. Instagram can't schedule, so its Reel is published once
that time has come.
"""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from autopilot.config import Config, env
from autopilot.errors import AutopilotError, ProviderError
from autopilot.models import JobStatus, SocialPost, VideoJob, now_utc
from autopilot.utils.logging import for_job
from autopilot.utils.retry import request

log = logging.getLogger(__name__)

VERSION = "v27.0"
GRAPH = f"https://graph.facebook.com/{VERSION}"
RUPLOAD = "https://rupload.facebook.com"
MAX_CAPTION = 2200  # Instagram's limit
SCHEDULE_AHEAD = timedelta(minutes=12)  # Facebook schedules only 10 minutes or more ahead
GIVE_UP_AFTER = timedelta(days=2)
MAX_ATTEMPTS = 3
POLL_SECONDS = 10
POLL_LIMIT = 60  # about ten minutes for Instagram to process a video
UPLOAD_TRIES = 2  # a refused upload is sent once more, into the same container
AFTER_REFUSAL = 18  # about three minutes to see whether a refused upload finished anyway

Platform = Literal["facebook", "instagram"]
PLATFORMS: tuple[Platform, ...] = ("facebook", "instagram")


def platforms(config: Config) -> list[Platform]:
    """The ones that are switched on and have their keys."""
    share = config.settings.share
    found: list[Platform] = []
    if env("META_PAGE_ID") and env("META_PAGE_TOKEN"):
        if share.facebook:
            found.append("facebook")
        if share.instagram and env("META_IG_USER_ID"):
            found.append("instagram")
    return found


def caption(job: VideoJob) -> str:
    assert job.metadata
    text = f"{job.metadata.title}\n\n{job.metadata.description}"
    if missing := [tag for tag in job.metadata.hashtags if tag not in text]:
        text += "\n\n" + " ".join(missing)
    text = re.sub(r"#shorts\b", "#reels", text, flags=re.IGNORECASE)
    return text if len(text) <= MAX_CAPTION else text[: MAX_CAPTION - 1] + "…"


def _token() -> str:
    return env("META_PAGE_TOKEN")


def _graph(method: str, path: str, job_id: str | None, **kwargs: Any) -> dict:
    response = request(
        method,
        f"{GRAPH}/{path}",
        what=f"Meta {path.rsplit('/', 1)[-1]}",
        job_id=job_id,
        headers={"Authorization": f"Bearer {_token()}"},
        **kwargs,
    )
    return response.json()


def _upload(url: str, video: Path, job_id: str | None) -> None:
    """Send the whole file to Meta's upload host."""
    data = video.read_bytes()
    response = request(
        "POST",
        url,
        what="Meta video upload",
        job_id=job_id,
        timeout=600,
        headers={
            "Authorization": f"OAuth {_token()}",
            "offset": "0",
            "file_size": str(len(data)),
            "Content-Type": "application/octet-stream",
        },
        data=data,
    )
    answer = response.json()
    if answer.get("success") is False or "debug_info" in answer:
        raise ProviderError(f"Meta video upload failed: {str(answer)[:300]}")


def post_facebook(video: Path, text: str, publish_at: datetime, job_id: str | None) -> SocialPost:
    page = env("META_PAGE_ID")
    video_id = _graph("POST", f"{page}/video_reels", job_id, json={"upload_phase": "start"})[
        "video_id"
    ]
    _upload(f"{RUPLOAD}/video-upload/{VERSION}/{video_id}", video, job_id)
    finish: dict[str, Any] = {
        "upload_phase": "finish",
        "video_id": video_id,
        "description": text,
        "video_state": "PUBLISHED",
    }
    if publish_at - now_utc() > SCHEDULE_AHEAD:
        finish |= {
            "video_state": "SCHEDULED",
            "scheduled_publish_time": int(publish_at.timestamp()),
        }
    _graph("POST", f"{page}/video_reels", job_id, params=finish)
    return SocialPost(
        id=str(video_id),
        url=f"https://www.facebook.com/reel/{video_id}",
        posted_at=now_utc(),
        live_at=max(publish_at, now_utc()),
    )


def _processed(container: str, job_id: str | None, sleep: Any, polls: int) -> dict:
    """Wait until Instagram is done with an upload, for at most `polls` checks."""
    status: dict = {}
    for _ in range(polls):
        status = _graph("GET", container, job_id, params={"fields": "status_code,status"})
        if status.get("status_code") in ("FINISHED", "ERROR", "EXPIRED"):
            break
        sleep(POLL_SECONDS)
    return status


def post_instagram(
    video: Path, text: str, job_id: str | None, sleep: Any = time.sleep, feed: bool = False
) -> SocialPost:
    """With `feed` off, the Reel goes to the Reels tab only, not the grid or followers' feeds."""
    account = env("META_IG_USER_ID")
    container = _graph(
        "POST",
        f"{account}/media",
        job_id,
        json={
            "media_type": "REELS",
            "upload_type": "resumable",
            "caption": text,
            "share_to_feed": feed,
        },
    )["id"]
    url = f"{RUPLOAD}/ig-api-upload/{VERSION}/{container}"
    refused: ProviderError | None = None
    status: dict = {}
    for _ in range(UPLOAD_TRIES):
        try:
            _upload(url, video, job_id)
            refused = None
        except ProviderError as exc:
            # The upload host gives up when processing a long video takes it more than about half
            # a minute, though the video often finishes anyway. So its status decides.
            for_job(log, job_id).warning("Instagram's upload host: %s", exc)
            refused = exc
        status = _processed(container, job_id, sleep, AFTER_REFUSAL if refused else POLL_LIMIT)
        if status.get("status_code") == "FINISHED" or not refused:
            break
    code = status.get("status_code")
    if code in ("ERROR", "EXPIRED"):
        raise ProviderError(f"Instagram couldn't process the video: {status.get('status')}")
    if code != "FINISHED":
        raise refused or ProviderError("Instagram took too long to process the video")
    media = _graph("POST", f"{account}/media_publish", job_id, json={"creation_id": container})[
        "id"
    ]
    link = _graph("GET", media, job_id, params={"fields": "permalink"}).get("permalink", "")
    return SocialPost(id=str(media), url=link, posted_at=now_utc(), live_at=now_utc())


def delete_post(post_id: str, job_id: str | None) -> None:
    """Take down a post, such as a Facebook Reel that is scheduled but not live yet."""
    _graph("DELETE", post_id, job_id)


def due(job: VideoJob, platform: Platform, now: datetime) -> bool:
    """Facebook goes up as soon as the video is approved and scheduled, Instagram when it's time."""
    post = job.social.get(platform)
    if post and (post.id or post.attempts >= MAX_ATTEMPTS):
        return False
    when = job.youtube.publish_at
    if when is None or now > when + GIVE_UP_AFTER:
        return False
    return platform == "facebook" or now >= when


def share_due(
    config: Config, state: Any, bot: Any, locate: Any, now: datetime | None = None
) -> int:
    """Post every scheduled video that's due on Instagram or Facebook. Returns how many posts."""
    now = now or now_utc()
    names = platforms(config)
    if not names or state.bot.paused:
        return 0
    done = 0
    for job in state.with_status(JobStatus.UPLOADED, JobStatus.PUBLISHED):
        logger = for_job(log, job.id)
        for platform in names:
            if not due(job, platform, now):
                continue
            post = job.social.setdefault(platform, SocialPost())
            try:
                video = locate(job, config)
                text = caption(job)
                assert job.youtube.publish_at
                job.social[platform] = (
                    post_facebook(video, text, job.youtube.publish_at, job.id)
                    if platform == "facebook"
                    else post_instagram(
                        video, text, job.id, feed=config.settings.share.instagram_feed
                    )
                )
            except AutopilotError as exc:
                post.attempts += 1
                post.error = str(exc)[:300]
                logger.error("%s post failed: %s", platform, exc)
                state.save_job(job)
                if post.attempts >= MAX_ATTEMPTS and bot:
                    bot.send_message(f"⚠️ Couldn't post to {platform.title()}: {post.error}")
                continue
            state.save_job(job)
            done += 1
            sent = job.social[platform]
            if bot:
                icon = "📘" if platform == "facebook" else "📸"
                when = "Scheduled" if sent.live_at and sent.live_at > now else "Posted"
                try:
                    bot.send_message(f"{icon} {when} on {platform.title()}\n{sent.url}")
                except AutopilotError as exc:
                    logger.warning("Could not send the notice: %s", exc)
    return done


def check() -> str:
    """Names the Page and the Instagram account the keys reach."""
    page = _graph("GET", env("META_PAGE_ID"), None, params={"fields": "name"})
    parts = [f"Page “{page.get('name')}”"]
    if account := env("META_IG_USER_ID"):
        info = _graph("GET", account, None, params={"fields": "username"})
        parts.append(f"Instagram @{info.get('username')}")
    return ", ".join(parts)
