"""AI voice: Kokoro-82M (Apache-2.0) through ONNX Runtime, on the CPU."""

from __future__ import annotations

import hashlib
import logging
import re
import unicodedata
from functools import cached_property
from pathlib import Path

import numpy as np

from autopilot.errors import AutopilotError, ConfigError
from autopilot.utils.logging import for_job
from autopilot.utils.retry import download
from autopilot.voice.base import VoiceTrack
from autopilot.voice.numbers import say_numbers

log = logging.getLogger(__name__)

SCENE_PAUSE = 0.1
RELEASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"
FILES = {
    "kokoro-v1.0.int8.onnx": "6e742170d309016e5891a994e1ce1559c702a2ccd0075e67ef7157974f6406cb",
    "voices-v1.0.bin": "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d",
}
SPOKEN_SYMBOLS = {"&": " and ", "%": " percent", "+": " plus ", "=": " equals ", "@": " at "}


def speakable(text: str) -> str:
    """Drop what can't be said: URLs, Markdown, emoji and other symbols."""
    text = re.sub(r"https?://\S+", "", text)
    for symbol, spoken in SPOKEN_SYMBOLS.items():
        text = text.replace(symbol, spoken)
    text = re.sub(r"[*_`#~<>|\\{}\[\]^]", " ", text)
    text = "".join(c for c in text if unicodedata.category(c) not in {"So", "Sk", "Cs", "Co", "Cf"})
    return re.sub(r"\s+", " ", text).strip()


def respell(text: str, pronounce: dict[str, str]) -> str:
    """Put each word the voice says wrong the way it should sound, as a whole word in any case."""
    for word, sound in pronounce.items():
        text = re.sub(rf"(?<![\w'’]){re.escape(word)}(?!\w)", sound, text, flags=re.IGNORECASE)
    return text


class KokoroVoice:
    def __init__(
        self,
        voice: str,
        cache_dir: Path,
        speed: float = 1.0,
        pronounce: dict[str, str] | None = None,
    ):
        self.voice = voice
        self.speed = speed
        self.pronounce = pronounce or {}  # words it says wrong, and how they should sound
        self.model_dir = cache_dir / "models" / "kokoro"

    def ensure_models(self) -> None:
        for name, checksum in FILES.items():
            path = self.model_dir / name
            if path.exists():
                continue
            download(f"{RELEASE}/{name}", path, what=f"Download {name}", timeout=300)
            with path.open("rb") as handle:
                actual = hashlib.file_digest(handle, "sha256").hexdigest()
            if actual != checksum:
                path.unlink()
                raise AutopilotError(f"{name} failed its checksum; it was deleted")

    @cached_property
    def _engine(self):
        from kokoro_onnx import Kokoro

        self.ensure_models()
        engine = Kokoro(*(str(self.model_dir / name) for name in FILES))
        if self.voice not in engine.get_voices():
            raise ConfigError(f"persona.kokoro_voice: Kokoro has no voice {self.voice!r}")
        return engine

    def synthesize(self, segments: list[str], dest: Path, job_id: str | None = None) -> VoiceTrack:
        import soundfile

        lang = "en-gb" if self.voice.startswith("b") else "en-us"
        pieces: list[np.ndarray] = []
        rate = 24000
        for text in filter(None, map(speakable, segments)):
            text = say_numbers(respell(text, self.pronounce))
            audio, rate = self._engine.create(text, voice=self.voice, speed=self.speed, lang=lang)
            pieces += [audio, np.zeros(int(rate * SCENE_PAUSE), dtype=audio.dtype)]
        if not pieces:
            raise AutopilotError("The script has nothing to say")
        track = np.concatenate(pieces[:-1])
        dest.parent.mkdir(parents=True, exist_ok=True)
        soundfile.write(str(dest), track, rate)
        duration = len(track) / rate
        for_job(log, job_id).info("Synthesized %.1f s of voice", duration)
        return VoiceTrack(dest, duration)
