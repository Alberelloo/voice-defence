import asyncio
import base64

from app.voice.base import SessionConfig
from app.voice.yandex import YandexRealtimeBackend


class FakeTransport:
    def __init__(self, incoming=None):
        self.incoming = list(incoming or [])
        self.sent = []
        self.connected_with = None
        self.closed = False
        self.close_count = 0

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
        self.close_count += 1


def _config(**overrides):
    base = dict(
        provider="yandex_realtime",
        model_id=None,
        voice="filipp",
        language="ru-RU",
        role_prompt="ROLE",
        question_bank=[{"id": "q1", "text": "Q1"}],
        probing_instructions="PROBE",
        turn_detection={"silence_duration_ms": 500, "threshold": 0.4},
        file_access=True,
        max_turns=7,
        max_duration_s=300,
        file_context="CTX",
    )
    base.update(overrides)
    return SessionConfig(**base)


def test_connect_sends_session_update():
    async def run():
        transport = FakeTransport()
        backend = YandexRealtimeBackend(
            url="wss://test", api_key="key-123", folder_id="folder-1", transport=transport
        )
        await backend.connect(_config())
        url, headers = transport.connected_with
        assert url == "wss://test"
        assert "key-123" in headers["Authorization"]
        assert headers["x-folder-id"] == "folder-1"

        update = transport.sent[-1]
        assert update["type"] == "session.update"
        session = update["session"]
        assert session["type"] == "realtime"
        assert "ROLE" in session["instructions"]
        assert "Q1" in session["instructions"]
        assert "PROBE" in session["instructions"]
        assert "CTX" in session["instructions"]
        assert "7" in session["instructions"] and "300" in session["instructions"]
        assert session["output_modalities"] == ["audio"]
        assert session["audio"]["input"]["format"] == {"type": "audio/pcm", "rate": 16000}
        assert session["audio"]["input"]["languages"] == ["ru-RU"]
        assert session["audio"]["input"]["turn_detection"]["type"] == "server_vad"
        assert session["audio"]["input"]["turn_detection"]["silence_duration_ms"] == 500
        assert session["audio"]["input"]["turn_detection"]["threshold"] == 0.4
        assert session["audio"]["output"]["format"] == {"type": "audio/pcm", "rate": 24000}
        assert session["audio"]["output"]["voice"] == "filipp"

    asyncio.run(run())


def test_send_audio_base64_and_empty_chunk():
    async def run():
        transport = FakeTransport()
        backend = YandexRealtimeBackend(url="wss://test", transport=transport)
        await backend.connect(_config())
        transport.sent.clear()

        await backend.send_audio(b"abc")
        assert transport.sent[0]["type"] == "input_audio_buffer.append"
        assert base64.b64decode(transport.sent[0]["audio"]) == b"abc"

        await backend.send_audio(b"")
        assert len(transport.sent) == 1

    asyncio.run(run())


def test_events_normalization():
    async def run():
        audio_chunk = base64.b64encode(b"AUDIO").decode()
        incoming = [
            {"type": "session.created", "session": {"id": "sess-1"}},
            {"type": "session.updated"},
            {"type": "conversation.item.input_audio_transcription.delta", "delta": "При"},
            {"type": "conversation.item.input_audio_transcription.completed", "transcript": "Привет"},
            {"type": "response.created"},
            {"type": "response.output_audio.delta", "delta": audio_chunk},
            {"type": "response.output_text.done", "text": "дубль текста"},
            {"type": "response.output_audio_transcript.delta", "delta": "Да"},
            {"type": "response.output_audio_transcript.done", "transcript": "Да, конечно"},
            {"type": "response.output_audio.delta", "delta": audio_chunk},
            {"type": "response.done", "response": {"usage": {"input_tokens": 10, "output_tokens": 20}}},
            {"type": "session.finished"},
        ]
        transport = FakeTransport(incoming)
        backend = YandexRealtimeBackend(url="wss://test", transport=transport)
        await backend.connect(_config())
        events = [e async for e in backend.events()]

        types = [e.type for e in events]
        assert types[0] == "session_created"
        assert events[0].provider_session_id == "sess-1"
        assert types[1] == "ready"

        user_events = [e for e in events if e.type == "user_transcript"]
        assert [e.final for e in user_events] == [False, True]
        assert user_events[-1].text == "Привет"

        agent_texts = [e for e in events if e.type == "agent_text"]
        assert [e.final for e in agent_texts] == [False, True]
        assert agent_texts[-1].text == "Да, конечно"

        agent_audio = [e for e in events if e.type == "agent_audio"]
        assert len(agent_audio) == 2
        assert all(e.data == b"AUDIO" for e in agent_audio)

        starts = [e.seq for e in events if e.type == "agent_turn_start"]
        ends = [e.seq for e in events if e.type == "agent_turn_end"]
        assert starts == [1] and ends == [1]

        usage = [e for e in events if e.type == "usage"]
        assert usage and usage[0].input_tokens == 10 and usage[0].output_tokens == 20
        assert types[-1] == "finished"

    asyncio.run(run())


