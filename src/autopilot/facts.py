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
    "monday tuesday wednesday thursday friday saturday sunday".split()
)


def _numbers(text: str) -> dict[str, bool]:
    """Every number in the text, and whether it is a percentage or an amount of money."""
    found: dict[str, bool] = {}
    for match in re.finditer(r"([₹$€£]\s?)?(\d[\d,]*(?:\.\d+)?)(\s?(?:%|percent))?", text):
        value = match[2].replace(",", "").rstrip(".")
        found[value] = found.get(value, False) or bool(match[1] or match[3])
    return found


def unsupported_numbers(text: str, source: str) -> list[str]:
    """Numbers missing from the source. Small plain ones pass: they are often just counts."""
    known = _numbers(source)
    year = str(now_utc().year)
    return [
        value
        for value, specific in _numbers(text).items()
        if value not in known and value != year and (specific or float(value) > 10)
    ]


def all_numbers_known(text: str, source: str) -> bool:
    """Stricter than `unsupported_numbers`: small numbers count too."""
    return _numbers(text).keys() <= _numbers(source).keys()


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
