from __future__ import annotations

import json
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.orm import Session as OrmSession

from app.audit import write_audit
from app.config import Settings, get_settings
from app.deps import get_db, require_admin
from app.errors import ApiError
from app.models import AdminUser, VerifierModel

router = APIRouter(prefix="/api/v1/admin/verifier-models", tags=["verifier-models"])


class CriterionLevel(BaseModel):
    level: int = Field(ge=0)
    description: str = ""


class Criterion(BaseModel):
    id: str = Field(min_length=1)
    label: str = Field(min_length=1)
    levels: list[CriterionLevel]


class VerifierModelIn(BaseModel):
    name: str = Field(min_length=1)
    provider: str = Field(min_length=1)
    model_id: str | None = None
    role_prompt: str = ""
    criteria: list[Criterion]
    reference_materials: str = ""
    output_schema: dict | None = None

    @model_validator(mode="after")
    def _validate_criteria(self):
        if not self.criteria:
            raise ValueError("criteria must not be empty")
        ids = [c.id for c in self.criteria]
        if len(ids) != len(set(ids)):
            raise ValueError("criteria ids must be unique")
        for criterion in self.criteria:
            if not criterion.levels:
                raise ValueError("criterion must have at least one level")
        return self


def _llm_providers(settings: Settings) -> dict:
    try:
        data = json.loads(settings.llm_providers or "{}")
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _serialize(m: VerifierModel) -> dict:
    return {
        "id": m.id,
        "name": m.name,
        "provider": m.provider,
        "model_id": m.model_id,
        "role_prompt": m.role_prompt,
        "criteria": m.criteria,
        "reference_materials": m.reference_materials,
        "output_schema": m.output_schema,
        "version": m.version,
        "created_at": m.created_at.isoformat() if m.created_at else None,
        "updated_at": m.updated_at.isoformat() if m.updated_at else None,
    }


def _assert_provider(provider: str, settings: Settings) -> None:
    if provider not in _llm_providers(settings):
        raise ApiError(422, "validation_error", f"Unknown LLM provider: {provider}")


@router.post("", status_code=201)
def create_verifier_model(
    payload: VerifierModelIn,
    settings: Settings = Depends(get_settings),
    db: OrmSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
):
    _assert_provider(payload.provider, settings)
    model = VerifierModel(version=1, **payload.model_dump())
    db.add(model)
    db.flush()
    write_audit(db, actor=admin.email, action="create", entity="verifier_model", entity_id=model.id)
    db.commit()
    db.refresh(model)
    return _serialize(model)


@router.get("")
def list_verifier_models(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: OrmSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
):
    query = db.query(VerifierModel)
    total = query.count()
    items = query.order_by(VerifierModel.created_at.desc()).offset(offset).limit(limit).all()
    return {"items": [_serialize(m) for m in items], "total": total}


@router.get("/{model_id}")
def get_verifier_model(
    model_id: UUID,
    db: OrmSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
):
    model = db.get(VerifierModel, str(model_id))
    if model is None:
        raise ApiError(404, "not_found", "Verifier model not found")
    return _serialize(model)


@router.put("/{model_id}")
def update_verifier_model(
    model_id: UUID,
    payload: VerifierModelIn,
    settings: Settings = Depends(get_settings),
    db: OrmSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
):
    model = db.get(VerifierModel, str(model_id))
    if model is None:
        raise ApiError(404, "not_found", "Verifier model not found")
    _assert_provider(payload.provider, settings)
    for key, value in payload.model_dump().items():
        setattr(model, key, value)
    model.version += 1
    write_audit(db, actor=admin.email, action="update", entity="verifier_model", entity_id=model.id)
    db.commit()
    db.refresh(model)
    return _serialize(model)
