from __future__ import annotations

import asyncio
import array
import math

from app.voice.base import Event, SessionConfig, VoiceBackend


def _tone_pcm(seconds: float = 0.25, sample_rate: int = 24000, freq: float = 440.0) -> bytes:
    count = int(seconds * sample_rate)
    samples = array.array("h")
    for i in range(count):
        value = int(900 * math.sin(2.0 * math.pi * freq * i / sample_rate))
        samples.append(value)
    return samples.tobytes()


class DemoVoiceBackend(VoiceBackend):
    """Fake-голос для локального визуального демо (DEMO_MODE=true).

    Не заменяет реальных провайдеров: он не распознаёт речь, а после
    накопления ~1.5 с аудио выдаёт фиксированную реплику и короткий тон.
    """

    def __init__(self) -> None:
        self._queue: asyncio.Queue = asyncio.Queue()
        self._closed = False
        self._audio_bytes = 0
        self._seq = 0
        self._config: SessionConfig | None = None
        self._token_counter = 0

    async def _respond(self, text: str) -> None:
        self._seq += 1
        seq = self._seq
        self._token_counter += 10
        await self._queue.put(Event(type="agent_turn_start", seq=seq))
        await self._queue.put(Event(type="agent_text", text=text, final=True))
        await self._queue.put(
            Event(type="agent_audio", data=_tone_pcm(), sample_rate=24000)
        )
        await self._queue.put(Event(type="agent_turn_end", seq=seq))
        await self._queue.put(
            Event(
                type="usage",
                input_tokens=20,
                output_tokens=self._token_counter,
                audio_in_s=0.0,
                audio_out_s=0.25,
            )
        )

    async def connect(self, config: SessionConfig) -> None:
        self._config = config
        await self._queue.put(Event(type="ready"))
        await self._respond("Здравствуйте! Я демо-экзаменатор. Расскажите о своей работе.")

    async def send_audio(self, chunk: bytes) -> None:
        if not chunk:
            return
        self._audio_bytes += len(chunk)
        if self._audio_bytes >= 48000:  # ~1.5 c PCM 16 кГц mono
            self._audio_bytes = 0
            await self._queue.put(
                Event(
                    type="user_transcript",
                    text="Демо-распознанная голосовая реплика студента.",
                    final=True,
                )
            )
            await self._respond("Демо-ответ на голосовую реплику. Расскажите подробнее.")

    async def send_text(self, text: str) -> None:
        await self._respond(f"Демо-ответ на текст: {text}")

    async def events(self):
        while True:
            event = await self._queue.get()
            if event is None:
                return
            yield event

    async def interrupt(self) -> None:
        await self._queue.put(Event(type="interrupted"))

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        await self._queue.put(None)
