from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.db import SessionLocal
from app.factory import create_app
from app.models import Assessment, Job, Link, Session, SubmissionFile, Turn
from app.object_store import InMemoryObjectStore

from helpers import admin_headers, generate_link, setup_pipeline


@pytest.fixture
def env():
    store = InMemoryObjectStore()
    app = create_app(settings=get_settings(), object_store=store)
    client = TestClient(app)
    headers = admin_headers(client)
    _, _, pipeline = setup_pipeline(client, headers)
    _, link_id = generate_link(client, headers, pipeline["id"], label="Иванов")
    return {"store": store, "client": client, "headers": headers, "pipeline": pipeline, "link_id": link_id}


def _make_session(link_id: str, *, status: str = "completed"):
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        link = db.get(Link, link_id)
        session = Session(
            link_id=link.id,
            pipeline_id=link.pipeline_id,
            status=status,
            provider="yandex_realtime",
            model_id=None,
            voice="filipp",
            language="ru-RU",
            config_snapshot=link.config_snapshot,
            started_at=now - timedelta(seconds=60),
            ended_at=now if status == "completed" else None,
            usage_cost={"input_tokens": 5},
        )
        db.add(session)
        db.flush()
        t1 = Turn(session_id=session.id, seq=1, role="student", text="Привет", ts_start=0, ts_end=1)
        t2 = Turn(session_id=session.id, seq=2, role="agent", text="Ответ", ts_start=1, ts_end=2)
        db.add_all(
            [
                t1,
                t2,
                SubmissionFile(
                    link_id=link.id,
                    name="a.txt",
                    kind="text",
                    size_bytes=5,
                    sha256="0" * 64,
                    storage_key="files/x",
                    extracted_text="data",
                ),
            ]
        )
        db.commit()
        return session.id, t1.id, t2.id


def _make_assessment(session_id: str) -> str:
    with SessionLocal() as db:
        session = db.get(Session, session_id)
        link = db.get(Link, session.link_id)
        verifier_config = (link.config_snapshot or {}).get("verifier_config") or {}
        a = Assessment(
            session_id=session_id,
            status="draft",
            criteria_results=[{"id": "c1", "level": 0, "justification": "old"}],
            summary="old",
            gaps=[],
            recommended_followup="old",
            verifier_config=verifier_config,
        )
        db.add(a)
        db.commit()
        return a.id


def test_list_sessions_filters(env):
    client = env["client"]
    headers = env["headers"]
    sid1, _, _ = _make_session(env["link_id"])
    _, link2 = generate_link(client, headers, env["pipeline"]["id"], label="Петров")
    sid2, _, _ = _make_session(link2)

    r = client.get(
        f"/api/v1/admin/sessions?pipeline_id={env['pipeline']['id']}&q=Иванов",
        headers=headers,
    )
    assert r.status_code == 200
    body = r.json()
    assert body["total"] >= 1
    for item in body["items"]:
        assert "Иванов" in item["student_label"]
    assert any(i["id"] == sid1 for i in body["items"])
    assert all(i["id"] != sid2 for i in body["items"])

    r2 = client.get(f"/api/v1/admin/sessions?pipeline_id={env['pipeline']['id']}&status=completed&limit=1", headers=headers)
    assert r2.status_code == 200
    assert len(r2.json()["items"]) <= 1


def test_session_card(env):
    client = env["client"]
    headers = env["headers"]
    sid, _, _ = _make_session(env["link_id"])
    r = client.get(f"/api/v1/admin/sessions/{sid}", headers=headers)
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "completed"
    assert body["student_label"] == "Иванов"
    assert [t["seq"] for t in body["turns"]] == [1, 2]
    assert len(body["files"]) >= 1
    assert body["assessment"] is None
    assert body["dialog_model_name"] == "D"
    assert body["verifier_model_name"] == "V"
    assert body["currency"] == "RUB"


