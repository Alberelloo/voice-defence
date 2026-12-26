"""Тесты инвариантов I1–I13 из docs/scale-resilience-spec.md.

Каждый инвариант покрыт отдельным тестом (для I5/I11/I12 — по нескольку
тестов, чтобы проверить обе ветки/бэкенда). Тесты работают с изолированной
тестовой БД (DATABASE_URL задаётся окружением) и не меняют app-код.
"""

from __future__ import annotations

import ast
import asyncio
import base64
import json
import os
import signal
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from starlette.websockets import WebSocket as StarletteWebSocket
from starlette.websockets import WebSocketDisconnect

from app.config import get_settings
from app.db import SessionLocal, check_db_fast, engine
from app.factory import create_app
from app.models import ActiveLink, Assessment, Job, Link, Session, Turn
from app.object_store import InMemoryObjectStore
from app.recovery import finalize_stale_sessions, recover_stale_jobs
from app.routers import student_ws
from app.routers.student_ws import CallState
from app.session_coordinator import (
    InProcessCoordinator,
    PostgresCoordinator,
)
from app.verification import schedule_verification
from app.verifier_worker import (
    _install_signal_handlers,
    _restore_signal_handlers,
    process_job,
    run_pending_jobs,
)
from app.voice.base import Event

from helpers import admin_headers, generate_link, setup_pipeline

ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# Общие помощники
# ---------------------------------------------------------------------------


class FakeBackend:
    def __init__(self, config, events=None):
        self.config = config
        self.events_list = list(events or [])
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


def _make_env(
    events=None,
    *,
    coordinator_backend: str = "in_process",
    dialog_max_turns: int = 10,
    dialog_max_duration_s: int = 600,
):
    store = InMemoryObjectStore()
    created = []

    def factory(config):
        backend = FakeBackend(config, events)
        created.append(backend)
        return backend

    settings = get_settings().model_copy(
        update={"session_coordinator_backend": coordinator_backend}
    )
    app = create_app(
        settings=settings,
        object_store=store,
        voice_backend_factory=factory,
        grace_seconds=60.0,
    )
    client = TestClient(app)
    headers = admin_headers(client)
    _, _, pipeline = setup_pipeline(
        client,
        headers,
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
        settings=settings,
        headers=headers,
        pipeline_id=pipeline["id"],
    )


def _new_link(env) -> tuple[str, str]:
    return generate_link(env.client, env.headers, env.pipeline_id)


def _create_session(
    env,
    *,
    link_id: str | None = None,
    status: str = "completed",
    started_at: datetime | None = None,
    ended_at: datetime | None = None,
    with_student: bool = True,
    link_status: str | None = None,
    turn_text: str = "ответ",
) -> str:
    if link_id is None:
        _token, link_id = _new_link(env)
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        link = db.get(Link, link_id)
        assert link is not None
        if link_status is not None:
            link.status = link_status
        session = Session(
            link_id=link.id,
            pipeline_id=link.pipeline_id,
            status=status,
            provider="yandex_realtime",
            voice="filipp",
            language="ru-RU",
            config_snapshot=link.config_snapshot,
            started_at=started_at if started_at is not None else now - timedelta(seconds=60),
            ended_at=ended_at
            if ended_at is not None
            else (now if status == "completed" else None),
            usage_cost={},
        )
        db.add(session)
        db.flush()
        if with_student:
            db.add(
                Turn(
                    session_id=session.id,
                    seq=1,
                    role="student",
                    text=turn_text,
                )
            )
        db.commit()
        return session.id


def _add_job(
    session_id: str,
    *,
    status: str = "pending",
    attempts: int = 0,
    locked_at: datetime | None = None,
    created_at: datetime | None = None,
    last_error: str | None = None,
) -> str:
    with SessionLocal() as db:
        job = Job(
            type="verifier",
            job_key=f"verifier:{session_id}",
            payload={"session_id": session_id},
            status=status,
            attempts=attempts,
            locked_at=locked_at,
            last_error=last_error,
            created_at=created_at or datetime.now(timezone.utc),
        )
        db.add(job)
        db.commit()
        return job.id


def _jobs_for(session_id: str) -> list[Job]:
    with SessionLocal() as db:
        rows = db.query(Job).filter(Job.type == "verifier").all()
        return [j for j in rows if (j.payload or {}).get("session_id") == session_id]


def _good_result() -> str:
    return json.dumps(
        {
            "criteria": [
                {
                    "id": "c1",
                    "level": 1,
                    "justification": "ok",
                    "evidence": [{"quote": "ответ", "ref": "turn:1"}],
                }
            ],
            "summary": "summary",
            "gaps": [],
            "recommended_followup": "",
        },
        ensure_ascii=False,
    )


# ---------------------------------------------------------------------------
# I1
# ---------------------------------------------------------------------------


