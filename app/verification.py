from __future__ import annotations

from sqlalchemy.orm import Session as OrmSession

from app.models import Assessment, Job


def schedule_verification(db: OrmSession, session_id: str) -> bool:
    """Идемпотентно ставит проверку сессии в очередь (T11)."""
    assessment = db.query(Assessment).filter(Assessment.session_id == str(session_id)).first()
    if assessment is not None and assessment.status == "finalized":
        return False
    existing = (
        db.query(Job)
        .filter(Job.type == "verifier", Job.status.in_(["pending", "running"]))
        .all()
    )
    for job in existing:
        if (job.payload or {}).get("session_id") == str(session_id):
            return False
    db.add(Job(type="verifier", payload={"session_id": str(session_id)}, status="pending"))
    db.commit()
    return True
