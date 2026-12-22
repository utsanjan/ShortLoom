"""Share finished videos as Reels on Instagram and a Facebook Page, through Meta's Graph API.

One Page access token covers both: it posts to the Page, and to the Instagram professional
account linked to it ("Instagram API with Facebook Login"). Facebook Reels are scheduled for
the same time as the YouTube video. Instagram can't schedule, so its Reel is published once
that time has come. Once a Reel is live, a teaser goes to the story (`teaser.py`) and a question
is posted under it.
"""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from autopilot.config import Config, env
from autopilot.cover import make_cover
from autopilot.errors import AutopilotError, ProviderError
from autopilot.models import JobStatus, SocialPost, VideoJob, now_utc
from autopilot.render import THUMBNAIL_AT
from autopilot.teaser import make_teaser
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

STORY_WINDOW = timedelta(hours=12)  # a teaser for an older Reel isn't worth a story
IG_METRICS = (
    "views", "reach", "saved", "shares", "likes", "comments", "ig_reels_avg_watch_time",
    "reels_skip_rate",
)  # fmt: skip
# What each feature needs on top of the permissions for posting Reels
NEEDS = {
    "instagram_comment": "instagram_manage_comments",
    "facebook_comment": "pages_manage_engagement",
    "instagram_insights": "instagram_manage_insights",
}
NEW_TOKEN = (
    "Make a new token with scripts/get_meta_token.py, which lists the permissions, and save "
    "META_PAGE_TOKEN in your GitHub secrets again."
)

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


def lacks_permission(exc: Exception) -> bool:
    """Meta's answer when the token wasn't given the permission an action needs."""
    return bool(re.search(r'"code":\s*(?:3|10|200)\b|\(#(?:3|10|200)\)|permission', str(exc), re.I))


def tell_once(state: Any, bot: Any, key: str, text: str) -> None:
    """Tell me about a problem the first time only, so a daily task doesn't repeat it daily."""
    if key in state.bot.told:
        return
    state.bot.told.append(key)
    state.save_bot()
    if bot:
        try:
            bot.send_message(text)
        except AutopilotError as exc:
            log.warning("Could not send the notice: %s", exc)


def insights_refused(state: Any, bot: Any) -> None:
    """Tell me once that the token can't read Instagram's numbers."""
    tell_once(
        state, bot, "instagram_insights_permission", "📊 To learn from Instagram too, your Meta "
        f"token needs the {NEEDS['instagram_insights']} permission. {NEW_TOKEN}",
    )  # fmt: skip


def solved(state: Any, *keys: str) -> None:
    """Something that failed works again, so I'll hear if it breaks once more."""
    if any(key in state.bot.told for key in keys):
        state.bot.told = [key for key in state.bot.told if key not in keys]
        state.save_bot()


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
    video: Path,
    text: str,
    job_id: str | None,
    sleep: Any = time.sleep,
    feed: bool = True,
    cover: dict | None = None,
) -> SocialPost:
    """With `feed` off, the Reel goes to the Reels tab only, not the grid or followers' feeds.
    `cover` is {"cover_url": ...} or {"thumb_offset": milliseconds}."""
    fields = {"media_type": "REELS", "caption": text, "share_to_feed": feed, **(cover or {})}
    media = _publish_instagram(video, fields, job_id, sleep)
    link = _graph("GET", media, job_id, params={"fields": "permalink"}).get("permalink", "")
    return SocialPost(id=str(media), url=link, posted_at=now_utc(), live_at=now_utc())


def post_instagram_story(video: Path, job_id: str | None, sleep: Any = time.sleep) -> SocialPost:
    """Meta's docs say only Business accounts can post stories through the API."""
    media = _publish_instagram(video, {"media_type": "STORIES"}, job_id, sleep)
    return SocialPost(id=str(media), posted_at=now_utc(), live_at=now_utc())


def post_facebook_story(video: Path, job_id: str | None) -> SocialPost:
    page = env("META_PAGE_ID")
    start = _graph("POST", f"{page}/video_stories", job_id, json={"upload_phase": "start"})
    video_id = start["video_id"]
    url = start.get("upload_url") or f"{RUPLOAD}/video-upload/{VERSION}/{video_id}"
    _upload(url, video, job_id)
    finish = {"upload_phase": "finish", "video_id": video_id}
    answer = _graph("POST", f"{page}/video_stories", job_id, json=finish)
    return SocialPost(
        id=str(answer.get("post_id") or video_id), posted_at=now_utc(), live_at=now_utc()
    )


def host_cover(cover: Path, job_id: str | None) -> tuple[str, str]:
    """Instagram takes a cover only from a public link. An unpublished Page photo gets one on
    Meta's own servers, and never shows on the Page. Returns the photo's id and its link."""
    page = env("META_PAGE_ID")
    with cover.open("rb") as handle:
        photo = _graph(
            "POST",
            f"{page}/photos",
            job_id,
            data={"published": "false"},
            files={"source": (cover.name, handle, "image/jpeg")},
        )["id"]
    images = _graph("GET", str(photo), job_id, params={"fields": "images"}).get("images") or []
    if not images:
        raise ProviderError("Meta gave the cover no link")
    return str(photo), max(images, key=lambda image: image.get("width", 0))["source"]


