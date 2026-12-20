from __future__ import annotations

import json
import time
from typing import Any

import httpx


class ProviderUnavailable(Exception):
    pass


def parse_providers(settings) -> dict:
    try:
        data = json.loads(settings.llm_providers or "{}")
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def call_llm(
    provider_cfg: dict,
    model_id: str | None,
    messages: list[dict],
    *,
    timeout: float = 120.0,
    retry_delays: tuple[float, ...] = (1.0, 2.0, 4.0),
    usage: dict | None = None,
) -> str:
    """OpenAI-совместимый вызов чат-модели с ретраями.

    Если передан ``usage``, туда записываются prompt/completion токены
    последнего успешного ответа — для расчёта стоимости проверки.
    """
    base_url = (provider_cfg.get("base_url") or "").rstrip("/")
    if not base_url:
        raise ProviderUnavailable("base_url is not configured")
    model = model_id or provider_cfg.get("default_model")
    url = f"{base_url}/chat/completions"
    headers = {"Authorization": f"Bearer {provider_cfg.get('api_key', '')}"}
    body = {"model": model, "messages": messages, "temperature": 0}

    attempts = max(1, len(retry_delays))
    last_error: Exception | None = None
    for attempt in range(attempts):
        try:
            with httpx.Client(timeout=timeout) as client:
                resp = client.post(url, headers=headers, json=body)
            if resp.status_code >= 500:
                raise ConnectionError(f"LLM HTTP {resp.status_code}")
            if resp.status_code >= 400:
                raise ProviderUnavailable(f"LLM HTTP {resp.status_code}")
            data = resp.json()
            if usage is not None:
                raw_usage = data.get("usage") or {}
                usage.clear()
                usage["input_tokens"] = int(
                    raw_usage.get("prompt_tokens") or raw_usage.get("input_tokens") or 0
                )
                usage["output_tokens"] = int(
                    raw_usage.get("completion_tokens") or raw_usage.get("output_tokens") or 0
                )
            return data["choices"][0]["message"]["content"]
        except ProviderUnavailable:
            raise
        except Exception as exc:
            last_error = exc
            if attempt < attempts - 1:
                time.sleep(retry_delays[attempt])
    raise ProviderUnavailable(str(last_error))
