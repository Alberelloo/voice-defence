import hashlib
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.db import SessionLocal
from app.factory import create_app
from app.models import Link
from app.object_store import InMemoryObjectStore

from helpers import admin_headers, generate_link, setup_pipeline


@pytest.fixture
def client() -> TestClient:
    app = create_app(settings=get_settings(), object_store=InMemoryObjectStore())
    return TestClient(app)


@pytest.fixture
def ctx(client):
    headers = admin_headers(client)
    _, _, pipeline = setup_pipeline(client, headers)
    token, link_id = generate_link(client, headers, pipeline["id"])
    return headers, pipeline, token, link_id


def test_first_open_marks_opened(client, ctx):
    headers, pipeline, token, link_id = ctx
    r = client.get(f"/api/v1/student/{token}")
    assert r.status_code == 200
    body = r.json()
    assert body["link"]["status"] == "opened"
    assert body["callable"] is True
    assert body["consent_required"] is True
    assert body["consent_accepted"] is False
    assert body["pipeline"]["consent_text"] == "consent text"

    with SessionLocal() as db:
        link = db.get(Link, link_id)
        assert link.status == "opened"


def test_no_internal_fields_leak(client, ctx):
    _, _, token, _ = ctx
    body = client.get(f"/api/v1/student/{token}").json()
    text = str(body)
    for forbidden in ("role_prompt", "question_bank", "criteria", "reference_materials"):
        assert forbidden not in text


def test_consent_flow(client, ctx):
    _, _, token, _ = ctx
    r = client.post(f"/api/v1/student/{token}/consent")
    assert r.status_code == 200
    assert r.json()["consent_accepted"] is True
    r2 = client.get(f"/api/v1/student/{token}")
    assert r2.json()["consent_accepted"] is True


def test_revoked_link(client, ctx):
    headers, _, token, link_id = ctx
    client.post(f"/api/v1/admin/links/{link_id}/revoke", headers=headers)
    r = client.get(f"/api/v1/student/{token}")
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "link_revoked"


def test_expired_link(client, ctx):
    _, _, token, link_id = ctx
    with SessionLocal() as db:
        link = db.get(Link, link_id)
        link.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
    r = client.get(f"/api/v1/student/{token}")
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "link_expired"


def test_unknown_token(client):
    r = client.get("/api/v1/student/not-a-real-token")
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "link_invalid"


def test_completed_link(client, ctx):
    _, _, token, link_id = ctx
    with SessionLocal() as db:
        link = db.get(Link, link_id)
        link.status = "completed"
        db.commit()
    r = client.get(f"/api/v1/student/{token}")
    assert r.status_code == 200
    assert r.json()["link"]["status"] == "completed"
    assert r.json()["callable"] is False
