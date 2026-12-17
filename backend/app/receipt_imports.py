"""Application-level request receipts, independent of the MCP transport."""
from __future__ import annotations

import re

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import ImportJob, ImportReceipt

REQUEST_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}\Z")


def validate_request_id(request_id: str) -> None:
    if not REQUEST_ID.fullmatch(request_id):
        raise HTTPException(422, "Invalid import request ID")


def begin_import_write(db: Session) -> None:
    # SQLite has no SELECT FOR UPDATE. Reserve the write lock before reads used for writes.
    if db.get_bind().dialect.name == "sqlite":
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")


def reserve(db: Session, request_id: str, digest: str, raw: dict) -> str:
    """Persist the operation and its Workbench job before normalization starts."""
    validate_request_id(request_id)
    if db.get_bind().dialect.name != "sqlite":
        raise HTTPException(501, "Keyed CSV imports currently require SQLite")
    begin_import_write(db)
    existing = db.get(ImportReceipt, request_id)
    if existing is not None:
        job = db.get(ImportJob, existing.job_id)
        if job is None:
            raise HTTPException(409, "Import receipt has no matching job")
        if job.digest != digest:
            raise HTTPException(409, "Import request ID is bound to a different payload")
    else:
        job = db.scalar(select(ImportJob).where(ImportJob.digest == digest))
        if job is None:
            job = ImportJob(digest=digest, adapter="standard-csv", is_demo=True, raw_data=raw)
            db.add(job)
            db.flush()
        db.add(ImportReceipt(request_id=request_id, job_id=job.id))
    job_id = job.id
    db.commit()
    return job_id


def status_view(request_id: str, job: ImportJob | dict) -> dict:
    def get(name: str):
        return job[name] if isinstance(job, dict) else getattr(job, name)

    return {
        "request_id": request_id,
        "job_id": get("id"),
        "status": get("status"),
        "result": get("result"),
        "error": get("error"),
    }


def get_receipt(db: Session, request_id: str) -> dict:
    validate_request_id(request_id)
    receipt = db.get(ImportReceipt, request_id)
    job = db.get(ImportJob, receipt.job_id) if receipt else None
    if job is None:
        raise HTTPException(404, "Import receipt not found")
    return status_view(request_id, job)
