"""Word timings: Whisper hears when each word is said, the script says how it is spelled."""

from __future__ import annotations

import logging
import re
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path

from autopilot.config import WhisperSettings
from autopilot.models import Word
from autopilot.utils.logging import for_job

log = logging.getLogger(__name__)

MIN_WORD = 0.04


@lru_cache(maxsize=1)
def _whisper(name: str, compute_type: str, root: str):
    """Loaded once a run: the AI voice asks it about every line."""
    from faster_whisper import WhisperModel

    return WhisperModel(name, device="cpu", compute_type=compute_type, download_root=root)


def transcribe(
    audio: Path, settings: WhisperSettings, cache_dir: Path, job_id: str | None = None
) -> list[Word]:
    model = _whisper(settings.model, settings.compute_type, str(cache_dir / "models" / "whisper"))
    segments, _ = model.transcribe(str(audio), word_timestamps=True, beam_size=5)
    words = [
        Word(
            word=w.word.strip(),
            start=round(float(w.start), 3),
            end=round(float(w.end), 3),
            probability=round(float(w.probability), 3),
        )
        for segment in segments
        for w in segment.words or []
    ]
    for_job(log, job_id).info("Whisper heard %d words", len(words))
    return words


def _normalize(word: str) -> str:
    return re.sub(r"[^\w]", "", word.lower()) or word


def match_ratio(script_words: list[str], heard: list[Word]) -> float:
    a, b = [_normalize(w) for w in script_words], [_normalize(w.word) for w in heard]
    return SequenceMatcher(None, a, b, autojunk=False).ratio()


def heard_words(said: list[str], heard: list[str]) -> set[int]:
    """Which of the words said were heard, in order, by their place in `said`."""
    a, b = [_normalize(w) for w in said], [_normalize(w) for w in heard]
    blocks = SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks()
    return {block.a + i for block in blocks for i in range(block.size)}


def _spread(words: list[str], start: float, end: float) -> list[Word]:
    """Share a time span between words, in proportion to their length."""
    total = sum(len(w) for w in words)
    result, cursor = [], start
    for word in words:
        stop = cursor + (end - start) * len(word) / total
        result.append(Word(word=word, start=cursor, end=stop))
        cursor = stop
    return result


def align(script_words: list[str], heard: list[Word], duration: float) -> list[Word]:
    """Give every script word a time. The result has exactly one entry per script word."""
    a, b = [_normalize(w) for w in script_words], [_normalize(w.word) for w in heard]
    result: list[Word] = []
    for op, a1, a2, b1, b2 in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            result += [
                Word(word=script_words[a1 + i], start=heard[b1 + i].start, end=heard[b1 + i].end)
                for i in range(a2 - a1)
            ]
        elif op == "replace":
            result += _spread(script_words[a1:a2], heard[b1].start, heard[b2 - 1].end)
        elif op == "delete":  # in the script but not heard: use the gap around it
            before = heard[b1 - 1].end if b1 > 0 else 0.0
            after = heard[b1].start if b1 < len(heard) else duration
            result += _spread(script_words[a1:a2], before, max(after, before))
        # "insert" means Whisper heard something that isn't in the script. Ignore it.
    cursor = 0.0
    for word in result:  # keep times in order and inside the audio
        word.start = round(min(max(word.start, cursor), duration), 3)
        word.end = round(min(max(word.end, word.start + MIN_WORD), max(duration, word.start)), 3)
        cursor = word.start
    return result


def scene_boundaries(segments: list[str], words: list[Word], total: float) -> list[float]:
    """Cut points for the scenes: [0, start of scene 2, ..., total].

    `segments` is one text per scene followed by the CTA, which belongs to the last scene.
    """
    cuts, index = [0.0], 0
    for text in segments[:-2]:
        index += len(text.split())
        cuts.append(words[index].start)
    return [*cuts, total]
