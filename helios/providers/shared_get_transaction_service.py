"""Shared raw `getTransaction` coalescing and short-lived caching."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Protocol

from helios.monitoring.metrics_get_transaction import SharedGetTransactionMetrics
from helios.providers.rpc_client import RpcClient

RawTransactionResult = dict[str, Any]
_GET_TRANSACTION_METHOD = "getTransaction"


@dataclass(frozen=True)
class SharedGetTransactionSettings:
    """Resolved runtime settings for shared raw transaction fetching."""

    concurrency_limit: int
    success_ttl_seconds: int
    cache_max_entries: int


@dataclass(frozen=True)
class SharedGetTransactionCacheEntry:
    """Short-lived cached raw transaction payload."""

    result: RawTransactionResult
    expires_at_monotonic: float


class SharedGetTransactionClient(Protocol):
    """Narrow client contract used by collectors in Phase 3."""

    async def fetch(self, signature: str) -> RawTransactionResult | None:
        """Return one raw `getTransaction` payload or `None`."""

    async def fetch_many(
        self, signatures: list[str]
    ) -> list[RawTransactionResult | None]:
        """Return raw `getTransaction` payloads in the same order as the input."""


def resolve_shared_get_transaction_settings(
    config: object,
    *,
    default_concurrency_limit: Any | None = None,
) -> SharedGetTransactionSettings:
    """Resolve shared fetcher settings with thin-config-safe defaults."""

    volume_gettx_concurrency = _coerce_int(
        getattr(config, "VOLUME_GETTX_CONCURRENCY", 10), 10
    )
    resolved_default_concurrency = (
        _coerce_int(default_concurrency_limit, volume_gettx_concurrency + 100)
        if default_concurrency_limit is not None
        else volume_gettx_concurrency + 100
    )
    return SharedGetTransactionSettings(
        concurrency_limit=_coerce_int(
            getattr(
                config,
                "SHARED_GETTRANSACTION_CONCURRENCY",
                resolved_default_concurrency,
            ),
            resolved_default_concurrency,
        ),
        success_ttl_seconds=_coerce_int(
            getattr(config, "SHARED_GETTRANSACTION_SUCCESS_TTL_SECONDS", 2), 2
        ),
        cache_max_entries=_coerce_int(
            getattr(config, "SHARED_GETTRANSACTION_CACHE_MAX_ENTRIES", 10000), 10000
        ),
    )


class SharedGetTransactionService:
    """Deduplicate raw `getTransaction` fetches within one process."""

    def __init__(
        self,
        rpc_client: RpcClient,
        *,
        concurrency_limit: int,
        success_ttl_seconds: int | float,
        cache_max_entries: int,
        metrics: SharedGetTransactionMetrics | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        if concurrency_limit < 1:
            raise ValueError("concurrency_limit must be >= 1")
        if success_ttl_seconds < 0:
            raise ValueError("success_ttl_seconds must be >= 0")
        if cache_max_entries < 1:
            raise ValueError("cache_max_entries must be >= 1")

        self._rpc_client = rpc_client
        self._concurrency_limit = concurrency_limit
        self._success_ttl_seconds = float(success_ttl_seconds)
        self._cache_max_entries = cache_max_entries
        self._metrics = metrics
        self._logger = logger or logging.getLogger(__name__)
        self._lock = asyncio.Lock()
        self._network_semaphore = asyncio.Semaphore(concurrency_limit)
        self._inflight: dict[str, asyncio.Task[RawTransactionResult | None]] = {}
        self._success_cache: OrderedDict[str, SharedGetTransactionCacheEntry] = (
            OrderedDict()
        )
        self._set_gauge_best_effort(
            getattr(self._metrics, "g_inflight_requests_active", None), 0
        )
        self._set_gauge_best_effort(
            getattr(self._metrics, "g_cache_entries_active", None), 0
        )

    async def fetch(self, signature: str) -> RawTransactionResult | None:
        """Fetch one raw transaction payload with in-flight deduplication."""

        now = time.monotonic()
        task_to_wait: asyncio.Task[RawTransactionResult | None]

        async with self._lock:
            self._prune_expired_cache_prefix_locked(now)
            cached = self._success_cache.get(signature)
            if cached is not None:
                if cached.expires_at_monotonic > now:
                    self._inc_counter_best_effort(
                        getattr(self._metrics, "c_cache_hits_total", None)
                    )
                    self._update_cache_entries_gauge_locked()
                    return cached.result
                self._success_cache.pop(signature, None)
                self._update_cache_entries_gauge_locked()

            existing_task = self._inflight.get(signature)
            if existing_task is not None:
                self._inc_counter_best_effort(
                    getattr(self._metrics, "c_coalesced_waits_total", None)
                )
                task_to_wait = existing_task
            else:
                self._inc_counter_best_effort(
                    getattr(self._metrics, "c_network_misses_total", None)
                )
                task_to_wait = asyncio.create_task(self._run_fetch(signature))
                self._inflight[signature] = task_to_wait
                self._update_inflight_gauge_locked()

        # One caller cancelling their await should not cancel the shared in-flight
        # fetch that other coalesced waiters still depend on.
        return await asyncio.shield(task_to_wait)

    async def fetch_many(
        self, signatures: list[str]
    ) -> list[RawTransactionResult | None]:
        """Fetch many raw transaction payloads while preserving input order."""

        if not signatures:
            return []
        return await asyncio.gather(
            *(self.fetch(signature) for signature in signatures)
        )

    async def _run_fetch(self, signature: str) -> RawTransactionResult | None:
        result: RawTransactionResult | None = None
        try:
            result = await self._fetch_from_network(signature)
            return result
        finally:
            async with self._lock:
                if result is not None and self._success_ttl_seconds > 0:
                    self._success_cache[signature] = SharedGetTransactionCacheEntry(
                        result=result,
                        expires_at_monotonic=(
                            time.monotonic() + self._success_ttl_seconds
                        ),
                    )
                    self._evict_cache_overflow_locked()
                self._inflight.pop(signature, None)
                self._update_inflight_gauge_locked()
                self._update_cache_entries_gauge_locked()

    async def _fetch_from_network(self, signature: str) -> RawTransactionResult | None:
        async with self._network_semaphore:
            try:
                return await self._call_get_transaction(
                    signature, include_max_supported_version=True
                )
            except Exception as primary_exc:
                self._inc_counter_best_effort(
                    getattr(self._metrics, "c_fallback_retries_total", None)
                )
                self._log_best_effort(
                    logging.DEBUG,
                    (
                        "Shared getTransaction primary fetch failed for %s: %s; "
                        "retrying without explicit maxSupportedTransactionVersion"
                    ),
                    signature,
                    primary_exc,
                )
                try:
                    return await self._call_get_transaction(
                        signature, include_max_supported_version=False
                    )
                except Exception as fallback_exc:
                    self._inc_counter_best_effort(
                        getattr(self._metrics, "c_errors_total", None)
                    )
                    self._log_best_effort(
                        logging.WARNING,
                        (
                            "Shared getTransaction failed for %s after fallback. "
                            "primary=%s fallback=%s"
                        ),
                        signature,
                        primary_exc,
                        fallback_exc,
                    )
                    return None

    async def _call_get_transaction(
        self, signature: str, *, include_max_supported_version: bool
    ) -> RawTransactionResult | None:
        params: list[Any] = [
            signature,
            {
                "encoding": "jsonParsed",
                "commitment": "finalized",
            },
        ]
        if include_max_supported_version:
            params[1]["maxSupportedTransactionVersion"] = 0
        result = await self._rpc_client.call(_GET_TRANSACTION_METHOD, params)
        return result if isinstance(result, dict) else None

    def _prune_expired_cache_prefix_locked(self, now_monotonic: float) -> None:
        pruned_any = False
        while self._success_cache:
            oldest_signature = next(iter(self._success_cache))
            oldest_entry = self._success_cache[oldest_signature]
            if oldest_entry.expires_at_monotonic > now_monotonic:
                break
            self._success_cache.popitem(last=False)
            pruned_any = True
        if pruned_any:
            self._update_cache_entries_gauge_locked()

    def _evict_cache_overflow_locked(self) -> None:
        while len(self._success_cache) > self._cache_max_entries:
            self._success_cache.popitem(last=False)

    def _update_inflight_gauge_locked(self) -> None:
        self._set_gauge_best_effort(
            getattr(self._metrics, "g_inflight_requests_active", None),
            len(self._inflight),
        )

    def _update_cache_entries_gauge_locked(self) -> None:
        self._set_gauge_best_effort(
            getattr(self._metrics, "g_cache_entries_active", None),
            len(self._success_cache),
        )

    @staticmethod
    def _inc_counter_best_effort(counter: Any) -> None:
        if counter is None:
            return
        try:
            counter.inc()
        except Exception:
            pass

    @staticmethod
    def _set_gauge_best_effort(gauge: Any, value: int) -> None:
        if gauge is None:
            return
        try:
            gauge.set(float(value))
        except Exception:
            pass

    def _log_best_effort(self, level: int, message: str, *args: object) -> None:
        try:
            if self._logger is not None:
                self._logger.log(level, message, *args)
        except Exception:
            pass


def _coerce_int(value: Any, default: int) -> int:
    try:
        if value is None:
            return default
        return int(value)
    except (TypeError, ValueError):
        return default