def test_i1_no_session_held_across_await(monkeypatch):
    """Пока обработчик ждёт receive_json, нет живых SessionLocal и соединений пула."""
    from sqlalchemy.orm import Session as OrmSession
    from sqlalchemy.orm import sessionmaker

    live: set[int] = set()
    created = {"count": 0}

    class TrackingSession(OrmSession):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            created["count"] += 1
            live.add(id(self))

        def close(self):
            live.discard(id(self))
            return super().close()

    tracking_sessionmaker = sessionmaker(
        bind=engine,
        class_=TrackingSession,
        autoflush=False,
        autocommit=False,
    )
    monkeypatch.setattr(student_ws, "SessionLocal", tracking_sessionmaker)

    real_receive_json = StarletteWebSocket.receive_json
    samples: list[tuple[str, int, int]] = []

    async def patched_receive_json(self, *args, **kwargs):
        samples.append(
            (
                self.url.path,
                len(live),
                engine.pool.checkedout(),
            )
        )
        return await real_receive_json(self, *args, **kwargs)

    monkeypatch.setattr(StarletteWebSocket, "receive_json", patched_receive_json)

    env = _make_env([Event(type="ready")])
    url = f"/ws/student/{env.token}/call"
    with env.client.websocket_connect(url) as ws:
        ws.send_json({"type": "start"})
        created_msg = ws.receive_json()
        assert created_msg["type"] == "session_created"
        session_id = created_msg["session_id"]
        assert ws.receive_json()["type"] == "ready"

        # Обработчик ждёт следующее сообщение клиента в receive_json.
        time.sleep(0.1)
        assert live == set(), "есть незакрытые SQLAlchemy-сессии при ожидании receive_json"
        assert engine.pool.checkedout() == 0, "соединение пула удерживается через await"

        ws.send_json({"type": "text", "text": "привет"})
        deadline = time.time() + 3
        while time.time() < deadline and "привет" not in env.created[0].sent_text:
            time.sleep(0.02)
        assert "привет" in env.created[0].sent_text, "текст не был обработан обработчиком"

        ws.send_json({"type": "finish"})
        assert ws.receive_json()["type"] == "finished"

    assert samples, "receive_json ни разу не был await-нут обработчиком"
    assert all(live_count == 0 for _, live_count, _ in samples), samples
    assert all(checkedout == 0 for _, _, checkedout in samples), samples
    assert created["count"] >= 3, "трекер не видел созданных сессий"
    assert live == set(), "после завершения остались незакрытые сессии"
    assert engine.pool.checkedout() == 0

    with SessionLocal() as db:
        assert db.get(Session, session_id).status == "completed"


# ---------------------------------------------------------------------------
# I2
# ---------------------------------------------------------------------------


def test_i2_pool_settings_from_env():
    """DB_POOL_SIZE/DB_MAX_OVERFLOW из окружения применяются к engine."""
    env = os.environ.copy()
    env.update(
        {
            "DB_POOL_SIZE": "7",
            "DB_MAX_OVERFLOW": "3",
            "DB_POOL_TIMEOUT": "2",
            "DB_POOL_PRE_PING": "true",
        }
    )
    code = "\n".join(
        [
            "import json",
            "import app.db as d",
            "p = d.engine.pool",
            "conns = [d.engine.connect() for _ in range(8)]",
            "out = {",
            "    'pool_class': type(p).__name__,",
            "    'size': int(p.size()),",
            "    'overflow': int(p.overflow()),",
            "    'max_overflow': int(p._max_overflow),",
            "    'timeout': float(p._timeout),",
            "    'pre_ping': bool(p._pre_ping),",
            "    'checkedout': int(p.checkedout()),",
            "}",
            "print(json.dumps(out))",
            "for c in conns: c.close()",
        ]
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout.strip().splitlines()[-1])
    assert payload["pool_class"] == "QueuePool"
    assert payload["size"] == 7
    assert payload["max_overflow"] == 3
    # 8 одновременных соединений: 7 из пула + 1 overflow.
    assert payload["checkedout"] == 8
    assert payload["overflow"] == 1
    assert payload["timeout"] == 2
    assert payload["pre_ping"] is True


# ---------------------------------------------------------------------------
# I3
# ---------------------------------------------------------------------------


def test_i3_health_fast_when_main_pool_exhausted():
    """При полностью исчерпанном основном пуле healthz отвечает ≤ 1 с."""
    app = create_app(settings=get_settings(), object_store=InMemoryObjectStore(healthy=True))
    client = TestClient(app)

    pool = engine.pool
    baseline = pool.checkedout()
    assert baseline == 0, f"до теста уже занято соединений: {baseline}"
    capacity = pool.size() + pool._max_overflow
    assert capacity >= 5

    conns = []
    try:
        for _ in range(capacity):
            conns.append(engine.connect())
        assert pool.checkedout() == capacity
        assert pool.overflow() == pool._max_overflow

        started = time.perf_counter()
        ok = check_db_fast()
        direct_elapsed = time.perf_counter() - started
        assert ok is True
        assert direct_elapsed <= 1.0, f"check_db_fast took {direct_elapsed:.3f}s"

        started = time.perf_counter()
        response = client.get("/healthz")
        http_elapsed = time.perf_counter() - started
        assert response.status_code == 200
        assert response.json() == {"status": "ok", "db": True, "object_store": True}
        assert http_elapsed <= 1.0, f"/healthz took {http_elapsed:.3f}s"
    finally:
        for conn in conns:
            conn.close()

    assert pool.checkedout() == baseline
    assert client.get("/healthz").status_code == 200


