"""Координация активных WebSocket-ссылок.

Абстракция ``SessionCoordinator`` хранит «какая ссылка в каком сокете активна»
и разрешает конфликтующие подключения:

- ``InProcessCoordinator`` — состояние в памяти одного процесса (dict + asyncio.Lock).
  Используется по умолчанию. Модульные глобалы ACTIVE_SESSIONS/ACTIVE_LINKS/
  ACTIVE_STATES больше не нужны — их роль играет этот класс.
- ``PostgresCoordinator`` — состояние в таблице ``active_links`` (модель
  ``ActiveLink``), атомарный ``SELECT ... FOR UPDATE`` + ``INSERT ... ON CONFLICT
  (link_id) DO UPDATE``,
  ``DELETE`` при release и ``LISTEN/NOTIFY`` на канале ``voice_link:<link_id>``
  для перехвата старого сокета в другом процессе.

Семантика ``acquire(link_id, session_id, ws_id)``:

- ``AcquireResult.status == "ok"`` — сокет стал владельцем ссылки (или уже был им);
- ``"conflict"`` — ссылка занята другим сокетом с *другой* сессией
  (``Session.id``); новый сокет не должен продолжать работу;
- ``"taken_over"`` — прежний владелец с той же сессией вытеснен: строка/запись
  переведена на новый ``ws_id``, старый сокет получает сигнал закрыться (через
  ``wait_for_takeover``). Новый сокет продолжает ту же сессию (resumed=True).

Все методы, работающие с состоянием, асинхронные. Блокирующие DB-вызовы
Postgres-бэкенда выполняются в threadpool (``asyncio.to_thread``), соединения
короткоживущие.

``release(link_id, session_id)`` по спеке не знает ``ws_id``. Чтобы старый сокет
после перехвата своим ``finally`` не удалил запись нового владельца, реализация
принимает необязательный ``ws_id``: если он передан, запись удаляется только при
совпадении владельца. WebSocket-обработчик всегда передаёт ``ws_id``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import queue
import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal

from app.config import get_settings
from app.db import SessionLocal

logger = logging.getLogger("voice_defence")

ACQUIRE_OK = "ok"
ACQUIRE_CONFLICT = "conflict"
ACQUIRE_TAKEN_OVER = "taken_over"
_COORDINATOR_CHANNEL_PREFIX = "voice_link:"


@dataclass(frozen=True)
class AcquireResult:
    """Результат ``acquire``. Различает ok / conflict / taken_over."""

    status: Literal["ok", "conflict", "taken_over"] = ACQUIRE_OK
    previous_ws_id: str | None = None
    previous_session_id: str | None = None

    OK = ACQUIRE_OK
    CONFLICT = ACQUIRE_CONFLICT
    TAKEN_OVER = ACQUIRE_TAKEN_OVER

    @property
    def outcome(self) -> str:
        return self.status

    @property
    def ok(self) -> bool:
        return self.status == ACQUIRE_OK

    @property
    def conflict(self) -> bool:
        return self.status == ACQUIRE_CONFLICT

    @property
    def taken_over(self) -> bool:
        return self.status == ACQUIRE_TAKEN_OVER


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class SessionCoordinator(ABC):
    """Интерфейс координатора активных ссылок + реестр сокетов для shutdown."""

    def __init__(self) -> None:
        # ws_id -> websocket (для graceful shutdown: закрыть активные сокеты).
        self._sockets: dict[str, Any] = {}

    # --- контракт ---------------------------------------------------------
    @abstractmethod
    async def acquire(self, link_id: str, session_id: str, ws_id: str) -> AcquireResult:
        ...

    @abstractmethod
    async def release(
        self, link_id: str, session_id: str, ws_id: str | None = None
    ) -> None:
        ...

    @abstractmethod
    async def active_session(self, link_id: str) -> str | None:
        ...

    @abstractmethod
    async def takeover(self, link_id: str, session_id: str) -> None:
        ...

    @abstractmethod
    async def wait_for_takeover(self, link_id: str, ws_id: str) -> bool:
        """Ждать, пока этот ``ws_id`` вытеснят.

        Возвращает ``True``, если сокет перехвачен (его нужно закрыть с 4009),
        ``False`` — если запись снята/освобождена без перехвата.
        """
        ...

    # --- жизненный цикл ----------------------------------------------------
    async def start(self) -> None:
        """Запустить фоновые задачи (для Postgres — LISTEN-соединение)."""
        return None

    async def aclose(self) -> None:
        """Освободить фоновые ресурсы координатора."""
        return None

    # --- реестр сокетов для graceful shutdown ------------------------------
    def register_socket(self, ws_id: str, websocket: Any) -> None:
        self._sockets[ws_id] = websocket

    def unregister_socket(self, ws_id: str) -> None:
        self._sockets.pop(ws_id, None)

    def active_socket_count(self) -> int:
        return len(self._sockets)

    async def close_active_sockets(self, code: int = 1012) -> int:
        """Закрыть все активные WebSocket-соединения (штатный disconnect-путь)."""
        sockets = list(self._sockets.values())
        closed = 0
        for websocket in sockets:
            try:
                await asyncio.wait_for(websocket.close(code=code), timeout=2.0)
                closed += 1
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.debug("session_coordinator.close_socket_failed", exc_info=True)
        return closed

    async def wait_until_idle(self, timeout: float = 15.0) -> bool:
        """Дождаться, пока обработчики закрытых сокетов завершат disconnect-путь."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, float(timeout))
        while self._sockets:
            if loop.time() >= deadline:
                return False
            await asyncio.sleep(0.05)
        return True


