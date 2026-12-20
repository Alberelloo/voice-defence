from __future__ import annotations

import hashlib
from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session as OrmSession

from app.deps import get_db
from app.errors import ApiError
from app.models import Link, Pipeline

router = APIRouter(prefix="/api/v1/student", tags=["student"])


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def resolve_link(db: OrmSession, token: str) -> Link:
    link = db.query(Link).filter(Link.token_hash == _hash_token(token)).first()
    if link is None:
        raise ApiError(404, "link_invalid", "Link not found")
    if link.status == "revoked":
        raise ApiError(403, "link_revoked", "Link revoked")
    if link.status == "expired":
        raise ApiError(403, "link_expired", "Link expired")
    if link.expires_at is not None and link.expires_at <= _now():
        raise ApiError(403, "link_expired", "Link expired")
    return link


def _pipeline_of(db: OrmSession, link: Link) -> Pipeline:
    pipeline = db.get(Pipeline, link.pipeline_id)
    if pipeline is None:
        raise ApiError(404, "not_found", "Pipeline not found")
    return pipeline


@router.get("/{token}")
def get_student_page(token: str, db: OrmSession = Depends(get_db)):
    link = resolve_link(db, token)
    pipeline = _pipeline_of(db, link)
    snapshot = link.config_snapshot or {}
    pcfg = snapshot.get("pipeline", {})

    if link.status == "completed":
        return {
            "link": {"status": "completed", "expires_at": link.expires_at.isoformat() if link.expires_at else None},
            "pipeline": {
                "name": pipeline.name,
                "consent_text": pcfg.get("consent_text", ""),
                "allowed_file_types": pcfg.get("allowed_file_types", []),
                "max_file_size_bytes": pcfg.get("max_file_size_bytes", 0),
                "max_total_bytes": pcfg.get("max_total_bytes", 0),
                "max_files": pcfg.get("max_files", 0),
                "default_duration_s": pcfg.get("default_duration_s", 0),
            },
            "student_label": link.student_label,
            "consent_required": True,
            "consent_accepted": link.consent_accepted_at is not None,
            "callable": False,
        }

    if link.status == "created":
        link.status = "opened"
        db.commit()
        db.refresh(link)

    return {
        "link": {"status": link.status, "expires_at": link.expires_at.isoformat() if link.expires_at else None},
        "pipeline": {
            "name": pipeline.name,
            "consent_text": pcfg.get("consent_text", ""),
            "allowed_file_types": pcfg.get("allowed_file_types", []),
            "max_file_size_bytes": pcfg.get("max_file_size_bytes", 0),
            "max_total_bytes": pcfg.get("max_total_bytes", 0),
            "max_files": pcfg.get("max_files", 0),
            "default_duration_s": pcfg.get("default_duration_s", 0),
        },
        "student_label": link.student_label,
        "consent_required": True,
        "consent_accepted": link.consent_accepted_at is not None,
        "callable": link.status == "opened",
    }


@router.post("/{token}/consent")
def accept_consent(token: str, db: OrmSession = Depends(get_db)):
    link = resolve_link(db, token)
    if link.consent_accepted_at is None:
        link.consent_accepted_at = _now()
        db.commit()
        db.refresh(link)
    return {
        "consent_accepted": link.consent_accepted_at is not None,
        "consent_accepted_at": link.consent_accepted_at.isoformat() if link.consent_accepted_at else None,
    }
