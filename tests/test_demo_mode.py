import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.db import SessionLocal
from app.factory import create_app
from app.models import Assessment, Job, Link, Session, Turn
from app.object_store import InMemoryObjectStore
from app.verification import schedule_verification
from app.verifier_worker import process_job
from app.voice.base import SessionConfig
from app.voice.demo import DemoVoiceBackend

from helpers import admin_headers, generate_link, setup_pipeline


def _config():
    return SessionConfig(
        provider="yandex_realtime",
        model_id=None,
        voice="filipp",
        language="ru-RU",
        role_prompt="ROLE",
        question_bank=[],
        probing_instructions="",
        turn_detection={},
        file_access=True,
        max_turns=10,
        max_duration_s=600,
        file_context="",
    )


def test_demo_voice_backend_events():
    async def run():
        backend = DemoVoiceBackend()
        await backend.connect(_config())
        agen = backend.events()
        assert (await agen.__anext__()).type == "ready"
        assert (await agen.__anext__()).type == "agent_turn_start"
        text_event = await agen.__anext__()
        assert text_event.type == "agent_text" and text_event.final is True
        audio_event = await agen.__anext__()
        assert audio_event.type == "agent_audio" and audio_event.sample_rate == 24000
        assert (await agen.__anext__()).type == "agent_turn_end"
        await agen.aclose()
        await backend.close()

    asyncio.run(run())


def _recv_until(ws, msg_type, contains=None, limit=100):
    for _ in range(limit):
        msg = ws.receive_json()
        if msg.get("type") == msg_type and (
            contains is None or contains in (msg.get("text") or "")
        ):
            return msg
    raise AssertionError(f"message {msg_type!r} not received")


def test_demo_mode_ws_conversation_and_finish():
    store = InMemoryObjectStore()
    settings = get_settings().model_copy(
        update={"demo_mode": True, "rate_limit_enabled": False}
    )
    app = create_app(settings=settings, object_store=store)
    client = TestClient(app)
    headers = admin_headers(client)
    _, _, pipeline = setup_pipeline(client, headers)
    token, _ = generate_link(client, headers, pipeline["id"], label="Демо")
    client.post(f"/api/v1/student/{token}/consent")
    client.get(f"/api/v1/student/{token}")

    with client.websocket_connect(f"/ws/student/{token}/call") as ws:
        ws.send_json({"type": "start"})
        created = ws.receive_json()
        assert created["type"] == "session_created"
        greeting = _recv_until(ws, "agent_text", "демо-экзаменатор")
        assert greeting["final"] is True
        ws.send_json({"type": "text", "text": "Мой ответ"})
        reply = _recv_until(ws, "agent_text", "Мой ответ")
        assert reply["final"] is True
        ws.send_json({"type": "finish"})
        _recv_until(ws, "finished")


def _make_session(link_id: str) -> str:
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        link = db.get(Link, link_id)
        session = Session(
            link_id=link.id,
            pipeline_id=link.pipeline_id,
            status="completed",
            provider="yandex_realtime",
            voice="filipp",
            language="ru-RU",
            config_snapshot=link.config_snapshot,
            started_at=now - timedelta(seconds=30),
            ended_at=now,
            usage_cost={},
        )
        db.add(session)
        db.flush()
        db.add(Turn(session_id=session.id, seq=1, role="student", text="Демо-ответ"))
        db.commit()
        return session.id


def test_demo_mode_verifier_creates_draft_without_llm():
    app = create_app(
        settings=get_settings().model_copy(update={"demo_mode": True}),
        object_store=InMemoryObjectStore(),
    )
    client = TestClient(app)
    headers = admin_headers(client)
    _, _, pipeline = setup_pipeline(client, headers)
    _, link_id = generate_link(client, headers, pipeline["id"])
    session_id = _make_session(link_id)
    with SessionLocal() as db:
        schedule_verification(db, session_id)
        job = (
            db.query(Job)
            .filter(Job.type == "verifier")
            .order_by(Job.created_at.desc())
            .all()
        )
        job = [j for j in job if (j.payload or {}).get("session_id") == session_id][0]

    process_job(job.id, demo_mode=True)

    with SessionLocal() as db:
        job = db.get(Job, job.id)
        assert job.status == "done"
        assessment = db.query(Assessment).filter(Assessment.session_id == session_id).first()
        assert assessment is not None
        assert assessment.status == "draft"
        assert assessment.criteria_results
        assert "Демо" in assessment.summary
