from __future__ import annotations

import json
import signal
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone

from app.config import get_settings
from app.cost import compute_cost, parse_cost_rates
from app.db import SessionLocal
from app.llm import ProviderUnavailable, call_llm, parse_providers
from app.logging_utils import log_event
from app.models import (
    Assessment,
    Job,
    Link,
    Session,
    SubmissionFile,
    Turn,
)

_POLL_INTERVAL_S = 1.0


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _setting(name: str, default):
    """Читает настройку с дефолтом, пока поле может отсутствовать в Settings."""
    try:
        return getattr(get_settings(), name, default)
    except Exception:
        return default


def _normalize_concurrency(value) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = 2
    return max(1, min(16, number))


def _verifier_concurrency() -> int:
    return _normalize_concurrency(_setting("verifier_concurrency", 2))


def _job_max_attempts() -> int:
    try:
        return max(1, int(_setting("job_max_attempts", 3)))
    except (TypeError, ValueError):
        return 3


def _fail(db, job: Job, code: str) -> None:
    job.status = "failed"
    job.last_error = code
    db.commit()
    log_event(
        "verifier.failed",
        session_id=(job.payload or {}).get("session_id"),
        job_id=job.id,
        code=code,
        error=code,
    )


def _validate_output(data, criteria: list) -> bool:
    if not isinstance(data, dict):
        return False
    items = data.get("criteria")
    if not isinstance(items, list) or not items:
        return False
    cfg = {}
    for c in criteria:
        if isinstance(c, dict) and "id" in c:
            cfg[c["id"]] = c
    if not cfg:
        return False
    seen = set()
    for item in items:
        if not isinstance(item, dict):
            return False
        cid = item.get("id")
        if cid not in cfg or cid in seen:
            return False
        level = item.get("level")
        if not isinstance(level, int) or isinstance(level, bool):
            return False
        levels = [lv.get("level") for lv in cfg[cid].get("levels", []) if isinstance(lv, dict)]
        if not levels or level < min(levels) or level > max(levels):
            return False
        seen.add(cid)
    return seen == set(cfg)


def _record_verifier_usage(
    db,
    session: Session,
    provider: str | None,
    model_id: str | None,
    usage: dict | None,
) -> None:
    """Добавляет стоимость проверяющей LLM к usage_cost сессии (в рублях)."""
    if not isinstance(usage, dict):
        return
    input_tokens = int(usage.get("input_tokens") or 0)
    output_tokens = int(usage.get("output_tokens") or 0)
    if input_tokens <= 0 and output_tokens <= 0:
        return
    rates = parse_cost_rates(get_settings())
    cost = compute_cost(
        provider or "",
        {"input_tokens": input_tokens, "output_tokens": output_tokens},
        rates,
    )
    uc = dict(session.usage_cost or {})
    uc["verifier_input_tokens"] = int(uc.get("verifier_input_tokens") or 0) + input_tokens
    uc["verifier_output_tokens"] = int(uc.get("verifier_output_tokens") or 0) + output_tokens
    uc["verifier_cost"] = round(float(uc.get("verifier_cost") or 0) + cost, 6)
    uc["verifier_provider"] = provider
    uc["verifier_model"] = model_id
    uc["total_cost"] = round(float(uc.get("cost") or 0) + float(uc.get("verifier_cost") or 0), 6)
    session.usage_cost = uc
    db.commit()


def _build_messages(verifier_cfg: dict, package: dict) -> list[dict]:
    criteria_json = json.dumps(verifier_cfg.get("criteria") or [], ensure_ascii=False)
    system = (
        (verifier_cfg.get("role_prompt") or "")
        + "\n\nКритерии оценки (JSON):\n"
        + criteria_json
        + "\n\nОпорные материалы:\n"
        + (verifier_cfg.get("reference_materials") or "")
        + "\n\nВерни строго JSON без markdown по схеме:\n"
        + '{"criteria":[{"id":"...","level":0,"justification":"...","evidence":[{"quote":"...","ref":"turn:1"}]}],'
        + '"summary":"...","gaps":["..."],"recommended_followup":"..."}'
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps(package, ensure_ascii=False)},
    ]


