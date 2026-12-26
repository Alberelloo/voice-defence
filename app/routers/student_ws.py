from __future__ import annotations

import asyncio
import base64
import io
import wave
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy import func

from app.config import get_settings
from app.cost import compute_cost, parse_cost_rates
from app.db import SessionLocal
from app.errors import ApiError
from app.logging_utils import log_event
from app.models import Link, Session, SubmissionFile, Turn
from app.routers.student import resolve_link
from app.verification import schedule_verification
from app.voice.base import Event, SessionConfig

router = APIRouter()

ACTIVE_SESSIONS: set[str] = set()
ACTIVE_LINKS: dict[str, str] = {}
ACTIVE_STATES: dict[str, "CallState"] = {}


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class CallState:
    session_id: str
    link_id: str
    store: Any
    max_turns: int = 20
    user_pcm: bytearray = field(default_factory=bytearray)
    user_sample_rate: int = 16000
    student_turns: int = 0
    current_agent_turn_id: str | None = None
    current_agent_turn_seq: int | None = None
    current_agent_audio: bytearray = field(default_factory=bytearray)
    current_agent_sample_rate: int = 24000
    finalized: bool = False
    stopped: bool = False
    replaced: bool = False
    retry_used: bool = False
    backend: Any = None
    started_at: datetime | None = None
    user_speech_started_at: float | None = None
    paused: bool = False
    pause_started_at: datetime | None = None
    pause_total_s: float = 0.0
    pause_count: int = 0
    grace_seconds: float = 60.0
    websocket: Any = None
    settings: Any = None
    send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


async def _send(state: CallState, payload: dict) -> None:
    try:
        async with state.send_lock:
            await state.websocket.send_json(payload)
    except Exception:
        pass


def _wav_bytes(pcm: bytes, sample_rate: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm)
    return buf.getvalue()


def _pcm_duration(pcm: bytes, sample_rate: int) -> float:
    return len(pcm) / float(sample_rate * 2)


def _elapsed(state: CallState) -> float:
    if state.started_at is None:
        return 0.0
    return max(0.0, (_now() - state.started_at).total_seconds())


def _close_pause_interval(state: CallState) -> None:
    if state.paused and state.pause_started_at is not None:
        state.pause_total_s += max(0.0, (_now() - state.pause_started_at).total_seconds())
    state.paused = False
    state.pause_started_at = None


def _persist_pause_metrics(state: CallState) -> None:
    _close_pause_interval(state)
    with SessionLocal() as db:
        session = db.get(Session, state.session_id)
        if session is not None:
            session.pause_total_s = float(state.pause_total_s)
            session.pause_count = int(state.pause_count)
            db.commit()


async def _takeover_active_connection(old_state: CallState, link_id: str) -> None:
    """Новый сокет забирает ту же сессию; старый закрывается без финализации."""
    if old_state.replaced or old_state.finalized:
        return
    old_state.replaced = True
    old_state.stopped = True
    _persist_user_audio(old_state)
    _persist_pause_metrics(old_state)
    try:
        await old_state.websocket.close(code=4009)
    except Exception:
        pass
    ACTIVE_SESSIONS.discard(old_state.session_id)
    if ACTIVE_LINKS.get(link_id) == old_state.session_id:
        ACTIVE_LINKS.pop(link_id, None)
    if ACTIVE_STATES.get(link_id) is old_state:
        ACTIVE_STATES.pop(link_id, None)


def _persist_user_audio(state: CallState) -> None:
    if not state.user_pcm:
        return
    key = f"audio/sessions/{state.session_id}/user.wav"
    state.store.put(key, _wav_bytes(bytes(state.user_pcm), state.user_sample_rate), "audio/wav")
    with SessionLocal() as db:
        session = db.get(Session, state.session_id)
        if session is not None:
            session.user_audio_storage_key = key
            session.user_audio_duration_s = _pcm_duration(bytes(state.user_pcm), state.user_sample_rate)
            db.commit()


