from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session as OrmSession

from app.models import Assessment, Job
from app.models import Session as VoiceSession


def _now() -> datetime:
    return datetime.now(timezone.utc)


def verifier_job_key(session_id: str) -> str:
    """Уникальный ключ задачи проверки одной сессии."""
    return f"verifier:{session_id}"


def _has_job_key() -> bool:
    """True, когда coder-a-db уже добавил Job.job_key в модель."""
    return "job_key" in Job.__table__.columns


def _active_job_exists(db: OrmSession, session_id: str) -> bool:
    """Fallback-проверка: есть ли pending/running задача для сессии (по payload)."""
    rows = (
        db.query(Job.payload)
        .filter(Job.type == "verifier", Job.status.in_(["pending", "running"]))
        .all()
    )
    return any((payload or {}).get("session_id") == session_id for (payload,) in rows)


def _legacy_active_job_exists(db: OrmSession, session_id: str) -> bool:
    """Активные задачи без job_key (созданы до появления поля/миграции)."""
    rows = (
        db.query(Job.payload)
        .filter(
            Job.type == "verifier",
            Job.status.in_(["pending", "running"]),
            Job.job_key.is_(None),
        )
        .all()
    )
    return any((payload or {}).get("session_id") == session_id for (payload,) in rows)


def _requeue_if_failed(db: OrmSession, job: Job) -> bool:
    """Повторный запуск после failed: переиспользуем ту же строку Job (без дубля).

    Прежняя реализация в этом случае создавала новую pending-задачу. С
    уникальным job_key новая строка невозможна, поэтому сбрасываем failed-задачу
    в pending (attempts=0) условным UPDATE: гонка двух вызовов даст ровно один
    успешный.
    """
    if job.status != "failed":
        return False
    result = db.execute(
        update(Job)
        .where(Job.id == job.id, Job.status == "failed")
        .values(status="pending", attempts=0, last_error=None, locked_at=None)
    )
    db.commit()
    return (result.rowcount or 0) > 0


def _schedule_with_job_key(db: OrmSession, session_id: str) -> bool:
    key = verifier_job_key(session_id)
    if _legacy_active_job_exists(db, session_id):
        return False

    existing = db.query(Job).filter(Job.job_key == key).first()
    if existing is not None:
        return _requeue_if_failed(db, existing)

    stmt = (
        pg_insert(Job)
        .values(
            id=str(uuid.uuid4()),
            type="verifier",
            payload={"session_id": session_id},
            status="pending",
            attempts=0,
            job_key=key,
            created_at=_now(),
        )
        .on_conflict_do_nothing(index_elements=["job_key"])
        .returning(Job.id)
    )
    inserted = db.execute(stmt).scalar_one_or_none()
    db.commit()
    if inserted is not None:
        return True

    # Гонка: ключ только что вставил и закоммитил параллельный вызов.
    existing = db.query(Job).filter(Job.job_key == key).first()
    if existing is None:
        return False
    return _requeue_if_failed(db, existing)


def _schedule_fallback(db: OrmSession, session_id: str) -> bool:
    """Fallback, пока Job.job_key ещё нет в модели.

    Блокируем строку сессии через FOR UPDATE, чтобы конкурентные потоки/процессы
    не прошли проверку payload.session_id одновременно. После добавления
    job_key используется уникальный индекс и ON CONFLICT DO NOTHING.
    """
    db.query(VoiceSession).filter(VoiceSession.id == session_id).with_for_update().first()
    if _active_job_exists(db, session_id):
        db.commit()
        return False
    db.add(Job(type="verifier", payload={"session_id": session_id}, status="pending"))
    db.commit()
    return True


def schedule_verification(db: OrmSession, session_id: str) -> bool:
    """Идемпотентно и потокобезопасно ставит проверку сессии в очередь.

    Возвращает True, только если задача была поставлена (или переоткрыта после
    failed). При наличии Job.job_key уникальный ключ ``verifier:<session_id>``
    гарантирует отсутствие дублей при параллельных вызовах из разных потоков
    и процессов: INSERT ... ON CONFLICT (job_key) DO NOTHING.
    """
    session_id = str(session_id)
    assessment = db.query(Assessment).filter(Assessment.session_id == session_id).first()
    if assessment is not None and assessment.status == "finalized":
        return False
    if _has_job_key():
        return _schedule_with_job_key(db, session_id)
    return _schedule_fallback(db, session_id)