# ---------------------------------------------------------------------------
# I4
# ---------------------------------------------------------------------------


def test_i4_one_in_progress_session_per_link():
    """Два конкурентных _prepare_call_sync создают ровно одну in_progress сессию."""
    env = _make_env([Event(type="ready")])
    barrier = threading.Barrier(2)
    results = []
    errors = []

    def worker():
        try:
            barrier.wait(timeout=10)
            results.append(student_ws._prepare_call_sync(env.token, env.store))
        except BaseException as exc:  # noqa: BLE001 - фиксируем причину в assert
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert all(not thread.is_alive() for thread in threads)
    assert not errors, errors
    assert len(results) == 2

    session_ids = {r.session_id for r in results}
    assert len(session_ids) == 1, session_ids
    resumed_flags = sorted(r.resumed for r in results)
    assert resumed_flags == [False, True]

    with SessionLocal() as db:
        rows = db.query(Session).filter(Session.link_id == env.link_id).all()
        assert len(rows) == 1
        assert rows[0].status == "in_progress"
        assert rows[0].id == next(iter(session_ids))

        # Частичный уникальный индекс гарантирует инвариант на уровне БД:
        # второй in_progress для той же ссылки вставить нельзя.
        duplicate = Session(
            link_id=env.link_id,
            pipeline_id=env.pipeline_id,
            status="in_progress",
            provider="yandex_realtime",
            voice="filipp",
            language="ru-RU",
            config_snapshot={},
            started_at=datetime.now(timezone.utc),
            usage_cost={},
        )
        db.add(duplicate)
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        indexdef = db.execute(
            text(
                "SELECT indexdef FROM pg_indexes "
                "WHERE indexname = 'uq_sessions_one_in_progress_per_link'"
            )
        ).scalar()
        assert indexdef is not None, "частичный уникальный индекс не создан"
        assert "UNIQUE INDEX" in indexdef.upper()
        normalized = indexdef.lower().replace(" ", "").replace("(", "").replace(")", "")
        assert "where" in normalized
        assert "status::text='in_progress'::text" in normalized, indexdef


# ---------------------------------------------------------------------------
# I5 (оба бэкенда координатора)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "coordinator_backend,expected_class",
    [
        ("in_process", InProcessCoordinator),
        ("postgres", PostgresCoordinator),
    ],
    ids=["in_process", "postgres"],
)
def test_i5_takeover_closes_old_socket(coordinator_backend, expected_class):
    """Второй сокет получает resumed=true, первый — close 4009, сессия одна."""
    env = _make_env([Event(type="ready")], coordinator_backend=coordinator_backend)
    assert isinstance(env.app.state.coordinator, expected_class)
    url = f"/ws/student/{env.token}/call"
    try:
        with env.client.websocket_connect(url) as ws1:
            ws1.send_json({"type": "start"})
            first = ws1.receive_json()
            assert first["type"] == "session_created"
            session_id = first["session_id"]
            assert ws1.receive_json()["type"] == "ready"

            with env.client.websocket_connect(url) as ws2:
                ws2.send_json({"type": "start"})
                second = ws2.receive_json()
                assert second == {
                    "type": "session_created",
                    "session_id": session_id,
                    "resumed": True,
                }
                assert ws2.receive_json()["type"] == "ready"

                with pytest.raises(WebSocketDisconnect) as exc_info:
                    ws1.receive_json()
                assert exc_info.value.code == 4009

                ws2.send_json({"type": "finish"})
                assert ws2.receive_json()["type"] == "finished"
    finally:
        if coordinator_backend == "postgres":
            # Останавливаем LISTEN-поток координатора.
            asyncio.run(env.app.state.coordinator.aclose())

    with SessionLocal() as db:
        rows = db.query(Session).filter(Session.link_id == env.link_id).all()
        assert len(rows) == 1
        assert rows[0].id == session_id
        assert rows[0].status == "completed"


# ---------------------------------------------------------------------------
# I6
# ---------------------------------------------------------------------------


