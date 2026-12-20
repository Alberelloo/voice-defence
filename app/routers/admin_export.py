from __future__ import annotations

import io
import json
import os
import zipfile
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session as OrmSession

from app.cost import session_cost_breakdown
from app.deps import get_db, require_admin
from app.errors import ApiError
from app.models import AdminUser, Assessment, Link, Session, SubmissionFile, Turn

router = APIRouter(prefix="/api/v1/admin", tags=["admin-export"])


def _iso(dt) -> str | None:
    return dt.isoformat() if dt else None


def _assessment_dict(a: Assessment) -> dict:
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


def _transcript_md(session: Session, link: Link | None, turns: list[Turn]) -> str:
    lines = ["# Транскрипт сессии", ""]
    lines.append(f"Студент: {link.student_label if link else ''}")
    lines.append("")
    for t in turns:
        speaker = "Студент" if t.role == "student" else "Агент"
        lines.append(f"## {t.seq}. {speaker}")
        if t.role == "student" and t.thinking_time_s is not None:
            lines.append(f"Пауза перед ответом: {t.thinking_time_s:.1f} с")
        if t.role == "student":
            lines.append(f"Длительность ответа: {max(0.0, (t.ts_end or 0) - (t.ts_start or 0)):.1f} с")
        lines.append("")
        lines.append(t.text or "")
        lines.append("")
    return "\n".join(lines)


@router.get("/sessions/{session_id}/export")
def export_session(
    session_id: UUID,
    request: Request,
    db: OrmSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
):
    session = db.get(Session, str(session_id))
    if session is None:
        raise ApiError(404, "not_found", "Session not found")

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
    store = request.app.state.object_store
    missing: list[str] = []

    transcript = [
        {
            "seq": t.seq,
            "role": t.role,
            "text": t.text,
            "ts_start": t.ts_start,
            "ts_end": t.ts_end,
            "thinking_time_s": t.thinking_time_s,
            "audio_duration_s": t.audio_duration_s,
            "barge_in": t.barge_in,
        }
        for t in turns
    ]

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("transcript.json", json.dumps(transcript, ensure_ascii=False, indent=2))
        zf.writestr("transcript.md", _transcript_md(session, link, turns))

        if session.user_audio_storage_key:
            key = session.user_audio_storage_key
            if store.exists(key):
                zf.writestr("audio/user.wav", store.get(key))
            else:
                missing.append(key)

        for t in turns:
            if t.agent_audio_storage_key:
                key = t.agent_audio_storage_key
                if store.exists(key):
                    zf.writestr(f"audio/turn-{t.seq}.wav", store.get(key))
                else:
                    missing.append(key)

        for f in files:
            if store.exists(f.storage_key):
                zf.writestr(f"files/{os.path.basename(f.name)}", store.get(f.storage_key))
            else:
                missing.append(f.storage_key)

        if assessment is not None:
            zf.writestr(
                "assessment.json",
                json.dumps(_assessment_dict(assessment), ensure_ascii=False, indent=2),
            )

        cost = session_cost_breakdown(session.usage_cost)
        snapshot = session.config_snapshot or {}
        meta = {
            "session": {
                "id": session.id,
                "dialog_model_name": (snapshot.get("dialog_config") or {}).get("name") or "",
                "verifier_model_name": (snapshot.get("verifier_config") or {}).get("name") or "",
                "link_id": session.link_id,
                "pipeline_id": session.pipeline_id,
                "status": session.status,
                "provider": session.provider,
                "model_id": session.model_id,
                "voice": session.voice,
                "language": session.language,
                "usage_cost": session.usage_cost,
                "cost": {**cost, "currency": "RUB"},
                "pause_total_s": session.pause_total_s,
                "pause_count": session.pause_count,
                "error": session.error,
                "started_at": _iso(session.started_at),
                "ended_at": _iso(session.ended_at),
                "created_at": _iso(session.created_at),
            },
            "link": {
                "id": link.id if link else None,
                "pipeline_id": link.pipeline_id if link else None,
                "student_label": link.student_label if link else None,
                "status": link.status if link else None,
                "expires_at": _iso(link.expires_at) if link else None,
                "consent_accepted_at": _iso(link.consent_accepted_at) if link else None,
                "config_snapshot": link.config_snapshot if link else None,
            },
        }
        zf.writestr("meta.json", json.dumps(meta, ensure_ascii=False, indent=2))
        zf.writestr("missing.txt", "\n".join(missing))

    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="session-{session.id}.zip"'},
    )
