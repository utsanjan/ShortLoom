"""AI voice with feeling: Chatterbox Turbo (MIT), on the CPU, in your own voice or in Kokoro's.

Kokoro reads every line with the same melody, which sounds flat over a whole video. Chatterbox
Turbo copies a voice from a short clip and tells the story instead: yours, from
assets/voice/clip.wav, or else the Kokoro voice. On two real scripts its pitch moved about 50%
more and its lines stopped sharing one melody, while naturalness, accuracy and pace stayed the
same. Now and then it slurs a word, so Whisper listens to each line and an unclear one is read
again, and a word still in doubt holds the video for the owner to hear first. It is much
slower, a few minutes a video on a GitHub runner, so only the workflow that
makes videos installs it (requirements-voice.txt). Without it, or when it fails, Kokoro speaks,
but never in place of your own voice: then the video waits for a later run.
"""

from __future__ import annotations

import hashlib
import logging
import re
import tempfile
from difflib import SequenceMatcher
from functools import cached_property
from pathlib import Path

import numpy as np

from autopilot.config import AudioSettings, WhisperSettings
from autopilot.errors import AutopilotError
from autopilot.models import Word
from autopilot.transcribe import _normalize, transcribe
from autopilot.utils.ffmpeg import run_ffmpeg
from autopilot.utils.logging import for_job, redact
from autopilot.voice.base import VoiceTrack
from autopilot.voice.kokoro_tts import SCENE_PAUSE, KokoroVoice, respell, speakable
from autopilot.voice.numbers import say_numbers

log = logging.getLogger(__name__)


class NullWatermarker:
    def apply_watermark(self, audio, *args, **kwargs):
        return audio


REPO = "ResembleAI/chatterbox-turbo"
REVISION = "749d1c1a46eb10492095d68fbcf55691ccf137cd"  # pinned, so the voice can't change by itself
# Turbo needs only these: the rest of the repository is 1 GB for the slower model.
FILES = (
    "t3_turbo_v1.safetensors",
    "s3gen_meanflow.safetensors",
    "ve.safetensors",
    "vocab.json",
    "merges.txt",
    "added_tokens.json",
    "special_tokens_map.json",
    "tokenizer_config.json",
)
# What Kokoro reads for Chatterbox to copy. Calm on purpose: the feeling comes from each script.
REFERENCE = [
    "Nobody noticed the first transfer.",
    "By the time anyone looked, the money was gone, and so was he.",
    "It took the police three years to find out how.",
]
REFERENCE_LUFS = -27  # the loudness Chatterbox expects of a clip it copies
QUIET_DB = -40  # below the loudest sample, the silence trimmed off both ends of each line
KEEP = 0.04  # seconds of that silence kept
TAKES = 3  # an unclear line is read again, up to this many times, and the clearest take kept
CLEAR = 1.0  # the share of a line's words that must come through
# Below this, Whisper is guessing: on real videos, words said wrong came out at 0.01 to 0.2,
# while words said well are mostly above 0.5.
SURE = 0.3
DASHES = re.compile(r"[\s\-‐‑–—]+")  # Whisper hears "on-off" as "on off"
# An ordinary word must be heard as written. A name only needs to be heard with confidence,
# since Whisper spells names its own way, as "Katherine" for "Kathryn". Numbers aren't checked.
ORDINARY = re.compile(r"[a-z'’]+")
NAME = re.compile(r"[A-Za-z'’]+")
# Whisper writes numbers its own way, "1" for "one" and "50%" for "50 percent", so number words
# aren't checked either, nor the "a" of "a hundred" or the "and" of "two hundred and ten".
NUMBERS = frozenset(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
    "fifteen sixteen seventeen eighteen nineteen twenty thirty forty fifty sixty seventy "
    "eighty ninety hundred thousand million billion trillion percent".split()
)
EDGES = re.compile(r"^[^\w'’]+|[^\w'’]+$")
# Your own clip sets your voice but also your pace, so the finished track is brought to the pace
# of the narrator, pauses included. Then videos keep their length, and no script is rewritten.
WORDS_A_MINUTE = 130  # at voice_speed 1.0. At 1.2, 156: the narrator's pace on two real scripts
PACE_SLACK = 0.03  # this close, the pace is left alone
TEMPO = (0.85, 1.25)  # the most it is slowed down or sped up
# How a story is told, with voice_shape on: the hook a little brisker, a beat after it, a pause
# before the last scene, where the payoff and its riser are, and the payoff and the closing line
# a little slower. The planned pauses are kept out of the pace, so the rest isn't hurried.
HOOK_TEMPO = 1.06
END_TEMPO = 0.93
BEAT = 0.22  # seconds after the hook
BEFORE_PAYOFF = 0.45


