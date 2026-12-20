import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.db import SessionLocal
from app.factory import create_app
from app.llm import ProviderUnavailable
from app.models import Assessment, Job, Link, Session, SubmissionFile, Turn
from app.object_store import InMemoryObjectStore
from app.verification import schedule_verification
from app.verifier_worker import process_job

from helpers import admin_headers, generate_link, setup_pipeline


def _link_id() -> str:
    app = create_app(settings=get_settings(), object_store=InMemoryObjectStore())
    client = TestClient(app)
    headers = admin_headers(client)
    _, _, pipeline = setup_pipeline(client, headers)
    _, link_id = generate_link(client, headers, pipeline["id"])
    return link_id


def _make_session(link_id: str, *, with_student: bool = True, status: str = "completed") -> str:
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        link = db.get(Link, link_id)
        session = Session(
            link_id=link.id,
            pipeline_id=link.pipeline_id,
            status=status,
            provider="yandex_realtime",
            voice="filipp",
            language="ru-RU",
            config_snapshot=link.config_snapshot,
            started_at=now - timedelta(seconds=60),
            ended_at=now if status == "completed" else None,
            usage_cost={"input_tokens": 10},
        )
        db.add(session)
        db.flush()
        if with_student:
            db.add(Turn(session_id=session.id, seq=1, role="student", text="мой ответ"))
            db.add(Turn(session_id=session.id, seq=2, role="agent", text="вопрос"))
        db.add(
            SubmissionFile(
                link_id=link.id,
                name="a.txt",
                kind="text",
                size_bytes=5,
                sha256="0" * 64,
                storage_key="files/test",
                extracted_text="данные",
            )
        )
        db.commit()
        return session.id


def _jobs_for_session(session_id: str) -> list[Job]:
    with SessionLocal() as db:
        jobs = db.query(Job).filter(Job.type == "verifier").all()
        return [j for j in jobs if (j.payload or {}).get("session_id") == session_id]


def _good_result() -> str:
    return json.dumps(
        {
            "criteria": [
                {
                    "id": "c1",
                    "level": 1,
                    "justification": "ok",
                    "evidence": [{"quote": "мой ответ", "ref": "turn:1"}],
                }
            ],
            "summary": "summary",
            "gaps": ["gap"],
            "recommended_followup": "followup",
        },
        ensure_ascii=False,
    )


def test_schedule_is_idempotent():
    link_id = _link_id()
    session_id = _make_session(link_id)
    with SessionLocal() as db:
        assert schedule_verification(db, session_id) is True
        assert schedule_verification(db, session_id) is False
    assert len(_jobs_for_session(session_id)) == 1


def test_worker_creates_assessment():
    link_id = _link_id()
    session_id = _make_session(link_id)
    with SessionLocal() as db:
        schedule_verification(db, session_id)
    job = _jobs_for_session(session_id)[0]

    captured = {}

    def fake_llm(cfg, model, messages):
        captured["cfg"] = cfg
        captured["messages"] = messages
        return _good_result()

    process_job(job.id, llm_call=fake_llm, retry_delays=(0, 0, 0))

    with SessionLocal() as db:
        job = db.get(Job, job.id)
        assert job.status == "done"
        assert job.last_error is None
        assessment = db.query(Assessment).filter(Assessment.session_id == session_id).first()
        assert assessment is not None
        assert assessment.status == "draft"
        assert assessment.criteria_results[0]["id"] == "c1"
        assert assessment.criteria_results[0]["level"] == 1
        assert assessment.summary == "summary"
        assert assessment.gaps == ["gap"]
        assert assessment.verifier_config
    assert captured["messages"]


def test_empty_session_done_without_assessment():
    link_id = _link_id()
    session_id = _make_session(link_id, with_student=False)
    with SessionLocal() as db:
        schedule_verification(db, session_id)
    job = _jobs_for_session(session_id)[0]
    process_job(job.id, llm_call=lambda c, m, msgs: _good_result())

    with SessionLocal() as db:
        job = db.get(Job, job.id)
        assert job.status == "done"
        assert job.last_error is None
        assert db.query(Assessment).filter(Assessment.session_id == session_id).first() is None


def test_invalid_json_fails():
    link_id = _link_id()
    session_id = _make_session(link_id)
    with SessionLocal() as db:
        schedule_verification(db, session_id)
    job = _jobs_for_session(session_id)[0]
    process_job(job.id, llm_call=lambda c, m, msgs: "not json")
    with SessionLocal() as db:
        job = db.get(Job, job.id)
        assert job.status == "failed"
        assert job.last_error == "invalid_verifier_output"


def test_level_out_of_range_fails():
    link_id = _link_id()
    session_id = _make_session(link_id)
    with SessionLocal() as db:
        schedule_verification(db, session_id)
    job = _jobs_for_session(session_id)[0]
    bad = json.dumps(
        {
            "criteria": [{"id": "c1", "level": 5, "justification": "x"}],
            "summary": "",
            "gaps": [],
            "recommended_followup": "",
        }
    )
    process_job(job.id, llm_call=lambda c, m, msgs: bad)
    with SessionLocal() as db:
        job = db.get(Job, job.id)
        assert job.status == "failed"
        assert job.last_error == "invalid_verifier_output"


def test_unknown_criterion_fails():
    link_id = _link_id()
    session_id = _make_session(link_id)
    with SessionLocal() as db:
        schedule_verification(db, session_id)
    job = _jobs_for_session(session_id)[0]
    bad = json.dumps(
        {
            "criteria": [{"id": "c_other", "level": 1, "justification": "x"}],
            "summary": "",
            "gaps": [],
            "recommended_followup": "",
        }
    )
    process_job(job.id, llm_call=lambda c, m, msgs: bad)
    with SessionLocal() as db:
        job = db.get(Job, job.id)
        assert job.status == "failed"
        assert job.last_error == "invalid_verifier_output"


def test_provider_unavailable_fails():
    link_id = _link_id()
    session_id = _make_session(link_id)
    with SessionLocal() as db:
        schedule_verification(db, session_id)
    job = _jobs_for_session(session_id)[0]

    def raising(cfg, model, messages):
        raise ProviderUnavailable("down")

    process_job(job.id, llm_call=raising, retry_delays=(0, 0, 0))
    with SessionLocal() as db:
        job = db.get(Job, job.id)
        assert job.status == "failed"
        assert job.last_error == "provider_unavailable"


def test_session_not_completed_fails():
    link_id = _link_id()
    session_id = _make_session(link_id, status="in_progress")
    with SessionLocal() as db:
        schedule_verification(db, session_id)
    job = _jobs_for_session(session_id)[0]
    process_job(job.id, llm_call=lambda c, m, msgs: _good_result())
    with SessionLocal() as db:
        job = db.get(Job, job.id)
        assert job.status == "failed"
        assert job.last_error == "session_not_completed"


def test_finalized_assessment_prevents_rerun():
    link_id = _link_id()
    session_id = _make_session(link_id)
    with SessionLocal() as db:
        db.add(
            Assessment(
                session_id=session_id,
                status="finalized",
                criteria_results=[],
                summary="",
                gaps=[],
                recommended_followup="",
                verifier_config={},
            )
        )
        db.commit()
        assert schedule_verification(db, session_id) is False
    assert len(_jobs_for_session(session_id)) == 0
