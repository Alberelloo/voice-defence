import uuid

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.factory import create_app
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


def _payload(**overrides):
    base = {
        "name": "Экзаменатор",
        "provider": "yandex_realtime",
        "voice": "filipp",
        "language": "ru-RU",
        "role_prompt": "Ты экзаменатор",
        "question_bank": [{"id": "q1", "text": "Почему такой дизайн?"}],
        "probing_instructions": "Спрашивай по рубрике",
        "max_turns": 20,
        "max_duration_s": 900,
    }
    base.update(overrides)
    return base


def test_create_and_get(client, headers):
    r = client.post("/api/v1/admin/dialog-models", json=_payload(), headers=headers)
    assert r.status_code == 201
    body = r.json()
    assert body["version"] == 1
    assert body["provider"] == "yandex_realtime"
    assert body["question_bank"][0]["id"] == "q1"

    r2 = client.get(f"/api/v1/admin/dialog-models/{body['id']}", headers=headers)
    assert r2.status_code == 200
    assert r2.json()["id"] == body["id"]


def test_create_audit_written(client, headers):
    r = client.post("/api/v1/admin/dialog-models", json=_payload(), headers=headers)
    assert r.status_code == 201
    audit = client.get("/api/v1/admin/audit?entity=dialog_model", headers=headers).json()
    assert any(i["action"] == "create" and i["entity_id"] == r.json()["id"] for i in audit["items"])


def test_provider_validation(client, headers):
    r = client.post("/api/v1/admin/dialog-models", json=_payload(provider="gpt"), headers=headers)
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "validation_error"


def test_duplicate_question_id_rejected(client, headers):
    payload = _payload(question_bank=[{"id": "q1", "text": "a"}, {"id": "q1", "text": "b"}])
    r = client.post("/api/v1/admin/dialog-models", json=payload, headers=headers)
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "validation_error"


def test_max_turns_positive(client, headers):
    r = client.post("/api/v1/admin/dialog-models", json=_payload(max_turns=0), headers=headers)
    assert r.status_code == 422


def test_put_increments_version(client, headers):
    created = client.post("/api/v1/admin/dialog-models", json=_payload(), headers=headers).json()
    mid = created["id"]
    r1 = client.put(f"/api/v1/admin/dialog-models/{mid}", json=_payload(name="v2"), headers=headers)
    assert r1.status_code == 200
    assert r1.json()["version"] == 2
    r2 = client.put(f"/api/v1/admin/dialog-models/{mid}", json=_payload(name="v3"), headers=headers)
    assert r2.json()["version"] == 3


def test_get_not_found(client, headers):
    r = client.get(f"/api/v1/admin/dialog-models/{uuid.uuid4()}", headers=headers)
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "not_found"


def test_list_pagination(client, headers):
    for i in range(3):
        client.post("/api/v1/admin/dialog-models", json=_payload(name=f"m{i}"), headers=headers)
    r = client.get("/api/v1/admin/dialog-models?limit=2&offset=0", headers=headers)
    assert r.status_code == 200
    body = r.json()
    assert len(body["items"]) == 2
    assert body["total"] >= 3


def test_requires_admin(client):
    r = client.get("/api/v1/admin/dialog-models")
    assert r.status_code == 401
