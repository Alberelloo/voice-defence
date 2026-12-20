from __future__ import annotations

import json
import logging

logger = logging.getLogger("voice_defence")


def log_event(event: str, **fields) -> None:
    """Структурированное событие в лог. Секреты сюда не передаются."""
    payload = {"event": event}
    payload.update(fields)
    logger.info(json.dumps(payload, ensure_ascii=False, default=str))
