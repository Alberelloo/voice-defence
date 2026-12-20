from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session as OrmSession

from app.cost import session_cost_breakdown
from app.deps import get_db, require_admin
from app.models import AdminUser, Link, Pipeline, Session

router = APIRouter(prefix="/api/v1/admin", tags=["admin-metrics"])


def _duration_s(session: Session) -> float:
    if session.started_at and session.ended_at:
        return max(0.0, (session.ended_at - session.started_at).total_seconds())
    return float(session.user_audio_duration_s or 0.0)


def _model_name(snapshot: dict, key: str) -> str:
    cfg = (snapshot or {}).get(key) or {}
    return str(cfg.get("name") or "")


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
        breakdown = session_cost_breakdown(s.usage_cost)
        cost = breakdown["total_cost"]
        duration_total += duration
        cost_total += cost
        entry = by_pipeline.setdefault(
            str(s.pipeline_id),
            {"sessions": 0, "cost": 0.0, "dialog_cost": 0.0, "verifier_cost": 0.0},
        )
        entry["sessions"] += 1
        entry["cost"] = round(entry["cost"] + cost, 6)
        entry["dialog_cost"] = round(entry["dialog_cost"] + breakdown["dialog_cost"], 6)
        entry["verifier_cost"] = round(entry["verifier_cost"] + breakdown["verifier_cost"], 6)
        entry["cost_avg"] = round(entry["cost"] / max(1, entry["sessions"]), 6)
    return {
        "sessions_total": len(sessions),
        "sessions_completed": sum(1 for s in sessions if s.status == "completed"),
        "sessions_failed": sum(1 for s in sessions if s.status == "failed"),
        "duration_total_s": round(duration_total, 3),
        "cost_total": round(cost_total, 6),
        "cost_currency": "RUB",
        "cost_by_pipeline": by_pipeline,
    }


@router.get("/costs")
def costs(
    db: OrmSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
):
    """Стоимость пайплайнов в рублях с разбивкой по сессиям."""
    pipelines = db.query(Pipeline).order_by(Pipeline.name.asc()).all()
    sessions = db.query(Session).all()
    links = {link.id: link for link in db.query(Link).all()}
    groups: dict[str, dict] = {}
    for pipeline in pipelines:
        groups[str(pipeline.id)] = {
            "pipeline_id": pipeline.id,
            "name": pipeline.name,
            "status": pipeline.status,
            "sessions_count": 0,
            "cost_total": 0.0,
            "cost_avg": 0.0,
            "dialog_cost_total": 0.0,
            "verifier_cost_total": 0.0,
            "dialog_model_name": str((pipeline.dialog_config or {}).get("name") or ""),
            "verifier_model_name": str((pipeline.verifier_config or {}).get("name") or ""),
            "duration_total_s": 0.0,
            "session_statuses": {},
            "link_statuses": {},
            "links_count": 0,
            "items": [],
        }
    total_cost = 0.0
    for session in sessions:
        breakdown = session_cost_breakdown(session.usage_cost)
        pid = str(session.pipeline_id)
        group = groups.get(pid)
        if group is None:
            group = groups.setdefault(
                pid,
                {
                    "pipeline_id": pid,
                    "name": "Без пайплайна",
                    "status": "unknown",
                    "sessions_count": 0,
                    "cost_total": 0.0,
                    "cost_avg": 0.0,
                    "dialog_cost_total": 0.0,
                    "verifier_cost_total": 0.0,
                    "dialog_model_name": "",
                    "verifier_model_name": "",
                    "duration_total_s": 0.0,
                    "session_statuses": {},
                    "link_statuses": {},
                    "links_count": 0,
                    "items": [],
                },
            )
        link = links.get(session.link_id)
        duration = _duration_s(session)
        snapshot = session.config_snapshot or {}
        dialog_model_name = _model_name(snapshot, "dialog_config") or group.get("dialog_model_name", "")
        verifier_model_name = _model_name(snapshot, "verifier_config") or group.get("verifier_model_name", "")
        group["sessions_count"] += 1
        group["cost_total"] = round(group["cost_total"] + breakdown["total_cost"], 6)
        group["dialog_cost_total"] = round(group["dialog_cost_total"] + breakdown["dialog_cost"], 6)
        group["verifier_cost_total"] = round(group["verifier_cost_total"] + breakdown["verifier_cost"], 6)
        group["duration_total_s"] = round(group["duration_total_s"] + duration, 3)
        group["session_statuses"][session.status] = group["session_statuses"].get(session.status, 0) + 1
        group["items"].append(
            {
                "session_id": session.id,
                "student_label": link.student_label if link else "",
                "status": session.status,
                "created_at": session.created_at.isoformat() if session.created_at else None,
                "duration_s": round(duration, 3),
                "dialog_cost": breakdown["dialog_cost"],
                "verifier_cost": breakdown["verifier_cost"],
                "total_cost": breakdown["total_cost"],
                "dialog_model_name": dialog_model_name,
                "verifier_model_name": verifier_model_name,
                "verifier_provider": (session.usage_cost or {}).get("verifier_provider"),
                "verifier_model": (session.usage_cost or {}).get("verifier_model"),
            }
        )
        total_cost += breakdown["total_cost"]
    for link in links.values():
        group = groups.get(str(link.pipeline_id))
        if group is None:
            continue
        group["links_count"] += 1
        group["link_statuses"][link.status] = group["link_statuses"].get(link.status, 0) + 1
    result = []
    for group in groups.values():
        group["cost_total"] = round(group["cost_total"], 6)
        group["dialog_cost_total"] = round(group["dialog_cost_total"], 6)
        group["verifier_cost_total"] = round(group["verifier_cost_total"], 6)
        group["cost_avg"] = (
            round(group["cost_total"] / group["sessions_count"], 6)
            if group["sessions_count"]
            else 0.0
        )
        group["items"].sort(key=lambda item: item["created_at"] or "", reverse=True)
        result.append(group)
    result.sort(key=lambda g: (-float(g["cost_total"]), g["name"].lower()))
    return {
        "currency": "RUB",
        "total_cost": round(total_cost, 6),
        "sessions_total": len(sessions),
        "pipelines": result,
    }
