"""Восстановление зависших сессий и задач.

Содержит:
- ``finalize_stale_sessions`` — синхронный reaper для ``Session.status == 'in_progress'``,
  у которых истекло окно ``started_at + max_duration_s + grace``;
- ``finalize_session`` — идемпотентная финализация одной сессии (используется reaper и
  совместимым ``_finalize_stale_session`` из ``app.routers.student_ws``);
- ``Reaper`` — фоновая asyncio-задача, периодически запускающая reaper в threadpool;
- ``recover_stale_jobs`` — helper для worker: возвращает в очередь ``Job.status == 'running'``
  с просроченным ``locked_at`` (FR-RS3).

Все функции работают с короткоживущими ``SessionLocal()`` и не держат соединение между
``await``-точками. Тяжёлая работа вызывается из event loop только через
``asyncio.to_thread`` / ``Reaper.run_once``.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from app.config import get_settings
from app.cost import compute_cost, parse_cost_rates
from app.db import SessionLocal
from app.logging_utils import log_event
from app.models import Job, Link, Session, Turn
from app.verification import schedule_verification

logger = logging.getLogger("voice_defence")

# Безопасный дефолт, если в config_snapshot нет max_duration_s.
DEFAULT_MAX_DURATION_S = 900
DEFAULT_GRACE_SECONDS = 60.0
DEFAULT_REAPER_INTERVAL_S = 60.0
DEFAULT_JOB_LEASE_S = 600.0
DEFAULT_JOB_MAX_ATTEMPTS = 3


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _max_duration_s(session: Session) -> int:
    """Длительность сессии из снимка конфигурации пайплайна.

    Снимок ссылки имеет вид ``{"dialog_config": {"max_duration_s": ...}, ...}``.
    Для старых/нестандартных снимков поддерживаем плоский ключ и безопасный дефолт.
    """
    snapshot = session.config_snapshot if isinstance(session.config_snapshot, dict) else {}
    dialog = snapshot.get("dialog_config")
    raw = None
    if isinstance(dialog, dict):
        raw = dialog.get("max_duration_s")
    if raw is None:
        raw = snapshot.get("max_duration_s")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_MAX_DURATION_S
    if value <= 0:
        return DEFAULT_MAX_DURATION_S
    return value


def _effective_grace_seconds(grace_seconds: float | None) -> float:
    if grace_seconds is not None:
        try:
            return max(0.0, float(grace_seconds))
        except (TypeError, ValueError):
            return DEFAULT_GRACE_SECONDS
    settings = get_settings()
    raw = getattr(settings, "grace_seconds", DEFAULT_GRACE_SECONDS)
    try:
        return max(0.0, float(raw))
    except (TypeError, ValueError):
        return DEFAULT_GRACE_SECONDS


def _deadline(session: Session, grace_seconds: float) -> datetime | None:
    started_at = _as_utc(session.started_at)
    if started_at is None:
        return None
    return started_at + timedelta(seconds=_max_duration_s(session) + grace_seconds)


def _release_active_link(link_id: str, session_id: str) -> None:
    """Best-effort удаление записи координатора из ``active_links``.

    Reaper может работать в процессе, где нет доступа к in-memory состоянию
    ``SessionCoordinator``; строка ``active_links`` — это разделяемое состояние
    Postgres-бэкенда. Для in-process бэкенда запись всё равно удаляется при
    штатном disconnect; ошибки (например, таблица ещё не создана в старой БД)
    не должны отменять уже зафиксированную финализацию сессии.
    """
    try:
        from app.models import ActiveLink  # локальный импорт: модель добавляет coder-a-db
    except Exception:  # pragma: no cover - зависит от версии дерева
        return
    try:
        with SessionLocal() as db:
            (
                db.query(ActiveLink)
                .filter(
                    ActiveLink.link_id == link_id,
                    ActiveLink.session_id == session_id,
                )
                .delete(synchronize_session=False)
            )
            db.commit()
    except Exception:  # pragma: no cover - таблицы может не быть в старой БД
        logger.debug("active_links cleanup skipped", exc_info=True)


def finalize_session(session_id: str, *, now: datetime | None = None) -> bool:
    """Идемпотентно финализирует одну ``in_progress`` сессию.

    Возвращает ``True``, если именно этот вызов перевёл сессию из ``in_progress``
    в ``completed``/``failed``. Повторный/параллельный вызов для уже
    финализированной сессии — no-op (``False``).

    ``completed`` — если есть хотя бы одна студенческая реплика, иначе
    ``failed`` с ``error='client_disconnected'``. При ``completed`` планируется
    проверка (идемпотентно, через ``schedule_verification``).
    """
    now_utc = _now() if now is None else (_as_utc(now) or _now())
    settings = get_settings()

    with SessionLocal() as db:
        session = (
            db.query(Session)
            .filter(Session.id == session_id, Session.status == "in_progress")
            .with_for_update()
            .first()
        )
        if session is None:
            # Уже финализирована другим процессом/вызовом.
            db.rollback()
            return False

        student_count = (
            db.query(Turn)
            .filter(Turn.session_id == session_id, Turn.role == "student")
            .count()
        )
        status = "completed" if student_count >= 1 else "failed"
        error = None if status == "completed" else "client_disconnected"

        rates = parse_cost_rates(settings)
        usage = dict(session.usage_cost or {})
        usage["cost"] = compute_cost(session.provider, usage, rates)
        usage["total_cost"] = round(
            float(usage["cost"]) + float(usage.get("verifier_cost") or 0), 6
        )
        session.usage_cost = usage
        session.status = status
        session.error = error
        session.ended_at = now_utc

        link = db.get(Link, session.link_id)
        if link is not None:
            if status == "completed":
                link.status = "completed"
            elif link.status == "in_progress":
                link.status = "opened"

        db.commit()

        log_event(
            "session.stale_finalized",
            session_id=session.id,
            provider=session.provider,
            status=status,
        )
        link_id = session.link_id
        if status == "completed":
            # schedule_verification коммитит сама; задача уникальна по job_key
            # (после изменений coder-a-db) — повторный вызов безопасен.
            schedule_verification(db, session_id)

    _release_active_link(link_id, session_id)
    return True


def finalize_stale_sessions(
    now: datetime | None = None,
    *,
    grace_seconds: float | None = None,
) -> int:
    """Находит и финализирует зависшие ``in_progress`` сессии.

    Кандидат: ``started_at + max_duration_s + grace < now``. ``max_duration_s``
    берётся из ``config_snapshot["dialog_config"]`` (дефолт 900 с), ``grace`` —
    из ``Settings.grace_seconds`` (или явного аргумента). Возвращает число
    фактически финализированных сессий.

    Функция синхронная и идемпотентная: безопасно вызывать из нескольких
    процессов/потоков одновременно — финализация каждой сессии защищена
    ``SELECT ... FOR UPDATE`` и проверкой статуса.
    """
    now_utc = _now() if now is None else (_as_utc(now) or _now())
    grace = _effective_grace_seconds(grace_seconds)

    with SessionLocal() as db:
        rows = db.query(Session).filter(Session.status == "in_progress").all()
        candidate_ids: list[str] = []
        for session in rows:
            deadline = _deadline(session, grace)
            if deadline is not None and deadline < now_utc:
                candidate_ids.append(session.id)

    finalized = 0
    for session_id in candidate_ids:
        try:
            if finalize_session(session_id, now=now_utc):
                finalized += 1
        except Exception:  # одна сломанная сессия не должна ронять весь проход
            logger.exception("reaper.finalize_failed session_id=%s", session_id)

    if finalized:
        log_event("reaper.finalized", count=finalized)
    return finalized


def recover_stale_jobs(
    now: datetime | None = None,
    *,
    lease_s: float | None = None,
    max_attempts: int | None = None,
) -> int:
    """Возвращает зависшие ``running`` задачи worker'а в очередь (FR-RS3).

    Задача считается зависшей, если ``locked_at`` старше ``JOB_LEASE_S``
    (или ``locked_at`` пуст). Если ``attempts < JOB_MAX_ATTEMPTS`` — статус
    ``pending`` (и ``locked_at`` сбрасывается), иначе ``failed``.
    """
    settings = get_settings()
    if lease_s is None:
        lease_s = float(getattr(settings, "job_lease_s", DEFAULT_JOB_LEASE_S))
    if max_attempts is None:
        max_attempts = int(getattr(settings, "job_max_attempts", DEFAULT_JOB_MAX_ATTEMPTS))
    now_utc = _now() if now is None else (_as_utc(now) or _now())
    lease = max(0.0, float(lease_s))

    recovered = 0
    with SessionLocal() as db:
        jobs = db.query(Job).filter(Job.status == "running").all()
        for job in jobs:
            locked_at = _as_utc(job.locked_at)
            if locked_at is not None and (now_utc - locked_at).total_seconds() <= lease:
                continue
            if int(job.attempts or 0) < int(max_attempts):
                job.status = "pending"
                job.locked_at = None
            else:
                job.status = "failed"
                job.last_error = "lease_expired"
            recovered += 1
        if recovered:
            db.commit()
            log_event("worker.stale_jobs_recovered", count=recovered)
        else:
            db.rollback()
    return recovered


# Синоним на случай, если worker-код ищет более конкретное имя.
recover_stale_running_jobs = recover_stale_jobs


class Reaper:
    """Фоновая задача: ``finalize_stale_sessions`` на старте и раз в интервал.

    Конструктор не запускает работу. ``start()`` вызывается из lifespan
    FastAPI; ``stop()`` отменяет ожидание и дожидается текущего тика.
    """

    def __init__(
        self,
        *,
        interval_s: float | None = None,
        grace_seconds: float | None = None,
    ) -> None:
        settings = get_settings()
        if interval_s is None:
            interval_s = getattr(settings, "reaper_interval_s", DEFAULT_REAPER_INTERVAL_S)
        try:
            interval_s = float(interval_s)
        except (TypeError, ValueError):
            interval_s = DEFAULT_REAPER_INTERVAL_S
        self.interval_s = max(1.0, interval_s or DEFAULT_REAPER_INTERVAL_S)
        self.grace_seconds = grace_seconds
        self._task: asyncio.Task | None = None
        self._stop_event: asyncio.Event | None = None

    def run_once_sync(self, now: datetime | None = None) -> int:
        return finalize_stale_sessions(now=now, grace_seconds=self.grace_seconds)

    async def run_once(self, now: datetime | None = None) -> int:
        """Один проход reaper в threadpool (не блокирует event loop)."""
        return await asyncio.to_thread(self.run_once_sync, now)

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(self._loop(), name="session-reaper")

    async def _loop(self) -> None:
        assert self._stop_event is not None
        stop_event = self._stop_event
        while not stop_event.is_set():
            try:
                count = await self.run_once()
                if count:
                    log_event("reaper.tick", finalized=int(count))
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("reaper.tick_failed")
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=self.interval_s)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:
                raise

    async def stop(self, timeout: float = 15.0) -> None:
        stop_event = self._stop_event
        if stop_event is not None:
            stop_event.set()
        task = self._task
        self._task = None
        self._stop_event = None
        if task is None:
            return
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        except Exception:
            logger.exception("reaper.stop_failed")


# Удобное короткое имя для кода, который называет компонент просто Reaper.
SessionReaper = Reaper