def clarity(text: str, heard: list[Word]) -> tuple[float, list[str]]:
    """The share of a line's words that came through, and the words in doubt.

    A word is in doubt when it was skipped, heard as another word (names excepted), or heard
    with too little confidence.
    """
    said = [EDGES.sub("", word) for word in DASHES.split(text) if word]
    checked = [i for i, word in enumerate(said) if NAME.fullmatch(word) and not _number(said, i)]
    if not checked:
        return 1.0, []
    words = [w for item in heard for w in _split(item)]
    a, b = [_normalize(w) for w in said], [_normalize(w.word) for w in words]
    match: dict[int, Word | None] = {}
    for op, a1, a2, b1, b2 in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        for k in range(a2 - a1):
            if op == "equal":
                match[a1 + k] = words[b1 + k]
            elif op == "replace" and k < b2 - b1 and not ORDINARY.fullmatch(said[a1 + k]):
                match[a1 + k] = words[b1 + k]  # a name, spelled Whisper's way
    doubts = [
        said[i] for i in checked if (found := match.get(i)) is None or found.probability < SURE
    ]
    return 1 - len(doubts) / len(checked), doubts


def _number(said: list[str], i: int) -> bool:
    """A number word, or the "a" or "and" of one."""
    word = said[i].lower()
    neighbors = said[i - 1 : i] + said[i + 1 : i + 2]
    return word in NUMBERS or (
        word in {"a", "an", "and"} and any(near.lower() in NUMBERS for near in neighbors)
    )


def _split(word: Word) -> list[Word]:
    """Whisper hears "on-off" as one word; the script splits it at the dash."""
    parts = [part for part in DASHES.split(word.word) if part]
    return [word.model_copy(update={"word": part}) for part in parts] or [word]


def at_loudness(audio: np.ndarray, rate: int, path: Path) -> Path:
    """Write a clip at the loudness Chatterbox expects of a voice it copies.

    Done here in float32: Chatterbox's own step turns the clip into float64 on NumPy 2, which its
    model can't mix with its weights.
    """
    import pyloudnorm
    import soundfile

    if audio.ndim > 1:
        audio = audio.mean(axis=1)
    loudness = pyloudnorm.Meter(rate).integrated_loudness(audio)
    soundfile.write(str(path), audio * np.float32(10 ** ((REFERENCE_LUFS - loudness) / 20)), rate)
    return path


def trim(audio: np.ndarray, rate: int) -> np.ndarray:
    """Cut the silence the model leaves around a line, so pauses stay even."""
    level = np.abs(audio)
    loud = np.flatnonzero(level > level.max() * 10 ** (QUIET_DB / 20))
    if not loud.size:
        return audio
    keep = int(KEEP * rate)
    return audio[max(loud[0] - keep, 0) : loud[-1] + keep]


