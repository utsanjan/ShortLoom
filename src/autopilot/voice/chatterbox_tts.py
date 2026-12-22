"""AI voice with feeling: Chatterbox Turbo (MIT), on the CPU, in your own voice or in Kokoro's.

Kokoro reads every line with the same melody, which sounds flat over a whole video. Chatterbox
Turbo copies a voice from a short clip and tells the story instead: yours, from
assets/voice/clip.wav, or else the Kokoro voice. On two real scripts its pitch moved about 50%
more and its lines stopped sharing one melody, while naturalness, accuracy and pace stayed the
same. Now and then it slurs a word, so Whisper listens to each line and an unclear one is read
again. It is much slower, a few minutes a video on a GitHub runner, so only the workflow that
makes videos installs it (requirements-voice.txt). Without it, or when it fails, Kokoro speaks,
but never in place of your own voice: then the video waits for a later run.
"""

from __future__ import annotations

import hashlib
import logging
import re
import tempfile
from functools import cached_property
from pathlib import Path

import numpy as np

from autopilot.config import WhisperSettings
from autopilot.errors import AutopilotError
from autopilot.transcribe import heard_words, transcribe
from autopilot.utils.ffmpeg import run_ffmpeg
from autopilot.utils.logging import for_job, redact
from autopilot.voice.base import VoiceTrack
from autopilot.voice.kokoro_tts import SCENE_PAUSE, KokoroVoice, speakable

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
TAKES = 2  # an unclear line is read once more, and the clearer take kept
CLEAR = 1.0  # the share of a line's ordinary words that Whisper must hear
DASHES = re.compile(r"[\s\-‐‑–—]+")  # Whisper hears "on-off" as "on off"
# Not a name or a number: Whisper spells those its own way, as "Katherine" for "Kathryn".
ORDINARY = re.compile(r"[a-z'’]+")
EDGES = re.compile(r"^[^\w'’]+|[^\w'’]+$")
# Your own clip sets your voice but also your pace, so the finished track is brought to the pace
# of the narrator, pauses included. Then videos keep their length, and no script is rewritten.
WORDS_A_MINUTE = 130  # at voice_speed 1.0. At 1.2, 156: the narrator's pace on two real scripts
PACE_SLACK = 0.03  # this close, the pace is left alone
TEMPO = (0.85, 1.25)  # the most it is slowed down or sped up


def clarity(text: str, heard: str) -> float:
    """The share of a line's ordinary words that Whisper heard, in order."""
    said = [word for word in DASHES.split(text) if word]
    ordinary = {i for i, word in enumerate(said) if ORDINARY.fullmatch(EDGES.sub("", word))}
    if not ordinary:
        return 1.0
    found = heard_words(said, [word for word in DASHES.split(heard) if word])
    return len(found & ordinary) / len(ordinary)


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
    ):
        self.kokoro = kokoro  # the voice it copies, and speaks instead when it can't
        self.cache_dir = cache_dir
        self.whisper = whisper  # listens to each line; without it, every line is read once
        self.clip = clip  # your own voice, if you recorded it: copied instead of Kokoro's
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
        engine = ChatterboxTurboTTS.from_pretrained(self.model_dir, device="cpu")
        engine.watermarker = NullWatermarker() 
        engine.prepare_conditionals(str(self.reference()), norm_loudness=False)
        return engine

    def _say(self, text: str, job_id: str | None, take: int) -> np.ndarray:
        """One take of a line, read the same way whenever the same video is made again."""
        import torch

        seed = hashlib.sha256(f"{job_id}:{take}:{text}".encode()).hexdigest()[:8]
        torch.manual_seed(int(seed, 16))
        with torch.inference_mode():
            audio = self._engine.generate(text)
        return trim(audio.squeeze(0).cpu().numpy().astype(np.float32), self._engine.sr)

    def _clarity(self, audio: np.ndarray, text: str, scratch: Path) -> float:
        """How much of the line Whisper hears as written."""
        import soundfile

        assert self.whisper
        path = scratch / "line.wav"
        soundfile.write(str(path), audio, self._engine.sr)
        return clarity(
            text, " ".join(w.word for w in transcribe(path, self.whisper, self.cache_dir))
        )

    def _line(self, text: str, job_id: str | None, scratch: Path, first: int = 0) -> np.ndarray:
        """The clearest of up to TAKES readings of a line."""
        best, best_score = np.zeros(0, np.float32), -1.0
        for take in range(first, first + TAKES):
            audio = self._say(text, job_id, take)
            if self.whisper is None:
                return audio
            score = self._clarity(audio, text, scratch)
            if score > best_score:
                best, best_score = audio, score
            if score >= CLEAR:
                break
            for_job(log, job_id).info("A line was %.0f%% clear: %s", score * 100, text)
        return best

    def synthesize(self, segments: list[str], dest: Path, job_id: str | None = None) -> VoiceTrack:
        import soundfile

        logger = for_job(log, job_id)
        lines = [text for text in map(speakable, segments) if text]
        if not lines:
            raise AutopilotError("The script has nothing to say")
        if self.failed:
            return self._instead(segments, dest, job_id)
        reading = self._readings.get(job_id or "", 0)
        self._readings[job_id or ""] = reading + 1
        try:
            with tempfile.TemporaryDirectory() as folder:
                scratch, first = Path(folder), reading * TAKES
                spoken = [self._line(text, job_id, scratch, first) for text in lines]
            rate = self._engine.sr
        except Exception as exc:  # not installed, no download, out of memory
            self.failed = redact(str(exc))[:200] or type(exc).__name__
            logger.warning("Chatterbox couldn't speak (%s)", self.failed)
            return self._instead(segments, dest, job_id)
        pause = np.zeros(int(rate * SCENE_PAUSE), np.float32)
        track = np.concatenate([part for line in spoken for part in (line, pause)][:-1])
        peak = float(np.abs(track).max())
        if peak > 0.99:
            track = track * (0.99 / peak)
        dest.parent.mkdir(parents=True, exist_ok=True)
        soundfile.write(str(dest), track, rate)
        duration = len(track) / rate
        if self.owner:
            duration = self._pace(dest, sum(len(text.split()) for text in lines), duration, job_id)
        logger.info("Chatterbox spoke %.1f s", duration)
        return VoiceTrack(dest, duration)

    def _instead(self, segments: list[str], dest: Path, job_id: str | None) -> VoiceTrack:
        """Kokoro reads, except in place of your own voice: then the video waits for a later run."""
        if self.backup is None:
            raise AutopilotError(f"Your voice couldn't be made: {self.failed}")
        return self.backup.synthesize(segments, dest, job_id)

    def _pace(self, path: Path, words: int, duration: float, job_id: str | None) -> float:
        """Bring your voice to the pace the scripts are written for. Returns the new length."""
        import soundfile

        target = words / (WORDS_A_MINUTE * self.kokoro.speed) * 60
        tempo = min(max(duration / target, TEMPO[0]), TEMPO[1])
        if abs(tempo - 1) <= PACE_SLACK:
            return duration
        paced = path.with_name(f"{path.stem}-paced{path.suffix}")
        run_ffmpeg(["-i", str(path), "-filter:a", f"atempo={tempo:.4f}", str(paced)], job_id=job_id)
        paced.replace(path)
        for_job(log, job_id).info("Your voice was brought to pace: %.2f times as fast", tempo)
        return float(soundfile.info(str(path)).duration)
