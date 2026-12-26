from __future__ import annotations

import asyncio
import base64
import io
import uuid
import wave
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import anyio
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from app.async_db import db_run, run_in_db_executor
from app.audio_spool import AudioSpool
from app.cost import compute_cost, parse_cost_rates
from app.db import SessionLocal
from app.errors import ApiError
from app.logging_utils import log_event
from app.models import Link, Session, SubmissionFile, Turn
from app.recovery import finalize_session
from app.routers.student import resolve_link
from app.verification import schedule_verification
from app.voice.base import Event, SessionConfig

router = APIRouter()

SUPPORTED_PROVIDERS = ("yandex_realtime", "qwen_omni_realtime")


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class CallState:
    session_id: str
    link_id: str
    store: Any
    max_turns: int = 20
    user_pcm: AudioSpool = field(default_factory=lambda: AudioSpool(16000))
    user_sample_rate: int = 16000
    student_turns: int = 0
    current_agent_turn_id: str | None = None
    current_agent_turn_seq: int | None = None
    current_agent_audio: AudioSpool = field(default_factory=lambda: AudioSpool(24000))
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
    # Сериализует DB-мутации одного диалога (offload'ы в threadpool могут
    # выполняться параллельно из receive-loop и consumer'а событий провайдера).
    db_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    ws_id: str = ""
    coordinator: Any = None
    takeover_task: asyncio.Task | None = None

    def __post_init__(self) -> None:
        # Совместимость с прежним API: CallState(user_pcm=bytearray(...)) и
        # CallState(current_agent_audio=bytearray(...)) нормализуем в AudioSpool.
        if not isinstance(self.user_pcm, AudioSpool):
            legacy_user = self.user_pcm
            user_spool = AudioSpool(int(self.user_sample_rate or 16000))
            if legacy_user:
                user_spool.append(bytes(legacy_user))
            self.user_pcm = user_spool
        if not isinstance(self.current_agent_audio, AudioSpool):
            legacy_agent = self.current_agent_audio
            agent_spool = AudioSpool(int(self.current_agent_sample_rate or 24000))
            if legacy_agent:
                agent_spool.append(bytes(legacy_agent))
            self.current_agent_audio = agent_spool


class _CallRejected(Exception):
    """Отказ в старте звонка с кодом закрытия WebSocket (поднимается из потока)."""

    def __init__(self, close_code: int, error: dict | None = None) -> None:
        super().__init__(str(close_code))
        self.close_code = close_code
        self.error = error


@dataclass
class PreparedCall:
    link_id: str
    session_id: str
    provider: str
    started_at: datetime | None
    pause_total_s: float
    pause_count: int
    student_turns: int
    history: list[dict]
    config: SessionConfig
    resumed: bool
    # WAV, ранее сохранённый в object store (для resume через
    # AudioSpool.load_wav_bytes); для новой сессии — пустые байты.
    user_wav: bytes
    user_sample_rate: int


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


def _audio_wav_and_duration(payload: Any, sample_rate: int) -> tuple[bytes, float]:
    """WAV и длительность из AudioSpool (или, для совместимости, из PCM-байтов)."""
    if isinstance(payload, AudioSpool):
        try:
            return payload.flush_wav_with_duration(sample_rate)
        except ValueError:
            # Spool уже закрыт параллельной операцией (её аудио уже сохранено).
            return b"", 0.0
    pcm = bytes(payload or b"")
    if not pcm:
        return b"", 0.0
    return _wav_bytes(pcm, sample_rate), _pcm_duration(pcm, sample_rate)


def _has_audio(payload: Any, sample_rate: int) -> bool:
    if isinstance(payload, AudioSpool):
        return payload.duration_s(sample_rate) > 0.0
    return bool(payload)


def _close_audio_spool(payload: Any) -> None:
    if isinstance(payload, AudioSpool):
        try:
            payload.close()
        except Exception:
            pass


def _reset_user_spool(state: CallState, spool: Any) -> None:
    """Закрыть использованный user-spool и подготовить пустой для поздних чанков."""
    _close_audio_spool(spool)
    if state.user_pcm is spool:
        state.user_pcm = AudioSpool(int(state.user_sample_rate or 16000))


def _elapsed(state: CallState) -> float:
    if state.started_at is None:
        return 0.0
    return max(0.0, (_now() - state.started_at).total_seconds())


def _close_pause_interval(state: CallState) -> None:
    if state.paused and state.pause_started_at is not None:
        state.pause_total_s += max(0.0, (_now() - state.pause_started_at).total_seconds())
    state.paused = False
    state.pause_started_at = None


