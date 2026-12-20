from __future__ import annotations

import base64
import json
from typing import AsyncIterator

from app.voice.base import Event, SessionConfig, VoiceBackend
from app.voice.transport import RealtimeTransport, WebSocketTransport


class YandexRealtimeBackend(VoiceBackend):
    def __init__(
        self,
        *,
        url: str,
        api_key: str = "",
        folder_id: str = "",
        transport: RealtimeTransport | None = None,
    ) -> None:
        self._url = url
        self._api_key = api_key
        self._folder_id = folder_id
        self._transport = transport
        self._connected = False
        self._closed = False
        self._ready = False
        self._config: SessionConfig | None = None
        self._turn_seq = 0
        self._agent_speaking = False
        self._current_item_id: str | None = None
        self._current_response_id: str | None = None
        self._seen_audio_output = False
        self._barge_in_sent = False

    @staticmethod
    def _build_instructions(config: SessionConfig) -> str:
        parts = [config.role_prompt]
        if config.question_bank:
            lines = [f"- {q.get('text', '')}" for q in config.question_bank if isinstance(q, dict)]
            if lines:
                parts.append("Банк вопросов:\n" + "\n".join(lines))
        if config.probing_instructions:
            parts.append("Наставления:\n" + config.probing_instructions)
        if config.file_context:
            parts.append("Материалы сдачи:\n" + config.file_context)
        parts.append(
            f"Лимиты: не более {config.max_turns} реплик студента и {config.max_duration_s} секунд."
        )
        return "\n\n".join(p for p in parts if p)

    def _session_payload(self, config: SessionConfig) -> dict:
        turn_detection = {"type": "server_vad", "silence_duration_ms": 1800}
        turn_detection.update(config.turn_detection or {})
        instructions = self._build_instructions(config)
        if config.language:
            instructions += f"\n\nЯзык общения: {config.language}."
        audio_input = {
            "format": {"type": "audio/pcm", "rate": 16000},
            "turn_detection": turn_detection,
        }
        if config.language:
            audio_input["languages"] = [config.language]
        audio_output = {"format": {"type": "audio/pcm", "rate": 24000}}
        if config.voice:
            audio_output["voice"] = config.voice
        return {
            "type": "realtime",
            "instructions": instructions,
            "output_modalities": ["audio"],
            "audio": {"input": audio_input, "output": audio_output},
        }

    async def connect(self, config: SessionConfig) -> None:
        self._config = config
        if self._transport is None:
            self._transport = WebSocketTransport()
        headers: dict = {}
        if self._api_key:
            headers["Authorization"] = f"Api-Key {self._api_key}"
        if self._folder_id:
            headers["x-folder-id"] = self._folder_id
        await self._transport.connect(self._url, headers)
        self._connected = True
        await self._transport.send_json(
            {"type": "session.update", "session": self._session_payload(config)}
        )

    async def send_audio(self, chunk: bytes) -> None:
        if not self._connected or not chunk or self._transport is None:
            return
        await self._transport.send_json(
            {
                "type": "input_audio_buffer.append",
                "audio": base64.b64encode(chunk).decode("ascii"),
            }
        )

    async def send_text(self, text: str) -> None:
        if not self._connected or not text or self._transport is None:
            return
        await self._transport.send_json(
            {
                "type": "conversation.item.create",
                "item": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": text}],
                },
            }
        )
        await self._transport.send_json({"type": "response.create"})

    async def interrupt(self) -> None:
        if not self._ready or self._transport is None or not self._agent_speaking:
            return
        if self._current_item_id:
            await self._transport.send_json(
                {
                    "type": "conversation.item.truncate",
                    "item_id": self._current_item_id,
                    "content_index": 0,
                    "audio_end_ms": 0,
                }
            )
        await self._transport.send_json({"type": "response.cancel"})

    async def pause(self) -> None:
        """Остановить текущий ответ и отключить VAD, чтобы диалог ждал продолжения."""
        if not self._connected or self._transport is None:
            return
        if self._agent_speaking:
            await self.interrupt()
        await self._transport.send_json(
            {
                "type": "session.update",
                "session": {"type": "realtime", "audio": {"input": {"turn_detection": None}}},
            }
        )

    async def resume(self) -> None:
        if not self._connected or self._transport is None:
            return
        turn_detection = {"type": "server_vad", "silence_duration_ms": 1800}
        if self._config is not None:
            turn_detection.update(self._config.turn_detection or {})
        await self._transport.send_json(
            {
                "type": "session.update",
                "session": {
                    "type": "realtime",
                    "audio": {"input": {"turn_detection": turn_detection}},
                },
            }
        )

    async def close(self) -> None:
        self._closed = True
        self._connected = False
        self._ready = False
        if self._transport is not None:
            try:
                await self._transport.close()
            except Exception:
                pass

    @staticmethod
    def _usage_event(usage: dict | None) -> Event | None:
        if not isinstance(usage, dict):
            return None
        input_tokens = usage.get("input_tokens")
        output_tokens = usage.get("output_tokens")
        audio_in_s = usage.get("audio_in_s")
        audio_out_s = usage.get("audio_out_s")
        if input_tokens is None and output_tokens is None and audio_in_s is None and audio_out_s is None:
            return None
        return Event(
            type="usage",
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            audio_in_s=audio_in_s,
            audio_out_s=audio_out_s,
        )

    def _normalize(self, raw: dict) -> list[Event]:
        event_type = raw.get("type", "")
        response_id = raw.get("response_id") or (raw.get("response") or {}).get("id")
        if event_type == "response.created":
            if response_id:
                self._current_response_id = response_id
        elif event_type.startswith("response.") and response_id and self._current_response_id:
            if response_id != self._current_response_id:
                return []
        if event_type == "session.created":
            session = raw.get("session") or {}
            return [Event(type="session_created", provider_session_id=session.get("id"))]
        if event_type == "session.updated":
            return [Event(type="ready")]
        if event_type in ("session.finished", "finished"):
            return [Event(type="finished")]
        if event_type == "conversation.item.input_audio_transcription.delta":
            return [Event(type="user_transcript", text=raw.get("delta", ""), final=False)]
        if event_type == "conversation.item.input_audio_transcription.completed":
            return [Event(type="user_transcript", text=raw.get("transcript", ""), final=True)]
        if event_type in ("response.output_audio_transcript.delta", "response.audio_transcript.delta"):
            return [Event(type="agent_text", text=raw.get("delta", ""), final=False)]
        if event_type in ("response.output_audio_transcript.done", "response.audio_transcript.done"):
            return [Event(type="agent_text", text=raw.get("transcript", ""), final=True)]
        if event_type in ("response.output_text.delta", "response.text.delta"):
            if self._seen_audio_output:
                return []
            return [Event(type="agent_text", text=raw.get("delta", ""), final=False)]
        if event_type in ("response.output_text.done", "response.text.done"):
            if self._seen_audio_output:
                return []
            return [Event(type="agent_text", text=raw.get("text", ""), final=True)]
        if event_type in ("response.output_audio.delta", "response.audio.delta"):
            self._seen_audio_output = True
            delta = raw.get("delta", "")
            try:
                data = base64.b64decode(delta) if delta else b""
            except Exception:
                data = b""
            if not data:
                return []
            return [Event(type="agent_audio", data=data, sample_rate=24000)]
        if event_type == "response.created":
            self._turn_seq += 1
            self._agent_speaking = True
            self._seen_audio_output = False
            self._barge_in_sent = False
            return [Event(type="agent_turn_start", seq=self._turn_seq)]
        if event_type == "response.done":
            self._agent_speaking = False
            self._barge_in_sent = False
            events = [Event(type="agent_turn_end", seq=self._turn_seq)]
            usage_event = self._usage_event((raw.get("response") or {}).get("usage"))
            if usage_event is not None:
                events.append(usage_event)
            return events
        if event_type == "response.output_item.added":
            item = raw.get("item") or {}
            if item.get("type") == "message" and item.get("id"):
                self._current_item_id = item["id"]
            return []
        if event_type == "response.function_call_arguments.done":
            arguments = raw.get("arguments", "{}")
            try:
                args = json.loads(arguments) if isinstance(arguments, str) else arguments
            except Exception:
                args = {}
            return [Event(type="tool_call", name=raw.get("name"), args=args)]
        if event_type == "input_audio_buffer.speech_started":
            events = [Event(type="user_speech_started")]
            if self._agent_speaking:
                events.append(Event(type="interrupted"))
            return events
        if event_type == "usage":
            usage_event = self._usage_event(raw.get("usage") or raw)
            return [usage_event] if usage_event else []
        if event_type == "error":
            error = raw.get("error") or {}
            message = error.get("message") or raw.get("message") or "Provider error"
            return [Event(type="error", code="provider_error", message=message)]
        return []

    async def events(self) -> AsyncIterator[Event]:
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
                if event.type == "finished":
                    return
                if event.type == "error":
                    await self.close()
                    return
