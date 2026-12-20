from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session as OrmSession

from app.deps import get_db, require_admin
from app.models import AuditLog, AdminUser

router = APIRouter(prefix="/api/v1/admin", tags=["admin-audit"])


def _serialize(entry: AuditLog) -> dict:
    return {
        "id": entry.id,
        "actor": entry.actor,
        "action": entry.action,
        "entity": entry.entity,
        "entity_id": entry.entity_id,
        "meta": entry.meta,
        "created_at": entry.created_at.isoformat() if entry.created_at else None,
    }


@router.get("/audit")
def list_audit(
    entity: str | None = None,
    action: str | None = None,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: OrmSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
):
    query = db.query(AuditLog)
    if entity:
        query = query.filter(AuditLog.entity == entity)
    if action:
        query = query.filter(AuditLog.action == action)
    total = query.count()
    items = (
        query.order_by(AuditLog.created_at.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    return {"items": [_serialize(i) for i in items], "total": total}
