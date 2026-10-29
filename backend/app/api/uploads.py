"""Dataset upload and controlled import (ADMIN only)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field

from app.config import get_settings
from app.db.hospital import get_hospital
from app.security.deps import client_ip, require
from app.services import audit, imports
from app.services.imports import NON_IMPORTABLE_TABLES, ImportError_

router = APIRouter(prefix="/api/admin/uploads", tags=["uploads"])


class PreviewIn(BaseModel):
    source: str = Field(max_length=200)
    target_table: str = Field(max_length=64)
    mapping: dict[str, str | None]
    strategy: str = "insert_only"


class CommitIn(BaseModel):
    preview_token: str = Field(max_length=128)
    confirm: bool = False


def _job(job_id: str) -> dict:
    job = imports.get_job(job_id)
    if not job:
        raise HTTPException(404, "Upload not found.")
    return job


def _hospital():
    h = get_hospital()
    if not h.available:
        raise HTTPException(503, "The hospital database is unavailable.")
    return h


@router.get("")
def list_uploads(_: dict = Depends(require("uploads.manage"))):
    h = _hospital()
    s = get_settings()
    targets = [{"name": t.name, "row_count": t.row_count, "primary_key": t.primary_key}
               for t in h.require().tables.values() if t.name not in NON_IMPORTABLE_TABLES and t.primary_key]
    return {"jobs": imports.list_jobs(), "targets": sorted(targets, key=lambda t: t["name"]),
            "limits": {"max_upload_mb": s.max_upload_mb, "max_rows": s.max_import_rows,
                       "accepted": ["CSV (.csv, UTF-8 preferred)", "Excel workbook (.xlsx)",
                                    "SQLite database (.sqlite, .sqlite3, .db) — read in isolation"]}}


@router.post("", status_code=201)
async def upload(request: Request, file: UploadFile = File(...), admin: dict = Depends(require("uploads.manage"))):
    s = get_settings()
    data = await file.read(s.max_upload_mb * 1024 * 1024 + 1)
    try:
        job = imports.store_upload(admin, file.filename or "upload", data)
    except ImportError_ as e:
        audit.record("UPLOAD", "rejected", user=admin, ip=client_ip(request),
                     details={"filename": (file.filename or "")[:120], "reason": str(e)})
        raise HTTPException(e.status, str(e)) from e
    audit.record("UPLOAD", "success", user=admin, ip=client_ip(request), target=f"import:{job['id']}",
                 details={"filename": job["filename"], "kind": job["kind"], "size": job["size_bytes"],
                          "sha256": job["sha256"]})
    return job


@router.get("/{job_id}")
def job_detail(job_id: str, _: dict = Depends(require("uploads.manage"))):
    job = _job(job_id)
    job = {k: v for k, v in job.items() if k != "stored_path"}
    for k in ("mapping", "summary"):
        job[k] = json.loads(job[k]) if job.get(k) else None
    try:
        job["sources"] = imports.list_sources(job["kind"], Path(imports.get_job(job_id)["stored_path"])) \
            if job["status"] not in {"cancelled"} else []
    except (ImportError_, FileNotFoundError):
        job["sources"] = []
    return job


@router.get("/{job_id}/inspect")
def inspect(job_id: str, source: str, target: str | None = None, _: dict = Depends(require("uploads.manage"))):
    job = _job(job_id)
    if job["status"] in {"committed", "cancelled", "committing"}:
        raise HTTPException(409, f"This upload is {job['status']}.")
    h = _hospital()
    try:
        info = imports.inspect(job, source, h)
    except ImportError_ as e:
        raise HTTPException(e.status, str(e)) from e
    if target:
        t = h.require().get(target)
        if not t or t.name in NON_IMPORTABLE_TABLES:
            raise HTTPException(400, "Unknown or non-importable destination table.")
        info["suggested_mapping"] = imports.suggest_mapping(info["headers"], t)
    chosen = target or (info["suggested_targets"][0]["table"] if info["suggested_targets"] else None)
    if chosen:
        t = h.require().get(chosen)
        info["target_schema"] = {"table": t.name, "primary_key": t.primary_key, "row_count": t.row_count,
                                 "columns": [{"name": c.name, "type": c.type, "references": c.references,
                                              "required": c.name == t.primary_key or (c.null_count == 0 and t.row_count > 0),
                                              "values": c.categorical_values} for c in t.columns]}
    return info


@router.post("/{job_id}/preview")
def preview(job_id: str, body: PreviewIn, request: Request, admin: dict = Depends(require("uploads.manage"))):
    job = _job(job_id)
    if job["status"] not in {"uploaded", "previewed", "failed"}:
        raise HTTPException(409, f"This upload is {job['status']} and cannot be previewed.")
    h = _hospital()
    try:
        v = imports.validate_import(job, body.source, body.target_table, body.mapping, body.strategy, h)
    except ImportError_ as e:
        raise HTTPException(e.status, str(e)) from e
    summary = v.summary()
    token = imports.preview_token(job, body.source, body.target_table, body.mapping, body.strategy)
    imports.update_job(job_id, status="previewed", source_name=body.source, target_table=body.target_table,
                       mapping=json.dumps(body.mapping), strategy=body.strategy, summary=json.dumps(summary, default=str))
    audit.record("IMPORT_PREVIEW", "success", user=admin, ip=client_ip(request), target=f"import:{job_id}",
                 details={"target": body.target_table, "strategy": body.strategy,
                          **{k: summary[k] for k in ("total_rows", "insert", "update", "skipped", "rejected")}})
    return {"summary": summary, "preview_token": token,
            "can_commit": (summary["insert"] + summary["update"]) > 0,
            "message": "Preview only — the database has not been changed."}


@router.post("/{job_id}/commit")
def commit(job_id: str, body: CommitIn, request: Request, admin: dict = Depends(require("uploads.manage"))):
    if not body.confirm:
        raise HTTPException(400, "Explicit confirmation is required to import.")
    job = _job(job_id)
    if job["status"] == "committed":
        raise HTTPException(409, "This upload has already been imported.")
    if job["status"] != "previewed":
        raise HTTPException(409, "Preview the import before committing.")
    mapping = json.loads(job["mapping"])
    expected = imports.preview_token(job, job["source_name"], job["target_table"], mapping, job["strategy"])
    if body.preview_token != expected:
        raise HTTPException(409, "The preview is out of date. Preview the import again.")
    if not imports.claim_for_commit(job_id):
        raise HTTPException(409, "This import is already being processed.")
    h = _hospital()
    ip = client_ip(request)
    try:
        # Re-validate against the current database state (it may have changed since the preview).
        v = imports.validate_import(job, job["source_name"], job["target_table"], mapping, job["strategy"], h)
        if not (v.to_insert or v.to_update):
            raise ImportError_("Nothing to import after re-validation.", 409)
        backup = imports.backup_working_copy(h)
        result = imports.commit_import(v, h.require().get(job["target_table"]), mapping, h)
    except Exception as e:  # noqa: BLE001 - every failure is recorded, rolled back and reported
        msg = str(e) if isinstance(e, ImportError_) else "The import failed and was rolled back."
        imports.update_job(job_id, status="failed", summary=json.dumps({**json.loads(job["summary"] or "{}"),
                                                                        "error": msg}, default=str))
        audit.record("IMPORT_COMMIT", "failed", user=admin, ip=ip, target=f"import:{job_id}",
                     details={"target": job["target_table"], "error": msg[:300]})
        raise HTTPException(getattr(e, "status", 500), msg) from e
    h.refresh_catalog()
    summary = {**v.summary(), **result, "backup": Path(backup).name}
    imports.update_job(job_id, status="committed", backup_path=str(backup), summary=json.dumps(summary, default=str))
    audit.record("IMPORT_COMMIT", "success", user=admin, ip=ip, target=f"import:{job_id}",
                 details={"target": job["target_table"], "filename": job["filename"], "sha256": job["file_sha256"],
                          "inserted": result["inserted"], "updated": result["updated"],
                          "skipped": len(v.skipped), "rejected": len(v.rejected), "backup": Path(backup).name})
    return {"message": "Import committed.", "result": summary}


@router.delete("/{job_id}")
def cancel(job_id: str, request: Request, admin: dict = Depends(require("uploads.manage"))):
    job = _job(job_id)
    if job["status"] in {"committed", "committing"}:
        raise HTTPException(409, "Committed imports cannot be cancelled.")
    shutil.rmtree(Path(job["stored_path"]).parent, ignore_errors=True)
    imports.update_job(job_id, status="cancelled")
    audit.record("UPLOAD_CANCEL", "success", user=admin, ip=client_ip(request), target=f"import:{job_id}")
    return {"message": "Upload cancelled and staged file deleted."}
