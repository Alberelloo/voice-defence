from __future__ import annotations

import argparse
import asyncio
import base64
import json
import statistics
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import httpx
import psutil
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import get_settings
from app.db import SessionLocal
from app.models import Link, Session as SessionModel, Turn


AUDIO_CHUNK = (b"\x00\x00" * 320)  # 20 ms PCM16 mono at 16 kHz
AUDIO_MESSAGE = json.dumps(
    {"type": "audio", "data": base64.b64encode(AUDIO_CHUNK).decode("ascii")}
)


def percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    values = sorted(values)
    k = (len(values) - 1) * p
    lo = int(k)
    hi = min(lo + 1, len(values) - 1)
    return values[lo] + (values[hi] - values[lo]) * (k - lo)


def ms(value: float | None) -> float | None:
    return None if value is None else round(value * 1000.0, 2)


def summarize(values: list[float]) -> dict:
    return {
        "count": len(values),
        "min_ms": round(min(values), 2) if values else None,
        "p50_ms": round(percentile(values, 0.50), 2) if values else None,
        "p95_ms": round(percentile(values, 0.95), 2) if values else None,
        "max_ms": round(max(values), 2) if values else None,
    }


async def login_admin(client: httpx.AsyncClient, base: str) -> str:
    settings = get_settings()
    response = await client.post(
        f"{base}/api/v1/admin/login",
        json={"email": settings.admin_email, "password": settings.admin_password},
    )
    response.raise_for_status()
    return response.json()["token"]


async def create_test_pipeline(
    client: httpx.AsyncClient,
    base: str,
    headers: dict,
    run_id: str,
    duration: int,
) -> str:
    settings = get_settings()
    try:
        providers = json.loads(settings.llm_providers or "{}")
    except Exception:
        providers = {}
    provider = "deepseek" if "deepseek" in providers else next(iter(providers), "deepseek")

    dialog_response = await client.post(
        f"{base}/api/v1/admin/dialog-models",
        headers=headers,
        json={
            "name": f"loadtest-{run_id}-dialog",
            "provider": "yandex_realtime",
            "voice": "denis",
            "language": "ru-RU",
            "role_prompt": "Тестовый диалог для нагрузочного прогона.",
            "question_bank": [{"id": "q1", "text": "Расскажите о своей работе."}],
            "probing_instructions": "Короткий тестовый диалог.",
            "file_access": False,
            "max_turns": 1000,
            "max_duration_s": duration + 120,
        },
    )
    dialog_response.raise_for_status()
    dialog_id = dialog_response.json()["id"]

    verifier_response = await client.post(
        f"{base}/api/v1/admin/verifier-models",
        headers=headers,
        json={
            "name": f"loadtest-{run_id}-verifier",
            "provider": provider,
            "role_prompt": "Тестовая проверка.",
            "criteria": [
                {
                    "id": "c1",
                    "label": "Тестовый критерий",
                    "levels": [
                        {"level": 0, "description": "не достигнут"},
                        {"level": 1, "description": "частично"},
                        {"level": 2, "description": "достигнут"},
                    ],
                }
            ],
            "reference_materials": "",
        },
    )
    verifier_response.raise_for_status()
    verifier_id = verifier_response.json()["id"]

    pipeline_response = await client.post(
        f"{base}/api/v1/admin/pipelines",
        headers=headers,
        json={
            "name": f"loadtest-{run_id}",
            "dialog_model_id": dialog_id,
            "verifier_model_id": verifier_id,
            "allowed_file_types": ["ipynb", "pdf", "docx"],
            "max_file_size_bytes": 10_000_000,
            "max_total_bytes": 50_000_000,
            "max_files": 20,
            "default_duration_s": duration + 120,
            "consent_text": "Тестовое согласие для нагрузочного прогона.",
            "status": "active",
        },
    )
    pipeline_response.raise_for_status()
    return pipeline_response.json()["id"]


