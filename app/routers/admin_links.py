from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.orm import Session as OrmSession

from app.audit import write_audit
from app.deps import get_db, require_admin
from app.errors import ApiError
from app.models import AdminUser, Link, Pipeline

router = APIRouter(prefix="/api/v1/admin", tags=["links"])


class LinkGenerateRequest(BaseModel):
    count: int = Field(ge=1, le=100)
    student_labels: list[str] | None = None
    expires_at: datetime | None = None

    @model_validator(mode="after")
    def _labels_length(self):
        if self.student_labels is not None and len(self.student_labels) != self.count:
            raise ValueError("student_labels length must equal count")
        return self


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _snapshot(pipeline: Pipeline) -> dict:
    return {
        "dialog_config": pipeline.dialog_config,
        "verifier_config": pipeline.verifier_config,
        "pipeline": {
            "allowed_file_types": pipeline.allowed_file_types,
            "max_file_size_bytes": pipeline.max_file_size_bytes,
            "max_total_bytes": pipeline.max_total_bytes,
            "max_files": pipeline.max_files,
            "default_duration_s": pipeline.default_duration_s,
            "consent_text": pipeline.consent_text,
        },
    }


def _serialize(link: Link, *, token: str | None = None) -> dict:
    data = {
        "id": link.id,
        "pipeline_id": link.pipeline_id,
        "student_label": link.student_label,
        "status": link.status,
        "expires_at": link.expires_at.isoformat() if link.expires_at else None,
        "consent_accepted_at": link.consent_accepted_at.isoformat() if link.consent_accepted_at else None,
        "created_at": link.created_at.isoformat() if link.created_at else None,
    }
    if token is not None:
        data["url"] = f"/i/{token}"
    return data


@router.post("/pipelines/{pipeline_id}/links", status_code=201)
def generate_links(
    pipeline_id: UUID,
    payload: LinkGenerateRequest,
    db: OrmSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
):
    pipeline = db.get(Pipeline, str(pipeline_id))
    if pipeline is None:
        raise ApiError(404, "not_found", "Pipeline not found")
    if pipeline.status != "active":
        raise ApiError(409, "conflict", "Pipeline is not active")

    expires_at = payload.expires_at
    if expires_at is not None:
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at <= datetime.now(timezone.utc):
            raise ApiError(422, "validation_error", "expires_at must be in the future")

    snapshot = _snapshot(pipeline)
    links = []
    for i in range(payload.count):
        token = secrets.token_urlsafe(32)
        label = payload.student_labels[i] if payload.student_labels is not None else ""
        link = Link(
            pipeline_id=pipeline.id,
            student_label=label,
            token_hash=_hash_token(token),
            status="created",
            expires_at=expires_at,
            config_snapshot=snapshot,
        )
        db.add(link)
        links.append((link, token))
    db.flush()
    for link, _token in links:
        write_audit(db, actor=admin.email, action="generate", entity="link", entity_id=link.id)
    db.commit()
    result = []
    for link, token in links:
        db.refresh(link)
        result.append(_serialize(link, token=token))
    return {"links": result}


@router.get("/pipelines/{pipeline_id}/links")
def list_links(
    pipeline_id: UUID,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: OrmSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
):
    pipeline = db.get(Pipeline, str(pipeline_id))
    if pipeline is None:
        raise ApiError(404, "not_found", "Pipeline not found")
    query = db.query(Link).filter(Link.pipeline_id == str(pipeline_id))
    total = query.count()
    items = query.order_by(Link.created_at.desc()).offset(offset).limit(limit).all()
    return {"items": [_serialize(l) for l in items], "total": total}


@router.post("/links/{link_id}/revoke")
def revoke_link(
    link_id: UUID,
    db: OrmSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
):
    link = db.get(Link, str(link_id))
    if link is None:
        raise ApiError(404, "not_found", "Link not found")
    if link.status not in ("created", "opened"):
        raise ApiError(409, "conflict", f"Cannot revoke link in status {link.status}")
    link.status = "revoked"
    write_audit(db, actor=admin.email, action="revoke", entity="link", entity_id=link.id)
    db.commit()
    db.refresh(link)
    return _serialize(link)