# ---------------------------------------------------------------------------
# Синхронные DB/файловые операции. Каждая открывает собственный короткоживущий
# SessionLocal() и вызывается только через db_run/run_in_db_executor.
# ---------------------------------------------------------------------------


def _persist_pause_metrics_sync(
    session_id: str, pause_total_s: float, pause_count: int
) -> None:
    with SessionLocal() as db:
        session = db.get(Session, session_id)
        if session is not None:
            session.pause_total_s = float(pause_total_s)
            session.pause_count = int(pause_count)
            db.commit()


async def _persist_pause_metrics(state: CallState) -> None:
    _close_pause_interval(state)
    await db_run(
        _persist_pause_metrics_sync,
        state.session_id,
        float(state.pause_total_s),
        int(state.pause_count),
    )


def _persist_user_audio_sync(
    session_id: str, pcm: Any, sample_rate: int, store: Any
) -> None:
    wav, duration = _audio_wav_and_duration(pcm, sample_rate)
    if not wav:
        return
    key = f"audio/sessions/{session_id}/user.wav"
    store.put(key, wav, "audio/wav")
    with SessionLocal() as db:
        session = db.get(Session, session_id)
        if session is not None:
            session.user_audio_storage_key = key
            session.user_audio_duration_s = duration
            db.commit()


async def _persist_user_audio(state: CallState) -> None:
    spool = state.user_pcm
    if not _has_audio(spool, state.user_sample_rate):
        return
    try:
        await run_in_db_executor(
            _persist_user_audio_sync,
            state.session_id,
            spool,
            state.user_sample_rate,
            state.store,
        )
    finally:
        _reset_user_spool(state, spool)


def _load_user_audio_sync(db, session_id: str, store: Any) -> tuple[bytes, int]:
    """Вернуть ранее сохранённый WAV целиком и частоту дискретизации из его заголовка."""
    session = db.get(Session, session_id)
    if session is None or not session.user_audio_storage_key:
        return b"", 16000
    key = session.user_audio_storage_key
    if not store.exists(key):
        return b"", 16000
    try:
        wav_bytes = store.get(key)
        with wave.open(io.BytesIO(wav_bytes), "rb") as w:
            return wav_bytes, int(w.getframerate() or 16000)
    except Exception:
        return b"", 16000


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


def _add_student_turn_sync(
    session_id: str,
    text: str,
    ts_start: float,
    ts_end: float,
    current_agent_turn_id: str | None,
) -> bool:
    with SessionLocal() as db:
        # FOR UPDATE сериализует выдачу seq между параллельными DB-операциями
        # (event-consumer и receive-loop теперь могут пересекаться на await).
        session = (
            db.query(Session)
            .filter(Session.id == session_id)
            .with_for_update()
            .first()
        )
        if session is None:
            db.rollback()
            return False
        prev_agent = (
            db.query(Turn)
            .filter(Turn.session_id == session.id, Turn.role == "agent")
            .order_by(Turn.seq.desc())
            .first()
        )
        thinking_time = None
        if prev_agent is not None:
            if current_agent_turn_id and prev_agent.id == current_agent_turn_id:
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
        return True


async def _add_student_turn(state: CallState, text: str, *, from_speech: bool = True) -> int:
    elapsed = _elapsed(state)
    if from_speech and state.user_speech_started_at is not None:
        ts_start = state.user_speech_started_at
    else:
        ts_start = elapsed
    async with state.db_lock:
        created = await db_run(
            _add_student_turn_sync,
            state.session_id,
            text,
            ts_start,
            elapsed,
            state.current_agent_turn_id,
        )
        if not created:
            return 0
        if from_speech:
            state.user_speech_started_at = None
        state.student_turns += 1
        return state.student_turns


def _start_agent_turn_sync(session_id: str) -> tuple[str, int] | None:
    with SessionLocal() as db:
        session = (
            db.query(Session)
            .filter(Session.id == session_id)
            .with_for_update()
            .first()
        )
        if session is None:
            db.rollback()
            return None
        turn = _create_turn(db, session, "agent", "")
        return turn.id, int(turn.seq)


async def _start_agent_turn(state: CallState) -> int:
    async with state.db_lock:
        result = await db_run(_start_agent_turn_sync, state.session_id)
        if result is None:
            return 0
        turn_id, seq = result
        state.current_agent_turn_id = turn_id
        state.current_agent_turn_seq = seq
        _close_audio_spool(state.current_agent_audio)
        state.current_agent_audio = AudioSpool(state.current_agent_sample_rate or 24000)
        return seq


