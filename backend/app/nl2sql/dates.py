"""Relative and named date expressions → concrete, half-open date ranges.

"last month", "previous year", "today", "past 30 days", "in March 2025", "Q2 2025" … are resolved
against *today in the configured timezone* (``MEDNEXUS_TIMEZONE``) and turned into literal ISO
bounds, so the SQL shown to the user states exactly which dates were used.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from app.config import get_settings

MONTHS = {m: i + 1 for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
     "november", "december"])}
MONTHS.update({"jan": 1, "feb": 2, "mar": 3, "apr": 4, "jun": 6, "jul": 7, "aug": 8, "sep": 9, "sept": 9,
               "oct": 10, "nov": 11, "dec": 12})
_MONTH_ALT = "|".join(sorted(MONTHS, key=len, reverse=True))


@dataclass
class DateRange:
    start: date        # inclusive
    end: date          # exclusive
    label: str         # "last month (2026-10-01 to 2026-10-31)"
    phrase: str        # the words in the question that produced it
    name: str = ""     # short name: "last month"
    assumption: str | None = None


def today() -> date:
    """Today's date in the configured timezone (falls back to the server's local date)."""
    tz = get_settings().timezone
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo(tz)).date()
    except Exception:  # noqa: BLE001 - unknown zone or no tz database on this machine
        return date.today()


def _month_start(d: date, offset: int = 0) -> date:
    idx = d.year * 12 + (d.month - 1) + offset
    return date(idx // 12, idx % 12 + 1, 1)


def _quarter_start(d: date, offset: int = 0) -> date:
    q = (d.month - 1) // 3
    return _month_start(date(d.year, q * 3 + 1, 1), offset * 3)


def _mk(start: date, end: date, name: str, phrase: str, assumption: str | None = None) -> DateRange:
    last = end - timedelta(days=1)
    span = start.isoformat() if last == start else f"{start.isoformat()} to {last.isoformat()}"
    return DateRange(start, end, f"{name} ({span})", phrase, name, assumption)


def extract(q: str, now: date | None = None) -> tuple[list[DateRange], str]:
    """Return the date ranges named in ``q`` (a normalised question) and ``q`` with them removed."""
    d = now or today()
    found: list[tuple[int, DateRange]] = []
    rest = q

    def take(pattern: str, build) -> None:
        nonlocal rest
        while True:
            m = re.search(pattern, rest)
            if not m:
                return
            rng = build(m)
            if rng is None:
                return
            found.append((m.start(), rng))
            rest = rest[: m.start()] + " " * (m.end() - m.start()) + rest[m.end():]

    lead = r"(?:(?:in|during|for|from|over|within|of|on)\s+)?(?:the\s+)?"

    def rolling(m):
        n, unit = int(m.group(1)), m.group(2)
        if unit.startswith("day"):
            start = d - timedelta(days=n)
        elif unit.startswith("week"):
            start = d - timedelta(weeks=n)
        elif unit.startswith("month"):
            start = _month_start(d, -n).replace(day=min(d.day, 28))
        else:
            start = date(d.year - n, d.month, min(d.day, 28))
        return _mk(start, d + timedelta(days=1), f"last {n} {unit}", m.group(0).strip())

    take(rf"\b{lead}(?:last|past|previous)\s+(\d{{1,4}})\s+(days?|weeks?|months?|years?)\b", rolling)
    take(r"\b(?:year to date|ytd|so far this year)\b",
         lambda m: _mk(date(d.year, 1, 1), d + timedelta(days=1), "year to date", m.group(0)))

    def named(m):
        which, unit = m.group(1), m.group(2)
        back = 0 if which in {"this", "current"} else -1
        if unit == "week":
            start = d - timedelta(days=d.weekday()) + timedelta(weeks=back)
            end = start + timedelta(days=7)
        elif unit == "month":
            start, end = _month_start(d, back), _month_start(d, back + 1)
        elif unit == "quarter":
            start, end = _quarter_start(d, back), _quarter_start(d, back + 1)
        else:
            start, end = date(d.year + back, 1, 1), date(d.year + back + 1, 1, 1)
        name = ("this" if back == 0 else "last") + f" {unit}"
        return _mk(start, end, name, m.group(0).strip())

    take(rf"\b{lead}(this|current|last|previous|past|prior)\s+(week|month|quarter|year)\b", named)

    def single_day(m):
        word = m.group(1)
        day = d + timedelta(days={"today": 0, "yesterday": -1, "tomorrow": 1}[word])
        return _mk(day, day + timedelta(days=1), word, m.group(0).strip())

    take(r"\b(today|yesterday|tomorrow)\b", single_day)

    def quarter(m):
        qn, year = int(m.group(1)), int(m.group(2))
        if not 1 <= qn <= 4:
            return None
        start = date(year, (qn - 1) * 3 + 1, 1)
        return _mk(start, _month_start(start, 3), f"Q{qn} {year}", m.group(0).strip())

    take(rf"\b{lead}(?:q|quarter\s+)([1-4])\s+(?:of\s+)?(20\d\d)\b", quarter)

    def month_year(m):
        month, year = MONTHS[m.group(1)], m.group(2)
        assumption = None
        if year:
            y = int(year)
        else:
            y = d.year if month <= d.month else d.year - 1
            assumption = f"'{m.group(1).capitalize()}' was read as {m.group(1).capitalize()} {y} (the most recent one)."
        start = date(y, month, 1)
        return _mk(start, _month_start(start, 1), f"{m.group(1).capitalize()} {y}", m.group(0).strip(), assumption)

    # "may" is also a verb, so a bare month needs a leading preposition.
    take(rf"\b{lead}({_MONTH_ALT})\s+(?:of\s+)?(20\d\d)\b", month_year)
    take(rf"\b(?:in|during|for)\s+(?:the\s+month\s+of\s+)?({_MONTH_ALT})\b()", month_year)

    def on_day(m):
        try:
            day = date.fromisoformat(m.group(1))
        except ValueError:
            return None
        return _mk(day, day + timedelta(days=1), m.group(1), m.group(0).strip())

    take(r"\bon\s+(\d{4}-\d{2}-\d{2})\b", on_day)

    found.sort(key=lambda x: x[0])
    return [r for _, r in found], re.sub(r"\s+", " ", rest).strip()


def condition(ref: str, rng: DateRange, iso: bool = True) -> str:
    """SQL predicate for a TEXT date/datetime column. ISO text compares correctly as text; any other
    stored format is passed through SQLite's date() first."""
    col = ref if iso else f"date({ref})"
    return f"({col} >= '{rng.start.isoformat()}' AND {col} < '{rng.end.isoformat()}')"
