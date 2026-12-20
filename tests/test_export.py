import io
import json
import zipfile
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.db import SessionLocal
from app.factory import create_app
from app.models import Assessment, Link, Session, SubmissionFile, Turn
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
    return {"store": store, "client": client, "headers": headers, "link_id": link_id}


def _make_session(env, *, with_assessment=True, missing_audio=False):
    store = env["store"]
    sid = None
    with SessionLocal() as db:
        link = db.get(Link, env["link_id"])
        now = datetime.now(timezone.utc)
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
            usage_cost={"input_tokens": 1},
        )
        db.add(session)
        db.flush()
        sid = session.id
        t1 = Turn(session_id=sid, seq=1, role="student", text="Привет", ts_start=0, ts_end=1)
        t2 = Turn(session_id=sid, seq=2, role="agent", text="Ответ", ts_start=1, ts_end=2)
        db.add_all([t1, t2])
        if missing_audio:
            session.user_audio_storage_key = "audio/missing.wav"
            t2.agent_audio_storage_key = "audio/missing-turn.wav"
        else:
            store.put(f"audio/sessions/{sid}/user.wav", b"USER", "audio/wav")
            store.put(f"audio/turns/{t2.id}.wav", b"TURN", "audio/wav")
            session.user_audio_storage_key = f"audio/sessions/{sid}/user.wav"
            t2.agent_audio_storage_key = f"audio/turns/{t2.id}.wav"
            store.put("files/aaa", b"FILEDATA", "text/plain")
            db.add(
                SubmissionFile(
                    link_id=link.id,
                    name="a.txt",
                    kind="text",
                    size_bytes=8,
                    sha256="0" * 64,
                    storage_key="files/aaa",
                    extracted_text="data",
                )
            )
        db.commit()
        if with_assessment:
            db.add(
                Assessment(
                    session_id=sid,
                    status="draft",
                    criteria_results=[{"id": "c1", "level": 0}],
                    summary="s",
                    gaps=[],
                    recommended_followup="f",
                    verifier_config=(link.config_snapshot or {}).get("verifier_config") or {},
                )
            )
            db.commit()
    return sid


def test_export_zip_contents(env):
    sid = _make_session(env)
    r = env["client"].get(f"/api/v1/admin/sessions/{sid}/export", headers=env["headers"])
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/zip")
    assert f"session-{sid}.zip" in r.headers["content-disposition"]

    zf = zipfile.ZipFile(io.BytesIO(r.content))
    names = set(zf.namelist())
    assert {"transcript.json", "transcript.md", "meta.json", "missing.txt", "assessment.json", "audio/user.wav", "audio/turn-2.wav", "files/a.txt"} <= names

    transcript = json.loads(zf.read("transcript.json"))
    assert [t["seq"] for t in transcript] == [1, 2]

    md = zf.read("transcript.md").decode()
    assert md.index("Привет") < md.index("Ответ")

    meta = zf.read("meta.json").decode()
    assert "api_key" not in meta

    assert zf.read("files/a.txt") == b"FILEDATA"


def test_export_missing_objects(env):
    sid = _make_session(env, with_assessment=False, missing_audio=True)
    r = env["client"].get(f"/api/v1/admin/sessions/{sid}/export", headers=env["headers"])
    assert r.status_code == 200
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    missing = zf.read("missing.txt").decode()
    assert "audio/missing.wav" in missing
    assert "audio/missing-turn.wav" in missing
    assert "audio/user.wav" not in zf.namelist()
    assert "assessment.json" not in zf.namelist()


def test_export_not_found(env):
    import uuid

    r = env["client"].get(f"/api/v1/admin/sessions/{uuid.uuid4()}/export", headers=env["headers"])
    assert r.status_code == 404
