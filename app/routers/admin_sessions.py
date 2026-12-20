from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy.orm import Session as OrmSession

from app.audit import write_audit
from app.cost import session_cost_breakdown
from app.deps import get_db, require_admin
from app.errors import ApiError
from app.models import (
    AdminUser,
    Assessment,
    Job,
    Link,
    Session,
    SubmissionFile,
    Turn,
)
from app.verification import schedule_verification

router = APIRouter(prefix="/api/v1/admin", tags=["admin-sessions"])


def _now() -> datetime:
    return datetime.now(timezone.utc)


class FinalizeIn(BaseModel):
    criteria_results: list | None = None
    summary: str | None = None
    gaps: list | None = None
    recommended_followup: str | None = None


def _iso(dt) -> str | None:
    return dt.isoformat() if dt else None


def _serialize_assessment(a: Assessment) -> dict:
    return {
        "id": a.id,
        "session_id": a.session_id,
        "status": a.status,
        "criteria_results": a.criteria_results,
        "summary": a.summary,
        "gaps": a.gaps,
        "recommended_followup": a.recommended_followup,
        "verifier_config": a.verifier_config,
        "created_at": _iso(a.created_at),
        "finalized_by": a.finalized_by,
        "finalized_at": _iso(a.finalized_at),
    }


def _duration_s(session: Session) -> float:
    if session.started_at and session.ended_at:
        return max(0.0, (session.ended_at - session.started_at).total_seconds())
    return float(session.user_audio_duration_s or 0.0)


def _serialize_session_card(db: OrmSession, session: Session) -> dict:
    link = db.get(Link, session.link_id)
    turns = (
        db.query(Turn).filter(Turn.session_id == session.id).order_by(Turn.seq.asc()).all()
    )
    files = (
        db.query(SubmissionFile)
        .filter(SubmissionFile.link_id == session.link_id)
        .order_by(SubmissionFile.created_at.asc())
        .all()
    )
    assessment = db.query(Assessment).filter(Assessment.session_id == session.id).first()
    cost = session_cost_breakdown(session.usage_cost)
    snapshot = session.config_snapshot or {}
    dialog_model_name = str((snapshot.get("dialog_config") or {}).get("name") or "")
    verifier_model_name = str((snapshot.get("verifier_config") or {}).get("name") or "")
    return {
        "id": session.id,
        "link_id": session.link_id,
        "pipeline_id": session.pipeline_id,
        "student_label": link.student_label if link else "",
        "status": session.status,
        "duration_s": _duration_s(session),
        "provider": session.provider,
        "model_id": session.model_id,
        "voice": session.voice,
        "language": session.language,
        "usage_cost": session.usage_cost,
        "dialog_cost": cost["dialog_cost"],
        "verifier_cost": cost["verifier_cost"],
        "total_cost": cost["total_cost"],
        "dialog_model_name": dialog_model_name,
        "verifier_model_name": verifier_model_name,
        "currency": "RUB",
        "pause_total_s": session.pause_total_s,
        "pause_count": session.pause_count,
        "error": session.error,
        "started_at": _iso(session.started_at),
        "ended_at": _iso(session.ended_at),
        "created_at": _iso(session.created_at),
        "has_user_audio": bool(session.user_audio_storage_key),
        "turns": [
            {
                "id": t.id,
                "seq": t.seq,
                "role": t.role,
                "text": t.text,
                "ts_start": t.ts_start,
                "ts_end": t.ts_end,
                "thinking_time_s": t.thinking_time_s,
                "audio_duration_s": t.audio_duration_s,
                "agent_audio_storage_key": t.agent_audio_storage_key,
                "tool_events": t.tool_events,
                "barge_in": t.barge_in,
            }
            for t in turns
        ],
        "files": [
            {
                "id": f.id,
                "name": f.name,
                "kind": f.kind,
                "size_bytes": f.size_bytes,
                "sha256": f.sha256,
                "created_at": _iso(f.created_at),
            }
            for f in files
        ],
        "assessment": _serialize_assessment(assessment) if assessment else None,
    }


def _validate_criteria_results(criteria_results, verifier_config: dict) -> None:
    if not isinstance(criteria_results, list):
        raise ApiError(422, "validation_error", "criteria_results must be a list")
    criteria_cfg = (verifier_config or {}).get("criteria") or []
    cfg = {}
    for c in criteria_cfg:
        if isinstance(c, dict) and "id" in c:
            cfg[c["id"]] = c
    for item in criteria_results:
        if not isinstance(item, dict):
            raise ApiError(422, "validation_error", "Invalid criteria_results item")
        cid = item.get("id")
        if not isinstance(cid, str) or not cid:
            raise ApiError(422, "validation_error", "Criterion id is required")
        level = item.get("level")
        if not isinstance(level, int) or isinstance(level, bool):
            raise ApiError(422, "validation_error", "Criterion level must be int")
        if cfg:
            if cid not in cfg:
                raise ApiError(422, "validation_error", f"Unknown criterion: {cid}")
            levels = [
                lv.get("level")
                for lv in cfg[cid].get("levels", [])
                if isinstance(lv, dict)
            ]
            if not levels or level < min(levels) or level > max(levels):
                raise ApiError(422, "validation_error", f"Level out of range for {cid}")


