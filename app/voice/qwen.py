from __future__ import annotations

from urllib.parse import quote

from app.voice.base import Event, SessionConfig
from app.voice.transport import WebSocketTransport
from app.voice.yandex import YandexRealtimeBackend

QWEN_VAD_MODES = {"server_vad", "semantic_vad"}
QWEN_DEFAULT_MODEL = "qwen3.8-omni-flash-realtime"


class QwenOmniBackend(YandexRealtimeBackend):
    """Qwen3.8-Omni-Flash-Realtime (DashScope/QwenCloud, WebSocket протокол)."""

    def __init__(self, *, url: str, api_key: str = "", transport=None) -> None:
        super().__init__(url=url, api_key=api_key, folder_id="", transport=transport)

    def _session_payload(self, config: SessionConfig) -> dict:
        if not config.voice:
            raise ValueError("validation_error: Qwen voice is required")
        turn_detection = dict(config.turn_detection or {})
        mode = turn_detection.get("type") or "semantic_vad"
        if mode not in QWEN_VAD_MODES:
            raise ValueError(f"validation_error: invalid turn_detection mode: {mode}")
        vad = {
            "type": mode,
            "threshold": float(turn_detection.get("threshold", 0.1)),
            "prefix_padding_ms": int(turn_detection.get("prefix_padding_ms", 500)),
            "silence_duration_ms": int(turn_detection.get("silence_duration_ms", 900)),
        }
        instructions = self._build_instructions(config)
        if config.language:
            instructions += f"\n\nЯзык общения: {config.language}."
        return {
            "modalities": ["text", "audio"],
            "voice": config.voice,
            "instructions": instructions,
            "audio": {
                "input": {"format": {"type": "pcm", "sample_rate": 16000}},
                "output": {"format": {"type": "pcm", "sample_rate": 24000}},
            },
            "input_audio_transcription": {"model": "qwen3-asr-flash-realtime"},
            "turn_detection": vad,
        }

    async def connect(self, config: SessionConfig) -> None:
        self._config = config
        payload = self._session_payload(config)
        model = config.model_id or QWEN_DEFAULT_MODEL
        url = self._url
        if "model=" not in url:
            separator = "&" if "?" in url else "?"
            url = f"{url}{separator}model={quote(model)}"
        if self._transport is None:
            self._transport = WebSocketTransport()
        headers = {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}
        await self._transport.connect(url, headers)
        self._connected = True
        await self._transport.send_json({"type": "session.update", "session": payload})

    async def events(self):
        if self._transport is None:
            return
        while not self._closed:
            try:
                raw = await self._transport.recv_json()
            except Exception as exc:
                if self._closed:
                    return
                yield Event(type="error", code="provider_error", message=str(exc))
                await self.close()
                return
            if raw is None:
                return
            if (
                raw.get("type") == "input_audio_buffer.speech_started"
                and self._agent_speaking
                and not self._barge_in_sent
            ):
                self._barge_in_sent = True
                try:
                    await self.interrupt()
                except Exception:
                    pass
            for event in self._normalize(raw):
                if event.type == "ready":
                    self._ready = True
                yield event
                if event.type in ("finished", "error"):
                    if event.type == "error":
                        await self.close()
                    return

    async def interrupt(self) -> None:
        if not self._ready or self._transport is None or not self._agent_speaking:
            return
        await self._transport.send_json({"type": "response.cancel"})

    async def pause(self) -> None:
        if not self._connected or self._transport is None:
            return
        if self._agent_speaking:
            await self.interrupt()
        await self._transport.send_json({"type": "session.update", "session": {"turn_detection": None}})

    async def resume(self) -> None:
        if not self._connected or self._transport is None:
            return
        raw = dict(self._config.turn_detection or {}) if self._config is not None else {}
        mode = raw.get("type") or "semantic_vad"
        turn_detection = {
            "type": mode,
            "threshold": float(raw.get("threshold", 0.1)),
            "prefix_padding_ms": int(raw.get("prefix_padding_ms", 500)),
            "silence_duration_ms": int(raw.get("silence_duration_ms", 900)),
        }
        await self._transport.send_json(
            {"type": "session.update", "session": {"turn_detection": turn_detection}}
        )
