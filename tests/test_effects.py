import numpy as np
import pytest
import soundfile

from autopilot.effects import (
    SNAP,
    SOUNDS,
    ZOOM,
    plan_sounds,
    snap_times,
    snap_zoom,
    write_sounds,
    zoom_at,
)
from autopilot.models import Word


def test_snap_zooms_land_on_words_and_leave_room():
    words = [Word(word="w", start=10 + i * 0.4, end=10.3 + i * 0.4) for i in range(20)]
    times = snap_times(words, 10, 16.6)
    assert len(times) == 2 and times == sorted(times)
    assert all(any(abs(10 + t - w.start) < 0.01 for w in words) for t in times)
    assert snap_times(words, 10, 12) == []  # short scenes change soon enough


@pytest.mark.parametrize("opening", [False, True])
def test_zoom_goes_in_and_back_out(opening):
    times = [1.0, 3.0]

    def zoom(seconds):
        names = {"min": min, "max": max, "pow": pow, "on": seconds * 30}
        return eval(snap_zoom(times, 30, opening), {"__builtins__": {}}, names)

    assert zoom(0) == pytest.approx(1.2 if opening else 1)
    assert zoom(1 + SNAP) == pytest.approx(1 + ZOOM) and zoom(3.5) == pytest.approx(1)
    for at in (0.9, 1.05, 2, 3.06, 4):  # drawings use the same zoom as a number
        assert zoom_at(at, times) == pytest.approx(zoom(at))


def test_sounds_follow_the_cuts(tmp_path):
    kinds, cuts = ["drawing", "graphic", "clip", "lines"], [0, 3, 6, 9, 12]
    sounds = plan_sounds(kinds, cuts, [6.5])
    names = [name for _, name in sounds]
    assert names == ["hit", "pop", "whoosh", "riser", "scratch", "thump"]
    assert dict((name, at) for at, name in sounds)["riser"] == pytest.approx(8.1)
    assert sounds[-1] == (6.5, "thump")
    track, rate = soundfile.read(write_sounds(sounds, 12, tmp_path / "fx.wav"))
    assert len(track) / rate == pytest.approx(12, abs=0.01)
    assert 0.3 < np.abs(track).max() <= 1 and np.abs(track[10 * rate :]).max() == 0


@pytest.mark.parametrize("name", SOUNDS)
def test_a_sound_at_the_very_end_is_cut_off(tmp_path, name):
    track, rate = soundfile.read(write_sounds([(1.95, name)], 2, tmp_path / "fx.wav"))
    assert len(track) == 2 * rate + 1 and np.isfinite(track).all()
