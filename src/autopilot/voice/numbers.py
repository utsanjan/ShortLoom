"""Numbers and money as a narrator says them, for the voice only: captions keep the digits.

The voice models guess at symbols and long numbers: "₹" came out as a made-up word and
"2000000" as "two thousand". So amounts are spelled out first. Rupees are read the Indian way,
in lakh and crore, as viewers in India say them, and written Indian groupings ("20,00,000") are
too; other amounts are read in thousands and millions.
"""

from __future__ import annotations

import re

ONES = (
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
    "fifteen sixteen seventeen eighteen nineteen"
).split()
TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()
WESTERN = [(10**12, "trillion"), (10**9, "billion"), (10**6, "million"), (1000, "thousand")]
INDIAN = [(10**7, "crore"), (10**5, "lakh"), (1000, "thousand")]
ORDINAL = {
    "one": "first", "two": "second", "three": "third", "five": "fifth", "eight": "eighth",
    "nine": "ninth", "twelve": "twelfth",
}  # fmt: skip
# Currency before the amount, and the word said after it: (one, many)
CURRENCY = {
    "₹": ("rupee", "rupees"), "rs.": ("rupee", "rupees"), "rs": ("rupee", "rupees"),
    "inr": ("rupee", "rupees"), "$": ("dollar", "dollars"), "us$": ("dollar", "dollars"),
    "usd": ("dollar", "dollars"), "€": ("euro", "euros"), "£": ("pound", "pounds"),
}  # fmt: skip
SCALES = {
    "k": "thousand", "thousand": "thousand", "m": "million", "mn": "million",
    "million": "million", "b": "billion", "bn": "billion", "billion": "billion",
    "trillion": "trillion", "lakh": "lakh", "lakhs": "lakh", "lac": "lakh", "l": "lakh",
    "crore": "crore", "crores": "crore", "cr": "crore",
}  # fmt: skip
INDIAN_GROUPS = re.compile(r"^\d{1,2}(,\d{2})+,\d{3}$")  # 20,00,000
NUMBER = r"\d[\d,]*(?:\.\d+)?"
MONEY = re.compile(
    rf"(?<![\w.])(₹|US\$|\$|€|£|(?:Rs\.?|INR|USD)\s?)\s*({NUMBER})"
    rf"(?:\s*(k|mn|m|bn|b|thousand|million|billion|trillion|lakhs?|lac|l|crores?|cr)\b)?",
    re.IGNORECASE,
)
SCALED = re.compile(rf"(?<![\w.])({NUMBER})\s*(k|mn|bn)\b", re.IGNORECASE)  # 5k, 2bn
ORDINALS = re.compile(r"(?<![\w.])(\d+)(st|nd|rd|th)\b", re.IGNORECASE)
RANGE = re.compile(r"(?<=\d)\s*[–—-]\s*(?=\d)")  # 2019-2021
PLAIN = re.compile(rf"(?<![\w.]){NUMBER}(?![\w])")
IN_RUPEES = re.compile(rf"(?<![\w.])({NUMBER})(?=\s*(?:rupees?|inr)\b)", re.IGNORECASE)


def below_thousand(n: int) -> str:
    if n < 20:
        return ONES[n]
    if n < 100:
        return TENS[n // 10] + ("" if n % 10 == 0 else f"-{ONES[n % 10]}")
    rest = n % 100
    return f"{ONES[n // 100]} hundred" + (f" {below_thousand(rest)}" if rest else "")


def cardinal(n: int, indian: bool = False) -> str:
    if n < 1000:
        return below_thousand(n)
    for size, name in INDIAN if indian else WESTERN:
        if n >= size:
            head, rest = divmod(n, size)
            words = f"{cardinal(head, indian)} {name}"
            return words + (f" {cardinal(rest, indian)}" if rest else "")
    return below_thousand(n)  # not reached


def ordinal(n: int) -> str:
    words = cardinal(n)
    last = re.split(r"[ -]", words)[-1]
    if last in ORDINAL:
        spoken = ORDINAL[last]
    elif last.endswith("y"):
        spoken = last[:-1] + "ieth"
    else:
        spoken = last + "th"
    return words[: len(words) - len(last)] + spoken


def year(n: int) -> str:
    """1994 as "nineteen ninety-four", 2007 as "two thousand seven"."""
    if 2000 <= n <= 2009:
        return cardinal(n)
    head, tail = divmod(n, 100)
    if tail == 0:
        return f"{cardinal(head)} hundred"
    return f"{cardinal(head)} {'oh ' + ONES[tail] if tail < 10 else cardinal(tail)}"


def amount(text: str, indian: bool = False) -> str:
    """A written number, with its decimals."""
    whole, _, decimals = text.replace(",", "").partition(".")
    indian = indian or bool(INDIAN_GROUPS.match(text))
    words = cardinal(int(whole), indian)
    if decimals:
        words += " point " + " ".join(ONES[int(d)] for d in decimals)
    return words


def _money(match: re.Match) -> str:
    symbol = match.group(1).strip().lower()
    one, many = CURRENCY[symbol]
    number, scale = match.group(2).rstrip(","), (match.group(3) or "").lower()
    indian = one == "rupee"
    words = amount(number, indian)
    if scale:
        return f"{words} {SCALES[scale]} {many}"
    return f"{words} {one if number == '1' else many}"


def _plain(match: re.Match) -> str:
    text = match.group(0).rstrip(",")
    tail = match.group(0)[len(text) :]
    digits = text.replace(",", "")
    if "," not in text and "." not in text and len(digits) == 4 and 1100 <= int(digits) <= 2099:
        if int(digits) % 1000 != 0:  # "2000 people" stays two thousand
            return year(int(digits)) + tail
    return amount(text) + tail


def say_numbers(text: str) -> str:
    """The line with its money, numbers, ordinals and years written out as they are said."""
    text = re.sub(r"(\d)\s*%", r"\1 percent", text)
    text = MONEY.sub(_money, text)
    text = IN_RUPEES.sub(lambda m: amount(m.group(1), indian=True), text)  # "2000000 rupees"
    text = SCALED.sub(lambda m: f"{amount(m.group(1))} {SCALES[m.group(2).lower()]}", text)
    text = ORDINALS.sub(lambda m: ordinal(int(m.group(1))), text)
    text = RANGE.sub(" to ", text)
    return PLAIN.sub(_plain, text)
