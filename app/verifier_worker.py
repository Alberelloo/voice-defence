from __future__ import annotations

import json
import time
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


def _now() -> datetime:
    return datetime.now(timezone.utc)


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
) -> None:
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        if job is None or job.status != "pending":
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


def run_pending_jobs(limit: int = 10, **kwargs) -> int:
    processed = 0
    while processed < limit:
        with SessionLocal() as db:
            job = (
                db.query(Job)
                .filter(Job.type == "verifier", Job.status == "pending")
                .order_by(Job.created_at.asc())
                .first()
            )
            job_id = job.id if job else None
        if job_id is None:
            break
        process_job(job_id, **kwargs)
        processed += 1
    return processed


def main() -> None:  # pragma: no cover
    while True:
        try:
            run_pending_jobs()
        except Exception:
            pass
        time.sleep(1.0)


if __name__ == "__main__":  # pragma: no cover
    main()
