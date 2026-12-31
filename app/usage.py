"""Normalize upstream usage without changing the client-facing response."""

from typing import TypedDict


class ReportedUsage(TypedDict):
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cached_tokens: int


def _token_count(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def read_usage(usage: object) -> ReportedUsage | None:
    """Use one cache counter: top-level, nested, then DeepSeek's native field."""
    if not isinstance(usage, dict):
        return None
    prompt = _token_count(usage.get("prompt_tokens"))
    completion = _token_count(usage.get("completion_tokens"))
    total = _token_count(usage.get("total_tokens"))
    if prompt is None and completion is None and total is None:
        return None

    cached = _token_count(usage.get("cached_tokens"))
    details = usage.get("prompt_tokens_details")
    if cached is None and isinstance(details, dict):
        cached = _token_count(details.get("cached_tokens"))
    if cached is None:
        cached = _token_count(usage.get("prompt_cache_hit_tokens"))
    return {
        "prompt_tokens": prompt or 0,
        "completion_tokens": completion or 0,
        "total_tokens": total if total is not None else (prompt or 0) + (completion or 0),
        "cached_tokens": min(cached or 0, prompt or 0),
    }
