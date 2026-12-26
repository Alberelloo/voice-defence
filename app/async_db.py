"""Асинхронные обёртки над синхронными DB-операциями.

Каждая операция получает сессию на время одного синхронного вызова в
worker-потоке и гарантированно закрывает её. Сессия никогда не удерживается
через ``await``.

Для DB/файловой работы используется собственный ленивый
``ThreadPoolExecutor`` (``get_db_executor()`` / ``DB_EXECUTOR``), а не
дефолтный executor event loop'а: иначе DB-операции конкурируют за потоки с
синхронными endpoint'ами Starlette (в т.ч. с health-check'ами).
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Any, TypeVar

from sqlalchemy import select

from app.config import get_settings
from app.db import SessionLocal

_T = TypeVar("_T")
_DEFAULT_DB_EXECUTOR_MAX_WORKERS = 64

_db_executor: ThreadPoolExecutor | None = None
_db_executor_lock = threading.Lock()


def _db_executor_max_workers() -> int:
    try:
        value = int(
            getattr(
                get_settings(),
                "db_executor_max_workers",
                _DEFAULT_DB_EXECUTOR_MAX_WORKERS,
            )
        )
    except Exception:  # pragma: no cover - зависит от конфигурации
        value = _DEFAULT_DB_EXECUTOR_MAX_WORKERS
    return max(1, value)


def get_db_executor() -> ThreadPoolExecutor:
    """Лениво создать/вернуть выделенный executor для DB и файловой работы."""
    global _db_executor
    # Позволяем тестам подменить executor модульным атрибутом DB_EXECUTOR.
    override = globals().get("DB_EXECUTOR")
    if override is not None:
        return override
    if _db_executor is None:
        with _db_executor_lock:
            if _db_executor is None:
                _db_executor = ThreadPoolExecutor(
                    max_workers=_db_executor_max_workers(),
                    thread_name_prefix="vd-db",
                )
    return _db_executor


def __getattr__(name: str) -> Any:
    """Ленивый доступ к ``DB_EXECUTOR`` как к модульному атрибуту."""
    if name == "DB_EXECUTOR":
        return get_db_executor()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


async def run_in_db_executor(
    fn: Callable[..., _T], *args: Any, **kwargs: Any
) -> _T:
    """Выполнить синхронную ``fn`` в выделенном DB-экзекьюторе.

    Используется не только для БД, но и для WAV-кодирования / ``store.put``
    в WebSocket-обработчике, чтобы не занимать дефолтный executor.
    """
    loop = asyncio.get_running_loop()
    if kwargs:
        return await loop.run_in_executor(
            get_db_executor(), partial(fn, *args, **kwargs)
        )
    return await loop.run_in_executor(get_db_executor(), fn, *args)


async def db_run(fn: Callable[..., _T], *args: Any, **kwargs: Any) -> _T:
    """Исполнить синхронную ``fn`` в потоке.

    ``fn`` сама открывает и закрывает ``SessionLocal``.
    """
    loop = asyncio.get_running_loop()
    if kwargs:
        return await loop.run_in_executor(
            get_db_executor(), partial(fn, *args, **kwargs)
        )
    return await loop.run_in_executor(get_db_executor(), fn, *args)


async def db_query_one(model: type[Any], **filters: Any) -> Any:
    """Вернуть первую строку ``model`` по фильтрам или ``None``."""

    def _run() -> Any:
        with SessionLocal() as db:
            try:
                stmt = select(model).filter_by(**filters)
                return db.execute(stmt).scalars().first()
            finally:
                db.close()

    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(get_db_executor(), _run)


async def db_query_all(model: type[Any], **filters: Any) -> list[Any]:
    """Вернуть список строк ``model`` по фильтрам."""

    def _run() -> list[Any]:
        with SessionLocal() as db:
            try:
                stmt = select(model).filter_by(**filters)
                return list(db.execute(stmt).scalars().all())
            finally:
                db.close()

    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(get_db_executor(), _run)


async def db_commit(mutator: Callable[..., _T], *args: Any, **kwargs: Any) -> _T:
    """Выполнить ``mutator(db, ...)`` в потоке и зафиксировать изменения.

    При исключении транзакция откатывается, исключение пробрасывается.
    Возвращается результат ``mutator``.
    """

    def _run() -> _T:
        with SessionLocal() as db:
            # После commit сессия закрывается, поэтому не даём ORM «забывать»
            # загруженные поля: результат mutator должен оставаться читаемым.
            db.expire_on_commit = False
            try:
                result = mutator(db, *args, **kwargs)
                db.commit()
                return result
            except Exception:
                db.rollback()
                raise
            finally:
                db.close()

    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(get_db_executor(), _run)
