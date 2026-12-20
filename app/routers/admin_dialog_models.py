from __future__ import annotations

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.orm import Session as OrmSession

from app.audit import write_audit
from app.deps import get_db, require_admin
from app.errors import ApiError
from app.models import AdminUser, DialogModel

router = APIRouter(prefix="/api/v1/admin/dialog-models", tags=["dialog-models"])


class QuestionItem(BaseModel):
    id: str = Field(min_length=1)
    text: str = Field(min_length=1)


class DialogModelIn(BaseModel):
    name: str = Field(min_length=1)
    provider: Literal["yandex_realtime", "qwen_omni_realtime"]
    model_id: str | None = None
    voice: str = Field(min_length=1)
    language: str = "ru-RU"
    role_prompt: str = ""
    question_bank: list[QuestionItem] = Field(default_factory=list)
    probing_instructions: str = ""
    turn_detection: dict = Field(
        default_factory=lambda: {
            "type": "server_vad",
            "silence_duration_ms": 1800,
            "threshold": 0.5,
        }
    )
    file_access: bool = True
    max_turns: int = Field(default=20, gt=0)
    max_duration_s: int = Field(default=900, gt=0)

    @model_validator(mode="after")
    def _unique_question_ids(self):
        ids = [q.id for q in self.question_bank]
        if len(ids) != len(set(ids)):
            raise ValueError("question_bank ids must be unique")
        return self


def _serialize(m: DialogModel) -> dict:
    return {
        "id": m.id,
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
        "version": m.version,
        "created_at": m.created_at.isoformat() if m.created_at else None,
        "updated_at": m.updated_at.isoformat() if m.updated_at else None,
    }


@router.post("", status_code=201)
def create_dialog_model(
    payload: DialogModelIn,
    db: OrmSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
):
    model = DialogModel(version=1, **payload.model_dump())
    db.add(model)
    db.flush()
    write_audit(db, actor=admin.email, action="create", entity="dialog_model", entity_id=model.id)
    db.commit()
    db.refresh(model)
    return _serialize(model)


@router.get("")
def list_dialog_models(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: OrmSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
):
    query = db.query(DialogModel)
    total = query.count()
    items = query.order_by(DialogModel.created_at.desc()).offset(offset).limit(limit).all()
    return {"items": [_serialize(m) for m in items], "total": total}


@router.get("/{model_id}")
def get_dialog_model(
    model_id: UUID,
    db: OrmSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
):
    model = db.get(DialogModel, str(model_id))
    if model is None:
        raise ApiError(404, "not_found", "Dialog model not found")
    return _serialize(model)


@router.put("/{model_id}")
def update_dialog_model(
    model_id: UUID,
    payload: DialogModelIn,
    db: OrmSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
):
    model = db.get(DialogModel, str(model_id))
    if model is None:
        raise ApiError(404, "not_found", "Dialog model not found")
    for key, value in payload.model_dump().items():
        setattr(model, key, value)
    model.version += 1
    write_audit(db, actor=admin.email, action="update", entity="dialog_model", entity_id=model.id)
    db.commit()
    db.refresh(model)
    return _serialize(model)