def _load_user_audio(state: CallState) -> None:
    with SessionLocal() as db:
        session = db.get(Session, state.session_id)
        if session is None or not session.user_audio_storage_key:
            return
        key = session.user_audio_storage_key
        if not state.store.exists(key):
            return
        try:
            with wave.open(io.BytesIO(state.store.get(key)), "rb") as w:
                state.user_pcm.extend(w.readframes(w.getnframes()))
                state.user_sample_rate = w.getframerate()
        except Exception:
            pass


def _create_turn(
    db,
    session: Session,
    role: str,
    text: str = "",
    *,
    ts_start: float | None = None,
    ts_end: float | None = None,
    thinking_time_s: float | None = None,
) -> Turn:
    elapsed = 0.0
    if session.started_at is not None:
        elapsed = max(0.0, (_now() - session.started_at).total_seconds())
    max_seq = db.query(func.coalesce(func.max(Turn.seq), 0)).filter(Turn.session_id == session.id).scalar() or 0
    turn = Turn(
        session_id=session.id,
        seq=int(max_seq) + 1,
        role=role,
        text=text,
        ts_start=elapsed if ts_start is None else ts_start,
        ts_end=elapsed if ts_end is None else ts_end,
        thinking_time_s=thinking_time_s,
    )
    db.add(turn)
    db.commit()
    db.refresh(turn)
    log_event("turn.created", session_id=session.id, provider=session.provider, turn=turn.seq, role=role)
    return turn


def _add_student_turn(state: CallState, text: str, *, from_speech: bool = True) -> int:
    with SessionLocal() as db:
        session = db.get(Session, state.session_id)
        if session is None:
            return 0
        elapsed = _elapsed(state)
        if from_speech and state.user_speech_started_at is not None:
            ts_start = state.user_speech_started_at
        else:
            ts_start = elapsed
        ts_end = elapsed
        prev_agent = (
            db.query(Turn)
            .filter(Turn.session_id == session.id, Turn.role == "agent")
            .order_by(Turn.seq.desc())
            .first()
        )
        thinking_time = None
        if prev_agent is not None:
            if state.current_agent_turn_id and prev_agent.id == state.current_agent_turn_id:
                thinking_time = 0.0
            else:
                if prev_agent.audio_duration_s:
                    agent_voice_end = float(prev_agent.ts_start or 0.0) + float(prev_agent.audio_duration_s or 0.0)
                else:
                    agent_voice_end = float(prev_agent.ts_end or 0.0)
                thinking_time = max(0.0, round(ts_start - agent_voice_end, 3))
        _create_turn(
            db,
            session,
            "student",
            text,
            ts_start=ts_start,
            ts_end=ts_end,
            thinking_time_s=thinking_time,
        )
    if from_speech:
        state.user_speech_started_at = None
    state.student_turns += 1
    return state.student_turns


def _start_agent_turn(state: CallState) -> int:
    with SessionLocal() as db:
        session = db.get(Session, state.session_id)
        if session is None:
            return 0
        turn = _create_turn(db, session, "agent", "")
        state.current_agent_turn_id = turn.id
        state.current_agent_turn_seq = turn.seq
        state.current_agent_audio = bytearray()
        return turn.seq


def _update_current_agent_text(state: CallState, text: str) -> None:
    if not state.current_agent_turn_id:
        return
    with SessionLocal() as db:
        turn = db.get(Turn, state.current_agent_turn_id)
        if turn is not None:
            turn.text = text
            db.commit()


def _finish_agent_turn(state: CallState) -> None:
    if not state.current_agent_turn_id:
        return
    turn_id = state.current_agent_turn_id
    key = None
    duration = None
    if state.current_agent_audio:
        key = f"audio/turns/{turn_id}.wav"
        state.store.put(
            key,
            _wav_bytes(bytes(state.current_agent_audio), state.current_agent_sample_rate),
            "audio/wav",
        )
        duration = _pcm_duration(bytes(state.current_agent_audio), state.current_agent_sample_rate)
    with SessionLocal() as db:
        turn = db.get(Turn, turn_id)
        if turn is not None:
            turn.ts_end = _elapsed(state)
            if key:
                turn.agent_audio_storage_key = key
                turn.audio_duration_s = duration
            db.commit()
    state.current_agent_turn_id = None
    state.current_agent_turn_seq = None
    state.current_agent_audio = bytearray()