def test_stale_response_events_ignored_after_new_response_created():
    async def run():
        old_audio = base64.b64encode(b"OLD").decode()
        new_audio = base64.b64encode(b"NEW").decode()
        incoming = [
            {"type": "session.updated"},
            {"type": "response.created", "response": {"id": "r1"}},
            {"type": "response.created", "response": {"id": "r2"}},
            {"type": "response.output_audio_transcript.done", "response_id": "r1", "transcript": "old"},
            {"type": "response.output_audio.delta", "response_id": "r1", "delta": old_audio},
            {"type": "response.done", "response": {"id": "r1"}},
            {"type": "response.output_audio.delta", "response_id": "r2", "delta": new_audio},
            {"type": "response.output_audio_transcript.done", "response_id": "r2", "transcript": "new"},
            {"type": "response.done", "response": {"id": "r2"}},
        ]
        transport = FakeTransport(incoming)
        backend = YandexRealtimeBackend(url="wss://test", transport=transport)
        await backend.connect(_config())
        events = [e async for e in backend.events()]

        starts = [e.seq for e in events if e.type == "agent_turn_start"]
        ends = [e.seq for e in events if e.type == "agent_turn_end"]
        final_texts = [e.text for e in events if e.type == "agent_text" and e.final]
        audio = [e.data for e in events if e.type == "agent_audio"]
        assert starts == [1, 2]
        assert ends == [2]
        assert final_texts == ["new"]
        assert audio == [b"NEW"]

    asyncio.run(run())


def test_interrupt_sends_cancel_after_response_created():
    async def run():
        transport = FakeTransport(
            [
                {"type": "session.updated"},
                {"type": "response.created", "response": {"id": "r1"}},
            ]
        )
        backend = YandexRealtimeBackend(url="wss://test", transport=transport)
        await backend.connect(_config())
        transport.sent.clear()

        await backend.interrupt()
        assert transport.sent == []

        agen = backend.events()
        assert (await agen.__anext__()).type == "ready"
        assert (await agen.__anext__()).type == "agent_turn_start"
        await backend.interrupt()
        assert transport.sent[-1] == {"type": "response.cancel"}
        await agen.aclose()

    asyncio.run(run())


def test_speech_started_barge_in_cancels_agent():
    async def run():
        transport = FakeTransport(
            [
                {"type": "session.updated"},
                {"type": "response.created", "response": {"id": "r1"}},
                {"type": "input_audio_buffer.speech_started"},
            ]
        )
        backend = YandexRealtimeBackend(url="wss://test", transport=transport)
        await backend.connect(_config())
        transport.sent.clear()
        agen = backend.events()
        assert (await agen.__anext__()).type == "ready"
        assert (await agen.__anext__()).type == "agent_turn_start"
        assert (await agen.__anext__()).type == "user_speech_started"
        assert (await agen.__anext__()).type == "interrupted"
        assert transport.sent[-1] == {"type": "response.cancel"}
        await agen.aclose()

    asyncio.run(run())


def test_pause_disables_vad_and_resume_restores_it():
    async def run():
        transport = FakeTransport([{"type": "session.updated"}])
        backend = YandexRealtimeBackend(url="wss://test", transport=transport)
        await backend.connect(_config())
        transport.sent.clear()
        await backend.pause()
        assert transport.sent[-1]["type"] == "session.update"
        assert transport.sent[-1]["session"]["audio"]["input"]["turn_detection"] is None
        await backend.resume()
        turn_detection = transport.sent[-1]["session"]["audio"]["input"]["turn_detection"]
        assert turn_detection["type"] == "server_vad"
        assert turn_detection["silence_duration_ms"] == 500
        assert turn_detection["threshold"] == 0.4

    asyncio.run(run())


def test_provider_error_and_close_idempotent():
    async def run():
        transport = FakeTransport([{"type": "error", "error": {"message": "boom"}}])
        backend = YandexRealtimeBackend(url="wss://test", transport=transport)
        await backend.connect(_config())
        events = [e async for e in backend.events()]
        assert len(events) == 1
        assert events[0].type == "error"
        assert events[0].code == "provider_error"
        assert "boom" in events[0].message
        assert transport.closed is True

        await backend.close()
        await backend.close()
        assert transport.closed is True

    asyncio.run(run())
