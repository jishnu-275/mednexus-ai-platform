"""Administrator-editable application settings stored in the application database.

Values here override the environment defaults at runtime. Only the keys below exist; each has
a validator. Secrets (SMTP credentials etc.) are never stored here — they stay in the environment.
"""

from __future__ import annotations

from datetime import datetime, timezone

from app.config import get_settings
from app.db.appdb import get_appdb

EDITABLE = {
    "registration_mode": {"type": "choice", "choices": ["open", "approval", "disabled"],
                          "label": "Public Analyst self-registration"},
    "invitation_expiry_hours": {"type": "int", "min": 1, "max": 336, "label": "Invitation validity (hours)"},
    "hospital_name": {"type": "text", "max": 120, "label": "Hospital name shown in invitations"},
}


def _default(key: str):
    return getattr(get_settings(), key)


def get(key: str):
    if key not in EDITABLE:
        raise KeyError(key)
    with get_appdb().session() as conn:
        row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
    if row is None:
        return _default(key)
    return int(row["value"]) if EDITABLE[key]["type"] == "int" else row["value"]


def all_settings() -> list[dict]:
    with get_appdb().session() as conn:
        rows = {r["key"]: dict(r) for r in conn.execute("SELECT * FROM app_settings")}
    out = []
    for key, spec in EDITABLE.items():
        r = rows.get(key)
        out.append({"key": key, **spec, "value": get(key), "default": _default(key), "overridden": r is not None,
                    "updated_at": r["updated_at"] if r else None})
    return out


def validate(key: str, value) -> str:
    spec = EDITABLE.get(key)
    if not spec:
        raise ValueError(f"Unknown setting '{key}'.")
    if spec["type"] == "choice":
        if value not in spec["choices"]:
            raise ValueError(f"{spec['label']}: choose one of {', '.join(spec['choices'])}.")
        return str(value)
    if spec["type"] == "int":
        try:
            v = int(value)
        except (TypeError, ValueError) as e:
            raise ValueError(f"{spec['label']} must be a whole number.") from e
        if not spec["min"] <= v <= spec["max"]:
            raise ValueError(f"{spec['label']} must be between {spec['min']} and {spec['max']}.")
        return str(v)
    v = str(value or "").strip()
    if not v or len(v) > spec["max"] or any(ch in v for ch in "<>{}"):
        raise ValueError(f"{spec['label']} must be 1–{spec['max']} plain characters.")
    return v


def set_value(key: str, value, user_id: int) -> None:
    stored = validate(key, value)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    with get_appdb().session() as conn:
        conn.execute("INSERT INTO app_settings (key, value, updated_at, updated_by) VALUES (?,?,?,?) "
                     "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at, "
                     "updated_by = excluded.updated_by", (key, stored, now, user_id))
