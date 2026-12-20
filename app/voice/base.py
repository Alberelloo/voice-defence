from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, AsyncIterator


@dataclass
class SessionConfig:
    provider: str
    model_id: str | None
    voice: str
    language: str
    role_prompt: str
    question_bank: list[dict] = field(default_factory=list)
    probing_instructions: str = ""
    turn_detection: dict = field(default_factory=dict)
    file_access: bool = True
    max_turns: int = 20
    max_duration_s: int = 900
    file_context: str = ""


@dataclass
class Event:
    type: str
    data: bytes | None = None
    text: str | None = None
    final: bool | None = None
    seq: int | None = None
    code: str | None = None
    message: str | None = None
    provider_session_id: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    audio_in_s: float | None = None
    audio_out_s: float | None = None
    name: str | None = None
    args: dict | None = None
    result: Any = None
    sample_rate: int | None = None


class VoiceBackend(ABC):
    @abstractmethod
    async def connect(self, config: SessionConfig) -> None:
        ...

    @abstractmethod
    async def send_audio(self, chunk: bytes) -> None:
        ...

    @abstractmethod
    async def send_text(self, text: str) -> None:
        ...

    @abstractmethod
    def events(self) -> AsyncIterator[Event]:
        ...

    @abstractmethod
    async def interrupt(self) -> None:
        ...

    @abstractmethod
    async def close(self) -> None:
        ...

    async def pause(self) -> None:
        """Приостановить приём/генерацию (для провайдеров, поддерживающих VAD-паузу)."""
        return None

    async def resume(self) -> None:
        return None
