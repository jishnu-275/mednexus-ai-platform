"""Display ordering for option lists (dropdowns, filters).

Ordinary text options are sorted A→Z, case-insensitively, ignoring surrounding whitespace, with
duplicates removed and the underlying values preserved. Values with an inherent order —
severities, triage colours, priorities, workflow states — keep that order instead. Numbers and
ISO dates sort numerically/chronologically. Database contents are never modified.
"""

from __future__ import annotations

import re

# Value sets whose order carries meaning. Matched by the set of values present (case-insensitive),
# so they apply wherever these values appear, plus a few column-specific workflows.
ORDINAL_SEQUENCES: list[list[str]] = [
    ["Mild", "Moderate", "Severe"],
    ["Low", "Moderate", "High"],
    ["Low", "Medium", "High", "Critical"],
    ["Not applicable", "Low", "Moderate", "High", "Critical"],
    ["Red", "Orange", "Yellow", "Green", "Blue"],
    ["Routine", "Urgent", "STAT"],
    ["Elective", "Urgent", "Emergency"],
    ["I", "II", "III", "IV", "V"],
    ["Raised", "Approved", "Partially received", "Received", "Cancelled"],
    ["Scheduled", "Reported", "Cancelled"],
    ["Pending", "Accepted", "Completed", "Declined"],
    ["Pending", "In progress", "Completed", "Cancelled"],
    ["Left before consultation", "In progress", "Completed", "Cancelled"],
    ["Pending", "Partially paid", "Paid", "Refunded", "Written off"],
    ["Pending", "More information required", "Approved", "Partially approved", "Rejected"],
]

_NUM_RE = re.compile(r"^-?\d+(\.\d+)?$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}(-\d{2})?")


def _key(v) -> str:
    return str(v).strip().casefold()


def sort_values(table: str | None, column: str | None, values) -> list:
    if not values:
        return []
    seen, unique = set(), []
    for v in values:
        k = _key(v)
        if k not in seen:
            seen.add(k)
            unique.append(v)
    keys = {_key(v) for v in unique}
    for seq in ORDINAL_SEQUENCES:
        order = [_key(s) for s in seq]
        if keys <= set(order) and len(keys) >= 2:
            return sorted(unique, key=lambda v: order.index(_key(v)))
    if all(isinstance(v, (int, float)) or _NUM_RE.match(str(v).strip()) for v in unique):
        return sorted(unique, key=lambda v: float(v))
    if all(_DATE_RE.match(str(v).strip()) for v in unique):
        return sorted(unique, key=lambda v: str(v).strip())
    return sorted(unique, key=_key)
