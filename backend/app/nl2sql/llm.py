"""Client for the hospital's central Ollama + Qwen server. No paid or cloud API is used.

Ollama runs on one central hospital server; this backend is its only client. Browsers never talk
to Ollama, and no user device needs Ollama or the model installed. The server address comes from
``MEDNEXUS_OLLAMA_URL`` and must be on the private network.

* Every request is independent (its own HTTP call with its own prompt), so concurrent users can
  never receive each other's SQL or results.
* ``MEDNEXUS_OLLAMA_MAX_CONCURRENCY`` requests run at once; others wait their turn up to
  ``MEDNEXUS_OLLAMA_QUEUE_TIMEOUT_SECONDS`` and are then answered by the rule engine.
* Downtime, timeouts and the model still loading on the server are handled: loading is retried,
  anything else raises ``ModelUnavailable`` and the pipeline falls back to the rule engine.

``status()`` reports honestly whether the configured model is actually reachable and installed; the
pipeline never claims model output when the model was not called.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import re
import socket
import threading
import time
from urllib.parse import urlparse

import httpx

from app.config import get_settings

log = logging.getLogger("mednexus.llm")
_status_cache: dict = {"at": 0.0, "value": None}
_slots_lock = threading.Lock()
_slots: dict = {"n": None, "sem": None}


class ModelUnavailable(RuntimeError):
    pass


def _headers() -> dict:
    key = get_settings().ollama_api_key
    return {"Authorization": f"Bearer {key}"} if key else {}


def _semaphore() -> threading.BoundedSemaphore:
    n = max(1, int(get_settings().ollama_max_concurrency))
    with _slots_lock:
        if _slots["n"] != n:
            _slots.update(n=n, sem=threading.BoundedSemaphore(n))
        return _slots["sem"]


def endpoint_problem(url: str | None = None) -> str | None:
    """Why the configured Ollama URL must not be used (None = acceptable). The central AI server must
    sit on the hospital's private network; a public address would expose the model API."""
    s = get_settings()
    url = url or s.ollama_url
    u = urlparse(url)
    if u.scheme not in {"http", "https"} or not u.hostname:
        return f"MEDNEXUS_OLLAMA_URL must be an http(s) URL with a host (got {url!r})."
    if not s.ollama_require_private:
        return None
    try:
        addrs = {ai[4][0] for ai in socket.getaddrinfo(u.hostname, u.port or 11434, proto=socket.IPPROTO_TCP)}
    except OSError:
        return None  # unresolved now; reported as unreachable by status()
    public = [a for a in addrs if not (ipaddress.ip_address(a.split("%")[0]).is_private
                                       or ipaddress.ip_address(a.split("%")[0]).is_loopback)]
    if public:
        return (f"The Ollama server {u.hostname} resolves to a public address ({', '.join(sorted(public))}). The AI "
                "server must be reachable only on the hospital's private network.")
    return None


def status(force: bool = False) -> dict:
    s = get_settings()
    if s.nl_engine == "rules":
        return {"available": False, "provider": "none", "model": None,
                "detail": "Model disabled by configuration (MEDNEXUS_NL_ENGINE=rules)."}
    now = time.monotonic()
    if not force and _status_cache["value"] and now - _status_cache["at"] < 30:
        return _status_cache["value"]
    problem = endpoint_problem()
    if problem:
        value = {"available": False, "provider": "ollama (central server)", "model": s.ollama_model, "detail": problem}
        _status_cache.update(at=now, value=value)
        return value
    try:
        r = httpx.get(f"{s.ollama_url}/api/tags", timeout=3, headers=_headers())
        r.raise_for_status()
        names = [m.get("name") for m in r.json().get("models", [])]
        installed = s.ollama_model in names or f"{s.ollama_model}:latest" in names
        value = {"available": installed, "provider": "ollama (central server)", "model": s.ollama_model,
                 "detail": "Model installed and reachable." if installed else
                 f"Ollama is running but model '{s.ollama_model}' is not installed. Installed: {', '.join(names) or 'none'}."}
    except (httpx.HTTPError, ValueError) as e:
        value = {"available": False, "provider": "ollama (central server)", "model": s.ollama_model,
                 "detail": f"Ollama not reachable at {s.ollama_url} ({type(e).__name__})."}
    _status_cache.update(at=now, value=value)
    return value