def _mark_barge_in(state: CallState) -> None:
    if not state.current_agent_turn_id:
        return
    with SessionLocal() as db:
        turn = db.get(Turn, state.current_agent_turn_id)
        if turn is not None:
            turn.barge_in = True
            db.commit()


def _accumulate_usage(state: CallState, event: Event) -> None:
    with SessionLocal() as db:
        session = db.get(Session, state.session_id)
        if session is None:
            return
        usage = dict(session.usage_cost or {})
        for key, value in (
            ("input_tokens", event.input_tokens),
            ("output_tokens", event.output_tokens),
            ("audio_in_s", event.audio_in_s),
            ("audio_out_s", event.audio_out_s),
        ):
            if value is not None:
                usage[key] = float(usage.get(key, 0) or 0) + value
        session.usage_cost = usage
        db.commit()


def _finalize_stale_session(session_id: str) -> None:
    """Финализирует сессию без клиента (истекло grace-окно)."""
    if session_id in ACTIVE_SESSIONS:
        return
    with SessionLocal() as db:
        session = db.get(Session, session_id)
        if session is None or session.status != "in_progress":
            return
        student_count = (
            db.query(Turn)
            .filter(Turn.session_id == session_id, Turn.role == "student")
            .count()
        )
        status = "completed" if student_count >= 1 else "failed"
        error = None if status == "completed" else "client_disconnected"
        rates = parse_cost_rates(get_settings())
        usage = dict(session.usage_cost or {})
        usage["cost"] = compute_cost(session.provider, usage, rates)
        usage["total_cost"] = round(float(usage["cost"]) + float(usage.get("verifier_cost") or 0), 6)
        session.usage_cost = usage
        session.status = status
        session.error = error
        session.ended_at = _now()
        link = db.get(Link, session.link_id)
        if link is not None:
            if status == "completed":
                link.status = "completed"
            elif link.status == "in_progress":
                link.status = "opened"
        db.commit()
        if ACTIVE_LINKS.get(session.link_id) == session.id:
            ACTIVE_LINKS.pop(session.link_id, None)
        if ACTIVE_LINKS.get(session.link_id) is None:
            ACTIVE_STATES.pop(session.link_id, None)
        log_event("session.stale_finalized", session_id=session.id, provider=session.provider, status=status)
        if status == "completed":
            schedule_verification(db, session_id)


async def _grace_finalize(session_id: str, seconds: float) -> None:
    await asyncio.sleep(max(0.0, seconds))
    _finalize_stale_session(session_id)


async def _finalize_state(state: CallState, status: str, error: str | None = None) -> None:
    if state.finalized:
        return
    state.finalized = True
    ACTIVE_SESSIONS.discard(state.session_id)
    if ACTIVE_LINKS.get(state.link_id) == state.session_id:
        ACTIVE_LINKS.pop(state.link_id, None)
    if ACTIVE_STATES.get(state.link_id) is state:
        ACTIVE_STATES.pop(state.link_id, None)
    _persist_user_audio(state)
    _close_pause_interval(state)
    with SessionLocal() as db:
        session = db.get(Session, state.session_id)
        if session is None:
            return
        if session.status == "in_progress":
            rates = {}
            if state.settings is not None:
                try:
                    rates = parse_cost_rates(state.settings)
                except Exception:
                    rates = {}
            usage = dict(session.usage_cost or {})
            usage["cost"] = compute_cost(session.provider, usage, rates)
            usage["total_cost"] = round(float(usage["cost"]) + float(usage.get("verifier_cost") or 0), 6)
            session.usage_cost = usage
            session.pause_total_s = float(state.pause_total_s)
            session.pause_count = int(state.pause_count)
            session.status = status
            session.error = error
            session.ended_at = _now()
            link = db.get(Link, session.link_id)
            if link is not None:
                if status == "completed":
                    link.status = "completed"
                elif link.status == "in_progress":
                    link.status = "opened"
            db.commit()
            student_count = (
                db.query(Turn)
                .filter(Turn.session_id == session.id, Turn.role == "student")
                .count()
            )
            log_event("session.finished", session_id=session.id, provider=session.provider, status=status)
            if status == "completed" and student_count >= 1:
                schedule_verification(db, session.id)


