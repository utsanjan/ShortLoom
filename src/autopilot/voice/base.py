from __future__ import annotations

from pathlib import Path
from typing import NamedTuple, Protocol


class VoiceTrack(NamedTuple):
    path: Path
    duration: float  # seconds


class SpeechSynthesizer(Protocol):
    def synthesize(
        self, segments: list[str], dest: Path, job_id: str | None = None
    ) -> VoiceTrack: ...


def wav_duration(path: Path) -> float:
    import soundfile

    return float(soundfile.info(str(path)).duration)
