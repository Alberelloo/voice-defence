"""Асинхронные обёртки над синхронными DB-операциями.

Каждая операция получает сессию на время одного синхронного вызова в
worker-потоке и гарантированно закрывает её. Сессия никогда не удерживается
через ``await``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any, TypeVar

from sqlalchemy import select

from app.db import SessionLocal

_T = TypeVar("_T")


async def db_run(fn: Callable[..., _T], *args: Any, **kwargs: Any) -> _T:
    """Исполнить синхронную ``fn`` в потоке.

    ``fn`` сама открывает и закрывает ``SessionLocal``.
    """
    return await asyncio.to_thread(fn, *args, **kwargs)


async def db_query_one(model: type[Any], **filters: Any) -> Any:
    """Вернуть первую строку ``model`` по фильтрам или ``None``."""

    def _run() -> Any:
        with SessionLocal() as db:
            try:
                stmt = select(model).filter_by(**filters)
                return db.execute(stmt).scalars().first()
            finally:
                db.close()

    return await asyncio.to_thread(_run)


async def db_query_all(model: type[Any], **filters: Any) -> list[Any]:
    """Вернуть список строк ``model`` по фильтрам."""

    def _run() -> list[Any]:
        with SessionLocal() as db:
            try:
                stmt = select(model).filter_by(**filters)
                return list(db.execute(stmt).scalars().all())
            finally:
                db.close()

    return await asyncio.to_thread(_run)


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

    return await asyncio.to_thread(_run)
