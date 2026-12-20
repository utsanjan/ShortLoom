import math

import numpy as np
import pytest

from autopilot import broll
from autopilot.models import Graphic, JobStatus, Scene
from autopilot.motion import (
    DETAIL,
    HOME,
    MIDDLE,
    MOTIONS,
    Stage,
    choose_motions,
    motion_frames,
    place,
)


def scene(motion: str = "", graphic: Graphic | None = None) -> Scene:
    return Scene(text="a", broll_query="a", motion=motion, graphic=graphic)


@pytest.mark.parametrize("name", MOTIONS)
def test_a_motion_stays_in_the_middle_of_the_frame(name):
    for seconds in (1.2, 5.0):  # short scenes squeeze the action
        for share in (0.15, 0.4, 0.6, 0.85):
            stage = Stage(seconds * share, seconds)
            x, y = place(MOTIONS[name][0](stage))
            assert 200 < x < 880 and MIDDLE - 250 < y < MIDDLE + 260
            for layer in (stage.white, stage.accent):
                if box := layer.getbbox():
                    left, top, right, bottom = (side / DETAIL for side in box)
                    assert top >= MIDDLE - 250 and bottom <= MIDDLE + 260
                    assert name == "speed" or (left >= 200 and right <= 880)


def test_nothing_but_the_dot_is_left_at_the_end():
    stage = Stage(3, 3)
    MOTIONS["clock"][0](stage)
    assert stage.white.getbbox() is None and stage.accent.getbbox() is None


def test_the_dot_carries_over_and_returns_for_the_replay():
    track = []
    frames = motion_frames("fill", 1, 15, "#19BC9C", start=(300, 900), end=HOME, track=track)
    last = None
    for frame in frames:
        assert frame.shape == (1920, 1080, 3)
        last = frame.reshape(-1, 3)
    assert len(track) == 15
    assert math.dist(track[0], (300, 900)) < 1 and math.dist(track[-1], HOME) < 12
    flat = last.astype(int)  # black, white and the accent are the only colors
    tint = np.array((25, 188, 156))
    share = flat[:, 1] / 188
    grey = np.abs(flat - flat[:, :1]).max(axis=1) <= 2
    accent = np.abs(flat - share[:, None] * tint).max(axis=1) <= 3
    assert (grey | accent).mean() > 0.999


def test_the_opening_dot_waits_below_the_hook():
    track = []
    list(motion_frames("orbit", 2.4, 5, "#19BC9C", hook_until=1.6, track=track))
    assert all(math.dist(at, HOME) < 12 for at in track[:8]) and track[-1][1] < MIDDLE + 260


def test_missing_and_repeated_motions_are_replaced():
    chosen = choose_motions([scene("lock"), scene("lock"), scene(), scene("orbit"), scene("x")])
    assert chosen[0] == "lock" and chosen[3] == "orbit"
    assert len(set(chosen)) == 5 and set(chosen) <= set(MOTIONS)


def test_without_any_keys_the_dot_leads_through_the_whole_video(studio, make_job, monkeypatch):
    monkeypatch.delenv("COVERR_API_KEY")
    monkeypatch.setattr(broll, "enabled", lambda: False)
    job = make_job(JobStatus.VOICED)
    job.script.lines[2].graphic = Graphic(kind="number", value="5 GB", title="Free limit")
    assert studio.shoot(job) == ["lines", "lines", "graphic", "lines", "lines", "lines"]
    assert studio.searched == studio.drawn == []
    first, second, third = studio.motions[:3]
    assert first == (None, None, True) and second == ((1.0, 0.0), None, False)
    assert third == (None, None, False)  # it can't carry over a graphic
    assert studio.motions[-1][1] == HOME