def _demo_result(verifier_cfg: dict) -> str:
    criteria = verifier_cfg.get("criteria") or []
    results = []
    for criterion in criteria:
        if not isinstance(criterion, dict):
            continue
        levels = criterion.get("levels") or []
        level = 0
        if levels:
            level = levels[-1].get("level", 0) if len(levels) == 1 else levels[1].get("level", 0)
        results.append(
            {
                "id": criterion.get("id"),
                "level": level,
                "justification": "Демо-проверка: реплики и файлы получены, глубокая оценка не выполнялась.",
                "evidence": [],
            }
        )
    return json.dumps(
        {
            "criteria": results,
            "summary": "Демо-черновик проверки. В DEMO_MODE реальная LLM не вызывается.",
            "gaps": ["Демо-режим: оценка не является настоящей проверкой."],
            "recommended_followup": "Запустите проверку с реальной проверяющей моделью.",
        },
        ensure_ascii=False,
    )


def _build_package(db, session: Session) -> dict:
    link = db.get(Link, session.link_id)
    turns = (
        db.query(Turn)
        .filter(Turn.session_id == session.id)
        .order_by(Turn.seq.asc())
        .all()
    )
    files = db.query(SubmissionFile).filter(SubmissionFile.link_id == session.link_id).all()
    snapshot = (link.config_snapshot if link else None) or session.config_snapshot or {}
    verifier_cfg = snapshot.get("verifier_config") or {}
    dialog_cfg = snapshot.get("dialog_config") or {}

    duration = 0.0
    if session.started_at and session.ended_at:
        duration = max(0.0, (session.ended_at - session.started_at).total_seconds())
    return {
        "session_id": session.id,
        "student_label": link.student_label if link else "",
        "dialog": {
            "provider": session.provider or dialog_cfg.get("provider"),
            "model_id": session.model_id or dialog_cfg.get("model_id"),
            "voice": session.voice or dialog_cfg.get("voice"),
        },
        "verifier": {
            "role_prompt": verifier_cfg.get("role_prompt", ""),
            "criteria": verifier_cfg.get("criteria") or [],
            "reference_materials": verifier_cfg.get("reference_materials", ""),
        },
        "turns": [
            {
                "seq": t.seq,
                "role": t.role,
                "text": t.text,
                "ts_start": t.ts_start,
                "ts_end": t.ts_end,
                "thinking_time_s": t.thinking_time_s,
                "audio_duration_s": t.audio_duration_s,
            }
            for t in turns
        ],
        "files": [
            {
                "name": f.name,
                "kind": f.kind,
                "sha256": f.sha256,
                "extracted_text": f.extracted_text,
            }
            for f in files
        ],
        "meta": {
            "duration_s": duration,
            "usage_cost": session.usage_cost or {},
            "pause_total_s": session.pause_total_s,
            "pause_count": session.pause_count,
        },
        "grader_report": None,
    }