async def generate_links(
    client: httpx.AsyncClient,
    base: str,
    headers: dict,
    pipeline_id: str,
    count: int,
    prefix: str,
) -> list[str]:
    tokens: list[str] = []
    remaining = count
    offset = 0
    while remaining > 0:
        batch = min(remaining, 100)
        labels = [f"{prefix}{offset + i:03d}" for i in range(batch)]
        response = await client.post(
            f"{base}/api/v1/admin/pipelines/{pipeline_id}/links",
            headers=headers,
            json={"count": batch, "student_labels": labels},
        )
        response.raise_for_status()
        links = response.json()["links"]
        tokens.extend(item["url"].rsplit("/", 1)[-1] for item in links)
        remaining -= batch
        offset += batch
    return tokens


async def prepare_links(
    client: httpx.AsyncClient,
    base: str,
    tokens: list[str],
    concurrency: int = 20,
) -> tuple[int, list[str]]:
    sem = asyncio.Semaphore(concurrency)
    errors: list[str] = []

    async def one(token: str) -> None:
        async with sem:
            try:
                page = await client.get(f"{base}/api/v1/student/{token}")
                page.raise_for_status()
                consent = await client.post(f"{base}/api/v1/student/{token}/consent")
                consent.raise_for_status()
            except Exception as exc:  # noqa: BLE001
                errors.append(type(exc).__name__)

    await asyncio.gather(*(one(token) for token in tokens))
    return len(tokens) - len(errors), errors


async def monitor(
    api_proc: psutil.Process,
    client: httpx.AsyncClient,
    base: str,
    stop: asyncio.Event,
    output: dict,
) -> None:
    api_proc.cpu_percent(None)
    psutil.cpu_percent(None)
    while not stop.is_set():
        await asyncio.sleep(1.0)
        if stop.is_set():
            break
        try:
            api_cpu = api_proc.cpu_percent(None)
            rss = api_proc.memory_info().rss / (1024 * 1024)
            host_cpu = psutil.cpu_percent(None)
        except psutil.Error:
            continue
        health_ms: float | None = None
        health_ok = False
        started = time.perf_counter()
        try:
            response = await client.get(f"{base}/healthz", timeout=5.0)
            health_ok = response.status_code == 200
        except Exception:  # noqa: BLE001
            pass
        health_ms = round((time.perf_counter() - started) * 1000.0, 2)
        output["samples"].append(
            {
                "api_cpu_pct": round(api_cpu, 1),
                "api_rss_mb": round(rss, 1),
                "host_cpu_pct": round(host_cpu, 1),
                "health_ms": health_ms,
                "health_ok": health_ok,
            }
        )


async def run_vu(
    token: str,
    ws_base: str,
    duration: float,
    run_start: float,
    start_audio: asyncio.Event,
    all_ready: asyncio.Event,
    readiness: dict,
    result: dict,
) -> None:
    uri = f"{ws_base}/ws/student/{token}/call"
    t_connect = time.perf_counter()
    result["connected"] = False
    result["ready"] = False
    result["finished"] = False
    result["errors"] = []
    result["agent_turns"] = 0
    result["agent_audio_events"] = 0
    result["user_transcripts"] = 0
    result["audio_chunks_sent"] = 0
    result["audio_bytes_sent"] = 0
    result["first_audio_ms"] = None

    try:
        async with connect(
            uri, max_size=None, open_timeout=10.0, ping_interval=None
        ) as ws:
            result["connected"] = True
            await ws.send(json.dumps({"type": "start"}))
            ready_evt = asyncio.Event()
            finished_evt = asyncio.Event()
            closed_evt = asyncio.Event()

            async def reader() -> None:
                try:
                    while True:
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=60.0)
                        except asyncio.TimeoutError:
                            result["errors"].append("recv_timeout")
                            break
                        except ConnectionClosed as exc:
                            result["close_code"] = exc.code
                            break
                        try:
                            message = json.loads(raw)
                        except Exception:  # noqa: BLE001
                            continue
                        mtype = message.get("type")
                        if mtype == "ready":
                            result["ready"] = True
                            result["ready_ms"] = ms(time.perf_counter() - t_connect)
                            result["ready_rel_s"] = round(time.perf_counter() - run_start, 3)
                            result["ready_t"] = time.perf_counter()
                            ready_evt.set()
                            readiness["ready"] += 1
                            if readiness["ready"] >= readiness["target"]:
                                all_ready.set()
                        elif mtype == "agent_audio":
                            if not result["first_audio_ms"]:
                                result["first_audio_ms"] = ms(time.perf_counter() - t_connect)
                            result["agent_audio_events"] += 1
                        elif mtype == "agent_turn_start":
                            result["agent_turns"] += 1
                        elif mtype == "user_transcript":
                            if message.get("final"):
                                result["user_transcripts"] += 1
                        elif mtype == "error":
                            result["errors"].append(str(message.get("code") or message.get("message")))
                        elif mtype == "finished":
                            result["finished"] = True
                            result["finished_at"] = time.perf_counter()
                            finished_evt.set()
                finally:
                    closed_evt.set()

            reader_task = asyncio.create_task(reader())
            try:
                await asyncio.wait_for(ready_evt.wait(), timeout=20.0)
            except asyncio.TimeoutError:
                result["errors"].append("ready_timeout")
            await asyncio.wait_for(start_audio.wait(), timeout=40.0)
            result["audio_start_t"] = time.perf_counter()
            result["audio_start_rel_s"] = round(result["audio_start_t"] - run_start, 3)
            deadline = result["audio_start_t"] + duration
            while time.perf_counter() < deadline and not finished_evt.is_set() and not closed_evt.is_set():
                try:
                    await ws.send(AUDIO_MESSAGE)
                    result["audio_chunks_sent"] += 1
                    result["audio_bytes_sent"] += len(AUDIO_CHUNK)
                except ConnectionClosed:
                    break
                await asyncio.sleep(0.02)
            if not finished_evt.is_set() and not closed_evt.is_set():
                try:
                    await ws.send(json.dumps({"type": "finish"}))
                except ConnectionClosed:
                    pass
            try:
                await asyncio.wait_for(finished_evt.wait(), timeout=15.0)
            except asyncio.TimeoutError:
                result["errors"].append("finish_timeout")
            reader_task.cancel()
            try:
                await reader_task
            except (asyncio.CancelledError, ConnectionClosed):
                pass
    except Exception as exc:  # noqa: BLE001
        result["errors"].append(type(exc).__name__)


