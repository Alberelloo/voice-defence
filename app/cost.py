from __future__ import annotations

import json


def parse_cost_rates(settings) -> dict:
    try:
        data = json.loads(settings.cost_rates or "{}")
    except Exception as exc:
        raise ValueError("Invalid COST_RATES JSON") from exc
    if not isinstance(data, dict):
        raise ValueError("COST_RATES must be a JSON object")
    return data


def _num(value) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def compute_cost(provider: str, usage: dict, rates: dict) -> float:
    if not isinstance(usage, dict) or not isinstance(rates, dict):
        return 0.0
    r = rates.get(provider) or {}
    if not isinstance(r, dict):
        return 0.0
    cost = (
        _num(usage.get("audio_in_s")) * _num(r.get("audio_in_per_s"))
        + _num(usage.get("audio_out_s")) * _num(r.get("audio_out_per_s"))
        + _num(usage.get("input_tokens")) / 1000.0 * _num(r.get("input_per_1k"))
        + _num(usage.get("output_tokens")) / 1000.0 * _num(r.get("output_per_1k"))
    )
    return round(cost, 6)
