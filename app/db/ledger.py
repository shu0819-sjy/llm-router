"""Usage event writer + cost estimation with price-version snapshots."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import uuid
from typing import Any, Literal

from app.db.cost import bill_usage, estimate_cost, usage_rates
from app.db.database import Database, utc_now_iso

# "estimated" remains in the type for forward-compatible stored rows, but
# v0.2.0 gateway paths only write actual|unavailable (no invented estimates).
AccountingStatus = Literal["actual", "estimated", "unavailable"]

logger = logging.getLogger("llm_router.ledger")

# Bounded write retry for SQLite lock/busy contention (PRAGMAs owned by Database).
_WRITE_RETRY_ATTEMPTS = 5
_WRITE_RETRY_BASE_DELAY_S = 0.02
_RETRYABLE_FRAGMENTS = ("database is locked", "database is busy", "busy")

# Re-export for `from app.db.ledger import estimate_cost`
__all__ = ["AccountingStatus", "UsageLedger", "estimate_cost", "is_retryable_db_error"]


def is_retryable_db_error(exc: BaseException) -> bool:
    """True for SQLite lock/busy errors that warrant a bounded write retry."""
    # aiosqlite.OperationalError subclasses sqlite3.OperationalError.
    if not isinstance(exc, sqlite3.OperationalError) and type(exc).__name__ != "OperationalError":
        return False
    msg = str(exc).lower()
    return any(fragment in msg for fragment in _RETRYABLE_FRAGMENTS)


class UsageLedger:
    """
    SQLite-backed usage store. Satisfies the UsageStore port in app.db.storage.

    accounting_status:
      - actual: tokens observed from upstream usage payload
      - unavailable: tokens unknown (e.g. stream without a usage-bearing chunk);
        cost is not invented in this case
      - estimated: reserved / unused by v0.2.0 gateway writers

    Write path uses bounded exponential backoff on lock/busy OperationalError.
    SQLite WAL / busy_timeout PRAGMAs are applied by the Database owner (or
    ensured at app startup); this class does not own connection configuration.
    """

    def __init__(
        self,
        db: Database,
        *,
        write_retries: int = _WRITE_RETRY_ATTEMPTS,
        retry_base_delay_s: float = _WRITE_RETRY_BASE_DELAY_S,
    ) -> None:
        self.db = db
        self.write_retries = max(1, int(write_retries))
        self.retry_base_delay_s = max(0.0, float(retry_base_delay_s))

    async def _execute_with_retry(self, sql: str, params: dict[str, Any]) -> Any:
        last: BaseException | None = None
        for attempt in range(self.write_retries):
            try:
                return await self.db.execute(sql, params)
            except Exception as exc:
                last = exc
                if not is_retryable_db_error(exc) or attempt >= self.write_retries - 1:
                    raise
                delay = self.retry_base_delay_s * (2**attempt)
                logger.debug(
                    "usage write retry %s/%s after %s (sleep %.3fs)",
                    attempt + 1,
                    self.write_retries,
                    exc,
                    delay,
                )
                if delay > 0:
                    await asyncio.sleep(delay)
        assert last is not None
        raise last

    async def record(
        self,
        *,
        api_key_id: int | None,
        provider_id: str,
        model: str,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        cached_tokens: int = 0,
        latency_ms: int = 0,
        status: str = "ok",
        request_id: str | None = None,
        accounting_status: AccountingStatus | str = "actual",
        ttfb_ms: int | None = None,
    ) -> dict[str, Any]:
        billing = bill_usage(
            await self.db.get_price(model),
            prompt_tokens,
            completion_tokens,
            cached_tokens,
            available=accounting_status != "unavailable",
        )
        row = {
            "api_key_id": api_key_id,
            "provider_id": provider_id,
            "model": model,
            **billing,
            "latency_ms": int(latency_ms),
            "status": status,
            "request_id": request_id or f"req_{uuid.uuid4().hex[:16]}",
            "accounting_status": accounting_status,
            "created_at": utc_now_iso(),
            "ttfb_ms": int(ttfb_ms) if ttfb_ms is not None else 0,
        }
        cur = await self._execute_with_retry(
            """
            INSERT INTO usage_events(
                api_key_id, provider_id, model,
                prompt_tokens, completion_tokens, cached_tokens, total_tokens,
                cost_usd, input_cost_usd, price_version,
                input_price_per_1m_usd, output_price_per_1m_usd, cached_input_price_per_1m_usd,
                latency_ms, status, request_id, accounting_status, created_at, ttfb_ms
            ) VALUES (
                :api_key_id, :provider_id, :model,
                :prompt_tokens, :completion_tokens, :cached_tokens, :total_tokens,
                :cost_usd, :input_cost_usd, :price_version,
                :input_price_per_1m_usd, :output_price_per_1m_usd, :cached_input_price_per_1m_usd,
                :latency_ms, :status, :request_id, :accounting_status, :created_at, :ttfb_ms
            )
            """,
            row,
        )
        return _with_usage_rates({"id": int(cur.lastrowid), **row})

    async def recent(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = await self.db.fetchall(
            """
            SELECT id, api_key_id, provider_id, model, prompt_tokens, completion_tokens,
                   cached_tokens, total_tokens, cost_usd, input_cost_usd, latency_ms, status,
                   request_id, accounting_status, price_version, created_at, ttfb_ms,
                   input_price_per_1m_usd, output_price_per_1m_usd, cached_input_price_per_1m_usd
            FROM usage_events ORDER BY id DESC LIMIT ?
            """,
            (limit,),
        )
        return [_with_usage_rates(dict(row)) for row in rows]


def _with_usage_rates(row: dict[str, Any]) -> dict[str, Any]:
    row.update(usage_rates(row["prompt_tokens"], row["cached_tokens"], row["input_cost_usd"]))
    return row
