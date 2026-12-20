import json
import logging
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.cost import compute_cost, parse_cost_rates, session_cost_breakdown
from app.db import SessionLocal
from app.factory import create_app
from app.logging_utils import log_event
from app.models import Link, Session
from app.object_store import InMemoryObjectStore
from app.voice.base import Event

from helpers import admin_headers, generate_link, setup_pipeline


class _FakeBackend:
    def __init__(self, events=None):
        self.events_list = list(events or [])
        self.sent_audio = []

    async def connect(self, config):
        return None

    async def send_audio(self, chunk):
        self.sent_audio.append(chunk)

    async def send_text(self, text):
        return None

    async def interrupt(self):
        return None

    async def close(self):
        return None

    async def events(self):
        for e in self.events_list:
            yield e


def test_compute_cost():
    rates = {
        "yandex_realtime": {
            "audio_in_per_s": 1.0,
            "audio_out_per_s": 2.0,
            "input_per_1k": 0.5,
            "output_per_1k": 1.0,
        }
    }
    usage = {"audio_in_s": 2, "audio_out_s": 3, "input_tokens": 1000, "output_tokens": 1000}
    assert compute_cost("yandex_realtime", usage, rates) == 9.5
    assert compute_cost("unknown", usage, rates) == 0.0
    assert compute_cost("yandex_realtime", usage, {}) == 0.0
    assert session_cost_breakdown({"cost": 1.5, "verifier_cost": 0.25}) == {
        "dialog_cost": 1.5,
        "verifier_cost": 0.25,
        "total_cost": 1.75,
    }


def test_invalid_cost_rates_fails_startup():
    bad = get_settings().model_copy(update={"cost_rates": "not-json"})
    with pytest.raises(ValueError):
        create_app(settings=bad, object_store=InMemoryObjectStore())


def test_session_completion_sets_cost():
    store = InMemoryObjectStore()
    custom = get_settings().model_copy(
        update={
            "cost_rates": json.dumps(
                {
                    "yandex_realtime": {
                        "audio_in_per_s": 1.0,
                        "audio_out_per_s": 2.0,
                        "input_per_1k": 0.5,
                        "output_per_1k": 1.0,
                    }
                }
            )
        }
    )

    def factory(config):
        return _FakeBackend(
            [
                Event(type="ready"),
                Event(type="usage", input_tokens=1000, output_tokens=1000, audio_in_s=2, audio_out_s=3),
            ]
        )

    app = create_app(
        settings=custom,
        object_store=store,
        voice_backend_factory=factory,
    )
    client = TestClient(app)
    headers = admin_headers(client)
    _, _, pipeline = setup_pipeline(client, headers)
    token, _ = generate_link(client, headers, pipeline["id"])
    client.post(f"/api/v1/student/{token}/consent")
    client.get(f"/api/v1/student/{token}")

    with client.websocket_connect(f"/ws/student/{token}/call") as ws:
        ws.send_json({"type": "start"})
        session_id = ws.receive_json()["session_id"]
        assert ws.receive_json()["type"] == "ready"
        assert ws.receive_json()["type"] == "usage"
        ws.send_json({"type": "finish"})
        assert ws.receive_json()["type"] == "finished"

    with SessionLocal() as db:
        session = db.get(Session, session_id)
        assert session.usage_cost["cost"] == 9.5