def _update_current_agent_text_sync(turn_id: str, text: str) -> None:
    with SessionLocal() as db:
        turn = db.get(Turn, turn_id)
        if turn is not None:
            turn.text = text
            db.commit()


async def _update_current_agent_text(state: CallState, text: str) -> None:
    turn_id = state.current_agent_turn_id
    if not turn_id:
        return
    async with state.db_lock:
        await db_run(_update_current_agent_text_sync, turn_id, text)


def _finish_agent_turn_sync(
    turn_id: str,
    pcm: Any,
    sample_rate: int,
    ts_end: float,
    store: Any,
) -> None:
    key = None
    duration = None
    wav, duration_s = _audio_wav_and_duration(pcm, sample_rate)
    if wav:
        key = f"audio/turns/{turn_id}.wav"
        store.put(key, wav, "audio/wav")
        duration = duration_s
    with SessionLocal() as db:
        turn = db.get(Turn, turn_id)
        if turn is not None:
            turn.ts_end = ts_end
            if key:
                turn.agent_audio_storage_key = key
                turn.audio_duration_s = duration
            db.commit()


async def _finish_agent_turn(state: CallState) -> None:
    turn_id = state.current_agent_turn_id
    if not turn_id:
        return
    spool = state.current_agent_audio
    sample_rate = state.current_agent_sample_rate
    ts_end = _elapsed(state)
    async with state.db_lock:
        try:
            await run_in_db_executor(
                _finish_agent_turn_sync,
                turn_id,
                spool,
                sample_rate,
                ts_end,
                state.store,
            )
        finally:
            state.current_agent_turn_id = None
            state.current_agent_turn_seq = None
            _close_audio_spool(spool)
            state.current_agent_audio = AudioSpool(sample_rate or 24000)


def _mark_barge_in_sync(turn_id: str) -> None:
    with SessionLocal() as db:
        turn = db.get(Turn, turn_id)
        if turn is not None:
            turn.barge_in = True
            db.commit()


async def _mark_barge_in(state: CallState) -> None:
    turn_id = state.current_agent_turn_id
    if not turn_id:
        return
    async with state.db_lock:
        await db_run(_mark_barge_in_sync, turn_id)


def _accumulate_usage_sync(
    session_id: str,
    input_tokens: float | None,
    output_tokens: float | None,
    audio_in_s: float | None,
    audio_out_s: float | None,
) -> None:
    with SessionLocal() as db:
        session = db.get(Session, session_id)
        if session is None:
            return
        usage = dict(session.usage_cost or {})
        for key, value in (
            ("input_tokens", input_tokens),
            ("output_tokens", output_tokens),
            ("audio_in_s", audio_in_s),
            ("audio_out_s", audio_out_s),
        ):
            if value is not None:
                usage[key] = float(usage.get(key, 0) or 0) + value
        session.usage_cost = usage
        db.commit()


async def _accumulate_usage(state: CallState, event: Event) -> None:
    async with state.db_lock:
        await db_run(
            _accumulate_usage_sync,
            state.session_id,
            event.input_tokens,
            event.output_tokens,
            event.audio_in_s,
            event.audio_out_s,
        )


def _finalize_state_sync(
    session_id: str,
    status: str,
    error: str | None,
    settings: Any,
    pause_total_s: float,
    pause_count: int,
    pcm: Any,
    sample_rate: int,
    store: Any,
) -> None:
    audio_key = None
    audio_duration = None
    wav, duration = _audio_wav_and_duration(pcm, sample_rate)
    if wav:
        audio_key = f"audio/sessions/{session_id}/user.wav"
        store.put(audio_key, wav, "audio/wav")
        audio_duration = duration
    with SessionLocal() as db:
        session = db.get(Session, session_id)
        if session is None:
            return
        if audio_key is not None:
            session.user_audio_storage_key = audio_key
            session.user_audio_duration_s = audio_duration
        if session.status != "in_progress":
            # Аудио могло дописаться, пока сессию уже финализировали.
            db.commit()
            return
        rates = {}
        if settings is not None:
            try:
                rates = parse_cost_rates(settings)
            except Exception:
                rates = {}
        usage = dict(session.usage_cost or {})
        usage["cost"] = compute_cost(session.provider, usage, rates)
        usage["total_cost"] = round(float(usage["cost"]) + float(usage.get("verifier_cost") or 0), 6)
        session.usage_cost = usage
        session.pause_total_s = float(pause_total_s)
        session.pause_count = int(pause_count)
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


