import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.factory import create_app
from app.object_store import InMemoryObjectStore


@pytest.fixture
def client() -> TestClient:
    app = create_app(settings=get_settings(), object_store=InMemoryObjectStore())
    return TestClient(app)


def test_root_redirects_to_admin(client):
    r = client.get("/", follow_redirects=False)
    assert r.status_code in (302, 307)
    assert r.headers["location"] == "/admin"


def test_admin_page_served(client):
    r = client.get("/admin")
    assert r.status_code == 200
    assert "Voice Defence" in r.text
    assert "admin.js" in r.text
    assert "admin.css" in r.text
    for nav in ("overview", "pipelines", "models", "links", "sessions"):
        assert f'data-nav="{nav}"' in r.text
    assert 'id="session-pipeline"' in r.text


def test_student_page_served(client):
    r = client.get("/i/some-token")
    assert r.status_code == 200
    assert "student.js" in r.text
    assert "student.css" in r.text
    assert "Голосовая защита" in r.text
    assert "Начать голосовую защиту результатов" in r.text
    assert "Завершить и сдать голосовую защиту результатов" in r.text
    assert "Пауза записи" in r.text
    assert "Перейти к голосовой защите" in r.text
    assert "interrupt-btn" not in r.text
    assert "Перебить" not in r.text


def test_static_assets_served(client):
    assert client.get("/static/student.js").status_code == 200
    assert client.get("/static/admin.js").status_code == 200
    assert client.get("/static/student.css").status_code == 200
    assert client.get("/static/admin.css").status_code == 200
    assert client.get("/static/style.css").status_code == 200