def test_i6_reaper_finalizes_stale_sessions():
    """Reaper финализирует зависшие сессии, освобождает ссылку, планирует проверку по репликам."""
    env = _make_env([Event(type="ready")])
    now = datetime.now(timezone.utc)

    # A: истёк срок, есть реплика студента -> completed + job
    token_a, link_a = _new_link(env)
    session_a = _create_session(
        env,
        link_id=link_a,
        status="in_progress",
        started_at=now - timedelta(seconds=700),
        link_status="in_progress",
        with_student=True,
        turn_text="ответ студента",
    )
    # B: истёк срок, реплик нет -> failed + client_disconnected, без job
    token_b, link_b = _new_link(env)
    session_b = _create_session(
        env,
        link_id=link_b,
        status="in_progress",
        started_at=now - timedelta(seconds=700),
        link_status="in_progress",
        with_student=False,
    )
    # C: срок ещё не истёк -> остаётся in_progress
    token_c, link_c = _new_link(env)
    session_c = _create_session(
        env,
        link_id=link_c,
        status="in_progress",
        started_at=now - timedelta(seconds=10),
        link_status="in_progress",
        with_student=False,
    )

    with SessionLocal() as db:
        db.add_all(
            [
                ActiveLink(
                    link_id=link_a,
                    session_id=session_a,
                    ws_id=str(uuid.uuid4()),
                    updated_at=now,
                ),
                ActiveLink(
                    link_id=link_b,
                    session_id=session_b,
                    ws_id=str(uuid.uuid4()),
                    updated_at=now,
                ),
            ]
        )
        db.commit()

    finalized = finalize_stale_sessions(now=now, grace_seconds=60.0)
    assert finalized >= 2, f"reaper финализировал {finalized} сессий"

    with SessionLocal() as db:
        row_a = db.get(Session, session_a)
        assert row_a.status == "completed"
        assert row_a.error is None
        assert row_a.ended_at is not None
        assert db.get(Link, link_a).status == "completed"

        row_b = db.get(Session, session_b)
        assert row_b.status == "failed"
        assert row_b.error == "client_disconnected"
        assert row_b.ended_at is not None
        assert db.get(Link, link_b).status == "opened"

        row_c = db.get(Session, session_c)
        assert row_c.status == "in_progress"
        assert row_c.ended_at is None

        assert (
            db.query(ActiveLink).filter(ActiveLink.link_id.in_([link_a, link_b])).count()
            == 0
        )

    jobs_a = _jobs_for(session_a)
    jobs_b = _jobs_for(session_b)
    jobs_c = _jobs_for(session_c)
    assert len(jobs_a) == 1
    assert jobs_a[0].status == "pending"
    assert jobs_a[0].job_key == f"verifier:{session_a}"
    assert jobs_b == []
    assert jobs_c == []

    # Повторный проход идемпотентен: сессии не меняются и дубли задач не появляются.
    finalize_stale_sessions(now=now, grace_seconds=60.0)
    with SessionLocal() as db:
        assert db.get(Session, session_a).status == "completed"
        assert db.get(Session, session_b).status == "failed"
        assert db.get(Session, session_c).status == "in_progress"
    assert len(_jobs_for(session_a)) == 1


# ---------------------------------------------------------------------------
# I7
# ---------------------------------------------------------------------------


def test_i7_worker_processes_each_job_exactly_once():
    """N задач, M конкурирующих worker-потоков → done=N, assessments=N, вызов LLM один."""
    env = _make_env([Event(type="ready")])
    n_jobs = 6
    m_threads = 4
    session_ids = []
    job_ids = []
    for _ in range(n_jobs):
        session_id = _create_session(env, status="completed", with_student=True)
        with SessionLocal() as db:
            assert schedule_verification(db, session_id) is True
        jobs = _jobs_for(session_id)
        assert len(jobs) == 1
        session_ids.append(session_id)
        job_ids.append(jobs[0].id)

    calls: dict[str, int] = {}
    lock = threading.Lock()

    def counting_llm(cfg, model, messages):
        package = json.loads(messages[-1]["content"])
        sid = package["session_id"]
        with lock:
            calls[sid] = calls.get(sid, 0) + 1
        time.sleep(0.05)
        return _good_result()

    processed_per_thread = []
    errors = []

    def worker():
        try:
            processed_per_thread.append(
                run_pending_jobs(
                    limit=n_jobs,
                    concurrency=1,
                    llm_call=counting_llm,
                )
            )
        except BaseException as exc:  # noqa: BLE001
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker) for _ in range(m_threads)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=120)
    assert all(not thread.is_alive() for thread in threads)
    assert not errors, errors
    # Ранее оставшиеся pending-задачи могли обработаться тоже, поэтому sum >= N.
    assert sum(processed_per_thread) >= n_jobs

    with SessionLocal() as db:
        for session_id, job_id in zip(session_ids, job_ids):
            job = db.get(Job, job_id)
            assert job.status == "done", (session_id, job.status, job.last_error)
            assert job.attempts == 1, (session_id, job.attempts)
            assert job.last_error is None
            assessments = (
                db.query(Assessment).filter(Assessment.session_id == session_id).all()
            )
            assert len(assessments) == 1, (session_id, len(assessments))
            assert assessments[0].status == "draft"
            assert assessments[0].criteria_results[0]["id"] == "c1"

    assert all(calls.get(sid) == 1 for sid in session_ids), calls
    # Ни одна наша задача не была обработана «второй раз» с ошибкой finalized.
    with SessionLocal() as db:
        for job_id in job_ids:
            job = db.get(Job, job_id)
            assert "assessment_finalized" not in (job.last_error or "")
        for session_id in session_ids:
            assert db.query(Job).filter(Job.job_key == f"verifier:{session_id}").count() == 1


# ---------------------------------------------------------------------------
# I8
# ---------------------------------------------------------------------------


