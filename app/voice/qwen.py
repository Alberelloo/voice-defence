from __future__ import annotations

from app.voice.base import SessionConfig
from app.voice.transport import WebSocketTransport
from app.voice.yandex import YandexRealtimeBackend

QWEN_VAD_MODES = {"server_vad", "semantic_vad"}
QWEN_VOICES = {
    "Tina",
    "Cindy",
    "Liora Mira",
    "Raymond",
    "Zane",
    "Katerina",
    "Alek",
    "Cherry",
    "Ethan",
    "Chelsie",
    "Serena",
}


class QwenOmniBackend(YandexRealtimeBackend):
    """Qwen3.8-Omni-Flash-Realtime (DashScope/QwenCloud, OpenAI-Realtime-совместимый)."""

    def __init__(self, *, url: str, api_key: str = "", transport=None) -> None:
        super().__init__(url=url, api_key=api_key, folder_id="", transport=transport)

    def _session_payload(self, config: SessionConfig) -> dict:
        if config.voice not in QWEN_VOICES:
            raise ValueError(f"validation_error: unknown Qwen voice: {config.voice}")
        turn_detection = dict(config.turn_detection or {})
        mode = turn_detection.get("type", "server_vad")
        if mode not in QWEN_VAD_MODES:
            raise ValueError(f"validation_error: invalid turn_detection mode: {mode}")
        turn_detection["type"] = mode
        return {
            "instructions": self._build_instructions(config),
            "voice": config.voice,
            "language": config.language,
            "modalities": ["audio", "text"],
            "input_audio_format": "pcm16",
            "output_audio_format": "pcm16",
            "input_audio_transcription": {"enabled": True, "language": config.language},
            "enable_input_audio_transcription": True,
            "turn_detection": turn_detection,
            "max_turns": config.max_turns,
            "max_duration_s": config.max_duration_s,
        }

    async def connect(self, config: SessionConfig) -> None:
        self._config = config
        payload = self._session_payload(config)
        if self._transport is None:
            self._transport = WebSocketTransport()
        headers = {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}
        await self._transport.connect(self._url, headers)
        self._connected = True
        await self._transport.send_json({"type": "session.update", "session": payload})

    async def interrupt(self) -> None:
        if not self._ready or self._transport is None:
            return
        await self._transport.send_json({"type": "response.cancel"})