def _cover(job: VideoJob, video: Path, config: Config) -> tuple[dict, str | None]:
    """The designed cover, or else the moment the hook is on screen."""
    try:
        photo, url = host_cover(make_cover(job, video, config), job.id)
        return {"cover_url": url}, photo
    except (AutopilotError, OSError) as exc:
        for_job(log, job.id).warning("No designed cover (%s); using the hook", exc)
        return {"thumb_offset": round((job.thumbnail_frame_s or THUMBNAIL_AT) * 1000)}, None


def cover_due(job: VideoJob, now: datetime) -> bool:
    """A Facebook Reel, scheduled or live this past week, still without the designed cover."""
    post = job.social.get("facebook")
    if not (post and post.id) or post.cover_set or post.cover_attempts >= MAX_ATTEMPTS:
        return False
    return bool(job.youtube.publish_at and now <= job.youtube.publish_at + timedelta(days=7))


def _facebook_cover(job: VideoJob, config: Config, state: Any, bot: Any, locate: Any) -> None:
    """Make the cover the Reel's thumbnail. It works on scheduled Reels too."""
    post = job.social["facebook"]
    try:
        cover = make_cover(job, locate(job, config), config)
        with cover.open("rb") as handle:
            _graph(
                "POST",
                f"{post.id}/thumbnails",
                job.id,
                data={"is_preferred": "true"},
                files={"source": (cover.name, handle, "image/jpeg")},
            )
    except (AutopilotError, OSError) as exc:
        for_job(log, job.id).warning("Facebook cover failed: %s", exc)
        post.cover_attempts += 1
        state.save_job(job)
        if post.cover_attempts >= MAX_ATTEMPTS:
            tell_once(state, bot, "facebook_cover", f"⚠️ Facebook didn't take the cover: {exc}")
        return
    post.cover_set = True
    state.save_job(job)
    solved(state, "facebook_cover")


def post_comment(object_id: str, text: str, job_id: str | None) -> str:
    """A comment from the account itself, under an Instagram Reel or a Facebook video."""
    return str(_graph("POST", f"{object_id}/comments", job_id, params={"message": text})["id"])


def instagram_insights(media_id: str, job_id: str | None = None) -> dict[str, float]:
    """A Reel's views, reach, saves, shares, likes, comments, average watch time in milliseconds,
    and the share of plays swiped away in the first seconds (`reels_skip_rate`)."""
    answer = _graph("GET", f"{media_id}/insights", job_id, params={"metric": ",".join(IG_METRICS)})
    found: dict[str, float] = {}
    for item in answer.get("data", []):
        values = item.get("values") or [item.get("total_value") or {}]
        value = values[0].get("value") if values else None
        if isinstance(value, int | float):
            found[item.get("name", "")] = float(value)
    return found


def facebook_numbers(video_id: str, job_id: str | None = None) -> dict[str, float]:
    """A Facebook Reel's public views, likes and comments. Its insights would need the
    read_insights permission; these counts don't."""
    fields = "views,likes.summary(true).limit(0),comments.summary(true).limit(0)"
    answer = _graph("GET", video_id, job_id, params={"fields": fields})

    def total(name: str) -> float:
        return float(((answer.get(name) or {}).get("summary") or {}).get("total_count") or 0)

    return {"views": float(answer.get("views") or 0), "likes": total("likes"),
            "comments": total("comments")}  # fmt: skip


