# helios/collectors/unique_trader_collector.py
"""Unique trader collector for tracking distinct traders per pool.

This module collects and tracks unique traders per pool using fee payer inference
from swap transactions, maintaining 15-second and 24-hour unique trader counts.
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set, Tuple, cast

from helios.providers.shared_get_transaction_service import (
    SharedGetTransactionClient,
    SharedGetTransactionService,
    resolve_shared_get_transaction_settings,
)
from helios.providers.ws_client import WsSubscriptionClient
from helios.providers.rpc_client import RpcClient
from helios.constants import (
    PUMPSWAP_AMM_PROGRAM_DEFAULT,
    RAYDIUM_CPMM_PROGRAM_DEFAULT,
    RAYDIUM_V4_PROGRAM_DEFAULT,
)
from helios.database.pipeline import PipelineDataAccess
from helios.schemas.unique_traders import (
    PoolTraderState,
    SYSTEM_ADDRESSES,
    TraderWindow,
)
from helios.parsers.ray_log import RayLogParser
from helios.utils.vault_balances import extract_vault_deltas, get_account_keys


VAULT_DELTA_UNIQUE_TRADER_PROGRAMS: frozenset[str] = frozenset(
    {
        PUMPSWAP_AMM_PROGRAM_DEFAULT,
        RAYDIUM_CPMM_PROGRAM_DEFAULT,
    }
)


class UniqueTraderCollector:
    """Collect and track unique traders per pool using fee payer inference.

    Strategy:
      - Subscribe to logs mentioning the pool address.
      - For supported swap notifications, fetch full transaction and extract fee payer.
      - Count unique fee payers per 15s window; approximate/compute 24h unique traders.
    """

    def __init__(
        self,
        ws_client: WsSubscriptionClient,
        rpc_client: RpcClient,
        config: Any,
        pipeline: Optional[PipelineDataAccess] = None,
        logger: Optional[Any] = None,
        transaction_fetcher: SharedGetTransactionClient | None = None,
    ) -> None:
        self.ws = ws_client
        self.rpc = rpc_client
        self.config = config
        self.pipeline = pipeline  # PipelineDataAccess; optional in monitor-only mode
        self.logger = logger
        self._transaction_fetcher = transaction_fetcher
        self._local_transaction_fetcher: SharedGetTransactionClient | None = (
            transaction_fetcher
        )
        self._logged_local_transaction_fetcher_fallback = False

        self.pool_states: Dict[str, PoolTraderState] = {}
        self._subscriptions: Dict[str, int] = {}  # pool_id -> sub_id
        self._queue: asyncio.Queue = asyncio.Queue()
        self._processor_task: Optional[asyncio.Task] = None
        self._monitor_task: Optional[asyncio.Task] = None
        self._started = False
        self._pool_mints: Dict[str, Tuple[Optional[str], Optional[str]]] = {}
        self._pool_vaults: Dict[str, Tuple[Optional[str], Optional[str]]] = {}
        self._pool_programs: Dict[str, Optional[str]] = {}

        self._raylog = RayLogParser()

        # Idempotency for persisted windows
        self._persisted_windows: Set[Tuple[str, datetime]] = set()
        self._persist_trader_windows = getattr(config, "PERSIST_TRADER_WINDOWS", False)
        self._batch_timeouts: int = 0
        self._process_loop_failures: int = 0
        self._empty_transaction_batches: int = 0

        # HLL availability (optional)
        self._use_hll = getattr(config, "USE_HLL_FOR_24H", False)
        self._hll_available = False
        if self._use_hll:
            try:
                import hyperloglog  # noqa: F401

                self._hll_available = True
            except Exception:
                self._hll_available = False
                if self.logger:
                    self._log_best_effort(
                        "warning", "HyperLogLog not available; using exact sets for 24h"
                    )
        # Optional per-window set cap when HLL is off; 0 disables the cap.
        # AppConfig is the source of truth here, so tests must opt into 0 explicitly.
        self._window_cap: int = int(config.UNIQUE_TRADER_WINDOW_CAP or 0)

    @staticmethod
    def _clean_optional_str(value: Optional[str]) -> Optional[str]:
        return (value or "").strip() or None

    def _log_best_effort(self, method_name: str, message: str, *args: Any) -> None:
        """Emit a log message without letting logger failures alter collector flow."""

        if not self.logger:
            return
        try:
            method = getattr(self.logger, method_name)
            method(message, *args)
        except TypeError:
            if not args:
                return
            try:
                method(message % args)
            except Exception:
                pass
        except Exception:
            pass

    def _get_transaction_fetcher(self) -> SharedGetTransactionClient:
        if self._local_transaction_fetcher is not None:
            return self._local_transaction_fetcher

        if not self._logged_local_transaction_fetcher_fallback:
            self._log_best_effort(
                "info",
                "UniqueTraderCollector creating local shared getTransaction fallback service; dedup is local to this collector instance only",
            )
            self._logged_local_transaction_fetcher_fallback = True

        settings = resolve_shared_get_transaction_settings(self.config)
        self._local_transaction_fetcher = SharedGetTransactionService(
            self.rpc,
            concurrency_limit=settings.concurrency_limit,
            success_ttl_seconds=settings.success_ttl_seconds,
            cache_max_entries=settings.cache_max_entries,
            metrics=None,
        )
        return self._local_transaction_fetcher

    async def _refresh_pool_metadata(self, pool_id: str) -> None:
        await self._refresh_pool_metadata_with_policy(pool_id, prefer_cached=False)

    async def _refresh_pool_metadata_with_policy(
        self, pool_id: str, *, prefer_cached: bool
    ) -> None:
        if self.pipeline is None:
            return
        try:
            row = await asyncio.to_thread(self.pipeline.get_pool_by_address, pool_id)
        except Exception:
            return
        if not isinstance(row, dict):
            return
        row_base_mint = cast(Optional[str], row.get("token1_address"))
        row_quote_mint = cast(Optional[str], row.get("token2_address"))
        row_base_vault = cast(Optional[str], row.get("token1_account"))
        row_quote_vault = cast(Optional[str], row.get("token2_account"))
        row_program_id = cast(Optional[str], row.get("program_id"))
        if prefer_cached and not self._metadata_candidate_matches_cache(
            pool_id,
            base_mint=row_base_mint,
            quote_mint=row_quote_mint,
            program_id=row_program_id,
        ):
            return
        self._cache_pool_metadata(
            pool_id,
            base_mint=row_base_mint,
            quote_mint=row_quote_mint,
            base_vault=row_base_vault,
            quote_vault=row_quote_vault,
            program_id=row_program_id,
            prefer_existing=prefer_cached,
        )

    def _cache_pool_metadata(
        self,
        pool_id: str,
        *,
        base_mint: Optional[str] = None,
        quote_mint: Optional[str] = None,
        base_vault: Optional[str] = None,
        quote_vault: Optional[str] = None,
        program_id: Optional[str] = None,
        prefer_existing: bool = False,
    ) -> None:
        cached_base_mint, cached_quote_mint = self._pool_mints.get(
            pool_id, (None, None)
        )
        cached_base_vault, cached_quote_vault = self._pool_vaults.get(
            pool_id, (None, None)
        )
        cached_program_id = self._pool_programs.get(pool_id)

        normalized_base_mint = self._clean_optional_str(base_mint)
        normalized_quote_mint = self._clean_optional_str(quote_mint)
        normalized_base_vault = self._clean_optional_str(base_vault)
        normalized_quote_vault = self._clean_optional_str(quote_vault)
        normalized_program_id = self._clean_optional_str(program_id)
        identity_changed = (
            (
                cached_program_id is not None
                and normalized_program_id is not None
                and cached_program_id != normalized_program_id
            )
            or (
                cached_base_mint is not None
                and normalized_base_mint is not None
                and cached_base_mint != normalized_base_mint
            )
            or (
                cached_quote_mint is not None
                and normalized_quote_mint is not None
                and cached_quote_mint != normalized_quote_mint
            )
        )

        if identity_changed and not prefer_existing:
            cached_base_vault = None
            cached_quote_vault = None

        if prefer_existing:
            next_base_mint = cached_base_mint or normalized_base_mint
            next_quote_mint = cached_quote_mint or normalized_quote_mint
            next_base_vault = cached_base_vault or normalized_base_vault
            next_quote_vault = cached_quote_vault or normalized_quote_vault
            next_program_id = cached_program_id or normalized_program_id
        else:
            next_base_mint = normalized_base_mint or cached_base_mint
            next_quote_mint = normalized_quote_mint or cached_quote_mint
            next_base_vault = normalized_base_vault or cached_base_vault
            next_quote_vault = normalized_quote_vault or cached_quote_vault
            next_program_id = normalized_program_id or cached_program_id

        self._pool_mints[pool_id] = (next_base_mint, next_quote_mint)
        self._pool_vaults[pool_id] = (next_base_vault, next_quote_vault)
        self._pool_programs[pool_id] = next_program_id

    def _metadata_candidate_matches_cache(
        self,
        pool_id: str,
        *,
        base_mint: Optional[str],
        quote_mint: Optional[str],
        program_id: Optional[str],
    ) -> bool:
        cached_base_mint, cached_quote_mint = self._pool_mints.get(
            pool_id, (None, None)
        )
        cached_program_id = self._pool_programs.get(pool_id)
        normalized_base_mint = self._clean_optional_str(base_mint)
        normalized_quote_mint = self._clean_optional_str(quote_mint)
        normalized_program_id = self._clean_optional_str(program_id)

        if (
            cached_program_id
            and normalized_program_id
            and cached_program_id != normalized_program_id
        ):
            return False
        if (
            cached_base_mint
            and normalized_base_mint
            and cached_base_mint != normalized_base_mint
        ):
            return False
        if (
            cached_quote_mint
            and normalized_quote_mint
            and cached_quote_mint != normalized_quote_mint
        ):
            return False
        return True

    def _needs_metadata_refresh(self, pool_id: str) -> bool:
        program_id = (self._pool_programs.get(pool_id) or "").strip() or None
        if program_id is None:
            return True
        if pool_id not in self._pool_mints:
            return True
        if program_id in VAULT_DELTA_UNIQUE_TRADER_PROGRAMS:
            base_vault, quote_vault = self._pool_vaults.get(pool_id, (None, None))
            return not base_vault or not quote_vault
        return False

    @staticmethod
    def _should_queue_notification(
        logs: Any,
        *,
        program_id: Optional[str],
        base_vault: Optional[str],
        quote_vault: Optional[str],
    ) -> bool:
        if not isinstance(logs, list):
            return False
        normalized_program = (program_id or "").strip()
        has_ray_log = any(isinstance(log, str) and "ray_log" in log for log in logs)
        if has_ray_log and (
            not normalized_program or normalized_program == RAYDIUM_V4_PROGRAM_DEFAULT
        ):
            return True
        if (
            normalized_program in VAULT_DELTA_UNIQUE_TRADER_PROGRAMS
            and base_vault
            and quote_vault
            and any(isinstance(log, str) and normalized_program in log for log in logs)
        ):
            return True
        return False

    def _is_supported_swap(
        self,
        tx_data: Dict[str, Any],
        *,
        logs: Any,
        program_id: Optional[str],
        base_mint: Optional[str],
        quote_mint: Optional[str],
        base_vault: Optional[str],
        quote_vault: Optional[str],
    ) -> bool:
        normalized_program = (program_id or "").strip()
        if normalized_program in VAULT_DELTA_UNIQUE_TRADER_PROGRAMS:
            deltas = extract_vault_deltas(
                tx_data,
                base_vault=base_vault or "",
                quote_vault=quote_vault or "",
                base_mint=base_mint,
                quote_mint=quote_mint,
            )
            if deltas is None:
                return False
            base_delta, quote_delta = deltas
            if base_delta == 0 and quote_delta == 0:
                return False
            if base_delta == 0 or quote_delta == 0:
                return False
            if (base_delta > 0 and quote_delta > 0) or (
                base_delta < 0 and quote_delta < 0
            ):
                return False
            return True

        entries = self._raylog.extract_from_logs(logs)
        if not entries:
            return False
        return any(
            e.log_type
            in (
                self._raylog.LOG_TYPE_SWAP_BASE_IN,
                self._raylog.LOG_TYPE_SWAP_BASE_OUT,
            )
            for e in entries
        )

    async def start(self) -> None:
        if self._started:
            return
        self._started = True
        self._batch_timeouts = 0
        self._process_loop_failures = 0
        self._empty_transaction_batches = 0
        self._processor_task = asyncio.create_task(self._process_loop())
        self._monitor_task = asyncio.create_task(self._monitor_memory())
        if self.logger:
            try:
                mode = "HLL" if (self._use_hll and self._hll_available) else "exact"
                self.logger.info(f"UniqueTraderCollector started (24h mode: {mode})")
            except Exception:
                pass

    async def stop(self) -> None:
        for _, sub_id in list(self._subscriptions.items()):
            try:
                await self.ws.unsubscribe(sub_id)
            except Exception:
                pass
        self._subscriptions.clear()
        tasks_to_drain: list[asyncio.Task[Any]] = []
        if self._processor_task:
            self._processor_task.cancel()
            tasks_to_drain.append(self._processor_task)
            self._processor_task = None
        if self._monitor_task:
            self._monitor_task.cancel()
            tasks_to_drain.append(self._monitor_task)
            self._monitor_task = None
        if tasks_to_drain:
            await asyncio.gather(*tasks_to_drain, return_exceptions=True)
        self._started = False

    def get_health(self, *, max_queue_size: int | None = None) -> Dict[str, Any]:
        """Return a small liveness snapshot for orchestrator-side self-healing."""

        processor_done: Optional[bool] = None
        if self._processor_task is not None:
            try:
                processor_done = self._processor_task.done()
            except Exception:
                processor_done = None
        monitor_done: Optional[bool] = None
        if self._monitor_task is not None:
            try:
                monitor_done = self._monitor_task.done()
            except Exception:
                monitor_done = None
        queue_size = self._queue.qsize()
        reason = "ok"
        is_healthy = True
        if not self._started:
            is_healthy = False
            reason = "not_started"
        elif self._processor_task is None:
            is_healthy = False
            reason = "processor_missing"
        elif processor_done:
            is_healthy = False
            reason = "processor_stopped"
        elif self._batch_timeouts > 0:
            is_healthy = False
            reason = "batch_timeout"
        elif self._process_loop_failures > 0:
            is_healthy = False
            reason = "process_loop_failure"
        elif (
            self._empty_transaction_batch_failure_threshold() > 0
            and self._empty_transaction_batches
            >= self._empty_transaction_batch_failure_threshold()
        ):
            is_healthy = False
            reason = "empty_transaction_batches"
        elif (
            max_queue_size is not None
            and max_queue_size > 0
            and queue_size > max_queue_size
        ):
            is_healthy = False
            reason = "queue_backlog"
        return {
            "is_healthy": is_healthy,
            "reason": reason,
            "queue_size": queue_size,
            "processor_task_done": processor_done,
            "monitor_task_done": monitor_done,
            "batch_timeouts": self._batch_timeouts,
            "process_loop_failures": self._process_loop_failures,
            "empty_transaction_batches": self._empty_transaction_batches,
            "subscriptions": len(self._subscriptions),
        }

    def _empty_transaction_batch_failure_threshold(self) -> int:
        try:
            threshold = int(
                getattr(self.config, "SIDE_COLLECTOR_EMPTY_TX_BATCH_FAILURES", 3)
            )
        except (TypeError, ValueError):
            threshold = 3
        return max(0, threshold)

    def _empty_transaction_batch_backoff_seconds(self) -> float:
        try:
            backoff = float(
                getattr(
                    self.config, "SIDE_COLLECTOR_EMPTY_TX_BATCH_BACKOFF_SECONDS", 1.0
                )
            )
        except (TypeError, ValueError):
            backoff = 1.0
        return max(0.0, backoff)

    def _requeue_batch_best_effort(self, batch: List[Dict[str, Any]]) -> None:
        for item in batch:
            try:
                self._queue.put_nowait(item)
            except Exception:
                pass

    async def add_pool(
        self,
        pool_id: str,
        *,
        base_mint: Optional[str] = None,
        quote_mint: Optional[str] = None,
        base_vault: Optional[str] = None,
        quote_vault: Optional[str] = None,
        program_id: Optional[str] = None,
    ) -> None:
        """Start tracking a pool (idempotent)."""
        # Initialize state
        if pool_id not in self.pool_states:
            self.pool_states[pool_id] = PoolTraderState(
                pool_id=pool_id,
                use_hll_for_24h=self._use_hll and self._hll_available,
            )
        self._cache_pool_metadata(
            pool_id,
            base_mint=base_mint,
            quote_mint=quote_mint,
            base_vault=base_vault,
            quote_vault=quote_vault,
            program_id=program_id,
        )
        if self._needs_metadata_refresh(pool_id):
            await self._refresh_pool_metadata_with_policy(
                pool_id,
                prefer_cached=any(
                    self._clean_optional_str(value) is not None
                    for value in (
                        base_mint,
                        quote_mint,
                        base_vault,
                        quote_vault,
                        program_id,
                    )
                ),
            )
        if pool_id in self._subscriptions:
            return
        sub_id = await self.ws.subscribe_logs(
            mentions=[pool_id],
            commitment="finalized",
            on_log=lambda notif: self._on_log(notif, pool_id),
        )
        self._subscriptions[pool_id] = sub_id

    async def remove_pool(self, pool_id: str) -> None:
        """Stop tracking a pool (idempotent)."""
        sub_id = self._subscriptions.pop(pool_id, None)
        if sub_id:
            try:
                await self.ws.unsubscribe(sub_id)
            except Exception:
                pass
        self.pool_states.pop(pool_id, None)
        self._pool_mints.pop(pool_id, None)
        self._pool_vaults.pop(pool_id, None)
        self._pool_programs.pop(pool_id, None)

    async def _on_log(self, notification: Dict[str, Any], pool_id: str) -> None:
        value = notification.get("value", {})
        signature = value.get("signature")
        logs = value.get("logs", [])
        if not signature:
            return
        program_id = self._pool_programs.get(pool_id)
        base_mint, quote_mint = self._pool_mints.get(pool_id, (None, None))
        base_vault, quote_vault = self._pool_vaults.get(pool_id, (None, None))
        if not self._should_queue_notification(
            logs,
            program_id=program_id,
            base_vault=base_vault,
            quote_vault=quote_vault,
        ):
            return
        await self._queue.put(
            {
                "signature": signature,
                "logs": logs,
                "pool_id": pool_id,
                "program_id": program_id,
                "base_mint": base_mint,
                "quote_mint": quote_mint,
                "base_vault": base_vault,
                "quote_vault": quote_vault,
                "slot": value.get("slot", 0),
            }
        )

    async def _process_loop(self) -> None:
        while self._started:
            try:
                batch: List[Dict[str, Any]] = []
                for _ in range(int(getattr(self.config, "BATCH_SIZE", 100))):
                    try:
                        batch.append(self._queue.get_nowait())
                    except asyncio.QueueEmpty:
                        break
                if not batch:
                    await asyncio.sleep(0.1)
                    continue
                try:
                    empty_batches_before = self._empty_transaction_batches
                    await asyncio.wait_for(
                        self._process_batch(batch),
                        timeout=float(
                            getattr(
                                self.config,
                                "SIDE_COLLECTOR_BATCH_TIMEOUT_SECONDS",
                                120,
                            )
                        ),
                    )
                    if self._empty_transaction_batches > empty_batches_before:
                        await asyncio.sleep(
                            self._empty_transaction_batch_backoff_seconds()
                        )
                except asyncio.TimeoutError:
                    self._batch_timeouts += 1
                    self._requeue_batch_best_effort(batch)
                    self._log_best_effort(
                        "error",
                        "Unique trader processor batch timeout size=%s",
                        len(batch),
                    )
                except Exception as e:
                    self._process_loop_failures += 1
                    self._log_best_effort(
                        "error",
                        "Unique trader processor batch failed size=%s err=%s",
                        len(batch),
                        type(e).__name__,
                    )
                    await asyncio.sleep(1)
            except Exception as e:
                self._process_loop_failures += 1
                if self.logger:
                    try:
                        self.logger.error(f"Unique trader processor error: {e}")
                    except Exception:
                        pass
                await asyncio.sleep(1)

    async def _process_batch(self, batch: List[Dict[str, Any]]) -> None:
        # Fetch transactions
        signatures = [b["signature"] for b in batch]
        try:
            results = await self._get_transaction_fetcher().fetch_many(signatures)
        except Exception:
            self._requeue_batch_best_effort(batch)
            raise
        if results and not any(isinstance(res, dict) for res in results):
            self._empty_transaction_batches += 1
            self._requeue_batch_best_effort(batch)
            self._log_best_effort(
                "warning",
                "Unique trader getTransaction returned no usable payloads batch=%s consecutive=%s",
                len(batch),
                self._empty_transaction_batches,
            )
            return
        self._empty_transaction_batches = 0
        for item, res in zip(batch, results):
            if isinstance(res, BaseException) or not isinstance(res, dict):
                continue
            meta = res.get("meta") or {}
            if isinstance(meta, dict) and meta.get("err"):
                continue
            if not self._is_supported_swap(
                res,
                logs=item["logs"],
                program_id=item.get("program_id"),
                base_mint=item.get("base_mint"),
                quote_mint=item.get("quote_mint"),
                base_vault=item.get("base_vault"),
                quote_vault=item.get("quote_vault"),
            ):
                continue
            # Extract fee payer
            try:
                keys = get_account_keys(res)
                fee_payer = keys[0] if keys else None
            except Exception:
                fee_payer = None
            if not fee_payer:
                continue
            if (
                getattr(self.config, "EXCLUDE_SYSTEM_ADDRESSES", True)
                and fee_payer in SYSTEM_ADDRESSES
            ):
                is_valid = False
            else:
                is_valid = True

            if not is_valid:
                continue
            pool_id = item["pool_id"]
            state = self.pool_states.get(pool_id)
            if not state:
                state = PoolTraderState(
                    pool_id=pool_id,
                    use_hll_for_24h=self._use_hll and self._hll_available,
                )
                self.pool_states[pool_id] = state

            # Use actual on-chain block time when available for alignment
            block_time = res.get("blockTime")
            tx_ts = (
                datetime.fromtimestamp(block_time, tz=timezone.utc)
                if block_time
                else datetime.now(timezone.utc)
            )
            # Update 15s window
            self._update_15s(state, fee_payer, tx_ts)
            # Update 24h tracking
            self._update_24h(state, fee_payer)

    def _update_15s(
        self, state: PoolTraderState, trader_address: str, now: datetime
    ) -> None:
        start = self._align_to_15s(now)
        end = start + timedelta(seconds=15)
        if (
            not state.current_15s_window
            or state.current_15s_window.window_start != start
        ):
            # Move previous to rolling and prune
            if state.current_15s_window:
                state.rolling_24h_windows.append(state.current_15s_window)
                cutoff = now - timedelta(hours=24)
                state.rolling_24h_windows = [
                    w for w in state.rolling_24h_windows if w.window_start >= cutoff
                ]
            state.current_15s_window = TraderWindow(
                pool_id=state.pool_id,
                window_start=start,
                window_end=end,
                window_type="15s",
            )
        win = state.current_15s_window
        before = len(win.unique_addresses)
        # Enforce per-window cap only when HLL is not active (cap is unnecessary with HLL)
        if self._window_cap > 0 and not (state.use_hll_for_24h and self._hll_available):
            if before >= self._window_cap:
                first_cap = not win.capped
                win.capped = True
                win.cap_dropped_count += 1
                if first_cap and self.logger:
                    try:
                        self.logger.info(
                            f"TRADER_WINDOW_CAPPED pool={state.pool_id} start={win.window_start.isoformat()} cap={self._window_cap}"
                        )
                    except Exception:
                        pass
                # Do not add new address beyond cap; keep processed count for throughput
            else:
                win.unique_addresses.add(trader_address)
        else:
            win.unique_addresses.add(trader_address)
        after = len(win.unique_addresses)
        if after > before:
            win.unique_count = after
        win.processed_transactions += 1
        win.last_update = now
        state.unique_traders_15s = after

    def _update_24h(self, state: PoolTraderState, trader_address: str) -> None:
        if state.use_hll_for_24h and self._hll_available:
            try:
                if state.hll_24h_sketch is None:
                    import hyperloglog

                    state.hll_24h_sketch = hyperloglog.HyperLogLog(
                        error_rate=getattr(self.config, "HLL_ERROR_RATE", 0.02)
                    )
                sketch = cast(Any, state.hll_24h_sketch)
                sketch.add(trader_address)
                state.unique_traders_24h = len(sketch)
                return
            except Exception:
                pass
        # Fallback exact: union across windows + current
        all_24h: Set[str] = set()
        for w in state.rolling_24h_windows:
            all_24h.update(w.unique_addresses)
        if state.current_15s_window:
            all_24h.update(state.current_15s_window.unique_addresses)
        state.unique_traders_24h = len(all_24h)

    async def flush_persistence(self, now: Optional[datetime] = None) -> None:
        if not (self.pipeline and self._persist_trader_windows):
            return
        now = now or datetime.now(timezone.utc)
        cutoff = now - timedelta(hours=24)
        self._persisted_windows = {
            (pid, ws) for (pid, ws) in self._persisted_windows if ws >= cutoff
        }
        rows: List[Dict[str, Any]] = []
        # Track the window objects corresponding to rows so we can clear sets post-persist when HLL is active
        windows_for_persist: List[Tuple[str, TraderWindow]] = []
        for pool_id, state in self.pool_states.items():
            for w in state.rolling_24h_windows:
                key = (pool_id, w.window_start)
                if key in self._persisted_windows:
                    continue
                windows_for_persist.append((pool_id, w))
                rows.append(
                    {
                        "pool_id": w.pool_id,
                        "window_start": w.window_start,
                        "window_end": w.window_end,
                        "window_type": w.window_type,
                        "unique_traders_count": len(w.unique_addresses),
                        "new_traders_count": w.new_traders,
                        "processed_transactions": w.processed_transactions,
                        "top_traders": None,
                    }
                )
        if rows:
            try:
                # First try batch insert (off event loop)
                t0 = time.time()
                await asyncio.to_thread(self.pipeline.store_trader_windows, rows)
                # Mark as persisted only after successful write
                for r in rows:
                    self._persisted_windows.add((r["pool_id"], r["window_start"]))
                # If HLL is active for this pool, clear historical sets to reclaim memory
                for pool_id, w in windows_for_persist:
                    st = self.pool_states.get(pool_id)
                    if st and (st.use_hll_for_24h and self._hll_available):
                        try:
                            w.unique_addresses.clear()
                            w.addresses_cleared = True
                        except Exception:
                            pass
                if self.logger:
                    try:
                        dur = int((time.time() - t0) * 1000)
                        self.logger.info(
                            f"WINDOW_PERSISTED type=traders count={len(rows)} dur_ms={dur}"
                        )
                    except Exception:
                        pass
            except Exception as e:
                # Batch failed — retry in smaller chunks to maximize successful persistence
                failed_total = 0
                persisted_total = 0
                chunk_size = 10
                if self.logger:
                    try:
                        self.logger.error(
                            f"Failed to persist unique trader windows batch: {e}"
                        )
                    except Exception:
                        pass
                for i in range(0, len(rows), chunk_size):
                    chunk = rows[i : i + chunk_size]
                    chunk_windows = windows_for_persist[i : i + chunk_size]
                    try:
                        await asyncio.to_thread(
                            self.pipeline.store_trader_windows, chunk
                        )
                        for r in chunk:
                            self._persisted_windows.add(
                                (r["pool_id"], r["window_start"])
                            )
                        # Clear sets for HLL pools for these successfully persisted chunk windows
                        for pool_id, w in chunk_windows:
                            st = self.pool_states.get(pool_id)
                            if st and (st.use_hll_for_24h and self._hll_available):
                                try:
                                    w.unique_addresses.clear()
                                    w.addresses_cleared = True
                                except Exception:
                                    pass
                        persisted_total += len(chunk)
                    except Exception as ce:
                        failed_total += len(chunk)
                        if self.logger:
                            try:
                                self.logger.error(
                                    f"Unique trader windows chunk persist failed index={i} size={len(chunk)} error={ce}"
                                )
                            except Exception:
                                pass
                # Track aggregate results
                self._persistence_errors = getattr(self, "_persistence_errors", 0) + (
                    failed_total if failed_total > 0 else 1
                )

    def get_trader_counts(self, pool_id: str) -> Dict[str, int]:
        if pool_id not in self.pool_states:
            return {"unique_traders_15s": 0, "unique_traders_24h": 0}
        st = self.pool_states[pool_id]
        return {
            "unique_traders_15s": st.unique_traders_15s,
            "unique_traders_24h": st.unique_traders_24h,
        }

    async def _monitor_memory(self) -> None:
        while self._started:
            try:
                entries_total = 0
                windows_total = 0
                for st in self.pool_states.values():
                    if st.current_15s_window:
                        entries_total += len(st.current_15s_window.unique_addresses)
                        windows_total += 1
                    for w in st.rolling_24h_windows:
                        entries_total += len(w.unique_addresses)
                        windows_total += 1
                approx_mb = (entries_total * 50) / (1024 * 1024)
                threshold = getattr(self.config, "MEMORY_THRESHOLD_MB", 1000)
                if self.logger:
                    try:
                        if approx_mb > threshold:
                            self.logger.warning(
                                f"UniqueTraderCollector memory ~{approx_mb:.1f}MB windows={windows_total} entries={entries_total} "
                                f"hll={'on' if (self._use_hll and self._hll_available) else 'off'} cap={self._window_cap}"
                            )
                        else:
                            self.logger.debug(
                                f"UniqueTraderCollector memory ~{approx_mb:.1f}MB windows={windows_total} entries={entries_total}"
                            )
                    except Exception:
                        pass
                await asyncio.sleep(300)
            except Exception:
                await asyncio.sleep(300)

    def _align_to_15s(self, dt: datetime) -> datetime:
        sec = (dt.second // 15) * 15
        return dt.replace(second=sec, microsecond=0)
