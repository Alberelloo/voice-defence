import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.factory import create_app
from app.object_store import InMemoryObjectStore

from helpers import generate_link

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


def _dialog(client, headers, **overrides):
    payload = {
        "name": "D",
        "provider": "yandex_realtime",
        "voice": "filipp",
        "role_prompt": "role-1",
        "question_bank": [{"id": "q1", "text": "Q"}],
        "max_turns": 10,
        "max_duration_s": 600,
    }
    payload.update(overrides)
    return client.post("/api/v1/admin/dialog-models", json=payload, headers=headers).json()


def _verifier(client, headers, **overrides):
    payload = {
        "name": "V",
        "provider": "test",
        "model_id": "test-model",
        "criteria": [
            {"id": "c1", "label": "C", "levels": [{"level": 0, "description": "no"}, {"level": 1, "description": "yes"}]}
        ],
        "reference_materials": "ref",
    }
    payload.update(overrides)
    return client.post("/api/v1/admin/verifier-models", json=payload, headers=headers).json()


def _pipeline(client, headers, dialog_id, verifier_id, **overrides):
    payload = {
        "name": "P",
        "dialog_model_id": dialog_id,
        "verifier_model_id": verifier_id,
        "allowed_file_types": ["txt", "md"],
        "max_file_size_bytes": 1000,
        "max_total_bytes": 5000,
        "max_files": 5,
        "default_duration_s": 600,
        "consent_text": "consent",
        "status": "draft",
    }
    payload.update(overrides)
    return client.post("/api/v1/admin/pipelines", json=payload, headers=headers)


def test_create_freezes_config(client, headers):
    d = _dialog(client, headers, role_prompt="initial")
    v = _verifier(client, headers)
    r = _pipeline(client, headers, d["id"], v["id"])
    assert r.status_code == 201
    body = r.json()
    assert body["dialog_config"]["role_prompt"] == "initial"
    assert body["dialog_config"]["version"] == d["version"]
    assert body["verifier_config"]["criteria"][0]["id"] == "c1"
    assert body["dialog_config"]["max_turns"] == 10


def test_editing_model_does_not_change_existing_pipeline(client, headers):
    d = _dialog(client, headers, role_prompt="initial")
    v = _verifier(client, headers)
    p = _pipeline(client, headers, d["id"], v["id"]).json()

    # меняем модель
    client.put(
        f"/api/v1/admin/dialog-models/{d['id']}",
        json={
            "name": "D",
            "provider": "yandex_realtime",
            "voice": "filipp",
            "role_prompt": "changed",
            "question_bank": [],
            "max_turns": 10,
            "max_duration_s": 600,
        },
        headers=headers,
    )
    got = client.get(f"/api/v1/admin/pipelines/{p['id']}", headers=headers).json()
    assert got["dialog_config"]["role_prompt"] == "initial"


def test_put_new_dialog_model_resnapshots(client, headers):
    d1 = _dialog(client, headers, role_prompt="one")
    d2 = _dialog(client, headers, role_prompt="two")
    v = _verifier(client, headers)
    p = _pipeline(client, headers, d1["id"], v["id"]).json()
    payload = {
        "name": "P",
        "dialog_model_id": d2["id"],
        "verifier_model_id": v["id"],
        "allowed_file_types": ["txt"],
        "max_file_size_bytes": 1000,
        "max_total_bytes": 5000,
        "max_files": 5,
        "default_duration_s": 600,
        "consent_text": "consent",
        "status": "draft",
    }
    r = client.put(f"/api/v1/admin/pipelines/{p['id']}", json=payload, headers=headers)
    assert r.status_code == 200
    assert r.json()["dialog_config"]["role_prompt"] == "two"


def test_student_texts_merge_defaults_and_apply_live(client, headers):
    d = _dialog(client, headers)
    v = _verifier(client, headers)
    custom = {
        "intro_title": "Защита проекта",
        "intro_steps": [{"title": "Этап 1", "text": "Сделайте раз"}],
        "consent_heading": "",
    }
    p = _pipeline(client, headers, d["id"], v["id"], status="active", student_texts=custom).json()
    texts = p["student_texts"]
    assert texts["intro_title"] == "Защита проекта"
    assert texts["intro_steps"] == [{"title": "Этап 1", "text": "Сделайте раз"}]
    assert texts["consent_heading"] == ""
    assert texts["materials_title"] == "Материалы сдачи"

    base = {
        "name": "P",
        "dialog_model_id": d["id"],
        "verifier_model_id": v["id"],
        "allowed_file_types": ["txt", "md"],
        "max_file_size_bytes": 1000,
        "max_total_bytes": 5000,
        "max_files": 5,
        "default_duration_s": 600,
        "consent_text": "consent",
        "status": "active",
    }
    r = client.put(f"/api/v1/admin/pipelines/{p['id']}", json=base, headers=headers)
    assert r.status_code == 200
    assert r.json()["student_texts"]["intro_title"] == "Защита проекта"

    token, _ = generate_link(client, headers, p["id"])
    page = client.get(f"/api/v1/student/{token}").json()
    assert page["pipeline"]["student_texts"]["intro_title"] == "Защита проекта"

    r = client.put(
        f"/api/v1/admin/pipelines/{p['id']}",
        json={**base, "student_texts": {"intro_title": "Новая защита", "intro_steps": []}},
        headers=headers,
    )
    assert r.status_code == 200
    page = client.get(f"/api/v1/student/{token}").json()
    assert page["pipeline"]["student_texts"]["intro_title"] == "Новая защита"
    assert page["pipeline"]["student_texts"]["intro_steps"] == []


def test_limits_validation(client, headers):
    d = _dialog(client, headers)
    v = _verifier(client, headers)
    r = _pipeline(client, headers, d["id"], v["id"], max_file_size_bytes=1000, max_total_bytes=500)
    assert r.status_code == 422


def test_status_transitions(client, headers):
    d = _dialog(client, headers)
    v = _verifier(client, headers)
    p = _pipeline(client, headers, d["id"], v["id"], status="active").json()
    base = {
        "name": "P",
        "dialog_model_id": d["id"],
        "verifier_model_id": v["id"],
        "allowed_file_types": ["txt"],
        "max_file_size_bytes": 1000,
        "max_total_bytes": 5000,
        "max_files": 5,
        "default_duration_s": 600,
        "consent_text": "consent",
    }
    archived = client.put(f"/api/v1/admin/pipelines/{p['id']}", json={**base, "status": "archived"}, headers=headers)
    assert archived.status_code == 200
    assert archived.json()["status"] == "archived"
    back = client.put(f"/api/v1/admin/pipelines/{p['id']}", json={**base, "status": "active"}, headers=headers)
    assert back.status_code == 422


def test_unknown_models(client, headers):
    import uuid

    v = _verifier(client, headers)
    r = _pipeline(client, headers, str(uuid.uuid4()), v["id"])
    assert r.status_code == 422