def _publish_instagram(video: Path, fields: dict, job_id: str | None, sleep: Any) -> str:
    """Upload a video to a new container, wait until Instagram has processed it, publish it."""
    account = env("META_IG_USER_ID")
    container = _graph(
        "POST", f"{account}/media", job_id, json={**fields, "upload_type": "resumable"}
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
    return str(
        _graph("POST", f"{account}/media_publish", job_id, json={"creation_id": container})["id"]
    )


def delete_post(post_id: str, job_id: str | None) -> None:
    """Take down a post, such as a Facebook Reel that is scheduled but not live yet."""
    _graph("DELETE", post_id, job_id)


def _forget(photo: str, job_id: str | None) -> None:
    """Delete the unpublished photo that hosted a cover. Instagram has its own copy by then."""
    try:
        delete_post(photo, job_id)
    except AutopilotError as exc:
        for_job(log, job_id).warning("Couldn't delete the cover photo: %s", exc)


def due(job: VideoJob, platform: Platform, now: datetime) -> bool:
    """Facebook goes up as soon as the video is approved and scheduled, Instagram when it's time."""
    post = job.social.get(platform)
    if post and (post.id or post.attempts >= MAX_ATTEMPTS):
        return False
    when = job.youtube.publish_at
    if when is None or now > when + GIVE_UP_AFTER:
        return False
    return platform == "facebook" or now >= when


def story_due(job: VideoJob, platform: Platform, now: datetime) -> bool:
    """The teaser goes up once the Reel is live, so the profile has the Reel it points to."""
    reel, story = job.social.get(platform), job.social.get(f"{platform}_story")
    if not (reel and reel.id and reel.live_at):
        return False
    if not reel.live_at <= now <= reel.live_at + STORY_WINDOW:
        return False
    return not (story and (story.id or story.attempts >= MAX_ATTEMPTS))


def comment_due(job: VideoJob, platform: Platform, now: datetime) -> bool:
    post = job.social.get(platform)
    if not (job.metadata and job.metadata.comment and post and post.id and post.live_at):
        return False
    if post.comment_id or post.comment_attempts >= MAX_ATTEMPTS:
        return False
    return post.live_at <= now <= post.live_at + GIVE_UP_AFTER


def _share_story(
    job: VideoJob, platform: Platform, config: Config, state: Any, bot: Any, locate: Any
) -> bool:
    key = f"{platform}_story"
    story = job.social.setdefault(key, SocialPost())
    try:
        teaser = make_teaser(job, locate(job, config), config)
        job.social[key] = (
            post_facebook_story(teaser, job.id)
            if platform == "facebook"
            else post_instagram_story(teaser, job.id)
        )
    except AutopilotError as exc:
        # A known refusal, like stories on an Instagram Creator account, isn't tried again.
        story.attempts = MAX_ATTEMPTS if key in state.bot.told else story.attempts + 1
        story.error = str(exc)[:300]
        for_job(log, job.id).error("%s story failed: %s", platform, exc)
        state.save_job(job)
        if story.attempts >= MAX_ATTEMPTS:
            hint = (
                " Meta's docs say only Business accounts can post stories through the API, so a "
                "Creator account can't. Switch the account type in Instagram's settings to turn "
                "this on, or set share.stories to false."
                if platform == "instagram"
                else ""
            )
            tell_once(
                state, bot, key, f"⚠️ Couldn't put the teaser in your {platform.title()} "
                f"story: {story.error}.{hint} I'll keep trying with new videos, without telling "
                "you again.",
            )  # fmt: skip
        return False
    state.save_job(job)
    solved(state, key)
    if bot:
        try:
            bot.send_message(f"{'📘' if platform == 'facebook' else '📸'} Teaser in your "
                             f"{platform.title()} story, pointing to the Reel")  # fmt: skip
        except AutopilotError as exc:
            for_job(log, job.id).warning("Could not send the notice: %s", exc)
    return True


def _comment(job: VideoJob, platform: Platform, state: Any, bot: Any) -> None:
    assert job.metadata
    post, key = job.social[platform], f"{platform}_comment"
    try:
        assert post.id
        post.comment_id = post_comment(post.id, job.metadata.comment, job.id)
    except AutopilotError as exc:
        for_job(log, job.id).warning("%s comment failed: %s", platform, exc)
        if lacks_permission(exc):
            post.comment_attempts = MAX_ATTEMPTS
            tell_once(
                state, bot, f"{key}_permission", f"💬 To post a question under each "
                f"{platform.title()} Reel, your Meta token needs the {NEEDS[key]} permission. "
                f"{NEW_TOKEN}",
            )  # fmt: skip
        else:
            post.comment_attempts += 1
            if post.comment_attempts >= MAX_ATTEMPTS:
                tell_once(state, bot, key, f"⚠️ Couldn't comment on {platform.title()}: {exc}")
        state.save_job(job)
        return
    state.save_job(job)
    solved(state, key, f"{key}_permission")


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
                if platform == "facebook":
                    job.social[platform] = post_facebook(
                        video, text, job.youtube.publish_at, job.id
                    )
                else:
                    cover, photo = _cover(job, video, config)
                    try:
                        job.social[platform] = post_instagram(
                            video, text, job.id, feed=config.settings.share.instagram_feed,
                            cover=cover,
                        )  # fmt: skip
                    finally:
                        if photo:
                            _forget(photo, job.id)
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
        share = config.settings.share
        if "facebook" in names and cover_due(job, now):
            _facebook_cover(job, config, state, bot, locate)
        for platform in names:
            if share.stories and story_due(job, platform, now):
                done += _share_story(job, platform, config, state, bot, locate)
            if share.comments and comment_due(job, platform, now):
                _comment(job, platform, state, bot)
    return done


def check() -> str:
    """Names the Page and the Instagram account the keys reach."""
    page = _graph("GET", env("META_PAGE_ID"), None, params={"fields": "name"})
    parts = [f"Page “{page.get('name')}”"]
    if account := env("META_IG_USER_ID"):
        info = _graph("GET", account, None, params={"fields": "username"})
        parts.append(f"Instagram @{info.get('username')}")
    return ", ".join(parts)