@dataclass
class _InProcessEntry:
    session_id: str
    ws_id: str


class InProcessCoordinator(SessionCoordinator):
    """Координатор для одного процесса: dict/set под asyncio.Lock."""

    def __init__(self) -> None:
        super().__init__()
        self._lock = asyncio.Lock()
        self._entries: dict[str, _InProcessEntry] = {}
        self._events: dict[tuple[str, str], asyncio.Event] = {}
        self._taken_over: set[tuple[str, str]] = set()

    async def acquire(self, link_id: str, session_id: str, ws_id: str) -> AcquireResult:
        async with self._lock:
            entry = self._entries.get(link_id)
            if entry is None:
                self._entries[link_id] = _InProcessEntry(session_id=session_id, ws_id=ws_id)
                self._events[(link_id, ws_id)] = asyncio.Event()
                self._taken_over.discard((link_id, ws_id))
                return AcquireResult(ACQUIRE_OK)

            if entry.ws_id == ws_id:
                # Повторный acquire тем же сокетом — идемпотентно.
                entry.session_id = session_id
                return AcquireResult(ACQUIRE_OK)

            if entry.session_id != session_id:
                # Другая активная сессия на ссылке — не перехватываем.
                return AcquireResult(
                    ACQUIRE_CONFLICT,
                    previous_ws_id=entry.ws_id,
                    previous_session_id=entry.session_id,
                )

            # Та же сессия, другой сокет: новый владелец вытесняет старый.
            old_key = (link_id, entry.ws_id)
            self._taken_over.add(old_key)
            old_event = self._events.setdefault(old_key, asyncio.Event())
            old_event.set()
            self._entries[link_id] = _InProcessEntry(session_id=session_id, ws_id=ws_id)
            self._events[(link_id, ws_id)] = asyncio.Event()
            self._taken_over.discard((link_id, ws_id))
            return AcquireResult(
                ACQUIRE_TAKEN_OVER,
                previous_ws_id=entry.ws_id,
                previous_session_id=entry.session_id,
            )

    async def release(
        self, link_id: str, session_id: str, ws_id: str | None = None
    ) -> None:
        async with self._lock:
            entry = self._entries.get(link_id)
            if entry is None:
                return
            if ws_id is not None:
                if entry.ws_id != ws_id:
                    return
            elif entry.session_id != session_id:
                return
            del self._entries[link_id]
            key = (link_id, entry.ws_id)
            self._taken_over.discard(key)
            event = self._events.pop(key, None)
            if event is not None:
                event.set()

    async def active_session(self, link_id: str) -> str | None:
        async with self._lock:
            entry = self._entries.get(link_id)
            return entry.session_id if entry is not None else None

    async def takeover(self, link_id: str, session_id: str) -> None:
        async with self._lock:
            entry = self._entries.get(link_id)
            if entry is None or entry.session_id != session_id:
                return
            key = (link_id, entry.ws_id)
            self._taken_over.add(key)
            event = self._events.get(key)
            if event is not None:
                event.set()

    async def wait_for_takeover(self, link_id: str, ws_id: str) -> bool:
        key = (link_id, ws_id)
        async with self._lock:
            if key in self._taken_over:
                self._taken_over.discard(key)
                self._events.pop(key, None)
                return True
            event = self._events.get(key)
            if event is None:
                entry = self._entries.get(link_id)
                # Сокет уже не текущий владелец — считаем перехваченным.
                return entry is not None and entry.ws_id != ws_id
        await event.wait()
        async with self._lock:
            taken = key in self._taken_over
            self._taken_over.discard(key)
            self._events.pop(key, None)
            return taken

    async def aclose(self) -> None:
        async with self._lock:
            for event in self._events.values():
                event.set()
            self._events.clear()
            self._entries.clear()
            self._taken_over.clear()


