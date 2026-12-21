"""Keep the drawings from repeating across videos. The look stays the same; the ideas change."""

from __future__ import annotations

from autopilot.models import JobStatus, VideoJob
from autopilot.utils.similarity import content_tokens

RECENT_VIDEOS = 10  # the next video draws nothing these already drew
# Words the drawing rules put into many subjects. Sharing them doesn't make two ideas the same.
COMMON = frozenset(
    content_tokens(
        "silhouette figure person man woman shadow shadowy giant huge large big small tiny "
        "black white red dark ink drawing behind masked into onto over under out off up down "
        "through around against while above below inside its"
    )
)
UNSEEN = (JobStatus.REJECTED, JobStatus.FAILED, JobStatus.REGENERATE)  # nobody saw their drawings


def idea(text: str) -> set[str]:
    """The words that make a drawing's subject what it is."""
    return set(content_tokens(text)) - COMMON


def same_idea(first: str, second: str) -> bool:
    """True when most of the shorter description is in the other one, such as "a hooded figure
    at a laptop" and "a hooded hacker typing on a laptop"."""
    one, two = idea(first), idea(second)
    if not one or not two:
        return False
    shared, shorter = len(one & two), min(len(one), len(two))
    return shared >= min(2, shorter) and shared >= 0.6 * shorter


def repeats(subject: str, earlier: list[str]) -> bool:
    return any(same_idea(subject, other) for other in earlier)


def recent_drawings(jobs: list[VideoJob], job_id: str) -> list[str]:
    """What the drawings of the last videos showed, oldest first."""
    earlier = [job for job in jobs if job.id != job_id and job.status not in UNSEEN]
    drawn: list[str] = []
    for job in earlier[-RECENT_VIDEOS:]:
        if job.drawings:
            drawn += job.drawings
        elif job.illustrations and job.script:  # made before drawings were recorded
            drawn += [scene.visual for scene in job.script.lines if scene.visual]
    return drawn
