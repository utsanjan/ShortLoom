"""The voice with feeling, installed and run as GitHub makes videos with it.

voice-check.yml runs this. Run it yourself with: pytest -m e2e tests/test_voice_e2e.py
"""

import pytest
import requests

from autopilot.pipeline import AI_DRIFT
from autopilot.transcribe import match_ratio, transcribe
from autopilot.voice.kokoro_tts import KokoroVoice
from conftest import REPO

pytestmark = pytest.mark.e2e
REAL_REQUEST = requests.request  # before the tests block the network
LINES = ["Nobody noticed the first transfer.", "By then, the money was already gone."]
# Kokoro reads this as a stand-in for the owner's recording, which never leaves its encryption.
STAND_IN = [
    "The night shift was quiet, so nobody looked at the screens.",
    "One message came in, then another, and the alarm stayed silent.",
    "By morning the vault was open and the logs were clean.",
]


def test_the_voice_reads_in_a_copied_voice(config, tmp_path, monkeypatch):
    pytest.importorskip("chatterbox.tts_turbo")
    from autopilot.voice.chatterbox_tts import ChatterboxVoice

    monkeypatch.setattr(requests, "request", REAL_REQUEST)  # models may need downloading
    cache, settings = REPO / "cache", config.settings
    kokoro = KokoroVoice(config.channel.persona.kokoro_voice, cache, settings.audio.voice_speed)
    clip = kokoro.synthesize(STAND_IN, tmp_path / "voice" / "clip.wav").path
    voice = ChatterboxVoice(kokoro, cache, settings.whisper, clip)
    assert voice.owner and voice.backup is None  # the path the owner's own voice takes
    track = voice.synthesize(LINES, tmp_path / "read.wav", "voice-check")
    assert not voice.failed and 2 < track.duration < 10
    heard = transcribe(track.path, settings.whisper, cache, None)
    assert match_ratio(" ".join(LINES).split(), heard) >= AI_DRIFT