async def run_scenario(
    base: str,
    ws_base: str,
    api_pid: int,
    sessions: int,
    duration: float,
    run_id: str,
    timeout: float,
) -> dict:
    run_start = time.perf_counter()
    result: dict = {
        "run_id": run_id,
        "sessions": sessions,
        "duration_s": duration,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "demo": True,
        "vu": [],
        "monitor": {"samples": []},
        "http_prepare_errors": [],
    }
    async with httpx.AsyncClient(timeout=20.0) as client:
        token = await login_admin(client, base)
        headers = {"Authorization": f"Bearer {token}"}
        prefix = f"lst-{run_id}-"
        pipeline_id = await create_test_pipeline(client, base, headers, run_id, int(duration))
        tokens = await generate_links(client, base, headers, pipeline_id, sessions, prefix)
        prepared, prep_errors = await prepare_links(client, base, tokens)
        result["http_prepare_errors"] = prep_errors[:20]
        result["links_prepared"] = prepared
        if prepared != sessions:
            result["error"] = f"only {prepared}/{sessions} links prepared"
            return result

        start_audio = asyncio.Event()
        all_ready = asyncio.Event()
        readiness = {"ready": 0, "target": sessions}
        vu_results = [{} for _ in range(sessions)]
        tasks = [
            asyncio.create_task(
                run_vu(
                    tokens[i],
                    ws_base,
                    duration,
                    run_start,
                    start_audio,
                    all_ready,
                    readiness,
                    vu_results[i],
                )
            )
            for i in range(sessions)
        ]
        monitor_stop = asyncio.Event()
        api_proc = psutil.Process(api_pid)
        monitor_task = asyncio.create_task(
            monitor(api_proc, client, base, monitor_stop, result["monitor"])
        )
        try:
            await asyncio.wait_for(all_ready.wait(), timeout=min(30.0, timeout / 2))
        except asyncio.TimeoutError:
            result["all_ready_timeout"] = True
        result["all_ready_rel_s"] = round(time.perf_counter() - run_start, 3)
        start_audio.set()
        done, pending = await asyncio.wait(tasks, timeout=timeout)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        monitor_stop.set()
        await monitor_task
        result["vu"] = vu_results
        result["elapsed_s"] = round(time.perf_counter() - run_start, 3)

    # DB consistency snapshot after the scenario; the worker may still be draining.
    await asyncio.sleep(2.0)
    with SessionLocal() as db:
        links = db.query(Link).filter(Link.student_label.like(f"{prefix}%")).all()
        sessions_db = db.query(SessionModel).filter(SessionModel.pipeline_id == pipeline_id).all()
        turns = (
            db.query(Turn)
            .filter(Turn.session_id.in_([s.id for s in sessions_db]))
            .all()
            if sessions_db
            else []
        )
        result["db"] = {
            "links_total": len(links),
            "link_statuses": {s: sum(1 for x in links if x.status == s) for s in sorted({x.status for x in links})},
            "sessions_total": len(sessions_db),
            "session_statuses": {s: sum(1 for x in sessions_db if x.status == s) for s in sorted({x.status for x in sessions_db})},
            "turns_total": len(turns),
            "turn_roles": {s: sum(1 for x in turns if x.role == s) for s in sorted({x.role for x in turns})},
            "usage_cost_sum": round(sum(float((s.usage_cost or {}).get("total_cost") or 0) for s in sessions_db), 6),
        }

    # Derived metrics.
    vus = result["vu"]
    ready_vus = [v for v in vus if v.get("ready")]
    finished_vus = [v for v in vus if v.get("finished")]
    result["summary"] = {
        "connected": sum(1 for v in vus if v.get("connected")),
        "ready": len(ready_vus),
        "finished": len(finished_vus),
        "errors": sum(1 for v in vus if v.get("errors")),
        "ready_ms": summarize([v["ready_ms"] for v in ready_vus if v.get("ready_ms") is not None]),
        "first_audio_ms": summarize([v["first_audio_ms"] for v in vus if v.get("first_audio_ms") is not None]),
        "agent_turns_total": sum(v.get("agent_turns", 0) for v in vus),
        "agent_turns_min": min((v.get("agent_turns", 0) for v in vus), default=0),
        "agent_turns_max": max((v.get("agent_turns", 0) for v in vus), default=0),
        "audio_bytes_sent_total": sum(v.get("audio_bytes_sent", 0) for v in vus),
        "audio_mb_sent_total": round(sum(v.get("audio_bytes_sent", 0) for v in vus) / (1024 * 1024), 2),
        "errors_list": [v.get("errors") for v in vus if v.get("errors")][:20],
    }
    samples = result["monitor"]["samples"]
    if samples:
        result["monitor"]["summary"] = {
            "samples": len(samples),
            "api_cpu_max_pct": max(s["api_cpu_pct"] for s in samples),
            "api_cpu_avg_pct": round(statistics.mean(s["api_cpu_pct"] for s in samples), 1),
            "api_rss_max_mb": max(s["api_rss_mb"] for s in samples),
            "host_cpu_max_pct": max(s["host_cpu_pct"] for s in samples),
            "host_cpu_avg_pct": round(statistics.mean(s["host_cpu_pct"] for s in samples), 1),
            "health_ms_p95": round(percentile([s["health_ms"] for s in samples], 0.95), 2),
            "health_ms_max": max(s["health_ms"] for s in samples),
            "health_failures": sum(1 for s in samples if not s["health_ok"]),
        }
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8010")
    parser.add_argument("--ws-base", default="ws://127.0.0.1:8010")
    parser.add_argument("--api-pid", type=int, required=True)
    parser.add_argument("--sessions", type=int, required=True)
    parser.add_argument("--duration", type=float, default=20.0)
    parser.add_argument("--timeout", type=float, default=90.0)
    parser.add_argument("--run-id", default=None)
    parser.add_argument("--out-dir", default="data/loadtest-results")
    args = parser.parse_args()

    run_id = args.run_id or uuid.uuid4().hex[:8]
    output = asyncio.run(
        run_scenario(
            args.base,
            args.ws_base,
            args.api_pid,
            args.sessions,
            args.duration,
            run_id,
            args.timeout,
        )
    )
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{run_id}.json"
    out_path.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    summary = {
        "run_id": run_id,
        "sessions": args.sessions,
        "duration_s": args.duration,
        "summary": output.get("summary"),
        "monitor": output.get("monitor", {}).get("summary"),
        "db": output.get("db"),
        "elapsed_s": output.get("elapsed_s"),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
