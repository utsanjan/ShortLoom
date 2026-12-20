"""Check a script against its source: numbers, names and copied wording."""

from __future__ import annotations

import re
from collections.abc import Iterable

from autopilot.models import now_utc

COPY_LENGTH = 8  # this many words in a row counts as copying
# Capitalized words that don't name anything specific to a story.
COMMON = frozenset(
    "i i'm i'd i'll i've ai app apps api india indian indians english hindi pc tv usb wifi ok "
    "january february march april may june july august september october november december "
    "jan feb mar apr jun jul aug sep sept oct nov dec "
    "monday tuesday wednesday thursday friday saturday sunday".split()
)
SMALL = (
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen"
).split()
TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
VALUES = {word: value for value, word in enumerate(SMALL)} | {
    word: 10 * value for value, word in enumerate(TENS, 2)
}
SCALES = {"hundred": 100, "thousand": 1000, "million": 1_000_000, "billion": 1_000_000_000}
NUMBER_WORD = f"(?:{'|'.join([*VALUES, *SCALES])})"
SPELLED = re.compile(rf"\b{NUMBER_WORD}(?:(?:[\s-]+|\s+and\s+){NUMBER_WORD})*\b", re.IGNORECASE)


def _spelled(text: str) -> set[str]:
    """Numbers written as words. A source's "fifty" allows "50" in the script."""
    found = set()
    for run in SPELLED.findall(text):
        total = part = 0
        for word in re.findall(r"[a-z]+", run.lower()):
            if word in VALUES:
                part += VALUES[word]
            elif word == "hundred":
                part = max(part, 1) * 100
            elif word in SCALES:
                total, part = total + max(part, 1) * SCALES[word], 0
        found.add(str(total + part))
    return found


def _numbers(text: str) -> dict[str, bool]:
    """Every number in the text, and whether it is a percentage or an amount of money."""
    found: dict[str, bool] = {}
    for match in re.finditer(r"([₹$€£]\s?)?(\d[\d,]*(?:\.\d+)?)(\s?(?:%|percent))?", text):
        value = match[2].replace(",", "").rstrip(".")
        found[value] = found.get(value, False) or bool(match[1] or match[3])
    return found


def unsupported_numbers(text: str, source: str) -> list[str]:
    """Numbers missing from the source. Small plain ones pass: they are often just counts."""
    known = _numbers(source).keys() | _spelled(source)
    year = str(now_utc().year)
    return [
        value
        for value, specific in _numbers(text).items()
        if value not in known and value != year and (specific or float(value) > 10)
    ]


def all_numbers_known(text: str, source: str) -> bool:
    """Stricter than `unsupported_numbers`: small numbers count too."""
    return _numbers(text).keys() <= _numbers(source).keys() | _spelled(source)


def is_exact_quote(quote: str, source: str) -> bool:
    def words(value: str) -> str:
        return " " + " ".join(re.findall(r"[\w']+", _plain(value))) + " "

    return words(quote) in words(source)


def _plain(text: str) -> str:
    return text.lower().replace("’", "'")


def unsupported_names(text: str, source: str) -> list[str]:
    """Capitalized words that aren't in the source. Skips the first word of each sentence."""
    known = set(re.findall(r"[\w'-]+", _plain(source)))
    names = []
    for sentence in re.split(r"(?<=[.!?:])\s+", text):
        for word in re.findall(r"[\w'’-]+", sentence)[1:]:
            plain = _plain(word).removesuffix("'s")
            if word[0].isupper() and plain not in COMMON and plain not in known:
                names.append(word)
    return list(dict.fromkeys(names))


def copied_phrase(text: str, sources: Iterable[str]) -> str | None:
    """The first run of words taken straight from a source, if there is one."""

    def words(value: str) -> list[str]:
        return re.findall(r"[\w']+", _plain(value))

    def runs(value: str) -> list[str]:
        tokens = words(value)
        return [" ".join(tokens[i : i + COPY_LENGTH]) for i in range(len(tokens) - COPY_LENGTH + 1)]

    known = {run for source in sources for run in runs(source)}
    return next((run for run in runs(text) if run in known), None)
