from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session as OrmSession

from app.deps import get_db, require_admin
from app.models import AdminUser, Session

router = APIRouter(prefix="/api/v1/admin", tags=["admin-metrics"])


def _duration_s(session: Session) -> float:
    if session.started_at and session.ended_at:
        return max(0.0, (session.ended_at - session.started_at).total_seconds())
    return float(session.user_audio_duration_s or 0.0)


@router.get("/metrics")
def metrics(
    db: OrmSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
):
    sessions = db.query(Session).all()
    by_pipeline: dict = {}
    duration_total = 0.0
    cost_total = 0.0
    for s in sessions:
        duration = _duration_s(s)
        cost = float((s.usage_cost or {}).get("cost") or 0.0)
        duration_total += duration
        cost_total += cost
        entry = by_pipeline.setdefault(str(s.pipeline_id), {"sessions": 0, "cost": 0.0})
        entry["sessions"] += 1
        entry["cost"] = round(entry["cost"] + cost, 6)
    return {
        "sessions_total": len(sessions),
        "sessions_completed": sum(1 for s in sessions if s.status == "completed"),
        "sessions_failed": sum(1 for s in sessions if s.status == "failed"),
        "duration_total_s": round(duration_total, 3),
        "cost_total": round(cost_total, 6),
        "cost_by_pipeline": by_pipeline,
    }