def _history_turns(db, session_id: str) -> list[dict]:
    turns = (
        db.query(Turn)
        .filter(Turn.session_id == session_id)
        .order_by(Turn.seq.asc())
        .all()
    )
    return [
        {"seq": turn.seq, "role": turn.role, "text": turn.text}
        for turn in turns
        if (turn.text or "").strip()
    ]


def _history_text(turns: list[dict]) -> str:
    lines = []
    for turn in turns[-60:]:
        speaker = "Студент" if turn.get("role") == "student" else "Экзаменатор"
        lines.append(f"{speaker}: {turn.get('text') or ''}")
    return "\n".join(lines)[-20000:]


def _build_session_config(db, link: Link, history: list[dict] | None = None) -> SessionConfig:
    snapshot = link.config_snapshot or {}
    dialog = snapshot.get("dialog_config") or {}
    files = (
        db.query(SubmissionFile)
        .filter(SubmissionFile.link_id == link.id)
        .order_by(SubmissionFile.created_at.asc())
        .all()
    )
    parts = []
    for f in files:
        text = (f.extracted_text or "")[:20000]
        parts.append(f"### {f.name}\n{text}")
    file_context = "\n\n".join(parts)[:80000]
    role_prompt = dialog.get("role_prompt", "")
    history_text = _history_text(history or [])
    if history_text:
        role_prompt = (
            role_prompt
            + "\n\nДиалог уже начат. Продолжи его с этого места, не повторяй уже заданные вопросы.\n"
            + "История состоявшегося диалога:\n"
            + history_text
        )
    return SessionConfig(
        provider=dialog.get("provider", ""),
        model_id=dialog.get("model_id"),
        voice=dialog.get("voice", ""),
        language=dialog.get("language", "ru-RU"),
        role_prompt=role_prompt,
        question_bank=dialog.get("question_bank", []) or [],
        probing_instructions=dialog.get("probing_instructions", ""),
        turn_detection=dialog.get("turn_detection", {}) or {},
        file_access=bool(dialog.get("file_access", True)),
        max_turns=int(dialog.get("max_turns", 20)),
        max_duration_s=int(dialog.get("max_duration_s", 900)),
        file_context=file_context,
    )


