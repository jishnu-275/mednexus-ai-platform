"""Local model client (Ollama). No paid or remote API is used.

``status()`` reports honestly whether the configured model is actually reachable and
installed; the pipeline never claims model output when the model was not called.
"""

from __future__ import annotations

import re
import time

import httpx

from app.config import get_settings

_status_cache: dict = {"at": 0.0, "value": None}


class ModelUnavailable(RuntimeError):
    pass


def status(force: bool = False) -> dict:
    s = get_settings()
    if s.nl_engine == "rules":
        return {"available": False, "provider": "none", "model": None,
                "detail": "Model disabled by configuration (MEDNEXUS_NL_ENGINE=rules)."}
    now = time.monotonic()
    if not force and _status_cache["value"] and now - _status_cache["at"] < 30:
        return _status_cache["value"]
    try:
        r = httpx.get(f"{s.ollama_url}/api/tags", timeout=3)
        r.raise_for_status()
        names = [m.get("name") for m in r.json().get("models", [])]
        installed = s.ollama_model in names or f"{s.ollama_model}:latest" in names
        value = {"available": installed, "provider": "ollama (local)", "model": s.ollama_model,
                 "detail": "Model installed and reachable." if installed else
                 f"Ollama is running but model '{s.ollama_model}' is not installed. Installed: {', '.join(names) or 'none'}."}
    except (httpx.HTTPError, ValueError) as e:
        value = {"available": False, "provider": "ollama (local)", "model": s.ollama_model,
                 "detail": f"Ollama not reachable at {s.ollama_url} ({type(e).__name__})."}
    _status_cache.update(at=now, value=value)
    return value


def generate(prompt: str, max_tokens: int = 400) -> str:
    s = get_settings()
    if not status()["available"]:
        raise ModelUnavailable(status()["detail"])
    try:
        r = httpx.post(f"{s.ollama_url}/api/generate", json={
            "model": s.ollama_model, "prompt": prompt, "stream": False,
            "options": {"temperature": 0, "num_predict": max_tokens, "num_ctx": 8192},
        }, timeout=s.ollama_timeout_seconds)
        r.raise_for_status()
        return r.json().get("response", "")
    except httpx.HTTPError as e:
        _status_cache["value"] = None
        raise ModelUnavailable(f"Model call failed: {type(e).__name__}") from e


def extract_sql(text: str) -> str | None:
    """Pull a single SQL statement out of model output (handles ``` fences)."""
    if not text:
        return None
    if "CANNOT_ANSWER" in text.upper():
        return None
    fence = re.search(r"```(?:sql|sqlite)?\s*(.*?)```", text, re.S | re.I)
    body = fence.group(1) if fence else text
    m = re.search(r"\b(WITH|SELECT)\b.*", body, re.S | re.I)
    if not m:
        return None
    sql = m.group(0).strip()
    # Keep everything up to the first statement terminator; trailing prose is discarded.
    if ";" in sql:
        sql = sql[: sql.index(";")]
    return sql.strip() or None


def cannot_answer_reason(text: str) -> str | None:
    m = re.search(r"CANNOT_ANSWER:?\s*(.*)", text or "", re.I | re.S)
    return m.group(1).strip().splitlines()[0][:300] if m else None
