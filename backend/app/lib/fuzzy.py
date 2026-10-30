"""Lightweight typo-tolerant matching for short texts (query-history search).

Every search term must match some word of the text (AND semantics). A term matches a word by,
in order of strength: exact/singular-plural equality, prefix (partial word), or a small
Damerau–Levenshtein distance (missing, extra, substituted or transposed characters) scaled to
the term length. Very short terms must match exactly or as a prefix, so unrelated texts that
merely share a few letters are not returned.
"""

from __future__ import annotations

import re

STRENGTH = {"exact_question": 4, "exact_word": 3, "partial_word": 2, "typo": 1}


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]+", " ", (text or "").lower())).strip()


def singular(w: str) -> str:
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 4 and w.endswith(("ses", "xes", "ches", "shes")):
        return w[:-2]
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def damerau_levenshtein(a: str, b: str, cap: int = 3) -> int:
    """Optimal-string-alignment distance, early exit once it exceeds ``cap``."""
    if abs(len(a) - len(b)) > cap:
        return cap + 1
    prev2: list[int] | None = None
    prev = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        cur = [i] + [0] * len(b)
        for j in range(1, len(b) + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            if prev2 is not None and i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                cur[j] = min(cur[j], prev2[j - 2] + 1)
        if min(cur) > cap:
            return cap + 1
        prev2, prev = prev, cur
    return prev[-1]


def _allowed_typos(term: str) -> int:
    n = len(term)
    return 0 if n <= 3 else 1 if n <= 6 else 2


def term_match(term: str, words: list[str]) -> str | None:
    """Return the match strength name for the best match of ``term`` among ``words``."""
    t, ts = term, singular(term)
    best = None
    for w in words:
        ws = singular(w)
        if t == w or ts == ws:
            return "exact_word"
        if len(t) >= 3 and (w.startswith(t) or ws.startswith(ts)):
            best = "partial_word"
            continue
        if best == "partial_word":
            continue
        k = _allowed_typos(t)
        if k and (damerau_levenshtein(t, w, k) <= k or damerau_levenshtein(ts, ws, k) <= k):
            best = best or "typo"
        elif k and len(t) >= 5 and len(w) > len(t) and damerau_levenshtein(t, w[: len(t)], 1) <= 1:
            best = best or "typo"  # misspelled partial word: "diagnois" ~ "diagnos(es)"
    return best


def score(query: str, text: str) -> int:
    """0 = no match. Higher is better: exact question > exact words > partial words > typos."""
    q, t = normalize(query), normalize(text)
    if not q:
        return 0
    if q == t:
        return 1000
    terms, words = q.split(), t.split()
    strengths = []
    for term in terms:
        s = term_match(term, words)
        if s is None:
            return 0
        strengths.append(STRENGTH[s])
    base = 200 if q in t else 0
    return base + 100 * min(strengths) + 10 * sum(strengths) // len(strengths)