class PostgresCoordinator(SessionCoordinator):
    """Координатор для нескольких процессов на таблице ``active_links``.

    * ``acquire`` — в одной транзакции: ``SELECT ... FOR UPDATE`` /
      ``INSERT ... ON CONFLICT (link_id) DO NOTHING`` (гонка первых подключений)
      и ``INSERT ... ON CONFLICT (link_id) DO UPDATE``; строки, которые заняты
      другой сессией, не перезаписываются (``conflict``). При перехвате в той
      же транзакции выполняется ``pg_notify('voice_link:<link_id>', ...)``.
    * ``release`` — ``DELETE`` по link_id/session_id (+ ws_id для безопасного
      ``finally`` старого сокета).
    * LISTEN — одно выделенное синхронное соединение psycopg в отдельном
      daemon-потоке на процесс (так работает и на Windows/ProactorEventLoop).
      Поток читает NOTIFY и перебрасывает их в event loop через
      ``call_soon_threadsafe``. Каналы ``voice_link:<link_id>``
      добавляются/убираются по мере появления watcher'ов. Payload NOTIFY:
      ``{"event": "takeover", "ws_id": <новый>, ...}``.
    * Дополнительно watcher раз в ``poll_interval`` сверяет ``active_links`` с БД
      (страховка на случай реконнекта LISTEN-соединения). Это не отменяет
      LISTEN/NOTIFY: при живом listener перехват приходит мгновенно.

    Соединения для acquire/release/poll — короткоживущие, в threadpool.
    """

    def __init__(self, settings: Any = None, *, poll_interval: float = 1.0) -> None:
        super().__init__()
        self._settings = settings
        self._poll_interval = max(0.05, float(poll_interval))
        self._waiters: dict[tuple[str, str], asyncio.Event] = {}
        self._takeover_flags: set[tuple[str, str]] = set()
        self._listen_counts: dict[str, int] = {}
        # Всё ниже используется из потока-listener'а: обычные потокобезопасные примитивы.
        self._channel_lock = threading.Lock()
        self._cmd_queue: queue.Queue = queue.Queue()
        self._listener_thread: threading.Thread | None = None
        self._listener_stop = threading.Event()
        self._loop: asyncio.AbstractEventLoop | None = None

    # --- инфраструктура ----------------------------------------------------
    def _resolved_settings(self):
        return self._settings if self._settings is not None else get_settings()

    def _dsn(self) -> str:
        from sqlalchemy.engine import make_url

        settings = self._resolved_settings()
        url = make_url(settings.database_url)
        # psycopg не понимает диалектный префикс "+psycopg".
        return url.set(drivername="postgresql").render_as_string(hide_password=False)

    @staticmethod
    def _table() -> str:
        from app.models import ActiveLink

        return ActiveLink.__tablename__

    @staticmethod
    def _channel(link_id: str) -> str:
        return f"{_COORDINATOR_CHANNEL_PREFIX}{link_id}"

    # --- acquire/release ---------------------------------------------------
    def _acquire_db(
        self, link_id: str, session_id: str, ws_id: str
    ) -> AcquireResult:
        from sqlalchemy import text

        table = self._table()
        select_sql = text(
            f"SELECT session_id::text AS session_id, ws_id::text AS ws_id "
            f"FROM {table} WHERE link_id = CAST(:link_id AS uuid) FOR UPDATE"
        )
        insert_sql = text(
            f"INSERT INTO {table} (link_id, session_id, ws_id, updated_at) "
            "VALUES (CAST(:link_id AS uuid), CAST(:session_id AS uuid), "
            "CAST(:ws_id AS uuid), now()) "
            "ON CONFLICT (link_id) DO NOTHING RETURNING link_id"
        )
        update_sql = text(
            f"UPDATE {table} SET session_id = CAST(:session_id AS uuid), "
            "ws_id = CAST(:ws_id AS uuid), updated_at = now() "
            "WHERE link_id = CAST(:link_id AS uuid)"
        )
        params = {"link_id": link_id, "session_id": session_id, "ws_id": ws_id}
        with SessionLocal() as db:
            row = db.execute(select_sql, {"link_id": link_id}).mappings().first()
            if row is None:
                inserted = db.execute(insert_sql, params).first()
                if inserted is not None:
                    db.commit()
                    return AcquireResult(ACQUIRE_OK)
                # Гонка первых подключений: строку только что вставил другой
                # процесс. Начинаем новый снимок и блокируем существующую строку.
                db.rollback()
                row = db.execute(select_sql, {"link_id": link_id}).mappings().first()
                if row is None:
                    db.rollback()
                    return AcquireResult(ACQUIRE_CONFLICT)
            prev_ws = row["ws_id"]
            prev_session = row["session_id"]
            if prev_ws == ws_id:
                db.execute(update_sql, params)
                db.commit()
                return AcquireResult(ACQUIRE_OK)
            if prev_session != session_id:
                # Ссылка занята другой активной сессией — не перезаписываем.
                db.rollback()
                return AcquireResult(ACQUIRE_CONFLICT)
            # Перехват: прежний владелец (prev_ws) должен закрыть свой сокет.
            db.execute(update_sql, params)
            payload = json.dumps(
                {
                    "event": "takeover",
                    "link_id": link_id,
                    "session_id": session_id,
                    "ws_id": ws_id,
                    "ts": _utc_now().isoformat(),
                }
            )
            db.execute(
                text("SELECT pg_notify(:channel, :payload)"),
                {"channel": self._channel(link_id), "payload": payload},
            )
            db.commit()
            return AcquireResult(
                ACQUIRE_TAKEN_OVER,
                previous_ws_id=prev_ws,
                previous_session_id=prev_session,
            )

    def _release_db(
        self, link_id: str, session_id: str, ws_id: str | None
    ) -> None:
        from sqlalchemy import text

        table = self._table()
        if ws_id is not None:
            sql = text(
                f"DELETE FROM {table} WHERE link_id = CAST(:link_id AS uuid) "
                "AND session_id = CAST(:session_id AS uuid) "
                "AND ws_id = CAST(:ws_id AS uuid)"
            )
            params = {
                "link_id": link_id,
                "session_id": session_id,
                "ws_id": ws_id,
            }
        else:
            sql = text(
                f"DELETE FROM {table} WHERE link_id = CAST(:link_id AS uuid) "
                "AND session_id = CAST(:session_id AS uuid)"
            )
            params = {"link_id": link_id, "session_id": session_id}
        with SessionLocal() as db:
            db.execute(sql, params)
            db.commit()

    async def acquire(self, link_id: str, session_id: str, ws_id: str) -> AcquireResult:
        result = await asyncio.to_thread(self._acquire_db, link_id, session_id, ws_id)
        if result.status == ACQUIRE_TAKEN_OVER:
            # Мгновенный локальный сигнал (LISTEN придёт из БД тоже, но с задержкой).
            self._wake_local(link_id, ws_id)
        return result

    async def release(
        self, link_id: str, session_id: str, ws_id: str | None = None
    ) -> None:
        await asyncio.to_thread(self._release_db, link_id, session_id, ws_id)

    def _active_session_db(self, link_id: str) -> str | None:
        from sqlalchemy import text

        table = self._table()
        with SessionLocal() as db:
            row = db.execute(
                text(
                    f"SELECT session_id::text FROM {table} "
                    "WHERE link_id = CAST(:link_id AS uuid)"
                ),
                {"link_id": link_id},
            ).first()
            return row[0] if row is not None else None

    async def active_session(self, link_id: str) -> str | None:
        try:
            return await asyncio.to_thread(self._active_session_db, link_id)
        except Exception:
            logger.debug("session_coordinator.active_session_failed", exc_info=True)
            return None

    def _poll_owner(self, link_id: str) -> tuple[bool, str | None]:
        from sqlalchemy import text

        table = self._table()
        try:
            with SessionLocal() as db:
                row = db.execute(
                    text(
                        f"SELECT ws_id::text FROM {table} "
                        "WHERE link_id = CAST(:link_id AS uuid)"
                    ),
                    {"link_id": link_id},
                ).first()
            return True, (row[0] if row is not None else None)
        except Exception:
            logger.debug("session_coordinator.poll_owner_failed", exc_info=True)
            return False, None

    def _notify_db(self, link_id: str, session_id: str) -> None:
        from sqlalchemy import text

        payload = json.dumps(
            {
                "event": "takeover",
                "link_id": link_id,
                "session_id": session_id,
                "ws_id": None,
                "ts": _utc_now().isoformat(),
            }
        )
        with SessionLocal() as db:
            db.execute(
                text("SELECT pg_notify(:channel, :payload)"),
                {"channel": self._channel(link_id), "payload": payload},
            )
            db.commit()

    async def takeover(self, link_id: str, session_id: str) -> None:
        await asyncio.to_thread(self._notify_db, link_id, session_id)
        self._wake_local(link_id, None)

    # --- LISTEN/NOTIFY -----------------------------------------------------
    def _wake_local(self, link_id: str, new_ws_id: str | None) -> None:
        for (waiter_link, waiter_ws), event in list(self._waiters.items()):
            if waiter_link != link_id:
                continue
            if new_ws_id is not None and waiter_ws == new_ws_id:
                continue
            self._takeover_flags.add((waiter_link, waiter_ws))
            event.set()

    def _dispatch_notify(self, channel: str, payload: str) -> None:
        if not channel.startswith(_COORDINATOR_CHANNEL_PREFIX):
            return
        link_id = channel[len(_COORDINATOR_CHANNEL_PREFIX):]
        new_ws_id: str | None = None
        try:
            data = json.loads(payload or "{}")
            if isinstance(data, dict):
                value = data.get("ws_id")
                new_ws_id = str(value) if value else None
        except Exception:
            new_ws_id = None
        self._wake_local(link_id, new_ws_id)

    def _ensure_listener(self) -> None:
        """Запустить поток LISTEN/NOTIFY (idempotent)."""
        if self._listener_thread is not None and self._listener_thread.is_alive():
            return
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:  # pragma: no cover - start() зовётся из event loop
            self._loop = None
            return
        self._listener_stop = threading.Event()
        self._listener_thread = threading.Thread(
            target=self._listener_main,
            name="session-coordinator-listener",
            daemon=True,
        )
        self._listener_thread.start()

    def _listener_main(self) -> None:  # pragma: no cover - требует PostgreSQL
        """Потоковый LISTEN.

        psycopg.AsyncConnection не работает на Windows ProactorEventLoop, поэтому
        используется синхронное соединение в отдельном потоке; уведомления
        пробрасываются в event loop через ``call_soon_threadsafe``.
        """
        import psycopg
        from psycopg import sql as pgsql

        stop_event = self._listener_stop
        while not stop_event.is_set():
            try:
                conn = psycopg.connect(
                    self._dsn(), autocommit=True, connect_timeout=5
                )
            except Exception:
                logger.warning(
                    "session_coordinator.listener_connect_failed", exc_info=True
                )
                stop_event.wait(1.0)
                continue
            try:
                # После (пере)подключения восстанавливаем LISTEN по текущим счётчикам.
                with self._channel_lock:
                    channels = list(self._listen_counts.keys())
                for channel in channels:
                    try:
                        conn.execute(
                            pgsql.SQL("LISTEN {}").format(pgsql.Identifier(channel))
                        )
                    except Exception:
                        logger.warning(
                            "session_coordinator.listen_failed channel=%s", channel
                        )

                while not stop_event.is_set():
                    # Применяем накопленные LISTEN/UNLISTEN.
                    while True:
                        try:
                            op, channel = self._cmd_queue.get_nowait()
                        except queue.Empty:
                            break
                        try:
                            if op == "LISTEN":
                                statement = pgsql.SQL("LISTEN {}").format(
                                    pgsql.Identifier(channel)
                                )
                            else:
                                statement = pgsql.SQL("UNLISTEN {}").format(
                                    pgsql.Identifier(channel)
                                )
                            conn.execute(statement)
                        except Exception:
                            logger.warning(
                                "session_coordinator.listen_command_failed op=%s channel=%s",
                                op,
                                channel,
                            )

                    # Синхронный генератор ждёт уведомления не дольше timeout,
                    # затем отдаёт управление для обработки команд/остановки.
                    try:
                        for notify in conn.notifies(timeout=0.2):
                            loop = self._loop
                            if loop is not None:
                                try:
                                    loop.call_soon_threadsafe(
                                        self._dispatch_notify,
                                        notify.channel,
                                        notify.payload,
                                    )
                                except RuntimeError:
                                    pass
                    except Exception:
                        logger.warning(
                            "session_coordinator.listener_read_failed", exc_info=True
                        )
                        break
            finally:
                try:
                    conn.close()
                except Exception:
                    pass
            if not stop_event.is_set():
                stop_event.wait(0.5)

    def _retain_channel(self, link_id: str) -> None:
        channel = self._channel(link_id)
        with self._channel_lock:
            count = self._listen_counts.get(channel, 0) + 1
            self._listen_counts[channel] = count
            if count == 1:
                self._cmd_queue.put(("LISTEN", channel))

    def _release_channel(self, link_id: str) -> None:
        channel = self._channel(link_id)
        with self._channel_lock:
            count = self._listen_counts.get(channel, 0)
            if count <= 1:
                self._listen_counts.pop(channel, None)
                if count >= 1:
                    self._cmd_queue.put(("UNLISTEN", channel))
            else:
                self._listen_counts[channel] = count - 1

    async def wait_for_takeover(self, link_id: str, ws_id: str) -> bool:
        key = (link_id, ws_id)
        event = asyncio.Event()
        self._waiters[key] = event
        try:
            self._ensure_listener()
            self._retain_channel(link_id)
            try:
                while True:
                    if key in self._takeover_flags:
                        return True
                    try:
                        await asyncio.wait_for(
                            event.wait(), timeout=self._poll_interval
                        )
                    except asyncio.TimeoutError:
                        known, current = await asyncio.to_thread(
                            self._poll_owner, link_id
                        )
                        if not known:
                            continue
                        if current is None:
                            return False
                        if current != ws_id:
                            self._takeover_flags.add(key)
                            return True
                        continue
                    return key in self._takeover_flags
            finally:
                self._release_channel(link_id)
        finally:
            self._waiters.pop(key, None)
            self._takeover_flags.discard(key)

    async def start(self) -> None:
        self._ensure_listener()

    async def aclose(self) -> None:
        self._listener_stop.set()
        thread = self._listener_thread
        self._listener_thread = None
        if thread is not None and thread.is_alive():
            try:
                await asyncio.to_thread(thread.join, 6.0)
            except Exception:
                pass
        for event in list(self._waiters.values()):
            event.set()
        self._waiters.clear()
        self._takeover_flags.clear()
        with self._channel_lock:
            self._listen_counts.clear()
        while True:
            try:
                self._cmd_queue.get_nowait()
            except queue.Empty:
                break
        self._loop = None
        await super().aclose()


def build_coordinator(settings: Any = None) -> SessionCoordinator:
    """Создать координатор по ``SESSION_COORDINATOR_BACKEND`` (in_process|postgres)."""
    if settings is None:
        settings = get_settings()
    backend = str(
        getattr(settings, "session_coordinator_backend", "in_process") or "in_process"
    ).strip().lower()
    if backend == "postgres":
        return PostgresCoordinator(settings=settings)
    if backend not in ("in_process", "inprocess", "memory", "local"):
        logger.warning(
            "session_coordinator.unknown_backend backend=%s; fallback=in_process",
            backend,
        )
    return InProcessCoordinator()


# Псевдонимы для удобства импорта.
make_coordinator = build_coordinator
create_coordinator = build_coordinator

__all__ = [
    "ACQUIRE_OK",
    "ACQUIRE_CONFLICT",
    "ACQUIRE_TAKEN_OVER",
    "AcquireResult",
    "SessionCoordinator",
    "InProcessCoordinator",
    "PostgresCoordinator",
    "build_coordinator",
    "make_coordinator",
    "create_coordinator",
]
