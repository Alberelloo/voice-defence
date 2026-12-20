import asyncio
import base64
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.config import get_settings
from app.db import SessionLocal
from app.factory import create_app
from app.models import Job, Link, Session, Turn
from app.object_store import InMemoryObjectStore
from app.routers.student_ws import _finalize_stale_session
from app.voice.base import Event

from helpers import admin_headers, generate_link, setup_pipeline


class FakeBackend:
    def __init__(self, config, events=None, event_delay=0.0):
        self.config = config
        self.events_list = list(events or [])
        self.event_delay = float(event_delay or 0.0)
        self.sent_audio = []
        self.sent_text = []
        self.interrupts = 0
        self.pauses = 0
        self.resumes = 0
        self.closed = False
        self.connected_config = None

    async def connect(self, config):
        self.connected_config = config

    async def send_audio(self, chunk):
        self.sent_audio.append(chunk)

    async def send_text(self, text):
        self.sent_text.append(text)

    async def interrupt(self):
        self.interrupts += 1

    async def pause(self):
        self.pauses += 1

    async def resume(self):
        self.resumes += 1

    async def close(self):
        self.closed = True

    async def events(self):
        for event in self.events_list:
            yield event
            if self.event_delay:
                await asyncio.sleep(self.event_delay)


def _make_env(
    events=None,
    grace_seconds=60.0,
    dialog_provider="yandex_realtime",
    dialog_max_turns=10,
    dialog_max_duration_s=600,
    events_per_backend=None,
    event_delay=0.0,
):
    store = InMemoryObjectStore()
    created = []

    def factory(config):
        ev = events
        if events_per_backend is not None and len(created) < len(events_per_backend):
            ev = events_per_backend[len(created)]
        backend = FakeBackend(config, ev, event_delay=event_delay)
        created.append(backend)
        return backend

    app = create_app(
        settings=get_settings(),
        object_store=store,
        voice_backend_factory=factory,
        grace_seconds=grace_seconds,
    )
    client = TestClient(app)
    headers = admin_headers(client)
    _, _, pipeline = setup_pipeline(
        client,
        headers,
        dialog_provider=dialog_provider,
        dialog_max_turns=dialog_max_turns,
        dialog_max_duration_s=dialog_max_duration_s,
    )
    token, link_id = generate_link(client, headers, pipeline["id"])
    client.post(f"/api/v1/student/{token}/consent")
    client.get(f"/api/v1/student/{token}")
    return SimpleNamespace(
        client=client,
        store=store,
        created=created,
        token=token,
        link_id=link_id,
        app=app,
    )


def test_start_audio_finish(client=None):
    env = _make_env([Event(type="ready")])
    ws_url = f"/ws/student/{env.token}/call"
    with env.client.websocket_connect(ws_url) as ws:
        ws.send_json({"type": "start"})
        created = ws.receive_json()
        assert created["type"] == "session_created"
        session_id = created["session_id"]
        assert ws.receive_json()["type"] == "ready"

        ws.send_json({"type": "audio", "data": base64.b64encode(b"PCM").decode()})
        ws.send_json({"type": "finish"})
        assert ws.receive_json()["type"] == "finished"

    assert env.created[0].sent_audio == [b"PCM"]
    with SessionLocal() as db:
        session = db.get(Session, session_id)
        assert session.status == "completed"
        assert session.user_audio_storage_key
        link = db.get(Link, env.link_id)
        assert link.status == "completed"
    assert env.store.exists(f"audio/sessions/{session_id}/user.wav")


def test_finish_without_student_turns_does_not_schedule_verification():
    env = _make_env([Event(type="ready")])
    with env.client.websocket_connect(f"/ws/student/{env.token}/call") as ws:
        ws.send_json({"type": "start"})
        session_id = ws.receive_json()["session_id"]
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "finish"})
        assert ws.receive_json()["type"] == "finished"
    with SessionLocal() as db:
        jobs = db.query(Job).filter(Job.type == "verifier").all()
        assert not [j for j in jobs if (j.payload or {}).get("session_id") == session_id]