async def _handle_backend_event(event: Event, state: CallState) -> None:
    if event.type == "ready":
        if not state.paused:
            await _send(state, {"type": "ready"})
    elif event.type == "user_speech_started":
        if state.user_speech_started_at is None:
            state.user_speech_started_at = _elapsed(state)
        await _send(state, {"type": "user_speech_started"})
    elif event.type == "user_transcript":
        await _send(state, {"type": "user_transcript", "text": event.text or "", "final": bool(event.final)})
        if event.final and (event.text or ""):
            count = _add_student_turn(state, event.text or "")
            if count >= state.max_turns:
                await _finalize_state(state, "completed")
                await _send(state, {"type": "finished", "session_id": state.session_id})
                await state.websocket.close(code=4002)
                state.stopped = True
    elif event.type == "agent_turn_start":
        seq = _start_agent_turn(state)
        await _send(state, {"type": "agent_turn_start", "seq": seq})
    elif event.type == "agent_text":
        await _send(state, {"type": "agent_text", "text": event.text or "", "final": bool(event.final)})
        if event.final and (event.text or ""):
            if not state.current_agent_turn_id:
                _start_agent_turn(state)
            _update_current_agent_text(state, event.text or "")
    elif event.type == "agent_audio":
        if event.data:
            if not state.current_agent_turn_id:
                _start_agent_turn(state)
            state.current_agent_audio.extend(event.data)
            if event.sample_rate:
                state.current_agent_sample_rate = event.sample_rate
            await _send(
                state,
                {
                    "type": "agent_audio",
                    "data": base64.b64encode(event.data).decode("ascii"),
                    "sample_rate": state.current_agent_sample_rate,
                },
            )
    elif event.type == "agent_turn_end":
        seq = state.current_agent_turn_seq
        _finish_agent_turn(state)
        await _send(state, {"type": "agent_turn_end", "seq": seq})
    elif event.type == "interrupted":
        await _send(state, {"type": "interrupted"})
        _mark_barge_in(state)
    elif event.type in ("tool_call", "tool_output"):
        await _send(
            state,
            {
                "type": event.type,
                "name": event.name,
                "args": event.args,
                "result": event.result,
            },
        )
    elif event.type == "usage":
        _accumulate_usage(state, event)
        await _send(
            state,
            {
                "type": "usage",
                "input_tokens": event.input_tokens,
                "output_tokens": event.output_tokens,
                "audio_in_s": event.audio_in_s,
                "audio_out_s": event.audio_out_s,
            },
        )
    elif event.type == "error":
        log_event(
            "provider.error",
            session_id=state.session_id,
            code=event.code or "provider_error",
            error=event.message or "",
        )
        await _send(state, {"type": "error", "code": event.code or "provider_error", "message": event.message or ""})
        await _finalize_state(state, "failed", error="provider_error")
        await state.websocket.close(code=4001)
        state.stopped = True
    elif event.type == "finished":
        await _send(state, {"type": "finished", "session_id": state.session_id})
        await _finalize_state(state, "completed")
        await state.websocket.close(code=1000)
        state.stopped = True


async def _duration_watchdog(state: CallState, seconds: float) -> None:
    await asyncio.sleep(max(0.0, seconds))
    if state.finalized or state.stopped:
        return
    await _finalize_state(state, "completed")
    await _send(state, {"type": "finished", "session_id": state.session_id})
    state.stopped = True
    try:
        await state.websocket.close(code=1000)
    except Exception:
        pass


async def _consume_backend_events(backend, state: CallState, factory, config) -> None:
    current = backend
    while True:
        try:
            async for event in current.events():
                if state.finalized or state.stopped:
                    return
                if event.type == "error" and not state.retry_used:
                    state.retry_used = True
                    log_event(
                        "provider.retry",
                        session_id=state.session_id,
                        code=event.code or "provider_error",
                        error=event.message or "",
                    )
                    try:
                        await current.close()
                    except Exception:
                        pass
                    current = factory(config)
                    state.backend = current
                    await current.connect(config)
                    break
                await _handle_backend_event(event, state)
                if state.stopped:
                    return
            else:
                return
        except asyncio.CancelledError:
            raise
        except Exception:
            if not state.finalized:
                await _send(state, {"type": "error", "code": "provider_error", "message": "provider error"})
                await _finalize_state(state, "failed", error="provider_error")
                try:
                    await state.websocket.close(code=4001)
                except Exception:
                    pass
                state.stopped = True
            return