def test_i8_stale_running_job_recovered():
    """Зависшая running-задача: pending/failed по attempts; повторная обработка не дублирует."""
    env = _make_env([Event(type="ready")])
    now = datetime.now(timezone.utc)

    session_recover = _create_session(env, status="completed", with_student=True)
    job_recover = _add_job(
        session_recover,
        status="running",
        attempts=1,
        locked_at=now - timedelta(seconds=3600),
    )
    session_exhausted = _create_session(env, status="completed", with_student=True)
    job_exhausted = _add_job(
        session_exhausted,
        status="running",
        attempts=3,
        locked_at=now - timedelta(seconds=3600),
    )
    session_fresh = _create_session(env, status="completed", with_student=True)
    job_fresh = _add_job(
        session_fresh,
        status="running",
        attempts=1,
        locked_at=now,
    )

    recovered = recover_stale_jobs(now=now, lease_s=600, max_attempts=3)
    assert recovered >= 2

    with SessionLocal() as db:
        j1 = db.get(Job, job_recover)
        assert j1.status == "pending"
        assert j1.locked_at is None
        assert j1.attempts == 1

        j2 = db.get(Job, job_exhausted)
        assert j2.status == "failed"
        assert j2.last_error == "lease_expired"
        assert j2.attempts == 3

        j3 = db.get(Job, job_fresh)
        assert j3.status == "running"
        assert j3.locked_at is not None

    # Повторная обработка восстановленной задачи: done, ровно один Assessment.
    process_job(job_recover, demo_mode=True)
    with SessionLocal() as db:
        j1 = db.get(Job, job_recover)
        assert j1.status == "done"
        assert j1.attempts == 2
        assert db.query(Assessment).filter(Assessment.session_id == session_recover).count() == 1
        assert db.query(Job).filter(Job.job_key == f"verifier:{session_recover}").count() == 1

    # Повторный вызов process_job для done-задачи — no-op.
    process_job(job_recover, demo_mode=True)
    with SessionLocal() as db:
        j1 = db.get(Job, job_recover)
        assert j1.status == "done"
        assert j1.attempts == 2
        assert db.query(Assessment).filter(Assessment.session_id == session_recover).count() == 1

    # Убираем «свежую» running-задачу, чтобы не мешать другим тестам.
    with SessionLocal() as db:
        fresh = db.get(Job, job_fresh)
        if fresh is not None:
            db.delete(fresh)
            db.commit()


# ---------------------------------------------------------------------------
# I9
# ---------------------------------------------------------------------------


def test_i9_disconnect_preserves_partial_data():
    """Обрыв без finish сохраняет аудио/реплики; сессия остаётся in_progress до грейса."""
    env = _make_env([Event(type="ready")])
    url = f"/ws/student/{env.token}/call"
    payload = b"\x01\x00" * 800  # 1600 сэмплов PCM16

    with env.client.websocket_connect(url) as ws:
        ws.send_json({"type": "start"})
        created = ws.receive_json()
        session_id = created["session_id"]
        assert ws.receive_json()["type"] == "ready"

        ws.send_json(
            {"type": "audio", "data": base64.b64encode(payload).decode("ascii")}
        )
        ws.send_json({"type": "text", "text": "частичный ответ"})

        deadline = time.time() + 5
        while time.time() < deadline and (
            not env.created[0].sent_audio
            or "частичный ответ" not in env.created[0].sent_text
        ):
            time.sleep(0.02)
        assert env.created[0].sent_audio, "аудио не дошло до backend"
        assert "частичный ответ" in env.created[0].sent_text
    # Выход из with закрывает сокет без finish.

    deadline = time.time() + 5
    session = None
    turns = []
    while time.time() < deadline:
        with SessionLocal() as db:
            session = db.get(Session, session_id)
            turns = (
                db.query(Turn)
                .filter(Turn.session_id == session_id, Turn.role == "student")
                .all()
            )
            if (
                session is not None
                and session.user_audio_storage_key
                and session.user_audio_duration_s
                and turns
            ):
                break
        time.sleep(0.05)

    assert session is not None
    assert session.user_audio_storage_key == f"audio/sessions/{session_id}/user.wav"
    assert session.user_audio_duration_s is not None
    assert session.user_audio_duration_s > 0
    assert [t.text for t in turns] == ["частичный ответ"]
    assert session.status == "in_progress"
    assert session.ended_at is None
    assert env.store.exists(f"audio/sessions/{session_id}/user.wav")
    assert _jobs_for(session_id) == [], "проверка не должна планироваться до грейса"

    # Сразу после обрыва reaper не трогает сессию: срок max_duration_s + grace впереди.
    finalize_stale_sessions(now=datetime.now(timezone.utc), grace_seconds=60.0)
    with SessionLocal() as db:
        assert db.get(Session, session_id).status == "in_progress"


# ---------------------------------------------------------------------------
# I10
# ---------------------------------------------------------------------------