def test_text_turn_and_send_text():
    env = _make_env([Event(type="ready")])
    with env.client.websocket_connect(f"/ws/student/{env.token}/call") as ws:
        ws.send_json({"type": "start"})
        session_id = ws.receive_json()["session_id"]
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "text", "text": "Привет"})
        ws.send_json({"type": "finish"})
        assert ws.receive_json()["type"] == "finished"

    assert env.created[0].sent_text == ["Привет"]
    with SessionLocal() as db:
        turns = db.query(Turn).filter(Turn.session_id == session_id).all()
        assert any(t.role == "student" and t.text == "Привет" for t in turns)


def test_agent_audio_stored_and_turn_updated():
    events = [
        Event(type="ready"),
        Event(type="agent_turn_start", seq=1),
        Event(type="agent_text", text="Да", final=True),
        Event(type="agent_audio", data=b"AUDIO", sample_rate=24000),
        Event(type="agent_turn_end", seq=1),
    ]
    env = _make_env(events)
    with env.client.websocket_connect(f"/ws/student/{env.token}/call") as ws:
        ws.send_json({"type": "start"})
        session_id = ws.receive_json()["session_id"]
        assert ws.receive_json()["type"] == "ready"
        assert ws.receive_json()["type"] == "agent_turn_start"
        assert ws.receive_json()["type"] == "agent_text"
        assert ws.receive_json()["type"] == "agent_audio"
        assert ws.receive_json()["type"] == "agent_turn_end"
        ws.send_json({"type": "finish"})
        assert ws.receive_json()["type"] == "finished"

    with SessionLocal() as db:
        turn = (
            db.query(Turn)
            .filter(Turn.session_id == session_id, Turn.role == "agent")
            .first()
        )
        assert turn is not None
        assert turn.text == "Да"
        assert turn.agent_audio_storage_key
        assert turn.audio_duration_s is not None
    assert env.store.exists(f"audio/turns/{turn.id}.wav")


def test_interrupt_marks_barge_in():
    events = [Event(type="ready"), Event(type="agent_turn_start", seq=1)]
    env = _make_env(events)
    with env.client.websocket_connect(f"/ws/student/{env.token}/call") as ws:
        ws.send_json({"type": "start"})
        session_id = ws.receive_json()["session_id"]
        assert ws.receive_json()["type"] == "ready"
        assert ws.receive_json()["type"] == "agent_turn_start"
        ws.send_json({"type": "interrupt"})
        ws.send_json({"type": "finish"})
        assert ws.receive_json()["type"] == "finished"

    assert env.created[0].interrupts == 1
    with SessionLocal() as db:
        turn = (
            db.query(Turn)
            .filter(Turn.session_id == session_id, Turn.role == "agent")
            .first()
        )
        assert turn is not None
        assert turn.barge_in is True


def test_max_turns_closes_4002():
    env = _make_env([Event(type="ready")], dialog_max_turns=2)
    with env.client.websocket_connect(f"/ws/student/{env.token}/call") as ws:
        ws.send_json({"type": "start"})
        session_id = ws.receive_json()["session_id"]
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "text", "text": "1"})
        ws.send_json({"type": "text", "text": "2"})
        # должно прийти finished, затем close 4002
        msg = ws.receive_json()
        assert msg["type"] == "finished"
        with pytest.raises(WebSocketDisconnect) as exc_info:
            ws.receive_json()
        assert exc_info.value.code == 4002

    with SessionLocal() as db:
        session = db.get(Session, session_id)
        assert session.status == "completed"
        count = db.query(Turn).filter(Turn.session_id == session_id, Turn.role == "student").count()
        assert count == 2


