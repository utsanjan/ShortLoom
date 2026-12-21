import pytest

from autopilot.models import JobStatus
from autopilot.variety import RECENT_VIDEOS, recent_drawings, same_idea


@pytest.mark.parametrize(
    ("first", "second", "same"),
    [
        ("a hooded figure at a laptop", "a hooded hacker typing on a laptop", True),
        ("a giant padlock snapping open", "a padlock cracking open", True),
        ("a padlock", "padlocks", True),
        ("a crow flying off with a bank note", "a bank hanging from puppet strings", False),
        ("a hand turning a giant key in a lock", "a key sliding into a glowing lock", False),
        ("a black silhouette in the shadow", "a giant red silhouette behind a door", False),
        ("", "a padlock", False),
    ],
)
def test_same_idea(first, second, same):
    assert same_idea(first, second) is same


def test_recent_drawings_are_what_viewers_saw(make_job):
    shown = make_job(JobStatus.UPLOADED, drawings=["a crow with a key"])
    make_job(JobStatus.REJECTED, drawings=["a sinking ship"])  # nobody saw it
    older = make_job(JobStatus.PUBLISHED, illustrations=1)  # from before drawings were kept
    older.script.lines[0].visual = "a cloud squeezed by a clamp"
    jobs = [shown, older]
    drawn = recent_drawings(jobs, "new")
    assert drawn == ["a crow with a key", "a cloud squeezed by a clamp"]
    assert recent_drawings(jobs, shown.id) == ["a cloud squeezed by a clamp"]  # not itself


def test_only_the_last_videos_count(make_job):
    jobs = [make_job(JobStatus.PUBLISHED, drawings=[f"subject {n}"]) for n in range(15)]
    drawn = recent_drawings(jobs, "new")
    assert len(drawn) == RECENT_VIDEOS and drawn[-1] == "subject 14"