@router.get("/sessions")
def list_sessions(
    pipeline_id: UUID | None = None,
    status: str | None = None,
    q: str | None = None,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: OrmSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
):
    query = db.query(Session).join(Link, Session.link_id == Link.id)
    if pipeline_id is not None:
        query = query.filter(Session.pipeline_id == str(pipeline_id))
    if status:
        query = query.filter(Session.status == status)
    if q:
        query = query.filter(Link.student_label.ilike(f"%{q}%"))
    total = query.count()
    items = (
        query.order_by(Session.created_at.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    return {
        "items": [_serialize_session_card(db, s) for s in items],
        "total": total,
    }


@router.get("/sessions/{session_id}")
def get_session(
    session_id: UUID,
    db: OrmSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
):
    session = db.get(Session, str(session_id))
    if session is None:
        raise ApiError(404, "not_found", "Session not found")
    return _serialize_session_card(db, session)


@router.get("/sessions/{session_id}/user-audio")
def get_user_audio(
    session_id: UUID,
    request: Request,
    db: OrmSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
):
    session = db.get(Session, str(session_id))
    if session is None:
        raise ApiError(404, "not_found", "Session not found")
    key = session.user_audio_storage_key
    if not key:
        raise ApiError(404, "not_found", "User audio not found")
    store = request.app.state.object_store
    if not store.exists(key):
        raise ApiError(404, "not_found", "User audio not found")
    return Response(content=store.get(key), media_type="audio/wav")


@router.get("/turns/{turn_id}/audio")
def get_turn_audio(
    turn_id: UUID,
    request: Request,
    db: OrmSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
):
    turn = db.get(Turn, str(turn_id))
    if turn is None or not turn.agent_audio_storage_key:
        raise ApiError(404, "not_found", "Turn audio not found")
    store = request.app.state.object_store
    if not store.exists(turn.agent_audio_storage_key):
        raise ApiError(404, "not_found", "Turn audio not found")
    return Response(content=store.get(turn.agent_audio_storage_key), media_type="audio/wav")


@router.post("/sessions/{session_id}/assess")
def assess_session(
    session_id: UUID,
    db: OrmSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
):
    session = db.get(Session, str(session_id))
    if session is None:
        raise ApiError(404, "not_found", "Session not found")
    if session.status != "completed":
        raise ApiError(409, "conflict", "Session is not completed")
    assessment = db.query(Assessment).filter(Assessment.session_id == session.id).first()
    if assessment is not None and assessment.status == "finalized":
        raise ApiError(409, "conflict", "Assessment is finalized")
    pending = (
        db.query(Job)
        .filter(Job.type == "verifier", Job.status.in_(["pending", "running"]))
        .all()
    )
    if any((j.payload or {}).get("session_id") == session.id for j in pending):
        raise ApiError(409, "conflict", "Verification already queued")
    schedule_verification(db, session.id)
    entity_id = assessment.id if assessment else session.id
    write_audit(db, actor=admin.email, action="update", entity="assessment", entity_id=entity_id)
    db.commit()
    return {"scheduled": True, "session_id": session.id}


@router.post("/assessments/{assessment_id}/finalize")
def finalize_assessment(
    assessment_id: UUID,
    payload: FinalizeIn | None = None,
    db: OrmSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
):
    assessment = db.get(Assessment, str(assessment_id))
    if assessment is None:
        raise ApiError(404, "not_found", "Assessment not found")
    if assessment.status == "finalized":
        raise ApiError(409, "conflict", "Assessment is already finalized")

    if payload is not None:
        if payload.criteria_results is not None:
            _validate_criteria_results(
                payload.criteria_results, assessment.verifier_config or {}
            )
            assessment.criteria_results = payload.criteria_results
        if payload.summary is not None:
            assessment.summary = payload.summary
        if payload.gaps is not None:
            assessment.gaps = payload.gaps
        if payload.recommended_followup is not None:
            assessment.recommended_followup = payload.recommended_followup

    assessment.status = "finalized"
    assessment.finalized_by = admin.email
    assessment.finalized_at = _now()
    write_audit(db, actor=admin.email, action="finalize", entity="assessment", entity_id=assessment.id)
    db.commit()
    db.refresh(assessment)
    return _serialize_assessment(assessment)