async def _finalize_state(state: CallState, status: str, error: str | None = None) -> None:
    if state.finalized:
        return
    state.finalized = True
    _close_pause_interval(state)
    coordinator = state.coordinator
    if coordinator is not None:
        try:
            await coordinator.release(state.link_id, state.session_id, ws_id=state.ws_id)
        except Exception:
            pass
    spool = state.user_pcm
    async with state.db_lock:
        try:
            await run_in_db_executor(
                _finalize_state_sync,
                state.session_id,
                status,
                error,
                state.settings,
                float(state.pause_total_s),
                int(state.pause_count),
                spool,
                state.user_sample_rate,
                state.store,
            )
        finally:
            _reset_user_spool(state, spool)


async def _release_state(state: CallState) -> None:
    coordinator = state.coordinator
    if coordinator is None:
        return
    try:
        await coordinator.release(state.link_id, state.session_id, ws_id=state.ws_id)
    except Exception:
        pass


async def _persist_partial_state(state: CallState) -> None:
    """Сохранить частичные данные при обрыве и удалить temp-файлы spool."""
    try:
        await _release_state(state)
        await _persist_user_audio(state)
        await _persist_pause_metrics(state)
    finally:
        _close_audio_spool(state.user_pcm)
        _close_audio_spool(state.current_agent_audio)


def _finalize_stale_session(session_id: str) -> None:
    """Совместимость: финализировать одну сессию без клиента (reaper helper).

    Старое имя используется тестами и внешним кодом. Реальная реализация
    (идемпотентная, с блокировкой строки) живёт в ``app.recovery``.
    """
    finalize_session(session_id)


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


def _find_in_progress_session(db, link_id: str) -> Session | None:
    return (
        db.query(Session)
        .filter(Session.link_id == link_id, Session.status == "in_progress")
        .order_by(Session.created_at.desc())
        .first()
    )


def _resolve_token_brief_sync(token: str) -> dict:
    with SessionLocal() as db:
        link = resolve_link(db, token)
        return {
            "id": link.id,
            "status": link.status,
            "consent_accepted_at": link.consent_accepted_at,
        }


def _prepare_call_sync(token: str, store: Any) -> PreparedCall:
    """Резолв ссылки, создание/возобновление сессии и сборка конфига — в потоке."""
    with SessionLocal() as db:
        link = resolve_link(db, token)
        if link.status in ("completed", "revoked", "expired"):
            raise _CallRejected(4409)
        existing = _find_in_progress_session(db, link.id)
        created = False
        if existing is None:
            if link.status != "opened":
                raise _CallRejected(4409)
            initial_config = _build_session_config(db, link, [])
            if initial_config.provider not in SUPPORTED_PROVIDERS:
                raise _CallRejected(
                    4001,
                    {"type": "error", "code": "provider_unavailable", "message": "Unsupported provider"},
                )
            session = Session(
                link_id=link.id,
                pipeline_id=link.pipeline_id,
                status="in_progress",
                provider=initial_config.provider,
                model_id=initial_config.model_id,
                voice=initial_config.voice,
                language=initial_config.language,
                config_snapshot=link.config_snapshot,
                started_at=_now(),
                usage_cost={},
            )
            db.add(session)
            link.status = "in_progress"
            try:
                db.commit()
            except IntegrityError:
                # Частичный уникальный индекс sessions(link_id) WHERE
                # status='in_progress' сработал из-за параллельного подключения:
                # перечитываем сессию-победителя и работаем с ней.
                db.rollback()
                link = resolve_link(db, token)
                existing = _find_in_progress_session(db, link.id)
                if existing is None:
                    raise _CallRejected(4409)
            else:
                db.refresh(session)
                created = True

        if created:
            current = session
            history: list[dict] = []
            config = initial_config
        else:
            current = existing
            history = _history_turns(db, current.id)
            config = _build_session_config(db, link, history)

        student_turns = (
            db.query(Turn)
            .filter(Turn.session_id == current.id, Turn.role == "student")
            .count()
        )
        user_wav, user_sample_rate = _load_user_audio_sync(db, current.id, store)
        return PreparedCall(
            link_id=link.id,
            session_id=current.id,
            provider=current.provider,
            started_at=current.started_at,
            pause_total_s=float(current.pause_total_s or 0.0),
            pause_count=int(current.pause_count or 0),
            student_turns=int(student_turns),
            history=history,
            config=config,
            resumed=not created,
            user_wav=user_wav,
            user_sample_rate=user_sample_rate,
        )