@router.websocket("/ws/student/{token}/call")
async def student_call_ws(websocket: WebSocket, token: str):
    await websocket.accept()

    db = SessionLocal()
    db.expire_on_commit = False
    try:
        try:
            link = resolve_link(db, token)
        except ApiError as exc:
            code = 4401 if exc.code in ("link_invalid", "unauthorized") else 4409
            await websocket.close(code=code)
            return

        if link.consent_accepted_at is None:
            await websocket.send_json(
                {"type": "error", "code": "consent_required", "message": "Consent required"}
            )
            await websocket.close(code=4401)
            return

        # Не держим соединение из пула, пока клиент может не прислать start.
        db.close()

        # ждём start
        while True:
            message = await websocket.receive_json()
            mtype = message.get("type")
            if mtype == "start":
                break
            if mtype == "finish":
                await websocket.close(code=4409)
                return
            if mtype == "ping":
                await websocket.send_json({"type": "pong"})
                continue
            await websocket.send_json(
                {"type": "error", "code": "not_started", "message": "Send start first"}
            )

        link = resolve_link(db, token)
        if link.status in ("completed", "revoked", "expired"):
            await websocket.close(code=4409)
            return
        if link.id in ACTIVE_LINKS:
            old_state = ACTIVE_STATES.get(link.id)
            if old_state is None or old_state.replaced or old_state.finalized:
                await websocket.send_json(
                    {"type": "error", "code": "already_active", "message": "Call is already active"}
                )
                await websocket.close(code=4009)
                return
            await _takeover_active_connection(old_state, link.id)

        existing = (
            db.query(Session)
            .filter(Session.link_id == link.id, Session.status == "in_progress")
            .order_by(Session.created_at.desc())
            .first()
        )
        history = _history_turns(db, existing.id) if existing is not None else []
        config = _build_session_config(db, link, history)
        if existing is None:
            if link.status != "opened":
                await websocket.close(code=4409)
                return
            if config.provider not in ("yandex_realtime", "qwen_omni_realtime"):
                await websocket.send_json(
                    {"type": "error", "code": "provider_unavailable", "message": "Unsupported provider"}
                )
                await websocket.close(code=4001)
                return
            session = Session(
                link_id=link.id,
                pipeline_id=link.pipeline_id,
                status="in_progress",
                provider=config.provider,
                model_id=config.model_id,
                voice=config.voice,
                language=config.language,
                config_snapshot=link.config_snapshot,
                started_at=_now(),
                usage_cost={},
            )
            db.add(session)
            link.status = "in_progress"
            db.commit()
            db.refresh(session)
        else:
            session = existing

        # Соединение с БД нужно только для создания/загрузки сессии; не держим его
        # на всё время голосового диалога (иначе 70 WebSocket исчерпывают пул).
        db.close()

        store = websocket.app.state.object_store
        state = CallState(
            session_id=session.id,
            link_id=link.id,
            store=store,
            max_turns=config.max_turns,
            websocket=websocket,
            settings=getattr(websocket.app.state, "settings", None),
            started_at=session.started_at,
            pause_total_s=float(session.pause_total_s or 0.0),
            pause_count=int(session.pause_count or 0),
            grace_seconds=float(getattr(websocket.app.state, "grace_seconds", 60.0)),
        )
        log_event("session.started", session_id=session.id, provider=session.provider)
        _load_user_audio(state)
        with SessionLocal() as count_db:
            state.student_turns = (
                count_db.query(Turn)
                .filter(Turn.session_id == session.id, Turn.role == "student")
                .count()
            )
        ACTIVE_SESSIONS.add(session.id)
        ACTIVE_LINKS[link.id] = session.id
        ACTIVE_STATES[link.id] = state

        await websocket.send_json(
            {"type": "session_created", "session_id": session.id, "resumed": existing is not None}
        )
        if history:
            await websocket.send_json({"type": "history", "session_id": session.id, "turns": history})

        factory = websocket.app.state.voice_backend_factory
        backend = factory(config)
        state.backend = backend
        connected = False
        fail_code = "provider_error"
        fail_message = "Provider connection failed"
        for attempt in range(2):
            try:
                await backend.connect(config)
                connected = True
                break
            except ValueError as exc:
                fail_code = "validation_error" if "validation_error" in str(exc) else "provider_error"
                fail_message = str(exc)
                break
            except Exception:
                if attempt == 0:
                    try:
                        await backend.close()
                    except Exception:
                        pass
                    backend = factory(config)
                    state.backend = backend
                    continue
        if not connected:
            await _send(state, {"type": "error", "code": fail_code, "message": fail_message})
            await _finalize_state(state, "failed", error=fail_code)
            try:
                await state.backend.close()
            except Exception:
                pass
            await websocket.close(code=4001)
            return

        event_task = asyncio.create_task(_consume_backend_events(backend, state, factory, config))
        elapsed = 0.0
        if session.started_at is not None:
            elapsed = max(0.0, (_now() - session.started_at).total_seconds())
        duration_task = asyncio.create_task(
            _duration_watchdog(state, max(0.0, config.max_duration_s - elapsed))
        )
        try:
            while True:
                message = await websocket.receive_json()
                if state.stopped:
                    break
                mtype = message.get("type")
                if mtype == "ping":
                    await _send(state, {"type": "pong"})
                elif mtype == "audio":
                    if state.paused:
                        continue
                    raw = message.get("data") or ""
                    try:
                        chunk = base64.b64decode(raw) if raw else b""
                    except Exception:
                        await _send(state, {"type": "error", "code": "validation_error", "message": "Invalid audio data"})
                        continue
                    if chunk:
                        state.user_pcm.extend(chunk)
                        await state.backend.send_audio(chunk)
                elif mtype == "text":
                    if state.paused:
                        continue
                    text = message.get("text") or ""
                    if not text:
                        continue
                    count = _add_student_turn(state, text, from_speech=False)
                    if count >= state.max_turns:
                        await _finalize_state(state, "completed")
                        await _send(state, {"type": "finished", "session_id": state.session_id})
                        await websocket.close(code=4002)
                        state.stopped = True
                        break
                    await state.backend.send_text(text)
                elif mtype == "pause":
                    if not state.paused:
                        state.paused = True
                        state.pause_started_at = _now()
                        state.pause_count += 1
                        try:
                            await state.backend.pause()
                        except Exception:
                            pass
                        _mark_barge_in(state)
                        await _send(state, {"type": "paused"})
                elif mtype == "resume":
                    if state.paused:
                        _close_pause_interval(state)
                        try:
                            await state.backend.resume()
                        except Exception:
                            pass
                        await _send(state, {"type": "resumed"})
                elif mtype == "interrupt":
                    await state.backend.interrupt()
                    _mark_barge_in(state)
                elif mtype == "finish":
                    await _finalize_state(state, "completed")
                    await _send(state, {"type": "finished", "session_id": state.session_id})
                    await websocket.close(code=1000)
                    break
                else:
                    await _send(state, {"type": "error", "code": "validation_error", "message": "Unknown message type"})
        except WebSocketDisconnect:
            if not state.finalized and not state.replaced:
                ACTIVE_SESSIONS.discard(session.id)
                if ACTIVE_LINKS.get(link.id) == session.id:
                    ACTIVE_LINKS.pop(link.id, None)
                if ACTIVE_STATES.get(link.id) is state:
                    ACTIVE_STATES.pop(link.id, None)
                _persist_user_audio(state)
                _persist_pause_metrics(state)
                # Сеть/страница могут пропасть: не закрываем сессию сразу,
                # оставляем её доступной для продолжения до конца лимита времени.
                remaining = max(0.0, config.max_duration_s - elapsed)
                asyncio.create_task(_grace_finalize(session.id, remaining + state.grace_seconds))
        finally:
            if not state.replaced:
                ACTIVE_SESSIONS.discard(session.id)
                if ACTIVE_LINKS.get(link.id) == session.id:
                    ACTIVE_LINKS.pop(link.id, None)
                if ACTIVE_STATES.get(link.id) is state:
                    ACTIVE_STATES.pop(link.id, None)
            duration_task.cancel()
            try:
                await duration_task
            except (asyncio.CancelledError, Exception):
                pass
            event_task.cancel()
            try:
                await event_task
            except (asyncio.CancelledError, Exception):
                pass
            if state.backend is not None:
                try:
                    await state.backend.close()
                except Exception:
                    pass
    except WebSocketDisconnect:
        pass
    finally:
        db.close()
