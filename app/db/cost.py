"""Leaf cost helpers + price quote type (no imports from database/ledger/storage)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TypedDict


@dataclass(frozen=True)
class PriceQuote:
    model: str
    input_per_1m_usd: float
    output_per_1m_usd: float
    version: str
    effective_from: str
    cached_input_per_1m_usd: float | None = None


def _input_cost(
    prompt_tokens: int,
    cached_tokens: int,
    input_per_1m_usd: float,
    cached_input_per_1m_usd: float | None,
) -> float:
    if cached_input_per_1m_usd is None or cached_tokens == 0:
        return prompt_tokens * input_per_1m_usd / 1_000_000
    return (
        (prompt_tokens - cached_tokens) * input_per_1m_usd + cached_tokens * cached_input_per_1m_usd
    ) / 1_000_000


def estimate_cost(
    prompt_tokens: int,
    completion_tokens: int,
    input_per_1m_usd: float,
    output_per_1m_usd: float,
    *,
    cached_tokens: int = 0,
    cached_input_per_1m_usd: float | None = None,
) -> float:
    prompt_tokens = max(0, prompt_tokens)
    cached_tokens = min(max(0, cached_tokens), prompt_tokens)
    return (
        _input_cost(prompt_tokens, cached_tokens, input_per_1m_usd, cached_input_per_1m_usd)
        + max(0, completion_tokens) * output_per_1m_usd / 1_000_000
    )


class UsageBilling(TypedDict):
    prompt_tokens: int
    completion_tokens: int
    cached_tokens: int
    total_tokens: int
    cost_usd: float
    input_cost_usd: float | None
    price_version: str | None
    input_price_per_1m_usd: float | None
    output_price_per_1m_usd: float | None
    cached_input_price_per_1m_usd: float | None


def bill_usage(
    quote: PriceQuote | None,
    prompt_tokens: int,
    completion_tokens: int,
    cached_tokens: int,
    *,
    available: bool,
) -> UsageBilling:
    """Normalize counts and freeze the applicable quote for both storage adapters."""
    prompt = max(0, prompt_tokens) if available else 0
    completion = max(0, completion_tokens) if available else 0
    cached = min(max(0, cached_tokens), prompt)
    input_cost = None
    cost = 0.0
    if quote is not None and available:
        input_cost = _input_cost(
            prompt, cached, quote.input_per_1m_usd, quote.cached_input_per_1m_usd
        )
        cost = input_cost + completion * quote.output_per_1m_usd / 1_000_000
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "cached_tokens": cached,
        "total_tokens": prompt + completion,
        "cost_usd": cost,
        "input_cost_usd": input_cost,
        "price_version": quote.version if quote else None,
        "input_price_per_1m_usd": quote.input_per_1m_usd if quote else None,
        "output_price_per_1m_usd": quote.output_per_1m_usd if quote else None,
        "cached_input_price_per_1m_usd": quote.cached_input_per_1m_usd if quote else None,
    }


def usage_rates(
    prompt_tokens: int,
    cached_tokens: int,
    input_cost_usd: float | None,
    *,
    priced_prompt_tokens: int | None = None,
) -> dict[str, float | None]:
    """For summaries, use only priced input in the effective price denominator."""
    priced = prompt_tokens if priced_prompt_tokens is None else priced_prompt_tokens
    effective_price: float | None = 0.0 if not prompt_tokens else None
    if input_cost_usd is not None and priced:
        effective_price = input_cost_usd * 1_000_000 / priced
    return {
        "cache_hit_rate": cached_tokens / prompt_tokens if prompt_tokens else 0.0,
        "effective_input_price_per_1m_usd": effective_price,
    }