async def _handle_takeover(state: CallState) -> None:
    """Старый сокет вытеснен новым: сохранить частичные данные и закрыть 4009."""
    if state.replaced or state.finalized:
        return
    state.replaced = True
    state.stopped = True
    try:
        await _persist_user_audio(state)
        await _persist_pause_metrics(state)
    finally:
        _close_audio_spool(state.user_pcm)
        _close_audio_spool(state.current_agent_audio)
        try:
            await state.websocket.close(code=4009)
        except Exception:
            pass


async def _watch_takeover(coordinator: Any, state: CallState) -> None:
    try:
        taken = await coordinator.wait_for_takeover(state.link_id, state.ws_id)
    except asyncio.CancelledError:
        raise
    except Exception:
        return
    if taken:
        await _handle_takeover(state)


async def _stop_takeover_task(state: CallState) -> None:
    task = state.takeover_task
    if task is None:
        return
    if task.done():
        try:
            task.result()
        except Exception:
            pass
        return
    if state.replaced:
        # Watcher уже сохраняет аудио/паузы перед закрытием — даём закончить.
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=5.0)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        except Exception:
            pass
    else:
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass


async def _handle_backend_event(event: Event, state: CallState) -> None:
    if event.type == "ready":
        if not state.paused:
            await _send(state, {"type": "ready"})
    elif event.type == "user_speech_started":
        if state.user_speech_started_at is None:
            state.user_speech_started_at = _elapsed(state)
        await _send(state, {"type": "user_speech_started"})
    elif event.type == "user_transcript":
        final = bool(event.final)
        text = event.text or ""
        # Реплика фиксируется до отправки final-транскрипта клиенту: иначе
        # пришедший сразу после неё finish мог бы отфинализировать сессию
        # раньше, чем студенческая реплика окажется в БД (и проверка не
        # запланировалась бы).
        count = state.student_turns
        if final and text:
            count = await _add_student_turn(state, text)
        await _send(state, {"type": "user_transcript", "text": text, "final": final})
        if final and text and count >= state.max_turns:
            await _finalize_state(state, "completed")
            await _send(state, {"type": "finished", "session_id": state.session_id})
            await state.websocket.close(code=4002)
            state.stopped = True
    elif event.type == "agent_turn_start":
        seq = await _start_agent_turn(state)
        await _send(state, {"type": "agent_turn_start", "seq": seq})
    elif event.type == "agent_text":
        await _send(state, {"type": "agent_text", "text": event.text or "", "final": bool(event.final)})
        if event.final and (event.text or ""):
            if not state.current_agent_turn_id:
                await _start_agent_turn(state)
            await _update_current_agent_text(state, event.text or "")
    elif event.type == "agent_audio":
        if event.data:
            if not state.current_agent_turn_id:
                await _start_agent_turn(state)
            state.current_agent_audio.append(event.data)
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
        await _finish_agent_turn(state)
        await _send(state, {"type": "agent_turn_end", "seq": seq})
    elif event.type == "interrupted":
        await _send(state, {"type": "interrupted"})
        await _mark_barge_in(state)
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
        await _accumulate_usage(state, event)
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
    app_state = websocket.app.state
    if getattr(app_state, "shutting_down", False):
        try:
            await websocket.close(code=1012)
        except Exception:
            pass
        return

    coordinator = getattr(app_state, "coordinator", None)
    if coordinator is None:  # pragma: no cover - create_app всегда задаёт coordinator
        from app.session_coordinator import InProcessCoordinator

        coordinator = InProcessCoordinator()
        app_state.coordinator = coordinator

    state: CallState | None = None
    event_task: asyncio.Task | None = None
    duration_task: asyncio.Task | None = None
    try:
        try:
            brief = await db_run(_resolve_token_brief_sync, token)
        except ApiError as exc:
            code = 4401 if exc.code in ("link_invalid", "unauthorized") else 4409
            await websocket.close(code=code)
            return

        if brief["consent_accepted_at"] is None:
            await websocket.send_json(
                {"type": "error", "code": "consent_required", "message": "Consent required"}
            )
            await websocket.close(code=4401)
            return

        # Ждём start без открытой DB-сессии (соединение пула не удерживается).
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

        try:
            prepared = await db_run(_prepare_call_sync, token, app_state.object_store)
        except _CallRejected as exc:
            if exc.error is not None:
                try:
                    await websocket.send_json(exc.error)
                except Exception:
                    pass
            await websocket.close(code=exc.close_code)
            return
        except ApiError as exc:
            code = 4401 if exc.code in ("link_invalid", "unauthorized") else 4409
            await websocket.close(code=code)
            return

        # Resume: ранее сохранённый WAV переносим в дисковый spool, чтобы
        # продолжать ту же запись без накопления PCM в RAM.
        user_spool = AudioSpool(prepared.user_sample_rate or 16000)
        try:
            if prepared.user_wav:
                await run_in_db_executor(
                    user_spool.load_wav_bytes,
                    prepared.user_wav,
                    prepared.user_sample_rate,
                )
        except BaseException:
            user_spool.close()
            raise

        ws_id = str(uuid.uuid4())
        result = await coordinator.acquire(prepared.link_id, prepared.session_id, ws_id)
        if result.status == "conflict":
            user_spool.close()
            await websocket.send_json(
                {"type": "error", "code": "already_active", "message": "Call is already active"}
            )
            await websocket.close(code=4009)
            return

        config = prepared.config
        state = CallState(
            session_id=prepared.session_id,
            link_id=prepared.link_id,
            store=app_state.object_store,
            max_turns=config.max_turns,
            websocket=websocket,
            settings=getattr(app_state, "settings", None),
            started_at=prepared.started_at,
            pause_total_s=prepared.pause_total_s,
            pause_count=prepared.pause_count,
            student_turns=prepared.student_turns,
            grace_seconds=float(getattr(app_state, "grace_seconds", 60.0)),
            user_pcm=user_spool,
            user_sample_rate=prepared.user_sample_rate,
            ws_id=ws_id,
            coordinator=coordinator,
        )
        coordinator.register_socket(ws_id, websocket)

        log_event("session.started", session_id=state.session_id, provider=prepared.provider)

        await websocket.send_json(
            {"type": "session_created", "session_id": state.session_id, "resumed": prepared.resumed}
        )
        if prepared.history:
            await websocket.send_json(
                {"type": "history", "session_id": state.session_id, "turns": prepared.history}
            )

        state.takeover_task = asyncio.create_task(_watch_takeover(coordinator, state))

        factory = app_state.voice_backend_factory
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
        if prepared.started_at is not None:
            elapsed = max(0.0, (_now() - prepared.started_at).total_seconds())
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
                        state.user_pcm.append(chunk)
                        await state.backend.send_audio(chunk)
                elif mtype == "text":
                    if state.paused:
                        continue
                    text = message.get("text") or ""
                    if not text:
                        continue
                    count = await _add_student_turn(state, text, from_speech=False)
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
                        await _mark_barge_in(state)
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
                    await _mark_barge_in(state)
                elif mtype == "finish":
                    await _finalize_state(state, "completed")
                    await _send(state, {"type": "finished", "session_id": state.session_id})
                    await websocket.close(code=1000)
                    break
                else:
                    await _send(state, {"type": "error", "code": "validation_error", "message": "Unknown message type"})
        except WebSocketDisconnect:
            if not state.finalized and not state.replaced:
                state.stopped = True
                # Сеть/страница могут пропасть: сохраняем частичные данные и
                # освобождаем активную ссылку. Сессия остаётся in_progress до
                # конца max_duration_s + grace — её позже финализирует reaper.
                # Shield: отмена задачи (TestClient / graceful shutdown) не
                # должна прерывать сохранение уже полученного аудио.
                with anyio.CancelScope(shield=True):
                    await _persist_partial_state(state)
        except asyncio.CancelledError:
            # Задачу могли отменить раньше, чем обработан websocket.disconnect
            # (так делает TestClient). Частичные данные всё равно сохраняем.
            if not state.finalized and not state.replaced:
                state.stopped = True
                with anyio.CancelScope(shield=True):
                    await _persist_partial_state(state)
            raise
        finally:
            if duration_task is not None:
                duration_task.cancel()
                try:
                    await duration_task
                except (asyncio.CancelledError, Exception):
                    pass
            if event_task is not None:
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
        if state is not None:
            try:
                await _stop_takeover_task(state)
                await _release_state(state)
                try:
                    coordinator.unregister_socket(state.ws_id)
                except Exception:
                    pass
            finally:
                # Удаляем temp-файлы spool даже при отмене/исключении выше.
                _close_audio_spool(state.user_pcm)
                _close_audio_spool(state.current_agent_audio)