def test_reconnect_resumes_same_session():
    env = _make_env([Event(type="ready")])
    ws_url = f"/ws/student/{env.token}/call"
    with env.client.websocket_connect(ws_url) as ws:
        ws.send_json({"type": "start"})
        session_id = ws.receive_json()["session_id"]
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "text", "text": "первая"})
        time.sleep(0.05)

    deadline = time.time() + 2
    while time.time() < deadline:
        with SessionLocal() as db:
            session = db.get(Session, session_id)
            if session and session.status == "in_progress":
                break
        time.sleep(0.02)

    with SessionLocal() as db:
        assert db.get(Session, session_id).status == "in_progress"

    with env.client.websocket_connect(ws_url) as ws:
        ws.send_json({"type": "start"})
        resumed = ws.receive_json()
        assert resumed["type"] == "session_created"
        assert resumed["session_id"] == session_id
        history = ws.receive_json()
        assert history["type"] == "history"
        assert history["session_id"] == session_id
        assert any(turn["text"] == "первая" for turn in history["turns"])
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "finish"})
        assert ws.receive_json()["type"] == "finished"

    assert "первая" in env.created[1].connected_config.role_prompt

    with SessionLocal() as db:
        assert db.get(Session, session_id).status == "completed"
        count = db.query(Turn).filter(Turn.session_id == session_id, Turn.role == "student").count()
        assert count >= 1
        total = db.query(Session).filter(Session.link_id == env.link_id).count()
        assert total == 1


def test_student_page_returns_in_progress_history():
    env = _make_env([Event(type="ready")])
    with env.client.websocket_connect(f"/ws/student/{env.token}/call") as ws:
        ws.send_json({"type": "start"})
        session_id = ws.receive_json()["session_id"]
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "text", "text": "первая"})
        time.sleep(0.05)

    page = env.client.get(f"/api/v1/student/{env.token}").json()
    assert page["link"]["status"] == "in_progress"
    assert page["session"]["id"] == session_id
    assert any(turn["text"] == "первая" for turn in page["session"]["turns"])
    assert page["session"]["turns"][0]["role"] == "student"


def test_grace_finalize_with_student_turn_completed():
    env = _make_env([Event(type="ready")])
    with env.client.websocket_connect(f"/ws/student/{env.token}/call") as ws:
        ws.send_json({"type": "start"})
        session_id = ws.receive_json()["session_id"]
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "text", "text": "ответ"})
        time.sleep(0.05)

    time.sleep(0.1)
    _finalize_stale_session(session_id)

    with SessionLocal() as db:
        session = db.get(Session, session_id)
        assert session.status == "completed"
        assert session.ended_at is not None
        job = db.query(Job).filter(Job.type == "verifier").order_by(Job.created_at.desc()).first()
        assert job is not None
        assert job.payload["session_id"] == session_id


def test_grace_finalize_without_turns_failed():
    env = _make_env([Event(type="ready")])
    with env.client.websocket_connect(f"/ws/student/{env.token}/call") as ws:
        ws.send_json({"type": "start"})
        session_id = ws.receive_json()["session_id"]
        assert ws.receive_json()["type"] == "ready"

    time.sleep(0.1)
    _finalize_stale_session(session_id)

    with SessionLocal() as db:
        session = db.get(Session, session_id)
        assert session.status == "failed"
        assert session.error == "client_disconnected"


def test_qwen_provider_starts_session():
    env = _make_env([Event(type="ready")], dialog_provider="qwen_omni_realtime")
    with env.client.websocket_connect(f"/ws/student/{env.token}/call") as ws:
        ws.send_json({"type": "start"})
        created = ws.receive_json()
        assert created["type"] == "session_created"
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "finish"})
        assert ws.receive_json()["type"] == "finished"


def test_max_duration_finishes_completed():
    env = _make_env([Event(type="ready")], dialog_max_duration_s=1)
    with env.client.websocket_connect(f"/ws/student/{env.token}/call") as ws:
        ws.send_json({"type": "start"})
        session_id = ws.receive_json()["session_id"]
        assert ws.receive_json()["type"] == "ready"
        msg = ws.receive_json()
        assert msg["type"] == "finished"
    with SessionLocal() as db:
        assert db.get(Session, session_id).status == "completed"


