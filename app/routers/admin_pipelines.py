from __future__ import annotations

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.orm import Session as OrmSession

from app.audit import write_audit
from app.deps import get_db, require_admin
from app.errors import ApiError
from app.models import AdminUser, DialogModel, Pipeline, VerifierModel
from app.student_texts import merge_student_texts

router = APIRouter(prefix="/api/v1/admin/pipelines", tags=["pipelines"])

_STATUS_TRANSITIONS = {
    "draft": {"draft", "active", "archived"},
    "active": {"active", "archived"},
    "archived": {"archived"},
}


class PipelineIn(BaseModel):
    name: str = Field(min_length=1)
    dialog_model_id: UUID
    verifier_model_id: UUID
    allowed_file_types: list[str]
    max_file_size_bytes: int = Field(default=10_000_000, gt=0)
    max_total_bytes: int = Field(default=50_000_000, gt=0)
    max_files: int = Field(default=20, gt=0)
    default_duration_s: int = Field(default=900, gt=0)
    consent_text: str = ""
    student_texts: dict | None = None
    status: Literal["draft", "active", "archived"] = "draft"

    @model_validator(mode="after")
    def _validate(self):
        if not self.allowed_file_types:
            raise ValueError("allowed_file_types must not be empty")
        if self.max_total_bytes < self.max_file_size_bytes:
            raise ValueError("max_total_bytes must be >= max_file_size_bytes")
        return self


def _dialog_snapshot(m: DialogModel) -> dict:
    return {
        "id": m.id,
        "version": m.version,
        "name": m.name,
        "provider": m.provider,
        "model_id": m.model_id,
        "voice": m.voice,
        "language": m.language,
        "role_prompt": m.role_prompt,
        "question_bank": m.question_bank,
        "probing_instructions": m.probing_instructions,
        "turn_detection": m.turn_detection,
        "file_access": m.file_access,
        "max_turns": m.max_turns,
        "max_duration_s": m.max_duration_s,
    }


def _verifier_snapshot(m: VerifierModel) -> dict:
    return {
        "id": m.id,
        "version": m.version,
        "name": m.name,
        "provider": m.provider,
        "model_id": m.model_id,
        "role_prompt": m.role_prompt,
        "criteria": m.criteria,
        "reference_materials": m.reference_materials,
        "output_schema": m.output_schema,
    }


def _serialize(p: Pipeline) -> dict:
    return {
        "id": p.id,
        "name": p.name,
        "dialog_model_id": p.dialog_model_id,
        "verifier_model_id": p.verifier_model_id,
        "dialog_config": p.dialog_config,
        "verifier_config": p.verifier_config,
        "allowed_file_types": p.allowed_file_types,
        "max_file_size_bytes": p.max_file_size_bytes,
        "max_total_bytes": p.max_total_bytes,
        "max_files": p.max_files,
        "default_duration_s": p.default_duration_s,
        "consent_text": p.consent_text,
        "student_texts": merge_student_texts(p.student_texts),
        "status": p.status,
        "created_at": p.created_at.isoformat() if p.created_at else None,
        "updated_at": p.updated_at.isoformat() if p.updated_at else None,
    }


def _resolve_models(db: OrmSession, dialog_id: UUID, verifier_id: UUID):
    dialog = db.get(DialogModel, str(dialog_id))
    verifier = db.get(VerifierModel, str(verifier_id))
    if dialog is None:
        raise ApiError(422, "validation_error", "dialog_model_id not found")
    if verifier is None:
        raise ApiError(422, "validation_error", "verifier_model_id not found")
    return dialog, verifier


@router.post("", status_code=201)
def create_pipeline(
    payload: PipelineIn,
    db: OrmSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
):
    dialog, verifier = _resolve_models(db, payload.dialog_model_id, payload.verifier_model_id)
    data = payload.model_dump()
    data["dialog_model_id"] = str(payload.dialog_model_id)
    data["verifier_model_id"] = str(payload.verifier_model_id)
    data["student_texts"] = payload.student_texts or {}
    data["dialog_config"] = _dialog_snapshot(dialog)
    data["verifier_config"] = _verifier_snapshot(verifier)
    pipeline = Pipeline(**data)
    db.add(pipeline)
    db.flush()
    write_audit(db, actor=admin.email, action="create", entity="pipeline", entity_id=pipeline.id)
    db.commit()
    db.refresh(pipeline)
    return _serialize(pipeline)


@router.get("")
def list_pipelines(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: OrmSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
):
    query = db.query(Pipeline)
    total = query.count()
    items = query.order_by(Pipeline.created_at.desc()).offset(offset).limit(limit).all()
    return {"items": [_serialize(p) for p in items], "total": total}


@router.get("/{pipeline_id}")
def get_pipeline(
    pipeline_id: UUID,
    db: OrmSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
):
    pipeline = db.get(Pipeline, str(pipeline_id))
    if pipeline is None:
        raise ApiError(404, "not_found", "Pipeline not found")
    return _serialize(pipeline)


@router.put("/{pipeline_id}")
def update_pipeline(
    pipeline_id: UUID,
    payload: PipelineIn,
    db: OrmSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
):
    pipeline = db.get(Pipeline, str(pipeline_id))
    if pipeline is None:
        raise ApiError(404, "not_found", "Pipeline not found")

    if payload.status not in _STATUS_TRANSITIONS.get(pipeline.status, set()):
        raise ApiError(422, "validation_error", f"Invalid status transition: {pipeline.status} -> {payload.status}")

    dialog_changed = str(payload.dialog_model_id) != str(pipeline.dialog_model_id)
    verifier_changed = str(payload.verifier_model_id) != str(pipeline.verifier_model_id)
    if dialog_changed or verifier_changed:
        dialog, verifier = _resolve_models(db, payload.dialog_model_id, payload.verifier_model_id)
        pipeline.dialog_config = _dialog_snapshot(dialog)
        pipeline.verifier_config = _verifier_snapshot(verifier)

    data = payload.model_dump()
    data["dialog_model_id"] = str(payload.dialog_model_id)
    data["verifier_model_id"] = str(payload.verifier_model_id)
    student_texts = data.pop("student_texts", None)
    for key, value in data.items():
        setattr(pipeline, key, value)
    if student_texts is not None:
        pipeline.student_texts = student_texts
    write_audit(db, actor=admin.email, action="update", entity="pipeline", entity_id=pipeline.id)
    db.commit()
    db.refresh(pipeline)
    return _serialize(pipeline)
