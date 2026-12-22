"""The AI voice with feeling, with its model and Whisper replaced."""

from types import SimpleNamespace

import numpy as np
import pytest
import soundfile

from autopilot import config as cfg
from autopilot import sealing
from autopilot.cli import CLIP_SECONDS, build_parser, cmd_voice_clip
from autopilot.config import WhisperSettings
from autopilot.errors import AutopilotError, ConfigError
from autopilot.models import Word
from autopilot.voice import chatterbox_tts as module
from autopilot.voice.base import VoiceTrack
from autopilot.voice.chatterbox_tts import KEEP, ChatterboxVoice, clarity, trim
from autopilot.voice.kokoro_tts import SCENE_PAUSE

RATE = 24000
LINE = "She flipped the on-off switch."
SIX = "Nobody noticed the first transfer today."
SEVEN = "By then the money was already gone."


def tone(seconds: float, level: float = 0.5) -> np.ndarray:
    t = np.arange(int(RATE * seconds)) / RATE
    return (level * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


def level(path) -> float:
    audio, _ = soundfile.read(str(path))
    return round(float(np.abs(audio).max()), 2)


class FakeKokoro:
    def __init__(self, voice="am_michael", cache_dir=None, speed=1.0):
        self.voice, self.speed, self.read = voice, speed, []

    def synthesize(self, segments, dest, job_id=None):
        self.read.append(segments)
        dest.parent.mkdir(parents=True, exist_ok=True)
        soundfile.write(str(dest), tone(1.0, 0.1), RATE)
        return VoiceTrack(dest, 1.0)


@pytest.fixture
def voice(tmp_path):
    voice = ChatterboxVoice(FakeKokoro(speed=1.2), tmp_path)
    voice._engine = SimpleNamespace(sr=RATE)  # loading the real one takes minutes
    return voice


@pytest.fixture
def takes(voice, monkeypatch):
    """Each take is a little louder, and Whisper hears `slurs[take]` words wrong."""
    said, slurs = [], {}

    def say(text, job_id, take):
        said.append(take)
        return tone(1.0, 0.2 + 0.1 * take)

    def hear(path, settings, cache_dir, job_id=None):
        take = round(level(path) * 10) - 2
        words = LINE.split()
        for i in range(slurs.get(take, 0)):
            words[i + 1] = "quit"
        return [Word(word=w, start=0, end=0) for w in words]

    voice.whisper = WhisperSettings()
    voice._say = say
    monkeypatch.setattr(module, "transcribe", hear)
    return SimpleNamespace(said=said, slurs=slurs)


def test_each_line_is_read_and_the_lines_are_joined(voice, tmp_path):
    said = []
    voice._say = lambda text, job_id, take: said.append(text) or tone(1.0)
    track = voice.synthesize(["First line.", "🔥", "Second line."], tmp_path / "v.wav", "job1")
    assert said == ["First line.", "Second line."]  # nothing to say in an emoji
    audio, rate = soundfile.read(str(track.path))
    assert rate == RATE and len(audio) == int(RATE * (2 + SCENE_PAUSE))
    assert track.duration == pytest.approx(2 + SCENE_PAUSE) and not voice.kokoro.read


def test_a_clear_line_is_read_once(voice, takes, tmp_path):
    voice.synthesize([LINE], tmp_path / "v.wav", "job1")
    assert takes.said == [0]


def test_an_unclear_line_is_read_again_and_the_clearer_take_kept(voice, takes, tmp_path):
    takes.slurs[0] = 1  # "flipped" came out as "quit"
    track = voice.synthesize([LINE], tmp_path / "v.wav", "job1")
    assert takes.said == [0, 1] and level(track.path) == 0.3


def test_of_two_unclear_takes_the_clearer_is_kept(voice, takes, tmp_path):
    takes.slurs.update({0: 1, 1: 2})
    track = voice.synthesize([LINE], tmp_path / "v.wav", "job1")
    assert takes.said == [0, 1] and level(track.path) == 0.2


@pytest.mark.parametrize(
    ("heard", "score"),
    [
        ("She flipped the on -off switch.", 1),  # a hyphen is a space
        ("She quit the on-off switch.", 0.8),
        ("She flipped the switch.", 0.6),  # skipped words count
        ("Martha and Zylo X sent $25.", 1),  # names and numbers don't
    ],
)
def test_clarity_counts_the_ordinary_words_heard(heard, score):
    line = LINE if heard.startswith("She") else "Marta and ZyloX sent $25."
    assert clarity(line, heard) == pytest.approx(score)


def test_a_loud_line_is_turned_down(voice, tmp_path):
    voice._say = lambda text, job_id, take: tone(1.0, 1.6)
    track = voice.synthesize(["Loud."], tmp_path / "v.wav")
    assert level(track.path) == 0.99


def test_kokoro_reads_when_it_fails_and_for_the_rest_of_the_run(voice, tmp_path):
    calls = []

    def fail(text, job_id, take):
        calls.append(text)
        raise RuntimeError("not enough memory")

    voice._say = fail
    track = voice.synthesize(["One.", "Two."], tmp_path / "a.wav", "job1")
    assert track.duration == 1.0 and voice.failed == "not enough memory"
    voice.synthesize(["Three."], tmp_path / "b.wav", "job2")
    assert calls == ["One."] and voice.kokoro.read == [["One.", "Two."], ["Three."]]


def test_a_script_with_nothing_to_say_is_an_error(voice, tmp_path):
    with pytest.raises(AutopilotError, match="nothing to say"):
        voice.synthesize(["", "🔥"], tmp_path / "v.wav")


def test_trim_keeps_a_little_of_the_silence_around_a_line():
    silence = np.zeros(RATE, np.float32)
    audio = np.concatenate([silence, tone(0.5), silence])
    assert len(trim(audio, RATE)) == pytest.approx(RATE * (0.5 + 2 * KEEP), abs=RATE * 0.002)
    assert len(trim(silence, RATE)) == RATE  # nothing to keep: left as it is


def test_the_voice_it_copies_is_kokoro_at_its_own_pace(voice, tmp_path, monkeypatch):
    pyloudnorm = pytest.importorskip("pyloudnorm")  # installed with Chatterbox
    made = []

    class Kokoro(FakeKokoro):
        def __init__(self, *args):
            super().__init__(*args)
            made.append(self)

    monkeypatch.setattr(module, "KokoroVoice", Kokoro)
    path = voice.reference()
    assert path.name == "reference-am_michael.wav" and made[0].speed == 1.0
    assert made[0].read == [module.REFERENCE]
    audio, rate = soundfile.read(str(path), dtype="float32")
    loudness = pyloudnorm.Meter(rate).integrated_loudness(audio)
    assert loudness == pytest.approx(module.REFERENCE_LUFS, abs=0.5)
    assert voice.reference() == path and len(made) == 1  # made once, then kept


# In your own voice


@pytest.fixture
def mine(tmp_path):
    """Speaking in my own voice, from a clip I recorded."""
    clip = tmp_path / "assets" / "voice" / "clip.wav"
    clip.parent.mkdir(parents=True)
    soundfile.write(str(clip), tone(8.0, 0.3), RATE)
    voice = ChatterboxVoice(FakeKokoro(speed=1.2), tmp_path / "cache", clip=clip)
    voice._engine = SimpleNamespace(sr=RATE)
    return voice


def test_my_clip_is_copied_from_beside_it_never_from_the_cache(mine):
    pyloudnorm = pytest.importorskip("pyloudnorm")
    path = mine.reference()
    # The Actions cache of a public repo can be read by others.
    assert path == mine.clip.with_name("reference.wav") and mine.cache_dir not in path.parents
    audio, rate = soundfile.read(str(path), dtype="float32")
    loudness = pyloudnorm.Meter(rate).integrated_loudness(audio)
    assert loudness == pytest.approx(module.REFERENCE_LUFS, abs=0.5) and not mine.kokoro.read


@pytest.mark.parametrize(
    ("seconds", "paced"),
    [
        (2.7, 5.0),  # 13 words at voice_speed 1.2 take 5 seconds, pauses included
        (4.0, 8.1 / 1.25),  # sped up by a quarter at most
        (2.0, 4.1 / 0.85),  # slowed down by 15% at most
        (2.5, 5.1),  # 2% off: left alone
    ],
)
def test_my_voice_is_brought_to_the_pace_of_the_scripts(mine, tmp_path, seconds, paced):
    mine._say = lambda text, job_id, take: tone(seconds)
    track = mine.synthesize([SIX, SEVEN], tmp_path / "v.wav", "job1")
    assert track.duration == pytest.approx(paced, abs=0.03)
    assert soundfile.info(str(track.path)).duration == pytest.approx(track.duration)
    assert [path.name for path in tmp_path.glob("*.wav")] == ["v.wav"]


def test_my_voice_never_hands_over_to_another(mine, tmp_path):
    calls = []

    def fail(text, job_id, take):
        calls.append(text)
        raise RuntimeError("not enough memory")

    mine._say = fail
    assert mine.owner and mine.backup is None
    for name in ("a", "b"):
        with pytest.raises(AutopilotError, match="Your voice couldn't be made: not enough memory"):
            mine.synthesize(["One.", "Two."], tmp_path / f"{name}.wav", "job1")
    assert calls == ["One."] and not mine.kokoro.read  # and it doesn't try again this run
    mine.clip.unlink()
    assert not mine.owner and mine.backup is mine.kokoro


def test_a_video_read_again_gets_new_takes(mine, tmp_path, monkeypatch):
    takes = []
    mine._say = lambda text, job_id, take: takes.append(take) or tone(1.0)
    monkeypatch.setattr(mine, "_pace", lambda path, words, duration, job_id: duration)
    for job_id in ("job1", "job1", "job2"):
        mine.synthesize(["One."], tmp_path / f"{job_id}.wav", job_id)
    assert takes == [0, 2, 0]


def test_my_recording_becomes_the_clip_and_can_be_turned_off(tmp_path, monkeypatch):
    monkeypatch.setattr(cfg, "ROOT", tmp_path)
    monkeypatch.setenv("AUTOPILOT_KEY", sealing.new_key())
    recording, rate = tmp_path / "me.wav", 48000
    t = np.arange(rate * 20) / rate
    stereo = np.column_stack([0.3 * np.sin(2 * np.pi * 220 * t)] * 2)
    soundfile.write(str(recording), stereo, rate)

    def run(*args):
        return cmd_voice_clip(build_parser().parse_args(["voice-clip", *args]))

    assert run(str(recording)) == 0
    clip, sealed = tmp_path / cfg.VOICE_CLIP, sealing.sealed_clip(tmp_path)
    info = soundfile.info(str(clip))
    assert (info.samplerate, info.channels) == (24000, 1)
    assert info.duration == pytest.approx(CLIP_SECONDS, abs=0.05)
    assert sealing.decrypt(sealed.read_bytes()) == clip.read_bytes()
    assert run("--off") == 0 and not clip.exists() and not sealed.exists()
    soundfile.write(str(recording), stereo[: rate * 3], rate)
    with pytest.raises(ConfigError, match="Record 10 to 15 seconds"):
        run(str(recording))
    assert not clip.exists() and not sealed.exists()