def process_job(
    job_id: str,
    *,
    llm_call=None,
    retry_delays: tuple[float, ...] = (1.0, 2.0, 4.0),
    timeout: float = 120.0,
    demo_mode: bool | None = None,
    already_claimed: bool = False,
) -> None:
    """Обрабатывает одну задачу проверки.

    ``already_claimed=True`` означает, что задачу уже атомарно забрал
    ``claim_pending_jobs`` (статус running, attempts/locked_at проставлены).
    Прямой вызов с pending-задачей сам захватывает её через FOR UPDATE
    SKIP LOCKED, поэтому два параллельных вызова не обработают её дважды.
    """
    with SessionLocal() as db:
        if already_claimed:
            job = db.get(Job, job_id)
            if job is None or job.status != "running":
                return
        else:
            job = (
                db.query(Job)
                .filter(Job.id == job_id)
                .with_for_update(skip_locked=True)
                .first()
            )
            if job is None or job.status != "pending":
                db.rollback()
                return
            job.status = "running"
            job.attempts = (job.attempts or 0) + 1
            job.locked_at = _now()
            db.commit()

        session_id = (job.payload or {}).get("session_id")
        session = db.get(Session, session_id) if session_id else None
        if session is None:
            _fail(db, job, "session_not_found")
            return
        if session.status != "completed":
            _fail(db, job, "session_not_completed")
            return
        student_count = (
            db.query(Turn)
            .filter(Turn.session_id == session.id, Turn.role == "student")
            .count()
        )
        if student_count == 0:
            job.status = "done"
            job.last_error = None
            db.commit()
            return

        assessment = db.query(Assessment).filter(Assessment.session_id == session.id).first()
        if assessment is not None and assessment.status == "finalized":
            _fail(db, job, "assessment_finalized")
            return

        snapshot = session.config_snapshot or {}
        link = db.get(Link, session.link_id)
        if link and link.config_snapshot:
            snapshot = link.config_snapshot
        verifier_cfg = snapshot.get("verifier_config") or {}

        package = _build_package(db, session)
        messages = _build_messages(verifier_cfg, package)
        if demo_mode is None:
            settings = get_settings()
            demo_mode = bool(settings.demo_mode or settings.demo_verifier)
        if demo_mode:
            content = _demo_result(verifier_cfg)
        else:
            provider = verifier_cfg.get("provider")
            providers = parse_providers(get_settings())
            provider_cfg = providers.get(provider) if provider else None
            if not provider_cfg:
                _fail(db, job, "provider_unavailable")
                return
            model_id = verifier_cfg.get("model_id") or provider_cfg.get("default_model")

            verifier_usage: dict = {}
            call = llm_call or (
                lambda cfg, model, msgs: call_llm(
                    cfg,
                    model,
                    msgs,
                    timeout=timeout,
                    retry_delays=retry_delays,
                    usage=verifier_usage,
                )
            )
            try:
                content = call(provider_cfg, model_id, messages)
            except ProviderUnavailable:
                _fail(db, job, "provider_unavailable")
                return
            except Exception:
                _fail(db, job, "provider_unavailable")
                return
            _record_verifier_usage(db, session, provider, model_id, verifier_usage)

        try:
            data = json.loads(content)
        except Exception:
            _fail(db, job, "invalid_verifier_output")
            return
        criteria = verifier_cfg.get("criteria") or []
        if not _validate_output(data, criteria):
            _fail(db, job, "invalid_verifier_output")
            return

        criteria_results = data.get("criteria") or []
        gaps = data.get("gaps")
        if not isinstance(gaps, list):
            gaps = []
        summary = data.get("summary") or ""
        recommended = data.get("recommended_followup") or ""

        if assessment is None:
            assessment = Assessment(
                session_id=session.id,
                status="draft",
                criteria_results=criteria_results,
                summary=summary,
                gaps=gaps,
                recommended_followup=recommended,
                verifier_config=verifier_cfg,
            )
            db.add(assessment)
        else:
            assessment.status = "draft"
            assessment.criteria_results = criteria_results
            assessment.summary = summary
            assessment.gaps = gaps
            assessment.recommended_followup = recommended
            assessment.verifier_config = verifier_cfg
        job.status = "done"
        job.last_error = None
        db.commit()
        log_event("verifier.done", session_id=session.id, job_id=job.id)


def claim_pending_jobs(limit: int) -> list[str]:
    """Атомарно забирает до ``limit`` pending-задач verifier.

    Строки блокируются в короткой транзакции: ``SELECT ... ORDER BY created_at
    LIMIT n FOR UPDATE SKIP LOCKED``, затем в той же транзакции переводятся в
    ``running`` (attempts += 1, locked_at = now) и коммитятся. Другой worker
    пропустит занятые строки (SKIP LOCKED) и не возьмёт уже помеченные running.
    """
    if limit <= 0:
        return []
    now = _now()
    with SessionLocal() as db:
        jobs = (
            db.query(Job)
            .filter(Job.type == "verifier", Job.status == "pending")
            .order_by(Job.created_at.asc())
            .limit(limit)
            .with_for_update(skip_locked=True)
            .all()
        )
        if not jobs:
            return []
        for job in jobs:
            job.status = "running"
            job.attempts = (job.attempts or 0) + 1
            job.locked_at = now
        job_ids = [job.id for job in jobs]
        db.commit()
    return job_ids


