"""Sort-instruction recognition.

Direction is decided from the *meaning* of the phrase, never from a single keyword:

* "ascending", "lowest to highest", "A to Z", "earliest to latest", "start with the lowest" → ASC
* "descending", "highest to lowest", "Z to A", "newest to oldest", "show the maximum first" → DESC
* "oldest patients first" is age DESC, but "oldest appointments first" is date ASC: superlatives such as
  *oldest/youngest* carry an ``age_word`` and are resolved against the column they end up sorting.
* several instructions are kept in the order they were written ("by department A to Z, then by age
  from highest to lowest" → ``ORDER BY department ASC, age DESC``).

``parse_sort`` returns the instructions and the question with them removed, so words such as
"highest" inside "lowest to highest" are never mistaken for MIN/MAX aggregates.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# (regex, target, direction). target: "value" = the measure, "label" = the category/name,
# "time" = chronological. Longer / reversed phrases first.
SORT_PATTERNS: list[tuple[str, str, str]] = [
    (r"reverse alphabetical(?:ly)?(?: order)?|(?:from )?z to a|z-a", "label", "DESC"),
    (r"alphabetical(?:ly)?(?: order)?|(?:from )?a to z|a-z", "label", "ASC"),
    (r"reverse chronological(?:ly)?(?: order)?|(?:from )?(?:latest|newest|most recent) to (?:earliest|oldest)|"
     r"latest first|newest first|most recent first", "time", "DESC"),
    (r"chronological(?:ly)?(?: order)?|(?:from )?(?:earliest|oldest) to (?:latest|newest|most recent)|"
     r"earliest first|oldest first", "time", "ASC"),
    (r"(?:in )?ascending(?: order)?|\basc\b|(?:from )?(?:lowest|smallest|least|fewest|minimum|shortest|low) to "
     r"(?:highest|largest|most|greatest|maximum|longest|biggest|high)|(?:in )?increasing(?: order)?|"
     r"start(?:ing)? with the (?:lowest|smallest|least|fewest|minimum|shortest)|"
     r"(?:show )?(?:the )?(?:minimum|lowest|smallest|least|fewest|shortest) first", "value", "ASC"),
    (r"(?:in )?descending(?: order)?|\bdesc\b|(?:from )?(?:highest|largest|most|greatest|maximum|longest|biggest|high) to "
     r"(?:lowest|smallest|least|fewest|minimum|shortest|low)|(?:in )?decreasing(?: order)?|"
     r"start(?:ing)? with the (?:highest|largest|most|greatest|maximum|biggest|longest)|"
     r"(?:show )?(?:the )?(?:maximum|highest|largest|greatest|biggest|longest) first", "value", "DESC"),
]

# Superlative → (target, direction, age_word). "oldest" is chronological-ascending for dates and
# descending for ages; the resolver flips it when the sorted column is an age.
SUPERLATIVES: dict[str, tuple[str, str, str | None]] = {
    "oldest": ("time", "ASC", "oldest"), "youngest": ("time", "DESC", "youngest"),
    "earliest": ("time", "ASC", None), "latest": ("time", "DESC", None), "newest": ("time", "DESC", None),
    "most recent": ("time", "DESC", None),
    "highest": ("value", "DESC", None), "largest": ("value", "DESC", None), "biggest": ("value", "DESC", None),
    "greatest": ("value", "DESC", None), "longest": ("value", "DESC", None), "maximum": ("value", "DESC", None),
    "most expensive": ("value", "DESC", None), "most": ("value", "DESC", None),
    "lowest": ("value", "ASC", None), "smallest": ("value", "ASC", None), "shortest": ("value", "ASC", None),
    "minimum": ("value", "ASC", None), "cheapest": ("value", "ASC", None), "least expensive": ("value", "ASC", None),
    "least": ("value", "ASC", None), "fewest": ("value", "ASC", None),
}
_SUP = "|".join(sorted((re.escape(s) for s in SUPERLATIVES), key=len, reverse=True))
_WORD = r"[a-z0-9_\-]+"
# Words that end a sort clause (a new condition starts).
_STOP = (r"(?=\s+(?:where|whose|who|that|which|with|having|limit|limited|top|for|during|since|between|before|"
         r"after|older|younger|only|excluding|except|in 20\d\d)\b|\s*$)")

SORT_BY_RE = re.compile(
    rf"\b(?:sort(?:ed)?|order(?:ed)?|arrange(?:d)?|rank(?:ed)?|organi[sz]ed?)\s+(?P<ent>(?:{_WORD}\s+){{0,4}}?)"
    rf"by\s+(?P<body>.+?){_STOP}")
ORDER_OF_RE = re.compile(
    rf"\b(?:in\s+)?(?P<dir>ascending|descending|increasing|decreasing)\s+(?:order\s+)?(?:of|by|on)\s+(?:the\s+)?"
    rf"(?P<col>{_WORD}(?:\s+{_WORD}){{0,4}}?){_STOP}")
FROM_TO_RE = re.compile(
    rf"\bfrom\s+(?:the\s+)?(?P<a>{_SUP})\s+(?P<col>(?:{_WORD}\s+){{1,4}}?)to\s+(?:the\s+)?(?P<b>{_SUP})\b")
SUP_FIRST_RE = re.compile(rf"\b(?:with\s+)?(?:the\s+)?(?P<sup>{_SUP})\s+(?P<col>(?:{_WORD}\s+){{1,4}}?)first\b")
_SEG_SPLIT = re.compile(r"\s*(?:,\s*(?:and\s+)?(?:then\s+)?|\s+and\s+then\s+|\s+then\s+|\s+and\s+within\s+each\s+"
                        rf"{_WORD}\s+|\s+and\s+)(?:by\s+)?")
_FILLER = re.compile(r"\b(?:the|their|its|in|order|from|of|within|each)\b")


@dataclass
class SortIntent:
    target: str                     # value | label | time | column
    direction: str                  # ASC | DESC
    phrase: str                     # literal words in the question
    column_phrase: str | None = None
    age_word: str | None = None     # "oldest" / "youngest"
    explicit: bool = True           # False when no direction was stated (defaults to ASC)
    pos: int = 0
    ranked: bool = False            # introduced by "rank … by": highest first unless told otherwise


def _direction_in(text: str) -> tuple[str, str, str, str | None] | None:
    """First direction phrase inside ``text`` → (target, direction, phrase, age_word)."""
    best = None
    for pat, target, direction in SORT_PATTERNS:
        m = re.search(rf"(?<![a-z0-9])(?:{pat})(?![a-z0-9])", text)
        if m and (best is None or m.start() < best[0]):
            best = (m.start(), target, direction, m.group(0).strip(), None)
    m = re.search(rf"(?<![a-z0-9])({_SUP})(?:\s+first)?\s*$", text)
    if m and best is None:
        target, direction, age = SUPERLATIVES[m.group(1)]
        best = (m.start(), target, direction, m.group(0).strip(), age)
    return best[1:] if best else None


def parse_sort(q: str) -> tuple[list[SortIntent], str]:
    """Return recognised sort instructions (in the order written) and the question without them."""
    text = f" {q} "
    intents: list[SortIntent] = []
    spans: list[tuple[int, int]] = []

    def free(a: int, b: int) -> bool:
        return all(b <= s or a >= e for s, e in spans)

    # 1. "in descending order of patient count", "ascending by age"
    for m in ORDER_OF_RE.finditer(text):
        direction = "ASC" if m.group("dir") in {"ascending", "increasing"} else "DESC"
        intents.append(SortIntent("column", direction, m.group(0).strip(), m.group("col").strip(), None, True,
                                  m.start()))
        spans.append((m.start(), m.end()))

    # 2. "sort <entity> by <col> [dir] (and|then|, ) <col> [dir] ..."
    m = SORT_BY_RE.search(text)
    if m and free(m.start(), m.end()):
        body, offset = m.group("body"), m.start("body")
        cursor = 0
        for seg in [s for s in _SEG_SPLIT.split(body) if s and s.strip()]:
            at = body.find(seg, cursor)
            cursor = at + len(seg)
            d = _direction_in(seg)
            col = seg
            if d:
                col = col.replace(d[2], " ")
            col = re.sub(r"\s+", " ", _FILLER.sub(" ", col)).strip()
            if d and not col:
                intents.append(SortIntent(d[0], d[1], seg.strip(), None, d[3], True, offset + at))
            else:
                ranked = m.group(0).lstrip().startswith("rank")
                intents.append(SortIntent("column", d[1] if d else ("DESC" if ranked else "ASC"), seg.strip(),
                                          col or None, d[3] if d else None, bool(d), offset + at, ranked))
        verb_end = m.start("ent")
        spans.append((m.start(), verb_end))            # the verb
        spans.append((m.end("ent"), m.end()))          # "by ..." (the entity words are kept)

    # 3. "from highest patient count to lowest"
    for m in FROM_TO_RE.finditer(text):
        if free(m.start(), m.end()):
            target, direction, age = SUPERLATIVES[m.group("a")]
            intents.append(SortIntent("column", direction, m.group(0).strip(), m.group("col").strip(), age, True,
                                      m.start()))
            spans.append((m.start(), m.end()))

    # 4. "oldest patients first", "highest net amount first"
    for m in SUP_FIRST_RE.finditer(text):
        if free(m.start(), m.end()):
            target, direction, age = SUPERLATIVES[m.group("sup")]
            intents.append(SortIntent(target, direction, m.group(0).strip(), m.group("col").strip(), age, True,
                                      m.start()))
            spans.append((m.start(), m.end()))

    # 5. bare directions: "ascending", "z to a", "newest first"
    for pat, target, direction in SORT_PATTERNS:
        for m in re.finditer(rf"(?<![a-z0-9])(?:{pat})(?![a-z0-9])", text):
            if free(m.start(), m.end()):
                age = "oldest" if m.group(0).strip() == "oldest first" else None
                intents.append(SortIntent(target, direction, m.group(0).strip(), None, age, True, m.start()))
                spans.append((m.start(), m.end()))

    # A bare direction right after a column-only "sort by X" belongs to that column.
    intents.sort(key=lambda i: i.pos)
    merged: list[SortIntent] = []
    for it in intents:
        prev = merged[-1] if merged else None
        if prev and prev.target == "column" and not prev.explicit and it.column_phrase is None \
                and it.target in {"value", "label", "time"}:
            prev.direction, prev.explicit = it.direction, True
            prev.phrase = it.phrase
            continue
        merged.append(it)

    out = list(text)
    for s, e in spans:
        out[s:e] = " " * (e - s)
    return merged, re.sub(r"\s+", " ", "".join(out)).strip()