def test_audio_endpoints(env):
    client = env["client"]
    headers = env["headers"]
    store = env["store"]
    sid, t1, t2 = _make_session(env["link_id"])
    user_key = f"audio/sessions/{sid}/user.wav"
    turn_key = f"audio/turns/{t2}.wav"
    store.put(user_key, b"USERAUDIO", "audio/wav")
    store.put(turn_key, b"TURNAUDIO", "audio/wav")
    with SessionLocal() as db:
        session = db.get(Session, sid)
        session.user_audio_storage_key = user_key
        turn = db.get(Turn, t2)
        turn.agent_audio_storage_key = turn_key
        db.commit()

    r = client.get(f"/api/v1/admin/sessions/{sid}/user-audio", headers=headers)
    assert r.status_code == 200
    assert r.content == b"USERAUDIO"
    card = client.get(f"/api/v1/admin/sessions/{sid}", headers=headers).json()
    assert card["has_user_audio"] is True
    r2 = client.get(f"/api/v1/admin/turns/{t2}/audio", headers=headers)
    assert r2.status_code == 200
    assert r2.content == b"TURNAUDIO"

    sid2, t1b, _ = _make_session(env["link_id"])
    assert client.get(f"/api/v1/admin/sessions/{sid2}/user-audio", headers=headers).status_code == 404
    assert client.get(f"/api/v1/admin/turns/{t1b}/audio", headers=headers).status_code == 404


def test_assess_creates_job_and_conflicts(env):
    client = env["client"]
    headers = env["headers"]
    sid, _, _ = _make_session(env["link_id"])
    r = client.post(f"/api/v1/admin/sessions/{sid}/assess", headers=headers)
    assert r.status_code == 200
    assert r.json()["scheduled"] is True

    with SessionLocal() as db:
        jobs = db.query(Job).filter(Job.type == "verifier").all()
        mine = [j for j in jobs if (j.payload or {}).get("session_id") == sid]
        assert len(mine) == 1
        assert mine[0].status == "pending"

    r2 = client.post(f"/api/v1/admin/sessions/{sid}/assess", headers=headers)
    assert r2.status_code == 409

    # не completed → 409
    sid2, _, _ = _make_session(env["link_id"], status="in_progress")
    r3 = client.post(f"/api/v1/admin/sessions/{sid2}/assess", headers=headers)
    assert r3.status_code == 409

    # finalized → 409
    sid3, _, _ = _make_session(env["link_id"])
    aid = _make_assessment(sid3)
    with SessionLocal() as db:
        a = db.get(Assessment, aid)
        a.status = "finalized"
        db.commit()
    r4 = client.post(f"/api/v1/admin/sessions/{sid3}/assess", headers=headers)
    assert r4.status_code == 409


def test_finalize_without_body(env):
    client = env["client"]
    headers = env["headers"]
    sid, _, _ = _make_session(env["link_id"])
    aid = _make_assessment(sid)
    r = client.post(f"/api/v1/admin/assessments/{aid}/finalize", headers=headers)
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "finalized"
    assert body["finalized_by"] == "admin@example.com"
    assert body["finalized_at"] is not None

    r2 = client.post(f"/api/v1/admin/assessments/{aid}/finalize", headers=headers)
    assert r2.status_code == 409


def test_finalize_with_body_replaces(env):
    client = env["client"]
    headers = env["headers"]
    sid, _, _ = _make_session(env["link_id"])
    aid = _make_assessment(sid)
    payload = {
        "criteria_results": [{"id": "c1", "level": 1, "justification": "new"}],
        "summary": "new summary",
        "gaps": ["g1"],
        "recommended_followup": "follow",
    }
    r = client.post(f"/api/v1/admin/assessments/{aid}/finalize", json=payload, headers=headers)
    assert r.status_code == 200
    body = r.json()
    assert body["summary"] == "new summary"
    assert body["criteria_results"][0]["level"] == 1
    assert body["gaps"] == ["g1"]


def test_finalize_invalid_criteria_422(env):
    client = env["client"]
    headers = env["headers"]
    sid, _, _ = _make_session(env["link_id"])
    aid = _make_assessment(sid)
    r = client.post(
        f"/api/v1/admin/assessments/{aid}/finalize",
        json={"criteria_results": [{"id": "c1", "level": 99}]},
        headers=headers,
    )
    assert r.status_code == 422
    r2 = client.post(
        f"/api/v1/admin/assessments/{aid}/finalize",
        json={"criteria_results": [{"id": "unknown", "level": 0}]},
        headers=headers,
    )
    assert r2.status_code == 422


def test_not_found_and_auth(env):
    client = env["client"]
    headers = env["headers"]
    import uuid

    assert client.get(f"/api/v1/admin/sessions/{uuid.uuid4()}", headers=headers).status_code == 404
    assert client.post(f"/api/v1/admin/assessments/{uuid.uuid4()}/finalize", headers=headers).status_code == 404
    assert client.get("/api/v1/admin/sessions").status_code == 401