def _release_failed_claim(job_id: str, exc: BaseException) -> None:
    """Не оставлять задачу в running, если process_job упал нештатно.

    Пока попыток меньше лимита — возвращаем в pending, иначе failed с кодом.
    """
    code = f"worker_error:{type(exc).__name__}"
    try:
        with SessionLocal() as db:
            job = db.get(Job, job_id)
            if job is None or job.status != "running":
                return
            job.locked_at = None
            if (job.attempts or 0) >= _job_max_attempts():
                job.status = "failed"
                job.last_error = code
            else:
                job.status = "pending"
                job.last_error = None
            db.commit()
    except Exception as error:  # pragma: no cover - защита от каскада ошибок
        log_event("verifier.release_failed", job_id=job_id, error=repr(error))


def run_pending_jobs(
    limit: int = 10,
    *,
    concurrency: int | None = None,
    executor: ThreadPoolExecutor | None = None,
    stop_event: threading.Event | None = None,
    **kwargs,
) -> int:
    """Забирает и параллельно обрабатывает pending-задачи verifier.

    ``limit`` — максимум задач за вызов. ``concurrency`` по умолчанию берётся
    из ``Settings.verifier_concurrency`` (1..16). ``kwargs`` передаются в
    ``process_job`` (llm_call, retry_delays, timeout, demo_mode).
    """
    if limit <= 0:
        return 0
    workers = _normalize_concurrency(concurrency if concurrency is not None else _verifier_concurrency())
    own_executor = executor is None
    pool = executor or ThreadPoolExecutor(max_workers=workers, thread_name_prefix="verifier")
    processed = 0
    try:
        while processed < limit and not (stop_event is not None and stop_event.is_set()):
            batch_size = min(limit - processed, workers)
            job_ids = claim_pending_jobs(batch_size)
            if not job_ids:
                break
            futures = {}
            for job_id in job_ids:
                futures[pool.submit(process_job, job_id, already_claimed=True, **kwargs)] = job_id
            for future in as_completed(futures):
                job_id = futures[future]
                processed += 1
                try:
                    future.result()
                except Exception as exc:
                    log_event("verifier.worker_error", job_id=job_id, error=repr(exc))
                    _release_failed_claim(job_id, exc)
    finally:
        if own_executor:
            pool.shutdown(wait=True)
    return processed


def _install_signal_handlers(stop_event: threading.Event) -> dict:
    def _handle(signum, _frame):
        stop_event.set()

    previous: dict = {}
    for name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            previous[sig] = signal.getsignal(sig)
            signal.signal(sig, _handle)
        except (ValueError, OSError):  # не главный поток / платформа без сигнала
            previous.pop(sig, None)
    return previous


def _restore_signal_handlers(previous: dict) -> None:
    for sig, handler in previous.items():
        try:
            signal.signal(sig, handler)
        except (ValueError, OSError):
            pass


def main() -> None:  # pragma: no cover
    stop = threading.Event()
    previous_handlers = _install_signal_handlers(stop)
    recovered = 0
    try:
        try:
            from app.recovery import recover_stale_jobs

            recovered = recover_stale_jobs()
        except Exception as exc:
            log_event("verifier.recovery_failed", error=repr(exc))
        workers = _verifier_concurrency()
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="verifier") as pool:
            try:
                while not stop.is_set():
                    try:
                        processed = run_pending_jobs(executor=pool, stop_event=stop)
                    except Exception as exc:
                        log_event("verifier.loop_failed", error=repr(exc))
                        processed = 0
                    if processed == 0 and not stop.is_set():
                        stop.wait(_POLL_INTERVAL_S)
            except KeyboardInterrupt:
                stop.set()
    except KeyboardInterrupt:
        stop.set()
    finally:
        _restore_signal_handlers(previous_handlers)
        log_event("verifier.stopped", recovered=recovered)


if __name__ == "__main__":  # pragma: no cover
    main()