class ChatterboxVoice:
    def __init__(
        self,
        kokoro: KokoroVoice,
        cache_dir: Path,
        whisper: WhisperSettings | None = None,
        clip: Path | None = None,
        pronounce: dict[str, str] | None = None,
        audio: AudioSettings | None = None,
    ):
        self.kokoro = kokoro  # the voice it copies, and speaks instead when it can't
        self.cache_dir = cache_dir
        self.whisper = whisper  # listens to each line; without it, every line is read once
        self.clip = clip  # your own voice, if you recorded it: copied instead of Kokoro's
        self.pronounce = pronounce or {}  # words it says wrong, and how they should sound
        self.doubts: list[str] = []  # words of the last track that may be said wrong
        # How it tells the story. Without settings it reads as it always did.
        self.shape = audio.voice_shape if audio else False
        self.pitch = audio.voice_pitch if audio else 0.0
        self.model_dir = cache_dir / "models" / "chatterbox-turbo"
        self.failed = ""  # once it fails, it doesn't try again this run
        self._readings: dict[str, int] = {}  # a video read again gets new takes

    @property
    def owner(self) -> bool:
        """It speaks in your own voice."""
        return self.clip is not None and self.clip.exists()

    @property
    def backup(self) -> KokoroVoice | None:
        """Who reads when it can't. Never another voice in place of yours."""
        return None if self.owner else self.kokoro

    def ensure_models(self) -> None:
        from huggingface_hub import hf_hub_download

        for name in FILES:
            if not (self.model_dir / name).exists():
                hf_hub_download(REPO, name, revision=REVISION, local_dir=self.model_dir)

    def reference(self) -> Path:
        """The voice it copies, at Chatterbox's loudness: yours, or Kokoro's at its own pace."""
        import soundfile

        if self.clip is not None and self.owner:
            # Next to your clip, never in cache/: the Actions cache of a public repo isn't private.
            audio, rate = soundfile.read(str(self.clip), dtype="float32")
            return at_loudness(audio, rate, self.clip.with_name("reference.wav"))
        path = self.model_dir / f"reference-{self.kokoro.voice}.wav"
        if not path.exists():
            KokoroVoice(self.kokoro.voice, self.cache_dir, 1.0).synthesize(REFERENCE, path)
            audio, rate = soundfile.read(str(path), dtype="float32")
            at_loudness(audio, rate, path)
        return path

    @cached_property
    def _engine(self):
        from chatterbox.tts_turbo import ChatterboxTurboTTS

        self.ensure_models()
        engine = ChatterboxTurboTTS.from_local(self.model_dir, "cpu")
        engine.watermarker = NullWatermarker()
        engine.prepare_conditionals(str(self.reference()), norm_loudness=False)
        return engine

    def _say(self, text: str, job_id: str | None, take: int) -> np.ndarray:
        """One take of a line, read the same way whenever the same video is made again."""
        import torch

        seed = hashlib.sha256(f"{job_id}:{take}:{text}".encode()).hexdigest()[:8]
        torch.manual_seed(int(seed, 16))
        with torch.inference_mode():
            audio = self._engine.generate(say_numbers(respell(text, self.pronounce)))
        return trim(audio.squeeze(0).cpu().numpy().astype(np.float32), self._engine.sr)

    def _clarity(self, audio: np.ndarray, text: str, scratch: Path) -> tuple[float, list[str]]:
        """How much of the line Whisper hears as written: the real words, not the respellings."""
        import soundfile

        assert self.whisper
        path = scratch / "line.wav"
        soundfile.write(str(path), audio, self._engine.sr)
        return clarity(text, transcribe(path, self.whisper, self.cache_dir))

    def _line(self, text: str, job_id: str | None, scratch: Path, first: int = 0) -> np.ndarray:
        """The clearest of up to TAKES readings of a line."""
        best, best_score, best_doubts = np.zeros(0, np.float32), -1.0, []
        for take in range(first, first + TAKES):
            audio = self._say(text, job_id, take)
            if self.whisper is None:
                return audio
            score, doubts = self._clarity(audio, text, scratch)
            if score > best_score:
                best, best_score, best_doubts = audio, score, doubts
            if score >= CLEAR:
                break
            for_job(log, job_id).info("A line was %.0f%% clear: %s", score * 100, text)
        self.doubts += [word for word in best_doubts if word not in self.doubts]
        return best

    def synthesize(self, segments: list[str], dest: Path, job_id: str | None = None) -> VoiceTrack:
        import soundfile

        logger = for_job(log, job_id)
        lines = [text for text in map(speakable, segments) if text]
        if not lines:
            raise AutopilotError("The script has nothing to say")
        if self.failed:
            return self._instead(segments, dest, job_id)
        self.doubts = []
        reading = self._readings.get(job_id or "", 0)
        self._readings[job_id or ""] = reading + 1
        try:
            with tempfile.TemporaryDirectory() as folder:
                scratch, first = Path(folder), reading * TAKES
                spoken = [self._line(text, job_id, scratch, first) for text in lines]
                pauses, extra = [SCENE_PAUSE] * (len(spoken) - 1), 0.0
                if self.shape and len(spoken) >= 4:
                    spoken, pauses, extra = self._shape(spoken, scratch, job_id)
            rate = self._engine.sr
        except Exception as exc:  # not installed, no download, out of memory
            self.failed = redact(str(exc))[:200] or type(exc).__name__
            logger.warning("Chatterbox couldn't speak (%s)", self.failed)
            return self._instead(segments, dest, job_id)
        parts = []
        for number, line in enumerate(spoken):
            parts.append(line)
            if number < len(pauses):
                parts.append(np.zeros(int(rate * pauses[number]), np.float32))
        track = np.concatenate(parts)
        peak = float(np.abs(track).max())
        if peak > 0.99:
            track = track * (0.99 / peak)
        dest.parent.mkdir(parents=True, exist_ok=True)
        soundfile.write(str(dest), track, rate)
        words = sum(len(say_numbers(text).split()) for text in lines)  # as spoken
        duration = self._finish(dest, words, len(track) / rate, job_id, extra)
        logger.info("Chatterbox spoke %.1f s", duration)
        return VoiceTrack(dest, duration)

    def _instead(self, segments: list[str], dest: Path, job_id: str | None) -> VoiceTrack:
        """Kokoro reads, except in place of your own voice: then the video waits for a later run."""
        if self.backup is None:
            raise AutopilotError(f"Your voice couldn't be made: {self.failed}")
        return self.backup.synthesize(segments, dest, job_id)

    def _shape(
        self, spoken: list[np.ndarray], scratch: Path, job_id: str | None
    ) -> tuple[list[np.ndarray], list[float], float]:
        """Tell it like a story: the lines, the pauses between them, and the seconds of planned
        pause beyond the usual."""
        payoff = len(spoken) - 2  # the last scene; the closing line follows it
        tempos = [HOOK_TEMPO] + [1.0] * (payoff - 1) + [END_TEMPO] * 2
        spoken = [
            self._tempo(line, tempo, scratch, job_id)
            for line, tempo in zip(spoken, tempos, strict=True)
        ]
        pauses = [SCENE_PAUSE] * (len(spoken) - 1)
        pauses[0], pauses[payoff - 1] = BEAT, BEFORE_PAYOFF
        return spoken, pauses, (BEAT - SCENE_PAUSE) + (BEFORE_PAYOFF - SCENE_PAUSE)

    def _tempo(
        self, audio: np.ndarray, tempo: float, scratch: Path, job_id: str | None
    ) -> np.ndarray:
        """A line read faster or slower, at the same pitch."""
        import soundfile

        if tempo == 1.0:
            return audio
        source, paced = scratch / "line-in.wav", scratch / "line-out.wav"
        soundfile.write(str(source), audio, self._engine.sr)
        run_ffmpeg(
            ["-i", str(source), "-filter:a", f"atempo={tempo:.4f}", str(paced)], job_id=job_id
        )
        out, _ = soundfile.read(str(paced), dtype="float32")
        return out

    def _finish(
        self, path: Path, words: int, duration: float, job_id: str | None, extra: float = 0.0
    ) -> float:
        """Bring your voice to the pace the scripts are written for, planned pauses aside, and
        any voice to its pitch, in one pass. Returns the new length."""
        import soundfile

        tempo = 1.0
        if self.owner:
            target = words / (WORDS_A_MINUTE * self.kokoro.speed) * 60 + extra
            tempo = min(max(duration / target, TEMPO[0]), TEMPO[1])
            if abs(tempo - 1) <= PACE_SLACK:
                tempo = 1.0
        if tempo == 1.0 and not self.pitch:
            return duration
        pace, steps = tempo, []
        if self.pitch:
            # Played slower to sound lower, then sped up again: the resonance moves with the
            # pitch, which is why the setting stays small.
            factor, rate = 2 ** (self.pitch / 12), soundfile.info(str(path)).samplerate
            steps = [f"asetrate={rate * factor:.0f}", f"aresample={rate}"]
            tempo /= factor
        steps.append(f"atempo={tempo:.4f}")
        done = path.with_name(f"{path.stem}-done{path.suffix}")
        run_ffmpeg(["-i", str(path), "-filter:a", ",".join(steps), str(done)], job_id=job_id)
        done.replace(path)
        for_job(log, job_id).info(
            "The voice is %.2f times as fast and %+.1f semitones", pace, self.pitch
        )
        return float(soundfile.info(str(path)).duration)