def test_i10_reconnect_continues_same_session():
    """Reconnect → тот же session.id, resumed=true, history передана, дубля сессии нет."""
    env = _make_env([Event(type="ready")])
    url = f"/ws/student/{env.token}/call"

    with env.client.websocket_connect(url) as ws:
        ws.send_json({"type": "start"})
        session_id = ws.receive_json()["session_id"]
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "text", "text": "первая реплика"})
        deadline = time.time() + 5
        while time.time() < deadline and "первая реплика" not in env.created[0].sent_text:
            time.sleep(0.02)
        assert "первая реплика" in env.created[0].sent_text

    # После обрыва сессия ещё in_progress.
    deadline = time.time() + 5
    while time.time() < deadline:
        with SessionLocal() as db:
            if db.get(Session, session_id).status == "in_progress":
                break
        time.sleep(0.02)
    with SessionLocal() as db:
        assert db.get(Session, session_id).status == "in_progress"

    with env.client.websocket_connect(url) as ws2:
        ws2.send_json({"type": "start"})
        resumed = ws2.receive_json()
        assert resumed == {
            "type": "session_created",
            "session_id": session_id,
            "resumed": True,
        }
        history = ws2.receive_json()
        assert history["type"] == "history"
        assert history["session_id"] == session_id
        assert any(t["role"] == "student" and t["text"] == "первая реплика" for t in history["turns"])
        assert ws2.receive_json()["type"] == "ready"
        ws2.send_json({"type": "finish"})
        assert ws2.receive_json()["type"] == "finished"

    with SessionLocal() as db:
        rows = db.query(Session).filter(Session.link_id == env.link_id).all()
        assert len(rows) == 1
        assert rows[0].id == session_id
        assert rows[0].status == "completed"
        student_turns = (
            db.query(Turn)
            .filter(Turn.session_id == session_id, Turn.role == "student")
            .all()
        )
        assert [t.text for t in student_turns] == ["первая реплика"]


# ---------------------------------------------------------------------------
# I11
# ---------------------------------------------------------------------------


