"""Аудит действий администратора (T16, IN-9)."""

from __future__ import annotations

from sqlalchemy.orm import Session as OrmSession

from app.models import AuditLog


def write_audit(
    db: OrmSession,
    *,
    actor: str,
    action: str,
    entity: str,
    entity_id: str,
    meta: dict | None = None,
) -> None:
    """Добавить запись аудита. Коммит делает вызывающий код."""
    db.add(
        AuditLog(
            actor=actor,
            action=action,
            entity=entity,
            entity_id=str(entity_id),
            meta=meta or {},
        )
    )
