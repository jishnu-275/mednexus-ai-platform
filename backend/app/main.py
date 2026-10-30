"""MEDNEXUS AI — FastAPI application."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api import admin_users, auth, explorer, insights, invitations, query, uploads, workspace
from app.config import PROJECT_DIR, get_settings
from app.db.appdb import get_appdb
from app.db.hospital import get_hospital

log = logging.getLogger("mednexus")


@asynccontextmanager
async def lifespan(_: FastAPI):
    get_appdb()
    h = get_hospital()
    if h.available:
        log.info("Hospital DB: original=%s working=%s tables=%d", h.original_path, h.working_path, len(h.catalog.tables))
    else:
        log.error("Hospital DB unavailable: %s", h.error)
    yield


app = FastAPI(title="MEDNEXUS AI API", version="1.0.0", lifespan=lifespan,
              description="Healthcare analytics and natural-language querying over the supplied hospital database.")

settings = get_settings()
app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origin_list, allow_credentials=True,
                   allow_methods=["GET", "POST", "PATCH", "DELETE"], allow_headers=["Content-Type", "X-CSRF-Token"],
                   expose_headers=["Content-Disposition", "X-Row-Count", "X-Truncated"])


@app.middleware("http")
async def security_middleware(request: Request, call_next):
    # Reject cross-site state-changing requests (defence in depth alongside SameSite cookies + CSRF token).
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        origin = request.headers.get("origin")
        if origin:
            host = request.headers.get("host", "")
            if origin not in settings.cors_origin_list and urlparse(origin).netloc != host:
                return JSONResponse({"detail": "Cross-origin request rejected."}, status_code=403)
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    if request.url.path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


@app.exception_handler(HTTPException)
async def http_error(_: Request, exc: HTTPException):
    detail = exc.detail
    if isinstance(detail, dict):
        return JSONResponse({"detail": detail.get("message"), "field": detail.get("field")}, status_code=exc.status_code)
    return JSONResponse({"detail": detail}, status_code=exc.status_code, headers=getattr(exc, "headers", None))


@app.exception_handler(RequestValidationError)
async def validation_error(_: Request, exc: RequestValidationError):
    first = exc.errors()[0] if exc.errors() else {}
    loc = ".".join(str(x) for x in first.get("loc", []) if x != "body")
    return JSONResponse({"detail": f"Invalid request: {loc} {first.get('msg', '')}".strip(), "field": loc or None},
                        status_code=422)


@app.exception_handler(Exception)
async def unhandled(_: Request, exc: Exception):
    log.exception("Unhandled error", exc_info=exc)  # full detail in server logs only
    return JSONResponse({"detail": "An unexpected error occurred. The error has been logged."}, status_code=500)


for r in (auth.router, admin_users.router, invitations.admin_router, invitations.public_router, query.router,
          explorer.router, insights.router, uploads.router, workspace.router):
    app.include_router(r)


# Serve the built frontend (single-port deployment) when it exists.
DIST = PROJECT_DIR / "frontend" / "dist"
if DIST.is_dir():
    app.mount("/assets", StaticFiles(directory=DIST / "assets"), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    async def spa(full_path: str):
        if full_path.startswith("api/"):
            raise HTTPException(404, "Not found")
        candidate = (DIST / full_path).resolve()
        if full_path and candidate.is_file() and DIST.resolve() in candidate.parents:
            return FileResponse(candidate)
        return FileResponse(Path(DIST / "index.html"))
