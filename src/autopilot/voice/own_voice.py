"""My voice: clean up a Telegram voice note."""

from __future__ import annotations

from pathlib import Path

from autopilot.utils.ffmpeg import run_ffmpeg
from autopilot.voice.base import VoiceTrack, wav_duration

# silenceremove only trims the start, so reverse the audio to trim the end as well.
TRIM = "silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.1"
FILTERS = (
    f"highpass=f=80,afftdn=nf=-25,{TRIM},areverse,{TRIM},areverse,loudnorm=I=-16:TP=-1.5:LRA=11"
)


def build_clean_args(source: Path, dest: Path) -> list[str]:
    return ["-i", str(source), "-af", FILTERS, "-ac", "1", "-ar", "24000", str(dest)]


def clean_recording(source: Path, dest: Path, job_id: str | None = None) -> VoiceTrack:
    dest.parent.mkdir(parents=True, exist_ok=True)
    run_ffmpeg(build_clean_args(source, dest), job_id=job_id)
    return VoiceTrack(dest, wav_duration(dest))
