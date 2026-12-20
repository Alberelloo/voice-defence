from __future__ import annotations

import json
from typing import Protocol


class RealtimeTransport(Protocol):
    async def connect(self, url: str, headers: dict) -> None: ...

    async def send_json(self, payload: dict) -> None: ...

    async def recv_json(self) -> dict: ...

    async def close(self) -> None: ...


class WebSocketTransport:
    """WebSocket-транспорт провайдера (по умолчанию — Yandex Realtime)."""

    def __init__(self) -> None:
        self._conn = None

    async def connect(self, url: str, headers: dict) -> None:
        from websockets.asyncio.client import connect

        self._conn = await connect(url, additional_headers=headers)

    async def send_json(self, payload: dict) -> None:
        if self._conn is None:
            raise RuntimeError("Transport is not connected")
        await self._conn.send(json.dumps(payload))

    async def recv_json(self) -> dict:
        if self._conn is None:
            raise RuntimeError("Transport is not connected")
        raw = await self._conn.recv()
        return json.loads(raw)

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None
