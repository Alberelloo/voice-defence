import hashlib
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.db import SessionLocal
from app.factory import create_app
from app.models import Link
from app.object_store import InMemoryObjectStore

ADMIN_EMAIL = "admin@example.com"
ADMIN_PASSWORD = "admin-pass"


@pytest.fixture
def client() -> TestClient:
    app = create_app(settings=get_settings(), object_store=InMemoryObjectStore())
    return TestClient(app)


@pytest.fixture
def headers(client) -> dict:
    r = client.post("/api/v1/admin/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _setup(client, headers, status="active"):
    d = client.post(
        "/api/v1/admin/dialog-models",
        json={
            "name": "D",
            "provider": "yandex_realtime",
            "voice": "filipp",
            "role_prompt": "role",
            "question_bank": [],
            "max_turns": 10,
            "max_duration_s": 600,
        },
        headers=headers,
    ).json()
    v = client.post(
        "/api/v1/admin/verifier-models",
        json={
            "name": "V",
            "provider": "test",
            "model_id": "test-model",
            "criteria": [{"id": "c1", "label": "C", "levels": [{"level": 0, "description": "no"}]}],
            "reference_materials": "ref",
        },
        headers=headers,
    ).json()
    p = client.post(
        "/api/v1/admin/pipelines",
        json={
            "name": "P",
            "dialog_model_id": d["id"],
            "verifier_model_id": v["id"],
            "allowed_file_types": ["txt"],
            "max_file_size_bytes": 1000,
            "max_total_bytes": 5000,
            "max_files": 5,
            "default_duration_s": 600,
            "consent_text": "consent",
            "status": status,
        },
        headers=headers,
    ).json()
    return d, v, p


def test_generate_links_and_no_plaintext_in_db(client, headers):
    _, _, p = _setup(client, headers)
    r = client.post(
        f"/api/v1/admin/pipelines/{p['id']}/links",
        json={"count": 5, "student_labels": ["a", "b", "c", "d", "e"]},
        headers=headers,
    )
    assert r.status_code == 201
    links = r.json()["links"]
    assert len(links) == 5
    tokens = [l["url"].split("/i/")[1] for l in links]
    assert len(set(tokens)) == 5

    with SessionLocal() as db:
        rows = db.query(Link).filter(Link.pipeline_id == p["id"]).all()
        hashes = {row.token_hash for row in rows}
        assert len(hashes) == 5
        for token in tokens:
            assert hashlib.sha256(token.encode()).hexdigest() in hashes
            assert token not in hashes  # plaintext не хранится


def test_generate_on_inactive_pipeline_conflict(client, headers):
    _, _, p = _setup(client, headers, status="draft")
    r = client.post(f"/api/v1/admin/pipelines/{p['id']}/links", json={"count": 1}, headers=headers)
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "conflict"


def test_generate_labels_length_mismatch(client, headers):
    _, _, p = _setup(client, headers)
    r = client.post(
        f"/api/v1/admin/pipelines/{p['id']}/links",
        json={"count": 2, "student_labels": ["a"]},
        headers=headers,
    )
    assert r.status_code == 422


def test_generate_expired(client, headers):
    _, _, p = _setup(client, headers)
    past = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    r = client.post(
        f"/api/v1/admin/pipelines/{p['id']}/links",
        json={"count": 1, "expires_at": past},
        headers=headers,
    )
    assert r.status_code == 422


def test_list_no_token(client, headers):
    _, _, p = _setup(client, headers)
    client.post(f"/api/v1/admin/pipelines/{p['id']}/links", json={"count": 2}, headers=headers)
    r = client.get(f"/api/v1/admin/pipelines/{p['id']}/links", headers=headers)
    assert r.status_code == 200
    assert r.json()["total"] == 2
    for item in r.json()["items"]:
        assert "url" not in item
        assert "token" not in item


def test_revoke_flow(client, headers):
    _, _, p = _setup(client, headers)
    links = client.post(f"/api/v1/admin/pipelines/{p['id']}/links", json={"count": 1}, headers=headers).json()["links"]
    lid = links[0]["id"]
    r = client.post(f"/api/v1/admin/links/{lid}/revoke", headers=headers)
    assert r.status_code == 200
    assert r.json()["status"] == "revoked"

    # повторный отзыв → 409
    r2 = client.post(f"/api/v1/admin/links/{lid}/revoke", headers=headers)
    assert r2.status_code == 409


def test_revoke_completed_conflict(client, headers):
    _, _, p = _setup(client, headers)
    links = client.post(f"/api/v1/admin/pipelines/{p['id']}/links", json={"count": 1}, headers=headers).json()["links"]
    lid = links[0]["id"]
    with SessionLocal() as db:
        link = db.get(Link, lid)
        link.status = "completed"
        db.commit()
    r = client.post(f"/api/v1/admin/links/{lid}/revoke", headers=headers)
    assert r.status_code == 409
