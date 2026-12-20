"""Text similarity for topic dedupe."""

from __future__ import annotations

import re
from collections.abc import Sequence

from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

STOPWORDS = frozenset(
    "a an and are as at be but by can do does for from have how i if in is it its just "
    "me my no not of on or so that the their them they this to was we what when why will with "
    "you your every most than then there these those who more very".split()
)
NUMBERS = {
    "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
    "six": "6", "seven": "7", "eight": "8", "nine": "9", "ten": "10",
}  # fmt: skip


def stem(word: str) -> str:
    """Crude stemmer: enough to match list/lists and mistake/mistakes."""
    for suffix in ("ing", "ies", "es", "ed", "s", "e"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[: -len(suffix)] + ("y" if suffix == "ies" else "")
    return word


def content_tokens(text: str) -> list[str]:
    words = re.findall(r"[a-z0-9+#]+", text.lower().replace("'", "").replace("’", ""))
    return [stem(NUMBERS.get(w, w)) for w in words if w not in STOPWORDS]


def max_similarity(candidate: str, past: Sequence[str]) -> float:
    """Highest similarity (0 to 1) between a candidate and any past text."""
    cand_tokens = content_tokens(candidate)
    past_tokens = [tokens for text in past if (tokens := content_tokens(text))]
    if not cand_tokens or not past_tokens:
        return 0.0
    docs = [" ".join(t) for t in (cand_tokens, *past_tokens)]
    matrix = TfidfVectorizer(analyzer=str.split, sublinear_tf=True).fit_transform(docs)
    cosine = float(cosine_similarity(matrix[0], matrix[1:]).max())
    cand = set(cand_tokens)
    jaccard = max(len(cand & set(t)) / len(cand | set(t)) for t in past_tokens)
    return max(cosine, jaccard)
