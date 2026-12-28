"""Request-body size limit, enforced before any parsing or authentication.

The framework reads and caches a whole request body before route dependencies run, so a limit
inside a route (or a Pydantic ``max_length``) cannot protect memory: an unauthenticated client
could make the server buffer hundreds of megabytes per request. This pure-ASGI middleware refuses
oversized bodies up front (from ``Content-Length``) and also while streaming (chunked uploads
without a declared length).
"""

from __future__ import annotations

import json

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
DRAIN_CAP = 32 * 1024 * 1024  # most bytes discarded (never stored) so the client can read the 413 reply


class BodyLimitMiddleware:
    def __init__(self, app, default_limit: int, path_limits: dict[tuple[str, str], int] | None = None):
        self.app = app
        self.default_limit = default_limit
        self.path_limits = path_limits or {}  # (method, path prefix) -> bytes

    def _limit(self, scope) -> int:
        method, path = scope["method"], scope["path"]
        for (m, prefix), limit in self.path_limits.items():
            if method == m and path.startswith(prefix):
                return limit
        return self.default_limit

    @staticmethod
    async def _drain(receive) -> None:
        """Read and throw away the rest of the body (bounded). Answering while the client is still
        sending makes many clients see a connection reset instead of the 413 message."""
        seen = 0
        while seen < DRAIN_CAP:
            message = await receive()
            if message["type"] != "http.request":
                return
            seen += len(message.get("body", b""))
            if not message.get("more_body"):
                return

    @staticmethod
    async def _reject(send, limit: int) -> None:
        size = f"{limit // (1024 * 1024)} MB" if limit >= 1024 * 1024 else f"{limit // 1024} KB"
        body = json.dumps({"detail": f"The request is too large (the limit is {size})."}).encode()
        await send({"type": "http.response.start", "status": 413,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                                (b"connection", b"close")]})
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] in SAFE_METHODS:
            return await self.app(scope, receive, send)
        limit = self._limit(scope)
        declared = dict(scope["headers"]).get(b"content-length")
        if declared is not None:
            try:
                if int(declared) > limit:
                    await self._drain(receive)  # discarded, not buffered
                    return await self._reject(send, limit)
            except ValueError:
                pass  # malformed header: the server layer rejects it
        state = {"received": 0, "rejected": False}

        async def limited_receive():
            if state["rejected"]:
                return {"type": "http.request", "body": b"", "more_body": False}
            message = await receive()
            if message["type"] == "http.request":
                state["received"] += len(message.get("body", b""))
                if state["received"] > limit:  # streamed (chunked) body without a declared length
                    state["rejected"] = True
                    if message.get("more_body"):
                        await self._drain(receive)
                    await self._reject(send, limit)
                    return {"type": "http.request", "body": b"", "more_body": False}
            return message

        async def guarded_send(message):
            if not state["rejected"]:  # once we have answered, discard whatever the app says next
                await send(message)

        await self.app(scope, limited_receive, guarded_send)
