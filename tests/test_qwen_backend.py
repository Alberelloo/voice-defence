import asyncio
import base64

import pytest

from app.voice.base import SessionConfig
from app.voice.qwen import QwenOmniBackend


class FakeTransport:
    def __init__(self, incoming=None):
        self.incoming = list(incoming or [])
        self.sent = []
        self.connected_with = None
        self.closed = False

    async def connect(self, url, headers):
        self.connected_with = (url, headers)

    async def send_json(self, payload):
        self.sent.append(payload)

    async def recv_json(self):
        if not self.incoming:
            raise ConnectionError("no more events")
        return self.incoming.pop(0)

    async def close(self):
        self.closed = True


def _config(**overrides):
    base = dict(
        provider="qwen_omni_realtime",
        model_id="qwen3.8-omni-flash-realtime",
        voice="Tina",
        language="ru-RU",
        role_prompt="ROLE",
        question_bank=[{"id": "q1", "text": "Q1"}],
        probing_instructions="PROBE",
        turn_detection={"type": "semantic_vad", "silence_duration_ms": 600},
        file_access=True,
        max_turns=5,
        max_duration_s=300,
        file_context="CTX",
    )
    base.update(overrides)
    return SessionConfig(**base)


def test_connect_payload_and_bearer_auth():
    async def run():
        transport = FakeTransport()
        backend = QwenOmniBackend(url="wss://qwen", api_key="qkey", transport=transport)
        await backend.connect(_config())
        url, headers = transport.connected_with
        assert url == "wss://qwen?model=qwen3.8-omni-flash-realtime"
        assert headers["Authorization"] == "Bearer qkey"
        update = transport.sent[-1]
        assert update["type"] == "session.update"
        session = update["session"]
        assert session["voice"] == "Tina"
        assert session["modalities"] == ["text", "audio"]
        assert session["audio"]["input"]["format"] == {"type": "pcm", "sample_rate": 16000}
        assert session["audio"]["output"]["format"] == {"type": "pcm", "sample_rate": 24000}
        assert session["input_audio_transcription"]["model"] == "qwen3-asr-flash-realtime"
        assert session["turn_detection"]["type"] == "semantic_vad"
        assert "ROLE" in session["instructions"]

    asyncio.run(run())


def test_invalid_voice_and_vad_mode():
    async def run():
        with pytest.raises(ValueError):
            await QwenOmniBackend(url="wss://qwen", transport=FakeTransport()).connect(
                _config(voice="")
            )
        with pytest.raises(ValueError):
            await QwenOmniBackend(url="wss://qwen", transport=FakeTransport()).connect(
                _config(turn_detection={"type": "manual"})
            )

    asyncio.run(run())


def test_events_normalization_and_sample_rate():
    async def run():
        audio_b64 = base64.b64encode(b"AUDIO").decode()
        incoming = [
            {"type": "session.created", "session": {"id": "qs-1"}},
            {"type": "session.updated"},
            {"type": "conversation.item.input_audio_transcription.completed", "transcript": "Привет"},
            {"type": "response.created"},
            {"type": "response.audio_transcript.done", "transcript": "Ответ"},
            {"type": "response.audio.delta", "delta": audio_b64},
            {"type": "response.done", "response": {"usage": {"input_tokens": 3, "output_tokens": 4}}},
            {"type": "session.finished"},
        ]
        transport = FakeTransport(incoming)
        backend = QwenOmniBackend(url="wss://qwen", transport=transport)
        await backend.connect(_config())
        events = [e async for e in backend.events()]
        types = [e.type for e in events]
        assert types[0] == "session_created"
        assert types[1] == "ready"
        assert "user_transcript" in types
        assert any(e.type == "agent_audio" and e.sample_rate == 24000 and e.data == b"AUDIO" for e in events)
        assert any(e.type == "usage" and e.input_tokens == 3 and e.output_tokens == 4 for e in events)
        assert types[-1] == "finished"

    asyncio.run(run())


def test_interrupt_sends_response_cancel():
    async def run():
        transport = FakeTransport(
            [
                {"type": "session.updated"},
                {"type": "response.created", "response": {"id": "r1"}},
            ]
        )
        backend = QwenOmniBackend(url="wss://qwen", transport=transport)
        await backend.connect(_config())
        transport.sent.clear()
        agen = backend.events()
        assert (await agen.__anext__()).type == "ready"
        assert (await agen.__anext__()).type == "agent_turn_start"
        await backend.interrupt()
        assert transport.sent[-1] == {"type": "response.cancel"}
        await agen.aclose()

    asyncio.run(run())
