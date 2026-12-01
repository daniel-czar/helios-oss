# helios/collectors/volume_collector.py
"""Volume collector for tracking swap transactions and trading volumes.

This module subscribes to WebSocket events and processes swap transactions to
calculate 15-second and 24-hour trading volumes for monitored pools.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone, timedelta
from decimal import Decimal
import time
from typing import Any, Dict, List, Literal, Optional, Set, Tuple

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
    USDC_MINT_ADDRESS,
    USDT_MINT_ADDRESS,
    USD1_MINT_ADDRESS,
    WSOL_MINT_ADDRESS,
    RAYDIUM_V4_PROGRAM_DEFAULT,
)
from helios.parsers.swap_instruction import SwapInstructionParser
from helios.parsers.ray_log import RayLogParser
from helios.calculators.volume_calculator import VolumeCalculator
from helios.database.pipeline import PipelineDataAccess
from helios.database.sources import DataSource, WriteContext
from helios.decoders.pumpswap_amm import (
    PumpSwapPoolState,
    parse_pumpswap_pool_state_b64,
)
from helios.decoders.raydium_cpmm import (
    CPMMPoolState,
    parse_raydium_cpmm_pool_state_b64,
)
from helios.schemas.volume import SwapTransaction, InstructionType, SwapDirection
from helios.utils.pricing_leg import select_base_currency_leg
from helios.utils.swap_pricing import calculate_swap_price
from helios.utils.token_decimals import get_known_decimals
from helios.utils.vault_balances import extract_vault_deltas, get_account_keys
from helios.monitoring.metrics_base import CounterMetricProtocol, init_metrics


VAULT_DELTA_VOLUME_PROGRAMS: frozenset[str] = frozenset(
    {
        PUMPSWAP_AMM_PROGRAM_DEFAULT,
        RAYDIUM_CPMM_PROGRAM_DEFAULT,
    }
)


class VolumeCollector:
    """Collect and calculate trading volumes from swap transactions."""

    def __init__(
        self,
        ws_client: WsSubscriptionClient,
        rpc_client: RpcClient,
        config: Any,
        price_oracle: Any,
        logger: Optional[Any] = None,
        pipeline: Optional[PipelineDataAccess] = None,
        transaction_fetcher: SharedGetTransactionClient | None = None,
    ) -> None:
        self.ws = ws_client
        self.rpc = rpc_client
        self.config = config
        self.price_oracle = price_oracle
        self.logger = logger
        self.pipeline = pipeline  # PipelineDataAccess; optional in monitor-only mode
        self._transaction_fetcher = transaction_fetcher
        self._local_transaction_fetcher: SharedGetTransactionClient | None = (
            transaction_fetcher
        )
        self._logged_local_transaction_fetcher_fallback = False

        self.instruction_parser = SwapInstructionParser()
        self.log_parser = RayLogParser()
        self.calculator = VolumeCalculator(config)

        self._subscriptions: Dict[str, int] = {}  # pool_id -> subscription_id
        self._processing_queue: asyncio.Queue = asyncio.Queue()
        self._processor_task: Optional[asyncio.Task] = None
        self._decimals_cache: Dict[str, int] = {}
        self._started = False
        # One-time info log guard when volume window persistence is disabled
        self._logged_windows_disabled: bool = False

        # Per-pool swap persistence gate (pipeline_state).
        # Key: pool_id -> (enabled, checked_at_epoch_s)
        self._swap_persist_gate_cache: Dict[str, Tuple[bool, float]] = {}
        self._swap_persist_gate_ttl_s: int = 60

        # Idempotency tracking for persisted windows: (pool_id, window_start)
        self._persisted_windows: Set[Tuple[str, datetime]] = set()

        # Per-pool vault pubkeys (optional; enables postTokenBalances reserve extraction)
        self._pool_vaults: Dict[str, Tuple[Optional[str], Optional[str]]] = {}
        self._pool_programs: Dict[str, Optional[str]] = {}
        self._vault_hydration_failures: Dict[str, float] = {}
        self._vault_hydration_retry_s: int = 300

        # Persistence metrics (best-effort counters)
        self._windows_persisted_count: int = 0
        self._swaps_persisted_count: int = 0
        self._persistence_errors: int = 0
        self._parse_errors: int = 0
        self._batch_timeouts: int = 0
        self._process_loop_failures: int = 0
        self._empty_transaction_batches: int = 0

        self._raydium_program = RAYDIUM_V4_PROGRAM_DEFAULT

        # Optional enhancement: align volume window anchors to on-chain blockTime
        # rather than local processing time to reduce drift vs unique trader windows.
        #
        # Config flag: VOLUME_ALIGN_TO_BLOCKTIME (bool)
        #   - Default: False (legacy behavior)
        #   - When True: window anchor = swap.timestamp (UTC, tz-aware) with
        #     defensive fallback to processing time if timestamp is missing/naive.
        #   - Risk: window boundaries change slightly; enable after staging verification.
        self._align_to_blocktime: bool = bool(
            getattr(config, "VOLUME_ALIGN_TO_BLOCKTIME", False)
        )

        self._prefer_reserves: bool = bool(
            getattr(config, "VOLUME_PRICE_FROM_RESERVES", False)
        )
        self._use_post_token_balances: bool = bool(
            getattr(config, "VOLUME_RESERVES_FROM_POSTTOKENBALANCES", True)
        )

        self._ratio_min_usd = self._coerce_decimal(
            getattr(config, "VOLUME_RATIO_PRICE_MIN_USD", Decimal("1")),
            Decimal("1"),
        )
        self._ratio_min_sol = self._coerce_decimal(
            getattr(config, "VOLUME_RATIO_PRICE_MIN_SOL", Decimal("0.01")),
            Decimal("0.01"),
        )

        # Pricing/reserves observability (best-effort, low-cardinality)
        self._c_pricing_events: CounterMetricProtocol | None
        self._c_pricing_volume_usd: CounterMetricProtocol | None
        self._c_reserve_source: CounterMetricProtocol | None
        try:
            fac = init_metrics("rpc")
            self._c_pricing_events = fac.mk_counter(
                "pricing_events_total",
                "Swap pricing decisions",
                labelnames=("component", "status", "source"),
            )
            self._c_pricing_volume_usd = fac.mk_counter(
                "pricing_volume_usd_total",
                "Swap USD volume weighted by pricing status/source",
                labelnames=("component", "status", "source"),
            )
            self._c_reserve_source = fac.mk_counter(
                "volume_reserve_source_total",
                "Reserve extraction source for VolumeCollector",
                labelnames=("vault_source",),
            )
        except Exception:
            self._c_pricing_events = None
            self._c_pricing_volume_usd = None
            self._c_reserve_source = None

    @staticmethod
    def _coerce_decimal(value: Any, default: Decimal) -> Decimal:
        if isinstance(value, Decimal):
            return value
        try:
            return Decimal(str(value))
        except Exception:
            return default

    def _log_best_effort(self, method_name: str, message: str, *args: Any) -> None:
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
                "VolumeCollector creating local shared getTransaction fallback service; dedup is local to this collector instance only",
            )
            self._logged_local_transaction_fetcher_fallback = True

        try:
            legacy_concurrency_limit = max(
                1, int(getattr(self.config, "VOLUME_GETTX_CONCURRENCY", 10))
            )
        except (TypeError, ValueError):
            legacy_concurrency_limit = 10

        settings = resolve_shared_get_transaction_settings(
            self.config,
            default_concurrency_limit=legacy_concurrency_limit,
        )
        self._local_transaction_fetcher = SharedGetTransactionService(
            self.rpc,
            concurrency_limit=settings.concurrency_limit,
            success_ttl_seconds=settings.success_ttl_seconds,
            cache_max_entries=settings.cache_max_entries,
            metrics=None,
        )
        return self._local_transaction_fetcher

    async def start(self) -> None:
        if self._started:
            return
        self._started = True
        self._batch_timeouts = 0
        self._process_loop_failures = 0
        self._empty_transaction_batches = 0
        self._processor_task = asyncio.create_task(self._process_swaps())
        self._log_best_effort("info", "Volume collector started")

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
        queue_size = self._processing_queue.qsize()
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
                self._processing_queue.put_nowait(item)
            except Exception:
                pass

    async def add_pool(
        self,
        pool_id: str,
        base_mint: str,
        quote_mint: str,
        *,
        base_vault: Optional[str] = None,
        quote_vault: Optional[str] = None,
        program_id: Optional[str] = None,
    ) -> None:
        """Start monitoring a pool for volume (idempotent)."""
        # Always refresh cached metadata (idempotent calls may provide vaults later).
        bv = (base_vault or "").strip() or None
        qv = (quote_vault or "").strip() or None
        program = (program_id or "").strip() or None
        cached_bv, cached_qv = self._pool_vaults.get(pool_id, (None, None))
        cached_program = (self._pool_programs.get(pool_id) or "").strip() or None
        program_changed = (
            program is not None
            and cached_program is not None
            and program != cached_program
        )
        if not program_changed:
            if bv is None:
                bv = cached_bv
            if qv is None:
                qv = cached_qv
        if program is None:
            program = cached_program

        # Optional: lazy-load vault pubkeys from DB when not provided.
        if (bv is None or qv is None or program is None) and self.pipeline is not None:
            try:
                row = await asyncio.to_thread(
                    self.pipeline.get_pool_by_address, pool_id
                )
                if isinstance(row, dict):
                    if bv is None:
                        bv = (row.get("token1_account") or "").strip() or None
                    if qv is None:
                        qv = (row.get("token2_account") or "").strip() or None
                    if program is None:
                        program = (row.get("program_id") or "").strip() or None
            except Exception:
                pass

        if (bv is None or qv is None) and program in VAULT_DELTA_VOLUME_PROGRAMS:
            hydrated = await self._hydrate_vaults_from_pool_state(
                pool_id=pool_id,
                program_id=program,
                base_mint=base_mint,
                quote_mint=quote_mint,
            )
            if hydrated is not None:
                bv, qv = hydrated

        self._pool_vaults[pool_id] = (bv, qv)
        self._pool_programs[pool_id] = program

        if pool_id in self._subscriptions:
            await self._cache_decimals(base_mint, quote_mint)
            return  # Already subscribed, avoid duplicates

        self._subscriptions[pool_id] = 0
        try:
            sub_id = await self.ws.subscribe_logs(
                mentions=[pool_id],
                commitment="finalized",
                on_log=lambda notif: self._on_log_received(
                    notif, pool_id, base_mint, quote_mint
                ),
            )
        except Exception:
            self._subscriptions.pop(pool_id, None)
            self._pool_vaults.pop(pool_id, None)
            self._pool_programs.pop(pool_id, None)
            self._vault_hydration_failures.pop(pool_id, None)
            raise
        self._subscriptions[pool_id] = sub_id
        await self._cache_decimals(base_mint, quote_mint)

    async def remove_pool(self, pool_id: str) -> None:
        sub_id = self._subscriptions.pop(pool_id, None)
        self._pool_vaults.pop(pool_id, None)
        self._pool_programs.pop(pool_id, None)
        self._vault_hydration_failures.pop(pool_id, None)
        self._swap_persist_gate_cache.pop(pool_id, None)
        self._persisted_windows = {
            (pid, window_start)
            for (pid, window_start) in self._persisted_windows
            if pid != pool_id
        }
        self._drop_pool_volume_state(pool_id)
        if sub_id:
            try:
                await self.ws.unsubscribe(sub_id)
            except Exception:
                pass

    def _drop_pool_volume_state(self, pool_id: str) -> None:
        remover = getattr(self.calculator, "remove_pool", None)
        if callable(remover):
            remover(pool_id)
            return
        states = getattr(self.calculator, "pool_states", None)
        if isinstance(states, dict):
            states.pop(pool_id, None)

    def _should_accept_pool_event(self, pool_id: str) -> bool:
        if not self._started:
            return True
        return pool_id in self._subscriptions

    def _on_log_received(
        self,
        notification: Dict[str, Any],
        pool_id: str,
        base_mint: str,
        quote_mint: str,
    ) -> None:
        if not self._should_accept_pool_event(pool_id):
            return
        base_vault, quote_vault = self._pool_vaults.get(pool_id, (None, None))
        asyncio.create_task(
            self._queue_potential_swap(
                notification, pool_id, base_mint, quote_mint, base_vault, quote_vault
            )
        )

    async def _queue_potential_swap(
        self,
        notification: Dict[str, Any],
        pool_id: str,
        base_mint: str,
        quote_mint: str,
        base_vault: Optional[str],
        quote_vault: Optional[str],
    ) -> None:
        try:
            if not self._should_accept_pool_event(pool_id):
                return
            value = notification.get("value", {})
            signature = value.get("signature")
            logs = value.get("logs", [])
            if not signature:
                return
            program_id = self._pool_programs.get(pool_id)
            if not self._should_queue_notification(
                logs,
                program_id=program_id,
                base_vault=base_vault,
                quote_vault=quote_vault,
            ):
                return
            await self._processing_queue.put(
                {
                    "signature": signature,
                    "logs": logs,
                    "pool_id": pool_id,
                    "base_mint": base_mint,
                    "quote_mint": quote_mint,
                    "base_vault": base_vault,
                    "quote_vault": quote_vault,
                    "program_id": program_id,
                    "slot": value.get("slot", 0),
                }
            )
        except Exception as e:
            if self.logger:
                try:
                    self.logger.error(f"Error queuing swap: {e}")
                except Exception:
                    pass

    async def _process_swaps(self) -> None:
        while self._started:
            try:
                batch: List[Dict[str, Any]] = []
                for _ in range(int(getattr(self.config, "VOLUME_BATCH_SIZE", 100))):
                    try:
                        batch.append(self._processing_queue.get_nowait())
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
                        "Volume processor batch timeout size=%s",
                        len(batch),
                    )
                except Exception as e:
                    self._process_loop_failures += 1
                    self._log_best_effort(
                        "error",
                        "Volume processor batch failed size=%s err=%s",
                        len(batch),
                        type(e).__name__,
                    )
                    await asyncio.sleep(1)
            except Exception as e:
                self._process_loop_failures += 1
                if self.logger:
                    try:
                        self.logger.error(f"Swap processor error: {e}")
                    except Exception:
                        pass
                await asyncio.sleep(1)

    async def _process_batch(self, batch: List[Dict[str, Any]]) -> None:
        active_batch = [
            item
            for item in batch
            if self._should_accept_pool_event(str(item.get("pool_id") or ""))
        ]
        if not active_batch:
            return

        now_processing = datetime.now(timezone.utc)
        signatures = [b["signature"] for b in active_batch]
        try:
            transactions = await self._fetch_transactions(signatures)
        except Exception:
            self._requeue_batch_best_effort(active_batch)
            raise
        if transactions and not any(tx is not None for tx in transactions):
            self._empty_transaction_batches += 1
            self._requeue_batch_best_effort(active_batch)
            self._log_best_effort(
                "warning",
                "Volume getTransaction returned no usable payloads batch=%s consecutive=%s",
                len(active_batch),
                self._empty_transaction_batches,
            )
            return
        self._empty_transaction_batches = 0

        for item, tx in zip(active_batch, transactions):
            pool_id = str(item.get("pool_id") or "")
            if not self._should_accept_pool_event(pool_id):
                continue
            if not tx:
                continue
            try:
                swap = await self._parse_swap_transaction(
                    tx,
                    item["logs"],
                    pool_id,
                    item["base_mint"],
                    item["quote_mint"],
                    item.get("base_vault"),
                    item.get("quote_vault"),
                    item["slot"],
                    item.get("program_id"),
                )
                if not self._should_accept_pool_event(pool_id):
                    continue
                if swap and swap.is_valid:
                    await self._calculate_usd_value(swap)
                    if not self._should_accept_pool_event(pool_id):
                        continue
                    if not swap.is_valid or swap.volume_usd is None:
                        continue
                    # Anchor window time either to tx blockTime (if enabled) or processing time.
                    # Defensive: only use swap.timestamp if present and timezone-aware.
                    if self._align_to_blocktime:
                        ts = getattr(swap, "timestamp", None)
                        is_aware_ts = False
                        if isinstance(ts, datetime) and ts.tzinfo is not None:
                            try:
                                is_aware_ts = ts.tzinfo.utcoffset(ts) is not None
                            except Exception:
                                is_aware_ts = False
                        anchor_time = (
                            ts
                            if is_aware_ts and isinstance(ts, datetime)
                            else now_processing
                        )
                    else:
                        anchor_time = now_processing
                    self.calculator.process_swap(swap, anchor_time)
            except Exception as e:
                if self.logger:
                    try:
                        self.logger.error(
                            f"Error processing swap {item['signature']}: {e}"
                        )
                    except Exception:
                        pass

    async def flush_persistence(self, now: Optional[datetime] = None) -> None:
        """Persist closed 15s windows and, optionally, individual swaps.

        - Only persists windows from rolling_24h_buckets (already closed).
        - Uses ON CONFLICT upsert semantics in DAO for idempotency.
        - Guarded by presence of self.pipeline; swaps governed by config flag.
        """
        if not self.pipeline:
            return
        try:
            now = now or datetime.now(timezone.utc)

            # Prune old entries (>24h) from idempotency set
            cutoff = now - timedelta(hours=24)
            self._persisted_windows = {
                (pid, ws) for (pid, ws) in self._persisted_windows if ws >= cutoff
            }

            # Prepare WriteContext for RPC live updates with price provenance
            ctx = WriteContext(
                source=DataSource.RPC_LIVE,
                price_provenance="HELIUS_RPC",
            )

            # Persist closed windows (guarded by config)
            if getattr(self.config, "PERSIST_VOLUME_WINDOWS", True):
                windows_rows: List[Dict[str, Any]] = []
                for pool_id, state in self.calculator.pool_states.items():
                    for w in state.rolling_24h_buckets:
                        key = (pool_id, w.window_start)
                        if key in self._persisted_windows:
                            continue
                        windows_rows.append(
                            {
                                "pool_id": w.pool_id,
                                "window_start": w.window_start,
                                "window_end": w.window_end,
                                "swap_count": w.swap_count,
                                "unique_traders": w.unique_traders,
                                "volume_base_raw": w.volume_base_raw,
                                "volume_quote_raw": w.volume_quote_raw,
                                "volume_usd": (
                                    w.volume_usd if w.volume_usd is not None else None
                                ),
                                "buy_volume_usd": (
                                    w.buy_volume_usd
                                    if w.buy_volume_usd is not None
                                    else None
                                ),
                                "sell_volume_usd": (
                                    w.sell_volume_usd
                                    if w.sell_volume_usd is not None
                                    else None
                                ),
                                "closing_price": (
                                    w.closing_price
                                    if w.closing_price is not None
                                    else None
                                ),
                            }
                        )

                if windows_rows:
                    try:
                        t0 = time.time()
                        # Pass context to DAL
                        await asyncio.to_thread(
                            self.pipeline.store_volume_windows, windows_rows, ctx=ctx
                        )
                        # Mark all rows as persisted only after successful batch write
                        for r in windows_rows:
                            self._persisted_windows.add(
                                (r["pool_id"], r["window_start"])
                            )
                        self._windows_persisted_count += len(windows_rows)
                        if self.logger:
                            try:
                                dur = int((time.time() - t0) * 1000)
                                self.logger.info(
                                    f"WINDOW_PERSISTED type=volume count={len(windows_rows)} dur_ms={dur}"
                                )
                            except Exception:
                                pass
                    except Exception as e:
                        # Batch failed — retry in smaller chunks to reduce blast radius
                        failed_total = 0
                        persisted_total = 0
                        chunk_size = 10
                        if self.logger:
                            try:
                                self.logger.error(
                                    f"Failed to persist volume windows batch: {e}"
                                )
                            except Exception:
                                pass
                        for i in range(0, len(windows_rows), chunk_size):
                            chunk = windows_rows[i : i + chunk_size]
                            try:
                                await asyncio.to_thread(
                                    self.pipeline.store_volume_windows, chunk, ctx=ctx
                                )
                                for r in chunk:
                                    self._persisted_windows.add(
                                        (r["pool_id"], r["window_start"])
                                    )
                                persisted_total += len(chunk)
                            except Exception as ce:
                                failed_total += len(chunk)
                                if self.logger:
                                    try:
                                        self.logger.error(
                                            f"Volume windows chunk persist failed index={i} size={len(chunk)} error={ce}"
                                        )
                                    except Exception:
                                        pass
                        self._windows_persisted_count += persisted_total
                        self._persistence_errors += (
                            failed_total if failed_total > 0 else 1
                        )
            else:
                if self.logger and not self._logged_windows_disabled:
                    try:
                        self.logger.info(
                            "PERSIST_VOLUME_WINDOWS=false — skipping 15s volume window persistence"
                        )
                        self._logged_windows_disabled = True
                    except Exception:
                        pass

            persist_individual_swaps = self._should_persist_individual_swaps()
            if not persist_individual_swaps:
                self._release_closed_window_payloads()

            # Persist individual swaps if enabled
            if persist_individual_swaps:
                swap_rows: List[Dict[str, Any]] = []
                swap_windows: List[Any] = []
                release_pool_ids: Set[Any] = set()
                for pool_id, state in self.calculator.pool_states.items():
                    if not isinstance(pool_id, str) or not pool_id:
                        release_pool_ids.add(pool_id)
                        continue
                    if not await self._is_swap_persist_enabled_for_pool(pool_id):
                        release_pool_ids.add(pool_id)
                        continue
                    for w in state.rolling_24h_buckets:
                        for s in w.swaps:
                            instruction_index = getattr(s, "instruction_index", 0)
                            if instruction_index is None:
                                instruction_index = 0
                            inner_instruction_index = getattr(
                                s, "inner_instruction_index", -1
                            )
                            if inner_instruction_index is None:
                                inner_instruction_index = -1
                            swap_rows.append(
                                {
                                    "signature": s.signature,
                                    "pool_id": s.pool_id,
                                    "slot": s.slot,
                                    "timestamp": s.timestamp,
                                    "instruction_index": int(instruction_index),
                                    "inner_instruction_index": int(
                                        inner_instruction_index
                                    ),
                                    "index_source": getattr(s, "index_source", None),
                                    "instruction_type": s.instruction_type.value,
                                    "direction": s.direction.value,
                                    "input_amount_raw": s.input_amount_raw,
                                    "output_amount_raw": s.output_amount_raw,
                                    "input_token": s.input_token,
                                    "output_token": s.output_token,
                                    "volume_usd": (
                                        s.volume_usd
                                        if s.volume_usd is not None
                                        else None
                                    ),
                                    "price_per_token": (
                                        s.price_per_token
                                        if s.price_per_token is not None
                                        else None
                                    ),
                                    "base_reserve_after_raw": getattr(
                                        s, "pool_coin_after", None
                                    ),
                                    "quote_reserve_after_raw": getattr(
                                        s, "pool_pc_after", None
                                    ),
                                    "trader_wallet": s.trader_wallet,
                                    "fee_amount": (
                                        s.fee_amount
                                        if s.fee_amount is not None
                                        else None
                                    ),
                                }
                            )
                            swap_windows.append(w)

                if release_pool_ids:
                    self._release_closed_window_payloads(pool_ids=release_pool_ids)

                if swap_rows:
                    # Chunk to avoid memory spikes
                    chunk_size = 1000
                    successful_window_ids: Set[int] = set()
                    failed_window_ids: Set[int] = set()
                    window_by_id: dict[int, Any] = {
                        id(window): window for window in swap_windows
                    }
                    for i in range(0, len(swap_rows), chunk_size):
                        chunk = swap_rows[i : i + chunk_size]
                        chunk_windows = swap_windows[i : i + chunk_size]
                        try:
                            # Pass context to DAL
                            await asyncio.to_thread(
                                self.pipeline.store_swap_transactions, chunk, ctx=ctx
                            )
                            self._swaps_persisted_count += len(chunk)
                            successful_window_ids.update(
                                id(window) for window in chunk_windows
                            )
                        except Exception as e:
                            failed_window_ids.update(
                                id(window) for window in chunk_windows
                            )
                            self._persistence_errors += 1
                            if self.logger:
                                try:
                                    self.logger.error(
                                        f"Failed to persist swap transactions: {e}"
                                    )
                                except Exception:
                                    pass
                    self._release_windows_by_id(
                        window_by_id, successful_window_ids - failed_window_ids
                    )
        except Exception as e:
            self._persistence_errors += 1
            if self.logger:
                try:
                    self.logger.error(f"flush_persistence error: {e}")
                except Exception:
                    pass

    def _should_persist_individual_swaps(self) -> bool:
        value = getattr(self.config, "PERSIST_INDIVIDUAL_SWAPS", False)
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "t", "yes", "y", "on"}
        return False

    def _release_closed_window_payloads(
        self, pool_ids: Optional[Set[Any]] = None
    ) -> None:
        states = getattr(self.calculator, "pool_states", {})
        if not isinstance(states, dict):
            return
        for pool_id, state in states.items():
            if pool_ids is not None and pool_id not in pool_ids:
                continue
            for window in getattr(state, "rolling_24h_buckets", []) or []:
                self._release_window_payload(window)

    def _release_windows_by_id(
        self, window_by_id: dict[int, Any], window_ids: Set[int]
    ) -> None:
        for window_id in window_ids:
            window = window_by_id.get(window_id)
            if window is not None:
                self._release_window_payload(window)

    @staticmethod
    def _release_window_payload(window: Any) -> None:
        swaps = getattr(window, "swaps", None)
        if isinstance(swaps, list):
            swaps.clear()
        unique_trader_ids = getattr(window, "unique_trader_ids", None)
        clear_unique_ids = getattr(unique_trader_ids, "clear", None)
        if callable(clear_unique_ids):
            clear_unique_ids()
        if hasattr(window, "last_swap_in_window"):
            window.last_swap_in_window = None

    async def _is_swap_persist_enabled_for_pool(self, pool_id: str) -> bool:
        """Return True when swap persistence is enabled for a pool via pipeline_state.

        Gate key: `swaps:persist_enabled:<pool_id>`.

        This is a safety gate so enabling `PERSIST_INDIVIDUAL_SWAPS=true` doesn't
        accidentally enable high-volume writes for every monitored pool.
        """
        now_s = time.time()
        cached = self._swap_persist_gate_cache.get(pool_id)
        if cached is not None and (now_s - cached[1]) < float(
            self._swap_persist_gate_ttl_s
        ):
            return bool(cached[0])

        pipeline = self.pipeline
        if pipeline is None:
            return False

        enabled = False
        try:
            key = f"swaps:persist_enabled:{pool_id}"
            val = await asyncio.to_thread(pipeline.get_pipeline_state_value, key)
            if isinstance(val, str):
                enabled = val.strip().lower() in {"1", "true", "t", "yes", "y", "on"}
            elif val is not None:
                enabled = str(val).strip().lower() in {
                    "1",
                    "true",
                    "t",
                    "yes",
                    "y",
                    "on",
                }
        except Exception:
            enabled = False

        self._swap_persist_gate_cache[pool_id] = (enabled, now_s)
        return enabled

    async def _fetch_transactions(
        self, signatures: List[str]
    ) -> List[Optional[Dict[str, Any]]]:
        t0 = time.time()
        fetcher = self._get_transaction_fetcher()
        results = await fetcher.fetch_many(signatures)
        txs: List[Optional[Dict[str, Any]]] = []
        for r in results:
            if isinstance(r, BaseException) or not r:
                txs.append(None)
            else:
                txs.append(r)
        self._log_best_effort(
            "debug",
            f"GETTX batch={len(signatures)} dur_ms={int((time.time() - t0) * 1000)}",
        )
        return txs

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
        if any(isinstance(log, str) and "ray_log" in log for log in logs):
            if (
                not normalized_program
                or normalized_program == RAYDIUM_V4_PROGRAM_DEFAULT
            ):
                return True
            return False
        if (
            normalized_program in VAULT_DELTA_VOLUME_PROGRAMS
            and base_vault
            and quote_vault
            and any(isinstance(log, str) and normalized_program in log for log in logs)
        ):
            return True
        return False

    async def _hydrate_vaults_from_pool_state(
        self,
        *,
        pool_id: str,
        program_id: Optional[str],
        base_mint: str,
        quote_mint: str,
    ) -> Optional[Tuple[str, str]]:
        if program_id not in VAULT_DELTA_VOLUME_PROGRAMS:
            return None
        failed_at = self._vault_hydration_failures.get(pool_id)
        if failed_at is not None and (time.time() - failed_at) < float(
            self._vault_hydration_retry_s
        ):
            return None
        try:
            response = await self.rpc.get_multiple_accounts(
                [pool_id],
                commitment="finalized",
                encoding="base64",
            )
            value = (
                response.get("value")
                if isinstance(response, dict)
                else getattr(response, "value", None)
            )
            if not isinstance(value, list) or not value:
                return None
            account_info = value[0]
            data = (
                account_info.get("data")
                if isinstance(account_info, dict)
                else getattr(account_info, "data", None)
            )
            b64_data = self._extract_account_data_b64(data)
            state: PumpSwapPoolState | CPMMPoolState
            if program_id == PUMPSWAP_AMM_PROGRAM_DEFAULT:
                state = parse_pumpswap_pool_state_b64(pool_id, b64_data)
            elif program_id == RAYDIUM_CPMM_PROGRAM_DEFAULT:
                state = parse_raydium_cpmm_pool_state_b64(pool_id, b64_data)
            else:
                return None

            decoded_base_mint = (getattr(state, "base_mint", "") or "").strip()
            decoded_quote_mint = (getattr(state, "quote_mint", "") or "").strip()
            if decoded_base_mint and decoded_base_mint != base_mint:
                return None
            if decoded_quote_mint and decoded_quote_mint != quote_mint:
                return None

            base_vault = (getattr(state, "base_vault", "") or "").strip()
            quote_vault = (getattr(state, "quote_vault", "") or "").strip()
            if not base_vault or not quote_vault:
                return None
            self._log_best_effort(
                "info",
                "VOLUME_VAULTS_HYDRATED pool=%s program=%s",
                pool_id,
                program_id,
            )
            self._vault_hydration_failures.pop(pool_id, None)
            return base_vault, quote_vault
        except Exception as exc:
            self._vault_hydration_failures[pool_id] = time.time()
            self._log_best_effort(
                "warning",
                "VOLUME_VAULT_HYDRATION_FAILED pool=%s program=%s err=%s",
                pool_id,
                program_id,
                type(exc).__name__,
            )
            return None

    @staticmethod
    def _extract_account_data_b64(data: Any) -> str:
        raw_payload = data
        if isinstance(data, tuple | list):
            if not data:
                raise ValueError("account data payload was empty")
            raw_payload = data[0]
        if isinstance(raw_payload, str):
            return raw_payload
        if isinstance(raw_payload, bytes | bytearray | memoryview):
            import base64

            return base64.b64encode(bytes(raw_payload)).decode("ascii")
        raise ValueError(
            f"unsupported account data payload: {type(raw_payload).__name__}"
        )

    async def _parse_swap_transaction(
        self,
        tx_data: Dict[str, Any],
        logs: List[str],
        pool_id: str,
        base_mint: str,
        quote_mint: str,
        base_vault: Optional[str],
        quote_vault: Optional[str],
        slot: int,
        program_id: Optional[str] = None,
    ) -> Optional[SwapTransaction]:
        try:
            target_program = (
                (program_id or "").strip()
                or (self._pool_programs.get(pool_id) or "")
                or self._raydium_program
            )
            signature = (
                tx_data.get("transaction", {}).get("signatures", [None])[0] or ""
            )

            meta = tx_data.get("meta") or {}
            if isinstance(meta, dict) and meta.get("err"):
                return None

            message = tx_data.get("transaction", {}).get("message", {}) or {}
            instructions = message.get("instructions", []) or []
            account_keys = get_account_keys(tx_data)

            def _ix_program_id(ix: dict[str, Any]) -> Optional[str]:
                pid = ix.get("programId")
                if isinstance(pid, str) and pid:
                    return pid
                idx = ix.get("programIdIndex")
                if isinstance(idx, int) and 0 <= idx < len(account_keys):
                    return account_keys[idx]
                return None

            def _ix_accounts(ix: dict[str, Any]) -> list[str]:
                accs = ix.get("accounts") or []
                if not isinstance(accs, list) or not accs:
                    return []
                out: list[str] = []
                for a in accs:
                    if isinstance(a, str):
                        out.append(a)
                    elif isinstance(a, int) and 0 <= a < len(account_keys):
                        out.append(account_keys[a])
                return out

            target_ix: Optional[dict[str, Any]] = None
            instruction_index: Optional[int] = None
            inner_instruction_index: int = -1
            index_source: Optional[Literal["outer", "inner"]] = None
            best_score = 0

            def _ix_score(accounts: list[str]) -> int:
                score = 0
                if pool_id in accounts:
                    score += 4
                if base_vault and base_vault in accounts:
                    score += 2
                if quote_vault and quote_vault in accounts:
                    score += 2
                return score

            def _consider_ix(
                ix: dict[str, Any],
                outer_idx: int,
                inner_idx: int,
                source: Literal["outer", "inner"],
            ) -> None:
                nonlocal target_ix
                nonlocal instruction_index
                nonlocal inner_instruction_index
                nonlocal index_source
                nonlocal best_score

                if _ix_program_id(ix) != target_program:
                    return
                score = _ix_score(_ix_accounts(ix))
                if score <= 0:
                    return
                if (
                    target_ix is None
                    or score > best_score
                    or (
                        score == best_score
                        and (outer_idx, inner_idx)
                        < (int(instruction_index or 0), inner_instruction_index)
                    )
                ):
                    target_ix = ix
                    instruction_index = outer_idx
                    inner_instruction_index = inner_idx
                    index_source = source
                    best_score = score

            for outer_idx, ix in enumerate(instructions):
                if not isinstance(ix, dict):
                    continue
                _consider_ix(ix, outer_idx, -1, "outer")

            # CPI case: target AMM invocation may appear under meta.innerInstructions.
            if target_ix is None and isinstance(meta, dict):
                inner_groups = meta.get("innerInstructions") or []
                for group in inner_groups:
                    if not isinstance(group, dict):
                        continue
                    group_index = group.get("index")
                    if not isinstance(group_index, int) or group_index < 0:
                        continue
                    for inner_idx, ix in enumerate(group.get("instructions") or []):
                        if not isinstance(ix, dict):
                            continue
                        _consider_ix(ix, group_index, inner_idx, "inner")
                    if target_ix is not None:
                        break

            if target_ix is None or instruction_index is None:
                return None

            instruction = None
            if target_program == self._raydium_program:
                instr_data = target_ix.get("data")
                instruction = (
                    self.instruction_parser.parse_base64(instr_data)
                    if isinstance(instr_data, str)
                    else None
                )
                if instruction is not None and not self.instruction_parser.is_swap(
                    instruction
                ):
                    return None

            log_entries: Optional[List[Any]] = None
            log_entry: Optional[Any] = None

            direction: Optional[SwapDirection] = None
            input_token: Optional[str] = None
            output_token: Optional[str] = None
            actual_in_raw: Optional[int] = None
            actual_out_raw: Optional[int] = None

            # Prefer vault-delta-derived amounts keyed by vault pubkeys. This avoids
            # ambiguous ray_log selection in multi-leg aggregator transactions.
            if base_vault and quote_vault:
                deltas = extract_vault_deltas(
                    tx_data,
                    base_vault=base_vault,
                    quote_vault=quote_vault,
                    base_mint=base_mint,
                    quote_mint=quote_mint,
                )
                if deltas is not None:
                    base_delta, quote_delta = deltas

                    # Skip non-swaps (no movement or same-sign deltas that look like LP ops).
                    if base_delta == 0 and quote_delta == 0:
                        return None
                    if base_delta == 0 or quote_delta == 0:
                        if self.logger:
                            try:
                                self.logger.warning(
                                    "ZERO_LEG_DELTA_SKIP sig=%s pool=%s base_delta=%s quote_delta=%s",
                                    signature,
                                    pool_id,
                                    base_delta,
                                    quote_delta,
                                )
                            except Exception:
                                pass
                        return None
                    if (base_delta > 0 and quote_delta > 0) or (
                        base_delta < 0 and quote_delta < 0
                    ):
                        return None

                    if base_delta > 0:
                        direction = SwapDirection.BASE_TO_QUOTE
                        input_token = "base"
                        output_token = "quote"
                        actual_in_raw = abs(base_delta)
                        actual_out_raw = abs(quote_delta)
                    else:
                        direction = SwapDirection.QUOTE_TO_BASE
                        input_token = "quote"
                        output_token = "base"
                        actual_in_raw = abs(quote_delta)
                        actual_out_raw = abs(base_delta)

                    if self.logger:
                        try:
                            self.logger.debug(
                                "VAULT_DELTA_USED sig=%s pool=%s base_delta=%s quote_delta=%s",
                                signature,
                                pool_id,
                                base_delta,
                                quote_delta,
                            )
                        except Exception:
                            pass

            if target_program in VAULT_DELTA_VOLUME_PROGRAMS and (
                direction is None or input_token is None or output_token is None
            ):
                return None
            if target_program != self._raydium_program and (
                direction is None or input_token is None or output_token is None
            ):
                return None

            # Fallback: ray_log only when unambiguous (single entry).
            if direction is None or input_token is None or output_token is None:
                log_entries = self.log_parser.extract_from_logs(logs)
                if not log_entries:
                    return None
                if len(log_entries) > 1:
                    if self.logger:
                        try:
                            self.logger.debug(
                                "MULTI_RAYLOG_SKIP sig=%s pool=%s entries=%s",
                                signature,
                                pool_id,
                                len(log_entries),
                            )
                        except Exception:
                            pass
                    return None
                log_entry = log_entries[0]

                actual_in_raw, actual_out_raw = self.log_parser.get_actual_amounts(
                    log_entry
                )
                input_token, output_token = self.log_parser.get_direction_tokens(
                    log_entry.direction
                )
                direction = log_entry.direction
                actual_in_raw = int(actual_in_raw or 0)
                actual_out_raw = int(actual_out_raw or 0)

            # decimals
            base_dec = await self._get_decimals(base_mint)
            quote_dec = await self._get_decimals(quote_mint)

            def _ui(raw: int, dec: int) -> Decimal:
                if int(dec or 0) <= 0:
                    return Decimal(0)
                return Decimal(raw) / (Decimal(10) ** Decimal(dec))

            input_ui = _ui(
                int(actual_in_raw or 0),
                base_dec if input_token == "base" else quote_dec,
            )
            output_ui = _ui(
                int(actual_out_raw or 0),
                base_dec if output_token == "base" else quote_dec,
            )

            trader_wallet = None
            try:
                keys = message.get("accountKeys", []) or []
                if isinstance(keys, list) and keys:
                    first = keys[0]
                    if isinstance(first, str):
                        trader_wallet = first
                    elif isinstance(first, dict):
                        trader_wallet = str(first.get("pubkey") or "")
            except Exception:
                pass

            pool_coin_after: Optional[int] = None
            pool_pc_after: Optional[int] = None
            vault_source: Optional[str] = None

            # Best-effort: ray_log reserves are only safe to use when unambiguous.
            if log_entry is not None:
                try:
                    ray_coin_after = int(getattr(log_entry, "pool_coin_after", 0) or 0)
                    ray_pc_after = int(getattr(log_entry, "pool_pc_after", 0) or 0)
                    if ray_coin_after > 0 and ray_pc_after > 0:
                        pool_coin_after = ray_coin_after
                        pool_pc_after = ray_pc_after
                        vault_source = "ray_log"
                except Exception:
                    pool_coin_after = None
                    pool_pc_after = None
                    vault_source = None

            # Prefer postTokenBalances reserves when configured and vault pubkeys are known.
            if self._use_post_token_balances and base_vault and quote_vault:
                post = self._get_post_swap_reserves(
                    tx_data=tx_data,
                    base_vault=base_vault,
                    quote_vault=quote_vault,
                    base_mint=base_mint,
                    quote_mint=quote_mint,
                )
                if post is not None:
                    pool_coin_after, pool_pc_after = post
                    vault_source = "postTokenBalances"
            elif (
                pool_coin_after is None or pool_pc_after is None
            ) and log_entry is None:
                # When postTokenBalances reserves are disabled/unavailable, fall back to ray_log
                # reserves only if there's exactly one ray_log entry.
                try:
                    if log_entries is None:
                        log_entries = self.log_parser.extract_from_logs(logs)
                    if isinstance(log_entries, list) and len(log_entries) == 1:
                        log_entry = log_entries[0]
                except Exception:
                    log_entry = None

                if log_entry is not None:
                    try:
                        ray_coin_after = int(
                            getattr(log_entry, "pool_coin_after", 0) or 0
                        )
                        ray_pc_after = int(getattr(log_entry, "pool_pc_after", 0) or 0)
                        if ray_coin_after > 0 and ray_pc_after > 0:
                            pool_coin_after = ray_coin_after
                            pool_pc_after = ray_pc_after
                            vault_source = "ray_log"
                    except Exception:
                        pass

            # Prefer actual on-chain block time when available
            block_time = tx_data.get("blockTime")
            tx_timestamp = (
                datetime.fromtimestamp(block_time, tz=timezone.utc)
                if block_time
                else datetime.now(timezone.utc)
            )

            return SwapTransaction(
                signature=signature,
                slot=slot,
                timestamp=tx_timestamp,
                pool_id=pool_id,
                instruction_type=(
                    instruction.instruction_type
                    if instruction
                    else InstructionType.SWAP_BASE_IN
                ),
                instruction_index=int(instruction_index or 0),
                inner_instruction_index=int(inner_instruction_index),
                index_source=index_source,
                base_mint=base_mint,
                quote_mint=quote_mint,
                base_decimals=base_dec,
                quote_decimals=quote_dec,
                input_amount_raw=int(actual_in_raw or 0),
                output_amount_raw=int(actual_out_raw or 0),
                input_amount_ui=input_ui,
                output_amount_ui=output_ui,
                direction=direction,
                input_token=str(input_token or ""),
                output_token=str(output_token or ""),
                trader_wallet=trader_wallet,
                pool_coin_after=pool_coin_after,
                pool_pc_after=pool_pc_after,
                vault_source=vault_source,
            )
        except Exception as e:
            # Log parse errors to surface silent drops
            try:
                sig = (
                    tx_data.get("transaction", {}).get("signatures", [None])[0]
                    if isinstance(tx_data, dict)
                    else None
                )
            except Exception:
                sig = None
            self._parse_errors += 1
            if self.logger:
                try:
                    self.logger.error(
                        f"SWAP_PARSE_ERROR signature={sig} pool={pool_id} error={e.__class__.__name__}: {e}"
                    )
                except Exception:
                    pass
            return None

    @staticmethod
    def _get_account_keys(tx_data: Dict[str, Any]) -> List[str]:
        return get_account_keys(tx_data)

    @classmethod
    def _get_post_swap_reserves(
        cls,
        *,
        tx_data: Dict[str, Any],
        base_vault: str,
        quote_vault: str,
        base_mint: str,
        quote_mint: str,
    ) -> Optional[Tuple[int, int]]:
        try:
            meta = tx_data.get("meta") or {}
            post_balances = meta.get("postTokenBalances") or []
            if not isinstance(post_balances, list) or not post_balances:
                return None

            account_keys = cls._get_account_keys(tx_data)
            if not account_keys:
                return None

            base_post: Optional[int] = None
            quote_post: Optional[int] = None
            for bal in post_balances:
                if not isinstance(bal, dict):
                    continue
                idx = bal.get("accountIndex", -1)
                if not isinstance(idx, int) or idx < 0 or idx >= len(account_keys):
                    continue
                pubkey = account_keys[idx]
                mint = str(bal.get("mint") or "")
                amount_raw = (bal.get("uiTokenAmount") or {}).get("amount") or "0"
                try:
                    amount = int(amount_raw)
                except Exception:
                    continue

                if pubkey == base_vault:
                    if mint and base_mint and mint != base_mint:
                        continue
                    base_post = amount
                elif pubkey == quote_vault:
                    if mint and quote_mint and mint != quote_mint:
                        continue
                    quote_post = amount

            if base_post is not None and quote_post is not None:
                return base_post, quote_post
            return None
        except Exception:
            return None

    async def _calculate_usd_value(self, swap: SwapTransaction) -> None:
        try:
            try:
                base_decimals = int(getattr(swap, "base_decimals", 0) or 0)
                quote_decimals = int(getattr(swap, "quote_decimals", 0) or 0)
            except Exception:
                base_decimals = 0
                quote_decimals = 0

            usd: Optional[Decimal] = None

            # USD volume computation via mint-aware base-currency leg selection
            leg = select_base_currency_leg(
                base_mint=swap.base_mint,
                quote_mint=swap.quote_mint,
                direction=swap.direction,
                input_amount_raw=swap.input_amount_raw,
                output_amount_raw=swap.output_amount_raw,
            )

            if leg is not None:
                if leg.mint in (
                    USDC_MINT_ADDRESS,
                    USDT_MINT_ADDRESS,
                    USD1_MINT_ADDRESS,
                ):
                    # Stable leg: UI amount is already USD.
                    amount_ui = Decimal(leg.amount_raw) / Decimal(10**leg.decimals)
                    usd = amount_ui
                elif leg.mint == WSOL_MINT_ADDRESS:
                    # SOL leg: price only with a live SOL/USD quote. Without
                    # one the swap stays unpriced, as in backfill; the display
                    # fallback constant is never used for volume.
                    sol_usd = await self.price_oracle.get_best_effort_sol_usd()
                    if sol_usd is not None:
                        amount_sol = Decimal(leg.amount_raw) / Decimal(10**leg.decimals)
                        usd = amount_sol * sol_usd

            raw_vault_source = getattr(swap, "vault_source", None)
            vault_source: Literal["postTokenBalances", "ray_log", "none"]
            if raw_vault_source in ("postTokenBalances", "ray_log"):
                vault_source = raw_vault_source
            else:
                vault_source = "none"

            pricing = calculate_swap_price(
                base_mint=swap.base_mint,
                quote_mint=swap.quote_mint,
                base_decimals=base_decimals,
                quote_decimals=quote_decimals,
                direction=swap.direction,
                input_amount_raw=swap.input_amount_raw,
                output_amount_raw=swap.output_amount_raw,
                pool_coin_after=getattr(swap, "pool_coin_after", None),
                pool_pc_after=getattr(swap, "pool_pc_after", None),
                prefer_reserves=self._prefer_reserves,
                ratio_min_usd=self._ratio_min_usd,
                ratio_min_sol=self._ratio_min_sol,
                vault_source=vault_source,
            )

            swap.price_per_token = pricing.price
            if usd is None:
                self._mark_swap_unpriced(swap, "base_currency_leg_unpriced")
            else:
                swap.volume_usd = usd
            try:
                volume_usd_float = float(swap.volume_usd or Decimal(0))
            except Exception:
                volume_usd_float = 0.0
            if (
                self._c_pricing_events is not None
                and self._c_pricing_volume_usd is not None
            ):
                try:
                    self._c_pricing_events.labels(
                        component="volume_collector",
                        status=pricing.status,
                        source=pricing.source,
                    ).inc()
                    self._c_pricing_volume_usd.labels(
                        component="volume_collector",
                        status=pricing.status,
                        source=pricing.source,
                    ).inc(volume_usd_float)
                except Exception:
                    pass
            if self._c_reserve_source is not None:
                try:
                    self._c_reserve_source.labels(vault_source=vault_source).inc()
                except Exception:
                    pass
        except Exception:
            self._mark_swap_unpriced(swap, "pricing_exception")

    def _mark_swap_unpriced(self, swap: Any, reason: str) -> None:
        try:
            swap.volume_usd = None
        except Exception:
            pass
        try:
            swap.is_valid = False
        except Exception:
            pass
        try:
            errors = getattr(swap, "validation_errors", None)
            if isinstance(errors, list):
                errors.append(reason)
            else:
                swap.validation_errors = [reason]
        except Exception:
            pass
        self._log_best_effort(
            "warning",
            "UNPRICED_SWAP_SKIP reason=%s signature=%s pool=%s",
            reason,
            getattr(swap, "signature", None),
            getattr(swap, "pool_id", None),
        )

    async def _cache_decimals(self, base_mint: str, quote_mint: str) -> None:
        await self._get_decimals(base_mint)
        await self._get_decimals(quote_mint)

    async def _get_decimals(self, mint: str) -> int:
        if mint in self._decimals_cache:
            return self._decimals_cache[mint]
        known = get_known_decimals(mint)
        if known is not None:
            self._decimals_cache[mint] = int(known)
            return self._decimals_cache[mint]
        try:
            result = await self.rpc.call(
                "getAccountInfo", [mint, {"encoding": "jsonParsed"}]
            )
            if result and result.get("value"):
                parsed = result["value"]["data"]["parsed"]["info"]
                self._decimals_cache[mint] = int(parsed["decimals"])
            else:
                self._decimals_cache[mint] = 0
        except Exception:
            self._decimals_cache[mint] = 0
        return self._decimals_cache[mint]

    def get_pool_volumes(self, pool_id: str) -> Dict[str, Any]:
        return self.calculator.get_current_volumes(pool_id)
