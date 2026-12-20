import numpy as np
import pytest
import soundfile

from autopilot.captions import caption_events
from autopilot.effects import (
    CUT,
    SNAP,
    SOUNDS,
    TRANSITIONS,
    plan_sounds,
    plan_transitions,
    snap_times,
    snap_zoom,
    write_sounds,
)
from autopilot.models import Graphic, Scene, Word


def scenes(count=8, graphics=(3,)):
    graphic = Graphic(kind="number", title="t", value="5 GB")
    return [
        Scene(text="x", broll_query="x", graphic=graphic if i in graphics else None)
        for i in range(count)
    ]


def test_transitions_vary_between_plain_cuts():
    plan = plan_transitions(scenes(), "punchy", "job1")
    assert len(plan) == 7 and plan == plan_transitions(scenes(), "punchy", "job1")
    assert [t.animated for t in plan] == [False, True, True, True, False, True, False]
    animated = [t.kind for t in plan if t.animated]
    assert len(set(animated)) == len(animated) and set(animated) <= set(TRANSITIONS["punchy"])
    assert plan_transitions(scenes(), "cut", "job1") == [CUT] * 7
    assert {t.kind for t in plan_transitions(scenes(), "fade", "job1")} == {"fade"}


def test_snap_zooms_land_on_words_and_leave_room():
    words = [Word(word="w", start=10 + i * 0.4, end=10.3 + i * 0.4) for i in range(20)]
    times = snap_times(words, 10, 16.6)
    assert len(times) == 2 and times == sorted(times)
    assert all(any(abs(10 + t - w.start) < 0.01 for w in words) for t in times)
    assert snap_times(words, 10, 12) == []  # short scenes change soon enough


@pytest.mark.parametrize("opening", [False, True])
def test_zoom_goes_in_and_back_out(opening):
    def zoom(seconds):
        names = {"min": min, "max": max, "pow": pow, "on": seconds * 30}
        return eval(snap_zoom([1.0, 3.0], 30, opening), {"__builtins__": {}}, names)

    assert zoom(0) == pytest.approx(1.2 if opening else 1)
    assert zoom(0.9) == pytest.approx(1)
    assert zoom(1 + SNAP) == pytest.approx(1.16)
    assert zoom(3.5) == pytest.approx(1)


def test_sounds_follow_the_cuts(tmp_path):
    shown, cuts = scenes(4, graphics=(1,)), [0, 3, 6, 9, 12]
    sounds = plan_sounds(shown, cuts, plan_transitions(shown, "punchy", "a"))
    assert [name for _, name in sounds] == ["hit", "whoosh", "pop", "whoosh", "riser"]
    assert sounds[-1][0] == pytest.approx(8.1)
    track, rate = soundfile.read(write_sounds(sounds, 12, tmp_path / "fx.wav"))
    assert len(track) / rate == pytest.approx(12, abs=0.01)
    assert 0.3 < np.abs(track).max() <= 1 and np.abs(track[10 * rate :]).max() == 0


@pytest.mark.parametrize("name", SOUNDS)
def test_a_sound_at_the_very_end_is_cut_off(tmp_path, name):
    track, rate = soundfile.read(write_sounds([(1.95, name)], 2, tmp_path / "fx.wav"))
    assert len(track) == 2 * rate + 1 and np.isfinite(track).all()


def test_only_the_first_word_of_a_caption_pops_in():
    chunk = [Word(word="Two", start=0, end=0.4), Word(word="words", start=0.4, end=0.8)]
    first, second = caption_events([chunk], 1, "&H0000FF", len, 100)
    assert first[2].count("\\t(0,") == 2 and "\\t(0," not in second[2]