def test_metrics_endpoint():
    store = InMemoryObjectStore()
    app = create_app(settings=get_settings(), object_store=store)
    client = TestClient(app)
    headers = admin_headers(client)
    _, _, pipeline = setup_pipeline(client, headers)
    _, link_id = generate_link(client, headers, pipeline["id"])
    with SessionLocal() as db:
        link = db.get(Link, link_id)
        now = datetime.now(timezone.utc)
        for cost in (1.5, 2.0):
            db.add(
                Session(
                    link_id=link.id,
                    pipeline_id=link.pipeline_id,
                    status="completed",
                    provider="yandex_realtime",
                    voice="filipp",
                    language="ru-RU",
                    config_snapshot=link.config_snapshot,
                    started_at=now - timedelta(seconds=10),
                    ended_at=now,
                    usage_cost={"cost": cost},
                )
            )
        db.commit()

    r = client.get("/api/v1/admin/metrics", headers=headers)
    assert r.status_code == 200
    body = r.json()
    for key in ("sessions_total", "sessions_completed", "sessions_failed", "duration_total_s", "cost_total", "cost_by_pipeline"):
        assert key in body
    entry = body["cost_by_pipeline"][str(pipeline["id"])]
    assert entry["sessions"] >= 2
    assert entry["cost"] >= 3.5


def test_costs_endpoint_includes_pipeline_total_and_session_breakdown():
    app = create_app(settings=get_settings(), object_store=InMemoryObjectStore())
    client = TestClient(app)
    headers = admin_headers(client)
    _, _, pipeline = setup_pipeline(client, headers)
    _, link_id = generate_link(client, headers, pipeline["id"])
    with SessionLocal() as db:
        link = db.get(Link, link_id)
        now = datetime.now(timezone.utc)
        for dialog_cost, verifier_cost in ((1.5, 0.25), (2.0, 0.5)):
            db.add(
                Session(
                    link_id=link.id,
                    pipeline_id=link.pipeline_id,
                    status="completed",
                    provider="yandex_realtime",
                    voice="filipp",
                    language="ru-RU",
                    config_snapshot=link.config_snapshot,
                    started_at=now - timedelta(seconds=10),
                    ended_at=now,
                    usage_cost={"cost": dialog_cost, "verifier_cost": verifier_cost},
                )
            )
        db.commit()

    r = client.get("/api/v1/admin/costs", headers=headers)
    assert r.status_code == 200
    body = r.json()
    assert body["currency"] == "RUB"
    assert body["total_cost"] >= 4.25
    group = next(g for g in body["pipelines"] if g["pipeline_id"] == pipeline["id"])
    assert group["sessions_count"] >= 2
    assert group["cost_total"] >= 4.25
    assert group["cost_avg"] > 0
    assert group["dialog_model_name"] == "D"
    assert group["verifier_model_name"] == "V"
    assert group["dialog_cost_total"] == pytest.approx(3.5)
    assert group["verifier_cost_total"] == pytest.approx(0.75)
    assert group["session_statuses"].get("completed", 0) >= 2
    assert group["links_count"] >= 1
    assert group["link_statuses"].get("created", 0) >= 1
    assert sum(item["total_cost"] for item in group["items"]) == pytest.approx(group["cost_total"])
    item = next(i for i in group["items"] if i["dialog_cost"] == 1.5)
    assert item["verifier_cost"] == 0.25
    assert item["total_cost"] == 1.75
    assert item["dialog_model_name"] == "D"
    assert item["verifier_model_name"] == "V"


def test_admin_llm_providers_endpoint():
    app = create_app(settings=get_settings(), object_store=InMemoryObjectStore())
    client = TestClient(app)
    headers = admin_headers(client)
    r = client.get("/api/v1/admin/llm-providers", headers=headers)
    assert r.status_code == 200
    providers = r.json()["providers"]
    assert "test" in providers
    assert "api_key" not in r.text
    assert client.get("/api/v1/admin/llm-providers").status_code == 401


def test_log_event_structured_without_secrets(caplog):
    with caplog.at_level(logging.INFO, logger="voice_defence"):
        log_event("test.event", session_id="s1", provider="yandex_realtime")
    records = [r for r in caplog.records if r.name == "voice_defence"]
    assert records
    payload = json.loads(records[-1].getMessage())
    assert payload["event"] == "test.event"
    assert payload["session_id"] == "s1"
    assert "api_key" not in records[-1].getMessage()