def generate(prompt: str, max_tokens: int = 400, force_json: bool = False) -> str:
    """One independent request to the central model. Waits for a free slot (bounded), retries while
    the model is loading on the server, and raises ``ModelUnavailable`` on downtime or timeout."""
    s = get_settings()
    if not status()["available"]:
        raise ModelUnavailable(status()["detail"])
    payload = {
        "model": s.ollama_model, "prompt": prompt, "stream": False, "keep_alive": s.ollama_keep_alive,
        "options": {"temperature": 0, "num_predict": max_tokens, "num_ctx": 8192},
    }
    if s.llm_structured_output or force_json:
        payload["format"] = "json"  # the model must return the structured plan, not free text
    sem = _semaphore()
    if not sem.acquire(timeout=max(0.0, s.ollama_queue_timeout_seconds)):
        raise ModelUnavailable("The central AI server is busy with other requests; try again shortly.")
    try:
        attempts = max(1, int(s.ollama_load_retries) + 1)
        for attempt in range(attempts):
            try:
                r = httpx.post(f"{s.ollama_url}/api/generate", json=payload, headers=_headers(),
                               timeout=httpx.Timeout(s.ollama_timeout_seconds, connect=5.0))
            except httpx.TimeoutException as e:
                raise ModelUnavailable("The central AI server did not answer in time.") from e
            except httpx.HTTPError as e:
                _status_cache["value"] = None
                raise ModelUnavailable(f"Model call failed: {type(e).__name__}") from e
            loading = r.status_code == 503 or (r.status_code >= 500 and "loading" in r.text.lower())
            if loading and attempt + 1 < attempts:
                log.info("central model is loading; retry %d/%d", attempt + 1, attempts - 1)
                time.sleep(min(8.0, 1.5 * (attempt + 1)))
                continue
            if r.status_code >= 400:
                _status_cache["value"] = None
                raise ModelUnavailable(f"Model call failed: HTTP {r.status_code}")
            try:
                return r.json().get("response", "")
            except ValueError as e:
                raise ModelUnavailable("The central AI server returned an unreadable response.") from e
        raise ModelUnavailable("The model is still loading on the central AI server.")
    finally:
        sem.release()


PLAN_KEYS = ("intent", "tables", "columns", "filters", "group_by", "order_by", "aggregations", "joins",
             "date_range", "limit", "assumptions", "ambiguities", "sql")


def parse_structured(text: str) -> dict | None:
    """The model's structured plan (JSON object with a ``sql`` key), or None when it replied with
    anything else. The plan is *data to validate*: nothing in it is executed or trusted as-is."""
    if not text:
        return None
    body = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", body, re.S)
    if fence:
        body = fence.group(1)
    if not body.startswith("{"):
        return None
    try:
        data = json.loads(body)
    except ValueError:
        return None
    if not isinstance(data, dict) or not ({"sql", "cannot_answer"} & set(data)):
        return None

    def as_list(v) -> list:
        if v is None or v == "":
            return []
        return [x for x in v if x not in (None, "")] if isinstance(v, list) else [v]

    plan = {k: data.get(k) for k in PLAN_KEYS}
    for k in ("tables", "columns", "filters", "group_by", "order_by", "aggregations", "joins", "assumptions",
              "ambiguities"):
        plan[k] = as_list(plan[k])
    plan["tables"] = [str(t).lower() for t in plan["tables"] if isinstance(t, str)]
    plan["intent"] = str(plan["intent"] or "")[:60] or None
    plan["sql"] = plan["sql"].strip().rstrip(";").strip() if isinstance(plan["sql"], str) else None
    reason = data.get("cannot_answer")
    plan["cannot_answer"] = str(reason)[:300] if reason else None
    return plan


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
