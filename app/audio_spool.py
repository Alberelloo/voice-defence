"""Дисковый буфер моно PCM16-аудио.

``AudioSpool`` хранит поступающие байты PCM во временном файле, а не в
памяти процесса: это нужно, чтобы длинная сессия не накапливала всё аудио
в RAM. На один экземпляр приходится один временный файл; ``close()`` его
удаляет.

Минимальный контракт::

    spool = AudioSpool(16000)
    spool.append(pcm_chunk)
    duration = spool.duration_s(16000)
    wav_bytes = spool.flush_wav(16000)
    spool.close()

Временные файлы лежат в каталоге ``settings.local_object_store_path`` (если
настройка доступна), иначе — в ``data/spool``.
"""

from __future__ import annotations

import io
import os
import tempfile
import threading
import wave
from pathlib import Path
from typing import BinaryIO

# PCM16, mono: два байта на семпл.
PCM_BYTES_PER_SAMPLE = 2
_COPY_CHUNK_SIZE = 64 * 1024


def _default_spool_dir() -> Path:
    """Каталог для временных spool-файлов.

    Предпочитаем каталог локального object store (рядом с ним уже есть
    место для аудио), но без жёсткой зависимости от конфигурации: если
    настройки недоступны, используем ``data/spool``.
    """
    base: str | None = None
    try:
        from app.config import get_settings

        base = getattr(get_settings(), "local_object_store_path", None)
    except Exception:  # pragma: no cover - зависит от окружения/раннего импорта
        base = None
    if base:
        return Path(base)
    return Path("data") / "spool"