def test_i11_static_no_sync_db_calls_in_async_handlers():
    """Статически: SessionLocal( только в sync-функциях, вызовы из async — обёрнуты."""
    source = (ROOT / "app" / "routers" / "student_ws.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    parents: dict[ast.AST, ast.AST] = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent

    sync_db_funcs: set[str] = set()
    sync_spans: list[tuple[int, int]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):  # не AsyncFunctionDef
            calls_session_local = any(
                isinstance(inner, ast.Call)
                and isinstance(inner.func, ast.Name)
                and inner.func.id == "SessionLocal"
                for inner in ast.walk(node)
            )
            if calls_session_local:
                sync_db_funcs.add(node.name)
                sync_spans.append((node.lineno, node.end_lineno))
    assert sync_db_funcs, "не найдено sync-функций, открывающих SessionLocal"

    # 1. Каждый вызов SessionLocal(...) находится внутри синхронной функции.
    session_local_calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "SessionLocal"
    ]
    assert session_local_calls, "SessionLocal(...) вообще не найден в student_ws.py"
    for call in session_local_calls:
        assert any(lo <= call.lineno <= hi for lo, hi in sync_spans), (
            f"SessionLocal() на строке {call.lineno} вне sync-функции"
        )

    # 1b. То же через grep по токенам исходника (комментарии не считаются).
    import io
    import tokenize

    tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
    name_calls = 0
    for idx, tok in enumerate(tokens):
        if tok.type == tokenize.NAME and tok.string == "SessionLocal":
            nxt = next(
                (
                    t
                    for t in tokens[idx + 1 :]
                    if t.type
                    not in (
                        tokenize.COMMENT,
                        tokenize.NL,
                        tokenize.NEWLINE,
                        tokenize.INDENT,
                        tokenize.DEDENT,
                    )
                ),
                None,
            )
            if nxt is not None and nxt.string == "(":
                name_calls += 1
                assert any(lo <= tok.start[0] <= hi for lo, hi in sync_spans), (
                    f"SessionLocal( на строке {tok.start[0]} вне sync-функции"
                )
    assert name_calls == len(session_local_calls)

    # 2. Async-функции не вызывают sync DB-хелперы напрямую — только как
    #    аргумент db_run/asyncio.to_thread/run_in_executor.
    bad_calls: list[tuple[str, int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef):
            for inner in ast.walk(node):
                if (
                    isinstance(inner, ast.Call)
                    and isinstance(inner.func, ast.Name)
                    and inner.func.id in sync_db_funcs
                ):
                    cur: ast.AST | None = inner
                    wrapped = False
                    while cur in parents:
                        cur = parents[cur]
                        if isinstance(cur, ast.Call):
                            func = cur.func
                            if isinstance(func, ast.Name) and func.id == "db_run":
                                wrapped = True
                                break
                            if isinstance(func, ast.Attribute) and func.attr in (
                                "to_thread",
                                "run_in_executor",
                            ):
                                wrapped = True
                                break
                    if not wrapped:
                        bad_calls.append((node.name, inner.lineno, inner.func.id))
    assert not bad_calls, f"прямые sync DB-вызовы в async-функциях: {bad_calls}"

    # 3. Никаких сырых db.query/db.execute/db.commit в async-функциях.
    raw_db_attrs = {"query", "execute", "commit", "rollback", "flush"}
    raw_calls: list[tuple[str, int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef):
            for inner in ast.walk(node):
                if (
                    isinstance(inner, ast.Call)
                    and isinstance(inner.func, ast.Attribute)
                    and inner.func.attr in raw_db_attrs
                    and isinstance(inner.func.value, ast.Name)
                    and inner.func.value.id in {"db", "session", "orm_session"}
                ):
                    raw_calls.append((node.name, inner.lineno, inner.func.attr))
    assert not raw_calls, f"сырые DB-вызовы в async-функциях: {raw_calls}"

    # 4. Обращения к DB действительно обёрнуты (санити: обёртки присутствуют).
    async_db_run_calls = 0
    async_run_in_executor_calls = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef):
            for inner in ast.walk(node):
                if isinstance(inner, ast.Call) and isinstance(inner.func, ast.Name):
                    if inner.func.id in {"db_run", "run_in_db_executor"}:
                        async_db_run_calls += 1
                if (
                    isinstance(inner, ast.Call)
                    and isinstance(inner.func, ast.Attribute)
                    and inner.func.attr == "run_in_executor"
                ):
                    async_run_in_executor_calls += 1
    assert async_db_run_calls >= 1
    assert async_run_in_executor_calls >= 1


def test_i11_db_calls_run_in_threadpool(monkeypatch):
    """Вызовы DB/файлов из корутин реально уходят в worker-поток (не в event loop)."""
    env = _make_env([Event(type="ready")])
    session_id = _create_session(
        env,
        status="in_progress",
        started_at=datetime.now(timezone.utc),
        with_student=False,
        link_status="in_progress",
    )

    class RecordingStore(InMemoryObjectStore):
        def __init__(self):
            super().__init__()
            self.put_threads: list[int] = []

        def put(self, key, data, content_type="application/octet-stream"):
            self.put_threads.append(threading.get_ident())
            return super().put(key, data, content_type)

    store = RecordingStore()
    loop_tid: dict[str, int] = {}
    violations: list[str] = []
    real_session_local = student_ws.SessionLocal

    def guarded_session_local(*args, **kwargs):
        if loop_tid.get("tid") == threading.get_ident():
            violations.append(f"SessionLocal in event loop thread at {time.time()}")
            raise AssertionError("SessionLocal() вызван в потоке event loop")
        return real_session_local(*args, **kwargs)

    monkeypatch.setattr(student_ws, "SessionLocal", guarded_session_local)

    real_db_run = student_ws.db_run
    real_run_in_db_executor = student_ws.run_in_db_executor
    offload_calls: list[str] = []

    async def tracking_db_run(fn, *args, **kwargs):
        offload_calls.append(getattr(fn, "__name__", repr(fn)))
        return await real_db_run(fn, *args, **kwargs)

    async def tracking_run_in_db_executor(fn, *args, **kwargs):
        offload_calls.append(getattr(fn, "__name__", repr(fn)))
        return await real_run_in_db_executor(fn, *args, **kwargs)

    monkeypatch.setattr(student_ws, "db_run", tracking_db_run)
    monkeypatch.setattr(student_ws, "run_in_db_executor", tracking_run_in_db_executor)

    errors: list[BaseException] = []

    def run_scenario():
        state = CallState(
            session_id=session_id,
            link_id=env.link_id,
            store=store,
            user_pcm=bytearray(b"\x01\x00" * 800),
            user_sample_rate=16000,
            ws_id=str(uuid.uuid4()),
            settings=get_settings(),
            started_at=datetime.now(timezone.utc),
        )

        async def scenario():
            loop_tid["tid"] = threading.get_ident()
            await student_ws._persist_user_audio(state)
            await student_ws._persist_pause_metrics(state)
            await student_ws._add_student_turn(state, "реплика", from_speech=False)
            await student_ws._start_agent_turn(state)
            await student_ws._finalize_state(state, "completed")
            assert threading.get_ident() == loop_tid["tid"]

        try:
            asyncio.run(scenario())
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    thread = threading.Thread(target=run_scenario)
    thread.start()
    thread.join(timeout=120)
    assert not thread.is_alive(), "сценарий завис"
    assert not errors, errors
    assert not violations, violations

    assert len(offload_calls) >= 5, offload_calls
    assert "_persist_user_audio_sync" in offload_calls
    assert "_add_student_turn_sync" in offload_calls
    assert "_finalize_state_sync" in offload_calls

    assert store.put_threads, "store.put не вызывался"
    assert all(tid != loop_tid["tid"] for tid in store.put_threads), (
        "store.put выполнен в потоке event loop"
    )

    with SessionLocal() as db:
        session = db.get(Session, session_id)
        assert session.status == "completed"
        assert session.user_audio_storage_key == f"audio/sessions/{session_id}/user.wav"
        assert session.user_audio_duration_s is not None and session.user_audio_duration_s > 0
        turns = db.query(Turn).filter(Turn.session_id == session_id).all()
        assert any(t.role == "student" and t.text == "реплика" for t in turns)
        assert any(t.role == "agent" for t in turns)
        assert len(_jobs_for(session_id)) == 1


# ---------------------------------------------------------------------------
# I12
# ---------------------------------------------------------------------------


class _FakeSocket:
    def __init__(self):
        self.codes: list[int] = []
        self.closed = asyncio.Event()

    async def close(self, code: int = 1012):
        self.codes.append(code)
        self.closed.set()


def test_i12_api_graceful_shutdown_closes_sockets():
    """Lifespan-shutdown закрывает активные сокеты 1012 и останавливает reaper."""
    settings = get_settings().model_copy(
        update={"shutdown_timeout_s": 0.5, "reaper_interval_s": 3600}
    )
    app = create_app(settings=settings, object_store=InMemoryObjectStore())
    coordinator = app.state.coordinator
    fake_socket = _FakeSocket()
    handler_task = None

    async def scenario():
        nonlocal handler_task
        async with app.router.lifespan_context(app):
            assert app.state.shutting_down is False
            assert app.state.reaper._task is not None

            coordinator.register_socket("fake-shutdown-ws", fake_socket)

            async def simulate_handler():
                # Штатный disconnect-путь: сокет закрыт → обработчик снимает регистрацию.
                await fake_socket.closed.wait()
                coordinator.unregister_socket("fake-shutdown-ws")

            handler_task = asyncio.create_task(simulate_handler())
            await asyncio.sleep(0.05)
        assert app.state.shutting_down is True
        assert fake_socket.codes == [1012]
        assert coordinator.active_socket_count() == 0

    asyncio.run(scenario())
    assert handler_task is not None
    assert app.state.shutting_down is True
    assert app.state.reaper._task is None


def test_i12_worker_graceful_shutdown_does_not_leave_running():
    """SIGTERM-хендлер ставит stop_event; worker не берёт новые задачи, running не остаётся."""
    env = _make_env([Event(type="ready")])

    # Дренируем всё, что могло остаться pending от предыдущих тестов.
    run_pending_jobs(limit=1000, concurrency=4, demo_mode=True)

    old = datetime.now(timezone.utc) - timedelta(hours=3)
    session_1 = _create_session(env, status="completed", with_student=True)
    job_1 = _add_job(session_1, status="pending", attempts=0, created_at=old)
    session_2 = _create_session(env, status="completed", with_student=True)
    job_2 = _add_job(
        session_2,
        status="pending",
        attempts=0,
        created_at=old + timedelta(minutes=1),
    )

    # 1. Хендлер, устанавливаемый воркером на SIGTERM, выставляет stop_event.
    stop_signal = threading.Event()
    previous = _install_signal_handlers(stop_signal)
    try:
        handler = signal.getsignal(signal.SIGTERM)
        assert callable(handler), f"SIGTERM-хендлер не установлен: {handler!r}"
        handler(signal.SIGTERM, None)
        assert stop_signal.is_set()
    finally:
        _restore_signal_handlers(previous)

    # 2. При уже выставленном stop_event новые задачи не забираются.
    processed = run_pending_jobs(
        limit=10,
        concurrency=2,
        stop_event=stop_signal,
        demo_mode=True,
    )
    assert processed == 0
    with SessionLocal() as db:
        assert db.get(Job, job_1).status == "pending"
        assert db.get(Job, job_2).status == "pending"

    # 3. Сигнал во время обработки: текущая задача завершается, следующая не берётся.
    stop_during = threading.Event()

    def stopping_llm(cfg, model, messages):
        stop_during.set()
        return _good_result()

    processed = run_pending_jobs(
        limit=2,
        concurrency=1,
        stop_event=stop_during,
        llm_call=stopping_llm,
    )
    assert processed == 1
    assert stop_during.is_set()

    with SessionLocal() as db:
        j1 = db.get(Job, job_1)
        j2 = db.get(Job, job_2)
        assert j1.status == "done", (j1.status, j1.last_error)
        assert j1.attempts == 1
        assert j2.status == "pending"
        assert j2.attempts == 0
        running_left = (
            db.query(Job)
            .filter(Job.status == "running", Job.id.in_([job_1, job_2]))
            .count()
        )
        assert running_left == 0


# ---------------------------------------------------------------------------
# I13
# ---------------------------------------------------------------------------


def test_i13_schedule_verification_idempotent():
    """Повторный/параллельный вызов schedule_verification → одна pending-задача."""
    env = _make_env([Event(type="ready")])

    # Последовательно.
    session_id = _create_session(env, status="completed", with_student=True)
    with SessionLocal() as db:
        assert schedule_verification(db, session_id) is True
        assert schedule_verification(db, session_id) is False
    jobs = _jobs_for(session_id)
    assert len(jobs) == 1
    assert jobs[0].status == "pending"
    assert jobs[0].job_key == f"verifier:{session_id}"

    # Параллельно: 8 потоков одновременно.
    session_id_2 = _create_session(env, status="completed", with_student=True)
    barrier = threading.Barrier(8)
    results: list[bool] = []
    errors: list[str] = []
    lock = threading.Lock()

    def worker():
        try:
            with SessionLocal() as db:
                barrier.wait(timeout=10)
                value = schedule_verification(db, session_id_2)
            with lock:
                results.append(bool(value))
        except BaseException as exc:  # noqa: BLE001
            with lock:
                errors.append(repr(exc))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert all(not thread.is_alive() for thread in threads)
    assert not errors, errors
    assert results.count(True) == 1, results
    jobs_2 = _jobs_for(session_id_2)
    assert len(jobs_2) == 1
    job_id = jobs_2[0].id
    assert jobs_2[0].status == "pending"

    # failed-задача переоткрывается в ту же строку Job, без второй задачи.
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        job.status = "failed"
        job.last_error = "invalid_verifier_output"
        db.commit()
    with SessionLocal() as db:
        assert schedule_verification(db, session_id_2) is True
    jobs_2 = _jobs_for(session_id_2)
    assert len(jobs_2) == 1
    assert jobs_2[0].id == job_id
    assert jobs_2[0].status == "pending"
    assert jobs_2[0].attempts == 0
    assert jobs_2[0].last_error is None