def test_second_connection_takes_over_same_session():
    env = _make_env([Event(type="ready")])
    url = f"/ws/student/{env.token}/call"
    with env.client.websocket_connect(url) as ws1:
        ws1.send_json({"type": "start"})
        first = ws1.receive_json()
        session_id = first["session_id"]
        assert ws1.receive_json()["type"] == "ready"
        with env.client.websocket_connect(url) as ws2:
            ws2.send_json({"type": "start"})
            created = ws2.receive_json()
            assert created["type"] == "session_created"
            assert created["session_id"] == session_id
            assert ws2.receive_json()["type"] == "ready"
            with pytest.raises(WebSocketDisconnect):
                ws1.receive_json()
            ws2.send_json({"type": "finish"})
            assert ws2.receive_json()["type"] == "finished"

    with SessionLocal() as db:
        assert db.get(Session, session_id).status == "completed"
        assert db.query(Session).filter(Session.link_id == env.link_id).count() == 1


def test_provider_error_retried_once():
    env = _make_env(
        events_per_backend=[
            [Event(type="ready"), Event(type="error", code="provider_error", message="boom")],
            [Event(type="ready")],
        ]
    )
    with env.client.websocket_connect(f"/ws/student/{env.token}/call") as ws:
        ws.send_json({"type": "start"})
        ws.receive_json()
        assert ws.receive_json()["type"] == "ready"
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "finish"})
        assert ws.receive_json()["type"] == "finished"
    assert len(env.created) == 2


def test_pause_resume_controls_backend_and_records_pause():
    env = _make_env([Event(type="ready")])
    with env.client.websocket_connect(f"/ws/student/{env.token}/call") as ws:
        ws.send_json({"type": "start"})
        session_id = ws.receive_json()["session_id"]
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "pause"})
        assert ws.receive_json()["type"] == "paused"
        ws.send_json({"type": "audio", "data": base64.b64encode(b"IGNORED").decode()})
        time.sleep(0.12)
        ws.send_json({"type": "resume"})
        assert ws.receive_json()["type"] == "resumed"
        ws.send_json({"type": "finish"})
        assert ws.receive_json()["type"] == "finished"

    backend = env.created[0]
    assert backend.pauses == 1
    assert backend.resumes == 1
    assert backend.sent_audio == []
    with SessionLocal() as db:
        session = db.get(Session, session_id)
        assert session.pause_count == 1
        assert session.pause_total_s > 0


def test_thinking_time_uses_end_of_agent_voice_and_speech_start():
    events = [
        Event(type="ready"),
        Event(type="agent_turn_start", seq=1),
        Event(type="agent_text", text="Вопрос", final=True),
        Event(type="agent_audio", data=b"A" * 24000, sample_rate=24000),
        Event(type="agent_turn_end", seq=1),
        Event(type="user_speech_started"),
        Event(type="user_transcript", text="Ответ", final=True),
    ]
    env = _make_env(events, event_delay=0.35)
    with env.client.websocket_connect(f"/ws/student/{env.token}/call") as ws:
        ws.send_json({"type": "start"})
        session_id = ws.receive_json()["session_id"]
        assert ws.receive_json()["type"] == "ready"
        while True:
            msg = ws.receive_json()
            if msg["type"] == "user_transcript" and msg.get("final"):
                break
        time.sleep(0.1)
        ws.send_json({"type": "finish"})
        while True:
            if ws.receive_json()["type"] == "finished":
                break

    with SessionLocal() as db:
        turns = (
            db.query(Turn)
            .filter(Turn.session_id == session_id)
            .order_by(Turn.seq.asc())
            .all()
        )
        student = [t for t in turns if t.role == "student"][-1]
        assert student.thinking_time_s is not None
        assert student.thinking_time_s > 0
        assert student.ts_end > student.ts_start


def test_completed_link_does_not_start():
    env = _make_env([Event(type="ready")])
    with SessionLocal() as db:
        link = db.get(Link, env.link_id)
        link.status = "completed"
        db.commit()
    with env.client.websocket_connect(f"/ws/student/{env.token}/call") as ws:
        ws.send_json({"type": "start"})
        with pytest.raises(WebSocketDisconnect) as exc_info:
            ws.receive_json()
        assert exc_info.value.code == 4409