class AudioSpool:
    """Файловый накопитель PCM16 mono с интерфейсом, похожим на bytearray."""

    def __init__(
        self,
        sample_rate: int = 16000,
        spool_dir: str | os.PathLike[str] | None = None,
    ) -> None:
        self.sample_rate = int(sample_rate)
        self._dir = Path(spool_dir) if spool_dir is not None else _default_spool_dir()
        self._path: Path | None = None
        self._file: BinaryIO | None = None
        self._size = 0
        self._closed = False
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    # Свойства/протокол накопителя
    # ------------------------------------------------------------------

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def size(self) -> int:
        """Сколько байт PCM накоплено (без WAV-заголовка)."""
        return self._size

    def __len__(self) -> int:
        return self._size

    def __bool__(self) -> bool:
        return self._size > 0

    def __enter__(self) -> "AudioSpool":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.close()
        return False

    def __repr__(self) -> str:  # pragma: no cover - отладочное
        return (
            f"AudioSpool(sample_rate={self.sample_rate}, size={self._size}, "
            f"closed={self._closed})"
        )

    # ------------------------------------------------------------------
    # Внутренние помощники (вызываются под self._lock)
    # ------------------------------------------------------------------

    def _ensure_open_locked(self) -> BinaryIO:
        if self._closed:
            raise ValueError("AudioSpool is closed")
        if self._file is None or self._file.closed:
            self._dir.mkdir(parents=True, exist_ok=True)
            if self._path is None:
                fd, name = tempfile.mkstemp(
                    prefix="vd-spool-", suffix=".pcm", dir=str(self._dir)
                )
                self._path = Path(name)
                # mkstemp отдаёт уже открытый дескриптор — переиспользуем его.
                self._file = os.fdopen(fd, "wb")
            else:
                # После flush_wav/load дескриптор мог быть закрыт: дописываем
                # в конец уже существующего файла.
                self._file = open(self._path, "ab")
        return self._file

    def _reset_locked(self) -> None:
        """Закрыть и удалить текущий файл, обнулить содержимое."""
        if self._file is not None:
            try:
                self._file.flush()
            except Exception:
                pass
            try:
                self._file.close()
            except Exception:
                pass
            self._file = None
        path = self._path
        self._path = None
        self._size = 0
        if path is not None:
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            except OSError:  # pragma: no cover - например, файл ещё открыт в Windows
                pass

    def _snapshot_locked(self, sample_rate: int) -> tuple[Path | None, int, int]:
        """Зафиксировать путь/размер снимка; вызывается под self._lock."""
        if self._closed:
            raise ValueError("AudioSpool is closed")
        if self._file is not None:
            # Буферизованная запись должна стать видимой отдельному читателю.
            try:
                self._file.flush()
            except ValueError:
                pass
        return self._path, self._size, int(sample_rate)

    @staticmethod
    def _build_wav(path: Path | None, size: int, sample_rate: int) -> bytes:
        """Собрать WAV из первых ``size`` байт файла (снимок уже зафиксирован)."""
        if path is None or size <= 0:
            return b""
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(PCM_BYTES_PER_SAMPLE)
            wav.setframerate(int(sample_rate))
            # Пишем чанками: не держим в RAM копию всего PCM вдобавок к WAV.
            with open(path, "rb") as src:
                remaining = size
                while remaining > 0:
                    chunk = src.read(min(_COPY_CHUNK_SIZE, remaining))
                    if not chunk:
                        break
                    wav.writeframes(chunk)
                    remaining -= len(chunk)
        return buf.getvalue()

    # ------------------------------------------------------------------
    # Публичный API
    # ------------------------------------------------------------------

    def append(self, pcm: bytes | bytearray | memoryview) -> None:
        """Дописать PCM в spool-файл (RAM не растёт)."""
        if not pcm:
            return
        data = bytes(pcm)
        if not data:
            return
        with self._lock:
            file = self._ensure_open_locked()
            file.write(data)
            self._size += len(data)

    def duration_s(self, sample_rate: int | None = None) -> float:
        """Длительность накопленного PCM в секундах."""
        rate = int(sample_rate or self.sample_rate)
        if rate <= 0:
            return 0.0
        return self._size / float(rate * PCM_BYTES_PER_SAMPLE)

    def flush_wav(self, sample_rate: int | None = None) -> bytes:
        """Вернуть содержимое spool как WAV (mono, PCM16).

        Spool остаётся пригодным для дальнейшей записи: после ``flush_wav``
        можно продолжать вызывать ``append``.
        """
        rate = int(sample_rate or self.sample_rate)
        with self._lock:
            path, size, rate = self._snapshot_locked(rate)
            # Сборка идёт под тем же lock: close() не должен удалить файл,
            # пока его читает параллельный flush (на Windows unlink открытого
            # файла падает, и temp-файл остался бы на диске).
            return self._build_wav(path, size, rate)

    def flush_wav_with_duration(
        self, sample_rate: int | None = None
    ) -> tuple[bytes, float]:
        """Атомарно вернуть WAV и длительность ровно по этому снимку."""
        rate = int(sample_rate or self.sample_rate)
        with self._lock:
            path, size, rate = self._snapshot_locked(rate)
            wav = self._build_wav(path, size, rate)
            if not wav:
                return b"", 0.0
            duration = size / float(rate * PCM_BYTES_PER_SAMPLE) if rate > 0 else 0.0
            return wav, duration

    def load_wav_bytes(
        self, wav_bytes: bytes, sample_rate: int | None = None
    ) -> "AudioSpool":
        """Заменить содержимое spool PCM-данными из готового WAV.

        Используется при resume: ранее сохранённый WAV становится началом
        новой записи, после чего ``append`` продолжает её. Возвращает ``self``.
        """
        if not wav_bytes:
            return self
        with wave.open(io.BytesIO(bytes(wav_bytes)), "rb") as wav:
            frames = wav.readframes(wav.getnframes())
            header_rate = int(wav.getframerate() or 0)
        with self._lock:
            if self._closed:
                raise ValueError("AudioSpool is closed")
            self._reset_locked()
            if frames:
                file = self._ensure_open_locked()
                file.write(frames)
                self._size = len(frames)
        chosen_rate = int(sample_rate or header_rate or self.sample_rate)
        if chosen_rate > 0:
            self.sample_rate = chosen_rate
        return self

    def close(self) -> None:
        """Закрыть и удалить временный файл (идемпотентно)."""
        with self._lock:
            self._closed = True
            if self._file is not None:
                try:
                    self._file.flush()
                except Exception:
                    pass
                try:
                    self._file.close()
                except Exception:
                    pass
                self._file = None
            path = self._path
            self._path = None
            self._size = 0
        if path is not None:
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            except OSError:  # pragma: no cover - зависит от ОС
                pass

    def __del__(self):  # pragma: no cover - страховка от утечки temp-файла
        try:
            self.close()
        except Exception:
            pass
