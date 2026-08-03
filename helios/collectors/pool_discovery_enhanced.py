# helios/collectors/pool_discovery_enhanced.py
"""Enhanced pool discovery with multi-AMM support and validation.

This module provides advanced pool discovery capabilities including support for
multiple AMM types (Raydium V4/CPMM/CLMM, Meteora, Pumpswap), token age
verification, and comprehensive pool validation.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone, timedelta
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from helios.providers.ws_client import WsSubscriptionClient
from helios.providers.rpc_client import RpcClient
from helios.providers.slot_tracker import SlotTracker
from helios.parsers.transaction_parser import PoolInitializationParser
from helios.parsers.pumpswap_initialization import PumpswapInitializationParser
from helios.parsers.raydium_clmm_initialization import RaydiumClmmInitializationParser
from helios.parsers.meteora_damm_initialization import MeteoraDammInitializationParser
from helios.parsers.raydium_cpmm_initialization import RaydiumCpmmInitializationParser
from helios.validators.pool_validator import PoolValidator
from helios.schemas.pool_discovery import (
    DiscoveredPoolEnhanced,
    PoolValidationStatus,
)
from helios.constants import (
    RAYDIUM_V4_PROGRAM_DEFAULT,
    RAYDIUM_CREATION_FEE_RECIPIENT_DEFAULT,
    RAYDIUM_CLMM_PROGRAM_DEFAULT,
    RAYDIUM_CPMM_PROGRAM_DEFAULT,
    PUMPSWAP_AMM_PROGRAM_DEFAULT,
    METEORA_DAMM_V2_PROGRAM_DEFAULT,
)
from helios.database.pipeline import PipelineDataAccess
from helios.collectors.token_age_verifier import TokenAgeVerifier, TokenAge
from helios.domain.pool_roles import derive_pool_role_view
from helios.monitoring.metrics_token_age import (
    token_age_pool_decisions,
    token_age_gating_enabled,
)
from helios.monitoring.metrics_base import init_metrics


logger = logging.getLogger(__name__)
_RETRYABLE_PARSE_FAILURE_PREFIXES: tuple[str, ...] = (
    "Failed to fetch transaction",
    "Parse error:",
)


@dataclass(frozen=True)
class EnhancedDiscoveryHealth:
    """Current liveness snapshot for the enhanced discovery collector."""

    is_healthy: bool
    reason: str
    details: Dict[str, Any]


class EnhancedPoolDiscoveryCollector:
    """Discover and validate AMM pools from WS logs + HTTP RPC (enhanced path).

    This collector generalizes the original Raydium‑only implementation to a
    multi‑AMM registry:

      - Subscribes to logs mentioning all enabled AMM programs.
      - For each signature with an init‑specific log marker, enqueue the
        transaction for parsing via the appropriate per‑AMM parser.
      - Validate the resulting pool and persist discovery records.
      - Optionally auto‑insert validated pools into the `pools` table.
    """

    def __init__(
        self,
        ws_client: WsSubscriptionClient,
        rpc_client: RpcClient,
        slot_tracker: SlotTracker,
        pipeline: PipelineDataAccess,
        config: Any,
        amm_programs: Optional[Dict[str, str]] = None,
        logger: Optional[Any] = None,
    ) -> None:
        self.ws = ws_client
        self.rpc = rpc_client
        self.slots = slot_tracker
        self.pipeline = pipeline
        self.config = config
        self.logger = logger if logger is not None else logging.getLogger(__name__)

        # Registry: program_id -> {"parser": ..., "log_indicator": ...}
        self._handlers: Dict[str, Dict[str, Any]] = {}

        if amm_programs is None:
            # Backwards‑compatible default: Raydium V4 only.
            program_id = RAYDIUM_V4_PROGRAM_DEFAULT
            fee_recipient = RAYDIUM_CREATION_FEE_RECIPIENT_DEFAULT
            self._handlers[program_id] = {
                "parser": PoolInitializationParser(
                    self.rpc, program_id=program_id, fee_recipient=fee_recipient
                ),
                "log_indicator": "initialize2: InitializeInstruction2",
            }
        else:
            for program_id, amm in amm_programs.items():
                program_id = (program_id or "").strip()
                if not program_id:
                    continue
                parser: Any
                if amm == "raydium_v4":
                    fee_recipient = getattr(
                        config,
                        "RAYDIUM_CREATION_FEE_RECIPIENT",
                        RAYDIUM_CREATION_FEE_RECIPIENT_DEFAULT,
                    )
                    parser = PoolInitializationParser(
                        self.rpc, program_id=program_id, fee_recipient=fee_recipient
                    )
                    log_indicator = "initialize2: InitializeInstruction2"
                elif amm == "raydium_clmm":
                    program_id = program_id or RAYDIUM_CLMM_PROGRAM_DEFAULT
                    parser = RaydiumClmmInitializationParser(
                        self.rpc, program_id=program_id
                    )
                    log_indicator = "Instruction: CreatePool"
                elif amm == "raydium_cpmm":
                    program_id = program_id or RAYDIUM_CPMM_PROGRAM_DEFAULT
                    parser = RaydiumCpmmInitializationParser(
                        self.rpc, program_id=program_id
                    )
                    # CPMM initialize logs include a distinctive liquidity summary line.
                    log_indicator = "liquidity:"
                elif amm == "pumpswap":
                    program_id = program_id or PUMPSWAP_AMM_PROGRAM_DEFAULT
                    parser = PumpswapInitializationParser(
                        self.rpc, program_id=program_id
                    )
                    log_indicator = "Instruction: CreatePool"
                elif amm == "meteora_damm_v2":
                    program_id = program_id or METEORA_DAMM_V2_PROGRAM_DEFAULT
                    parser = MeteoraDammInitializationParser(
                        self.rpc, program_id=program_id
                    )
                    # Meteora logs include either InitializePool or InitializePoolWithDynamicConfig.
                    log_indicator = "InitializePool"
                else:
                    # Unknown AMM key; ignore for now.
                    continue
                self._handlers[program_id] = {
                    "parser": parser,
                    "log_indicator": log_indicator,
                }

        if not self._handlers:
            raise ValueError(
                "EnhancedPoolDiscoveryCollector requires at least one enabled AMM program"
            )

        self._program_ids: List[str] = list(self._handlers.keys())
        # Default program used when tests call methods without explicit program_id.
        self._default_program_id: str = self._program_ids[0]

        # Global validator: behaviour is program‑aware via pool.program_id.
        self.validator = PoolValidator(self.rpc, config)

        self._queue: asyncio.Queue[Dict[str, Any]] = asyncio.Queue()
        # Track processed signatures with timestamps for TTL pruning
        self._processed_signatures: Dict[str, datetime] = {}
        self._subscription_ids: List[int] = []
        self._processor_task: Optional[asyncio.Task] = None
        self._prune_task: Optional[asyncio.Task] = None
        self._started = False
        self._started_monotonic: Optional[float] = None
        self._last_log_monotonic: Optional[float] = None
        self._last_log_by_program_monotonic: Dict[str, float] = {}
        self._last_enqueued_monotonic: Optional[float] = None
        self._last_batch_started_monotonic: Optional[float] = None
        self._last_batch_finished_monotonic: Optional[float] = None
        self._last_error_monotonic: Optional[float] = None
        self._last_error: Optional[str] = None
        self._enqueue_failures: int = 0
        self._process_loop_failures: int = 0
        self._batch_timeouts: int = 0
        self._requeued_batches: int = 0
        self._auto_insert_failures: int = 0
        self._events_by_stage_monotonic: Dict[str, float] = {}
        self._events_by_program_stage_monotonic: Dict[str, Dict[str, float]] = {}
        self._c_enhanced_discovery_events = None
        self._g_enhanced_discovery_last_event_ts = None
        self._g_enhanced_discovery_queue = None
        try:
            metrics_factory = init_metrics("rpc")
            self._c_enhanced_discovery_events = metrics_factory.mk_counter(
                "enhanced_discovery_events_total",
                "Enhanced discovery events by program and stage",
                labelnames=("program", "stage"),
            )
            self._g_enhanced_discovery_last_event_ts = metrics_factory.mk_gauge(
                "enhanced_discovery_last_event_timestamp_seconds",
                "Unix timestamp for the latest enhanced discovery event",
                labelnames=("program", "stage"),
            )
            self._g_enhanced_discovery_queue = metrics_factory.mk_gauge(
                "enhanced_discovery_queue_size",
                "Enhanced discovery queue size",
            )
        except Exception:
            self._c_enhanced_discovery_events = None
            self._g_enhanced_discovery_last_event_ts = None
            self._g_enhanced_discovery_queue = None
        # Token age verifier (two-phase background gating)
        self._age: Optional[TokenAgeVerifier]
        try:
            self._age = TokenAgeVerifier(self.rpc, self.pipeline, self.config)
        except Exception:
            self._age = None
        # Expose kill switch state as gauge
        try:
            token_age_gating_enabled.set(
                1 if getattr(self.config, "TOKEN_AGE_GATING_ENABLED", True) else 0
            )
        except Exception:
            pass

    @property
    def parser(self) -> Any:
        """Backwards‑compatible access to the default parser (Raydium V4)."""
        return self._handlers[self._default_program_id]["parser"]

    @parser.setter
    def parser(self, value: Any) -> None:
        self._handlers[self._default_program_id]["parser"] = value

    def _log_best_effort(
        self, log_call: Any, message: str, *args: Any, **kwargs: Any
    ) -> None:
        try:
            log_call(message, *args, **kwargs)
        except Exception:
            pass

    def _record_error(self, location: str, exc: BaseException) -> None:
        self._last_error_monotonic = time.monotonic()
        self._last_error = f"{location}: {exc.__class__.__name__}: {exc}"

    def _attach_task_done_callback(
        self,
        task: asyncio.Task[Any],
        *,
        task_name: str,
        long_running: bool = True,
    ) -> None:
        try:
            task.add_done_callback(
                lambda done_task: self._on_background_task_done(
                    done_task, task_name=task_name, long_running=long_running
                )
            )
        except Exception:
            pass

    def _on_background_task_done(
        self,
        task: asyncio.Task[Any],
        *,
        task_name: str,
        long_running: bool,
    ) -> None:
        if not self._started:
            return
        try:
            if task.cancelled():
                return
            exc = task.exception()
        except asyncio.CancelledError:
            return
        except Exception as e:
            self._record_error(f"{task_name}_done_callback", e)
            self._log_best_effort(
                self.logger.error,
                "ENHANCED_DISCOVERY_TASK_STATUS_ERROR task=%s error=%s",
                task_name,
                e,
            )
            return
        if exc is not None:
            self._record_error(task_name, exc)
            self._log_best_effort(
                self.logger.critical,
                "ENHANCED_DISCOVERY_TASK_DIED task=%s error=%s",
                task_name,
                exc,
                exc_info=True,
            )
            return
        if not long_running:
            return
        self._last_error_monotonic = time.monotonic()
        self._last_error = f"{task_name}: exited unexpectedly"
        self._log_best_effort(
            self.logger.critical,
            "ENHANCED_DISCOVERY_TASK_EXITED task=%s",
            task_name,
        )

    async def start(self) -> None:
        if self._started:
            return
        self._started = True
        self._started_monotonic = time.monotonic()
        self._batch_timeouts = 0
        self._requeued_batches = 0
        self._process_loop_failures = 0
        self._auto_insert_failures = 0
        self._last_error = None
        self._last_error_monotonic = None
        subscribed_ids: List[int] = []
        try:
            for program_id in self._program_ids:

                def on_program_log(
                    notification: Dict[str, Any],
                    *,
                    subscribed_program_id: str = program_id,
                ) -> None:
                    self._on_log(
                        notification,
                        subscribed_program_id=subscribed_program_id,
                    )

                sub_id = await self.ws.subscribe_logs(
                    mentions=[program_id],
                    commitment="finalized",
                    on_log=on_program_log,
                )
                subscribed_ids.append(sub_id)
            self._subscription_ids = subscribed_ids
            self._processor_task = asyncio.create_task(self._process_loop())
            self._attach_task_done_callback(self._processor_task, task_name="processor")
            # Periodic pruning of processed signatures (TTL = 1 hour)
            self._prune_task = asyncio.create_task(self._prune_signatures_ttl())
            self._attach_task_done_callback(self._prune_task, task_name="pruner")
            self._log_best_effort(
                self.logger.info,
                "ENHANCED_DISCOVERY_START programs=%s subscriptions=%s",
                self._program_ids,
                subscribed_ids,
            )
        except Exception:
            self._started = False
            self._started_monotonic = None
            for sub_id in subscribed_ids:
                try:
                    await self.ws.unsubscribe(sub_id)
                except Exception:
                    pass
            self._subscription_ids = []
            raise

    async def restart(self, *, reason: str) -> None:
        self._log_best_effort(
            self.logger.warning,
            "ENHANCED_DISCOVERY_RESTART_START reason=%s subscriptions=%s",
            reason,
            self._subscription_ids,
        )
        await self.stop()
        await self.start()
        self._log_best_effort(
            self.logger.warning,
            "ENHANCED_DISCOVERY_RESTART_COMPLETE reason=%s subscriptions=%s",
            reason,
            self._subscription_ids,
        )

    def _record_enhanced_discovery_event(self, program_id: str, stage: str) -> None:
        event_ts = time.time()
        try:
            event_monotonic = time.monotonic()
            self._events_by_stage_monotonic[stage] = event_monotonic
            self._events_by_program_stage_monotonic.setdefault(program_id, {})[
                stage
            ] = event_monotonic
        except Exception:
            pass
        try:
            if self._c_enhanced_discovery_events is not None:
                self._c_enhanced_discovery_events.labels(
                    program=program_id, stage=stage
                ).inc()
        except Exception:
            pass
        try:
            if self._g_enhanced_discovery_last_event_ts is not None:
                self._g_enhanced_discovery_last_event_ts.labels(
                    program=program_id, stage=stage
                ).set(event_ts)
        except Exception:
            pass

    def _record_queue_size(self) -> None:
        try:
            if self._g_enhanced_discovery_queue is not None:
                self._g_enhanced_discovery_queue.set(self._queue.qsize())
        except Exception:
            pass

    def _requeue_batch_nowait(
        self,
        batch: List[Dict[str, Any]],
        *,
        reason: str,
    ) -> None:
        if not batch:
            return
        for item in batch:
            try:
                self._queue.put_nowait(item)
            except Exception:
                signature = item.get("signature")
                if isinstance(signature, str):
                    self._processed_signatures.pop(signature, None)
        self._requeued_batches += 1
        self._record_queue_size()
        self._log_best_effort(
            self.logger.warning,
            "ENHANCED_DISCOVERY_BATCH_REQUEUED reason=%s size=%s queue_size=%s",
            reason,
            len(batch),
            self._queue.qsize(),
        )

    async def stop(self) -> None:
        self._started = False
        tasks_to_drain: list[asyncio.Task[Any]] = []
        if self._processor_task:
            self._processor_task.cancel()
            if isinstance(self._processor_task, asyncio.Task):
                tasks_to_drain.append(self._processor_task)
            self._processor_task = None
        if self._prune_task:
            self._prune_task.cancel()
            if isinstance(self._prune_task, asyncio.Task):
                tasks_to_drain.append(self._prune_task)
            self._prune_task = None
        if tasks_to_drain:
            await asyncio.gather(*tasks_to_drain, return_exceptions=True)
        for sub_id in list(self._subscription_ids):
            try:
                await self.ws.unsubscribe(sub_id)
            except Exception:
                pass
        self._subscription_ids = []
        self._started_monotonic = None

    # ---------------- Internal -----------------
    def _on_log(
        self,
        notification: Dict[str, Any],
        *,
        subscribed_program_id: Optional[str] = None,
    ) -> None:
        try:
            value = notification.get("value", {})
            log_monotonic = time.monotonic()
            self._last_log_monotonic = log_monotonic
            if subscribed_program_id:
                self._last_log_by_program_monotonic[subscribed_program_id] = (
                    log_monotonic
                )
            logs = value.get("logs", [])
            signature = value.get("signature")
            if not signature:
                return
            if signature in self._processed_signatures:
                return
            # Check for the init log marker on the subscription's program first.
            # Some AMMs share generic marker text like "Instruction: CreatePool".
            candidate_handlers: List[tuple[str, Dict[str, Any]]]
            if subscribed_program_id and subscribed_program_id in self._handlers:
                candidate_handlers = [
                    (subscribed_program_id, self._handlers[subscribed_program_id])
                ]
            else:
                candidate_handlers = list(self._handlers.items())
            matched_program_id: Optional[str] = None
            for program_id, handler in candidate_handlers:
                indicator = handler.get("log_indicator")
                if indicator and any(indicator in log for log in logs):
                    matched_program_id = program_id
                    break
            if not matched_program_id:
                return
            self._processed_signatures[signature] = datetime.now(timezone.utc)
            self._record_enhanced_discovery_event(matched_program_id, "matched")
            context = notification.get("context", {})
            fallback_slot = context.get("slot") if isinstance(context, dict) else None
            task = asyncio.create_task(
                self._enqueue(
                    signature,
                    matched_program_id,
                    fallback_slot=(
                        fallback_slot if isinstance(fallback_slot, int) else None
                    ),
                )
            )
            self._attach_task_done_callback(
                task, task_name="enqueue", long_running=False
            )
        except Exception as e:
            if self.logger:
                try:
                    self.logger.error(f"Enhanced discovery log callback error: {e}")
                except Exception:
                    pass

    async def _enqueue(
        self,
        signature: str,
        program_id: str,
        *,
        fallback_slot: Optional[int] = None,
    ) -> None:
        try:
            try:
                sync = await self.slots.update_sync_state()
                slot = int(sync.latest_slot)
                timestamp = sync.latest_timestamp
            except Exception as e:
                self._enqueue_failures += 1
                self._record_error("enqueue_sync_state", e)
                if fallback_slot is None:
                    self._processed_signatures.pop(signature, None)
                    self._log_best_effort(
                        self.logger.error,
                        "ENHANCED_DISCOVERY_ENQUEUE_FAILED signature=%s program=%s error=%s",
                        signature,
                        program_id,
                        e,
                    )
                    return
                slot = fallback_slot
                timestamp = datetime.now(timezone.utc)
                self._log_best_effort(
                    self.logger.warning,
                    "ENHANCED_DISCOVERY_ENQUEUE_FALLBACK signature=%s program=%s slot=%s error=%s",
                    signature,
                    program_id,
                    slot,
                    e,
                )
            await self._queue.put(
                {
                    "signature": signature,
                    "program_id": program_id,
                    "slot": slot,
                    "timestamp": timestamp,
                }
            )
            self._last_enqueued_monotonic = time.monotonic()
            self._record_queue_size()
        except Exception as e:
            self._enqueue_failures += 1
            self._processed_signatures.pop(signature, None)
            self._record_error("enqueue", e)
            self._log_best_effort(
                self.logger.error,
                "ENHANCED_DISCOVERY_ENQUEUE_FAILED signature=%s program=%s error=%s",
                signature,
                program_id,
                e,
            )

    async def _process_loop(self) -> None:
        try:
            while self._started:
                try:
                    batch: List[Dict[str, Any]] = []
                    for _ in range(
                        int(getattr(self.config, "POOL_DISCOVERY_BATCH_SIZE", 10))
                    ):
                        try:
                            item = self._queue.get_nowait()
                            batch.append(item)
                            self._record_queue_size()
                        except asyncio.QueueEmpty:
                            break
                    if not batch:
                        await asyncio.sleep(1)
                        continue
                    self._last_batch_started_monotonic = time.monotonic()
                    try:
                        await asyncio.wait_for(
                            self._process_batch(batch),
                            timeout=float(
                                getattr(
                                    self.config,
                                    "ENHANCED_DISCOVERY_BATCH_TIMEOUT_SECONDS",
                                    120,
                                )
                            ),
                        )
                    except asyncio.TimeoutError as e:
                        self._batch_timeouts += 1
                        self._record_error("process_batch_timeout", e)
                        self._requeue_batch_nowait(batch, reason="timeout")
                        self._log_best_effort(
                            self.logger.error,
                            "ENHANCED_DISCOVERY_BATCH_TIMEOUT size=%s timeout_seconds=%s",
                            len(batch),
                            getattr(
                                self.config,
                                "ENHANCED_DISCOVERY_BATCH_TIMEOUT_SECONDS",
                                120,
                            ),
                        )
                    except Exception as e:
                        self._process_loop_failures += 1
                        self._record_error("process_batch", e)
                        self._requeue_batch_nowait(batch, reason="error")
                        self._log_best_effort(
                            self.logger.error,
                            "Enhanced discovery loop error: %s",
                            e,
                            exc_info=True,
                        )
                        await asyncio.sleep(1)
                    finally:
                        self._last_batch_finished_monotonic = time.monotonic()
                except asyncio.CancelledError:
                    self._requeue_batch_nowait(batch, reason="cancelled")
                    raise
                except Exception as e:
                    self._process_loop_failures += 1
                    self._record_error("process_loop", e)
                    self._log_best_effort(
                        self.logger.error,
                        "Enhanced discovery loop error: %s",
                        e,
                        exc_info=True,
                    )
                    await asyncio.sleep(1)
        except asyncio.CancelledError:
            return
        except Exception as e:
            self._process_loop_failures += 1
            self._record_error("process_loop_outer", e)
            self._log_best_effort(
                self.logger.error,
                "Enhanced discovery loop error: %s",
                e,
                exc_info=True,
            )

    async def _prune_signatures_ttl(self) -> None:
        """Periodically prune processed signatures older than 1 hour."""
        try:
            while self._started:
                try:
                    cutoff = datetime.now(timezone.utc) - timedelta(hours=1)
                    self._processed_signatures = {
                        sig: ts
                        for sig, ts in self._processed_signatures.items()
                        if ts >= cutoff
                    }
                except Exception:
                    pass
                await asyncio.sleep(self.config.PRUNE_INTERVAL)
        except asyncio.CancelledError:
            return

    async def _process_batch(self, batch: List[Dict[str, Any]]) -> None:
        tasks = [
            self._process_one(
                b["signature"],
                b["slot"],
                b["timestamp"],
                b.get("program_id") or self._default_program_id,
            )
            for b in batch
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        errors = [res for res in results if isinstance(res, BaseException)]
        if errors:
            raise RuntimeError(
                f"enhanced discovery failed to process {len(errors)} item(s)"
            ) from errors[0]
        valid: List[DiscoveredPoolEnhanced] = []
        to_persist: List[DiscoveredPoolEnhanced] = []
        for res in results:
            if isinstance(res, DiscoveredPoolEnhanced):
                to_persist.append(res)
                self._record_enhanced_discovery_event(res.program_id, "parsed")
                if res.validation_status == PoolValidationStatus.VALID:
                    valid.append(res)
                    self._record_enhanced_discovery_event(res.program_id, "valid")

        if to_persist:
            try:
                # Persist discovery log with validation fields
                stored_count = await asyncio.to_thread(
                    self.pipeline.store_discovered_pools,
                    to_persist,
                )
                if stored_count < len(to_persist):
                    raise RuntimeError(
                        "discovery persistence wrote "
                        f"{stored_count}/{len(to_persist)} records"
                    )
                self._events_by_stage_monotonic["persisted"] = time.monotonic()
                for pool in to_persist:
                    self._record_enhanced_discovery_event(pool.program_id, "persisted")
            except Exception as e:
                self._record_error("persist_discovery", e)
                self._log_best_effort(
                    self.logger.error,
                    "Failed to persist discovery log: %s",
                    e,
                    exc_info=True,
                )
                raise

        if valid and self.config.POOL_DISCOVERY_AUTO_INSERT:
            await self._auto_insert_pools(valid)

    async def _process_one(
        self,
        signature: str,
        slot: int,
        timestamp: datetime,
        program_id: Optional[str] = None,
    ) -> Optional[DiscoveredPoolEnhanced]:
        try:
            pid = program_id or self._default_program_id
            handler = self._handlers.get(pid)
            if not handler:
                if self.logger:
                    try:
                        self.logger.warning(f"No parser configured for program {pid}")
                    except Exception:
                        pass
                return None
            parser = handler["parser"]

            parsed = await parser.parse_transaction(signature, slot, timestamp)
            if not parsed.success or not parsed.pool:
                parse_error = str(parsed.error or "")
                if parse_error.startswith(_RETRYABLE_PARSE_FAILURE_PREFIXES):
                    raise RuntimeError(parse_error)
                if self.logger:
                    try:
                        self.logger.warning(
                            f"Parse failed for {signature}: {parsed.error}"
                        )
                    except Exception:
                        pass
                return None
            pool = parsed.pool
            status, errors = await self.validator.validate_pool(pool)
            pool.validation_status = status
            pool.validation_errors = errors
            if status != PoolValidationStatus.VALID and self.logger:
                try:
                    self.logger.warning(f"Pool {pool.pool_id} invalid: {errors}")
                except Exception:
                    pass
            return pool
        except Exception as e:
            if self.logger:
                try:
                    self.logger.error(f"Discovery process error for {signature}: {e}")
                except Exception:
                    pass
            raise

    async def _auto_insert_pools(self, pools: List[DiscoveredPoolEnhanced]) -> None:
        # Ensure token stubs exist (FK constraint in pools table)
        try:
            stubs: List[str] = []
            for p in pools:
                stubs.append(p.base_mint)
                stubs.append(p.quote_mint)
            # Deduplicate
            stubs = list(dict.fromkeys(stubs))
            token_stub_ok = await asyncio.to_thread(
                self.pipeline.store_token_stubs_bulk,
                stubs,
            )
            if token_stub_ok is False:
                raise RuntimeError("token stub bulk insert returned false")
        except Exception as e:
            self._auto_insert_failures += len(pools)
            self._record_error("auto_insert_token_stubs", e)
            if self.logger:
                try:
                    self.logger.error(f"Token stub insertion failed: {e}")
                except Exception:
                    pass
            raise

        # Insert each validated pool and schedule background age verification
        failed_pool_ids: list[str] = []
        for p in pools:
            try:
                created_time = p.discovered_at
                initial_block_time = int(p.open_time.timestamp())
                pool_row: Dict[str, Any] = {
                    "pool_address": p.pool_id,
                    "program_id": p.program_id,
                    "token1_address": p.base_mint,
                    "token1_account": (p.base_vault or "").strip() or None,
                    "token2_address": p.quote_mint,
                    "token2_account": (p.quote_vault or "").strip() or None,
                    "created_time": created_time,
                    # Insert as ACTIVE; lifecycle handles any later demotion
                    "status": "ACTIVE",
                    "potentially_established": False,
                    "creator": p.creator_wallet,
                    "lp_token_address": p.lp_mint,
                    "initial_create_tx_hash": p.init_tx,
                    "initial_create_block_time": initial_block_time,
                }
                if getattr(self.config, "POOL_ROLE_DUAL_WRITE_ENABLED", False):
                    role_view = derive_pool_role_view(
                        p.base_mint,
                        p.quote_mint,
                        quote_mints=getattr(self.config, "QUOTE_TOKEN_ADDRESSES", ()),
                        is_reference_pool=False,
                    )
                    pool_row.update(role_view.as_db_fields())
                stored = await asyncio.to_thread(self.pipeline.store_pool, pool_row)
                if stored is False:
                    raise RuntimeError("store_pool returned false")
                # Non-blocking: verify token age and gate monitoring
                if self._age is not None:
                    asyncio.create_task(self._verify_age_background(p))
            except Exception as e:
                self._auto_insert_failures += 1
                self._record_error("auto_insert_pool", e)
                failed_pool_ids.append(p.pool_id)
                if self.logger:
                    try:
                        self.logger.error(
                            f"Auto-insert pool failed for {p.pool_id}: {e}"
                        )
                    except Exception:
                        pass
        if failed_pool_ids:
            raise RuntimeError(
                "auto-insert failed for pools: " + ",".join(failed_pool_ids)
            )

    def _seconds_since(
        self,
        timestamp_monotonic: Optional[float],
        *,
        now_monotonic: float,
    ) -> Optional[float]:
        if timestamp_monotonic is None:
            return None
        return max(0.0, now_monotonic - timestamp_monotonic)

    def get_health(
        self,
        *,
        stale_event_seconds: float = 900.0,
        startup_grace_seconds: float = 300.0,
        max_queue_size: int = 5000,
        now_monotonic: Optional[float] = None,
    ) -> EnhancedDiscoveryHealth:
        now = time.monotonic() if now_monotonic is None else now_monotonic
        started_for = self._seconds_since(self._started_monotonic, now_monotonic=now)
        last_log = self._last_log_monotonic
        last_matched = self._events_by_stage_monotonic.get("matched")
        last_persisted = self._events_by_stage_monotonic.get("persisted")
        last_any_event = (
            max(self._events_by_stage_monotonic.values())
            if self._events_by_stage_monotonic
            else None
        )
        processor_done: Optional[bool] = None
        if self._processor_task is not None:
            try:
                processor_done = self._processor_task.done()
            except Exception:
                processor_done = None
        pruner_done: Optional[bool] = None
        if self._prune_task is not None:
            try:
                pruner_done = self._prune_task.done()
            except Exception:
                pruner_done = None

        details: Dict[str, Any] = {
            "started": self._started,
            "started_for_seconds": started_for,
            "subscription_count": len(self._subscription_ids),
            "queue_size": self._queue.qsize(),
            "processed_signatures": len(self._processed_signatures),
            "processor_task_done": processor_done,
            "pruner_task_done": pruner_done,
            "seconds_since_last_log": self._seconds_since(
                self._last_log_monotonic, now_monotonic=now
            ),
            "seconds_since_last_matched": self._seconds_since(
                last_matched, now_monotonic=now
            ),
            "seconds_since_last_persisted": self._seconds_since(
                last_persisted, now_monotonic=now
            ),
            "seconds_since_last_event": self._seconds_since(
                last_any_event, now_monotonic=now
            ),
            "seconds_since_last_enqueued": self._seconds_since(
                self._last_enqueued_monotonic, now_monotonic=now
            ),
            "batch_active_seconds": (
                max(0.0, now - self._last_batch_started_monotonic)
                if self._last_batch_started_monotonic is not None
                and (
                    self._last_batch_finished_monotonic is None
                    or self._last_batch_finished_monotonic
                    < self._last_batch_started_monotonic
                )
                else None
            ),
            "enqueue_failures": self._enqueue_failures,
            "process_loop_failures": self._process_loop_failures,
            "batch_timeouts": self._batch_timeouts,
            "requeued_batches": self._requeued_batches,
            "auto_insert_failures": self._auto_insert_failures,
            "last_error": self._last_error,
            "program_freshness": {},
        }

        if not self._started:
            return EnhancedDiscoveryHealth(False, "not_started", details)
        if self._processor_task is None:
            return EnhancedDiscoveryHealth(False, "processor_missing", details)
        if processor_done:
            return EnhancedDiscoveryHealth(False, "processor_stopped", details)
        if pruner_done:
            return EnhancedDiscoveryHealth(False, "pruner_stopped", details)
        if not self._subscription_ids:
            return EnhancedDiscoveryHealth(False, "subscriptions_missing", details)
        if max_queue_size > 0 and self._queue.qsize() > max_queue_size:
            return EnhancedDiscoveryHealth(False, "queue_backlog", details)
        if self._batch_timeouts > 0:
            return EnhancedDiscoveryHealth(False, "batch_timeout", details)
        if self._requeued_batches > 0:
            return EnhancedDiscoveryHealth(False, "requeued_batches", details)

        stale_threshold = float(stale_event_seconds)
        grace = float(startup_grace_seconds)
        if stale_threshold > 0 and (started_for or 0.0) < grace:
            details["startup_grace_active"] = True
            return EnhancedDiscoveryHealth(True, "startup_grace", details)
        if stale_threshold > 0:
            seconds_since_log = self._seconds_since(last_log, now_monotonic=now)
            details["raw_log_freshness_stage"] = "raw_log"
            details["seconds_since_raw_log_anchor"] = seconds_since_log
            if seconds_since_log is None or seconds_since_log > stale_threshold:
                return EnhancedDiscoveryHealth(False, "stale_logs", details)

            program_raw_log_freshness: Dict[str, Optional[float]] = {}
            for program_id in self._program_ids:
                program_seconds_since_log = self._seconds_since(
                    self._last_log_by_program_monotonic.get(program_id),
                    now_monotonic=now,
                )
                program_raw_log_freshness[program_id] = program_seconds_since_log
                if (
                    program_seconds_since_log is None
                    or program_seconds_since_log > stale_threshold
                ):
                    details["stale_program_id"] = program_id
                    details["program_raw_log_freshness"] = program_raw_log_freshness
                    return EnhancedDiscoveryHealth(False, "stale_program_logs", details)
            details["program_raw_log_freshness"] = program_raw_log_freshness

            persistence_anchor = (
                last_persisted
                if last_persisted is not None
                else self._started_monotonic
            )
            seconds_since_persistence = self._seconds_since(
                persistence_anchor, now_monotonic=now
            )
            details["persistence_anchor_stage"] = (
                "persisted" if last_persisted is not None else "start"
            )
            details["seconds_since_persistence_anchor"] = seconds_since_persistence
            program_freshness: Dict[str, Dict[str, Optional[float]]] = {}
            for program_id in self._program_ids:
                program_events = self._events_by_program_stage_monotonic.get(
                    program_id, {}
                )
                program_matched = program_events.get("matched")
                program_persisted = program_events.get("persisted")
                program_persistence_anchor = (
                    program_persisted
                    if program_persisted is not None
                    else self._started_monotonic
                )
                program_seconds_since_matched = self._seconds_since(
                    program_matched, now_monotonic=now
                )
                program_seconds_since_persisted = self._seconds_since(
                    program_persistence_anchor, now_monotonic=now
                )
                program_freshness[program_id] = {
                    "seconds_since_matched": program_seconds_since_matched,
                    "seconds_since_persisted": program_seconds_since_persisted,
                }
                if (
                    program_matched is not None
                    and (
                        program_persisted is None or program_matched > program_persisted
                    )
                    and program_seconds_since_matched is not None
                    and program_seconds_since_matched <= stale_threshold
                    and program_seconds_since_persisted is not None
                    and program_seconds_since_persisted > stale_threshold
                ):
                    details["stale_program_id"] = program_id
                    details["program_freshness"] = program_freshness
                    return EnhancedDiscoveryHealth(False, "stale_persistence", details)
            details["program_freshness"] = program_freshness

        return EnhancedDiscoveryHealth(True, "ok", details)

    def get_stats(self) -> Dict[str, Any]:
        return {
            "queue_size": self._queue.qsize(),
            "processed_signatures": len(self._processed_signatures),
            "subscription_active": bool(self._subscription_ids),
        }

    async def _verify_age_background(self, pool: DiscoveredPoolEnhanced) -> None:
        """Background verification: set age-derived enrichment flags.

        Age-only enrichment: when classification is OLD, set potentially_established=true.
        Do not change pool status here; lifecycle manages transitions.
        """
        try:
            res = await self._age.verify_age_for_pool(pool) if self._age else None
            if not res:
                return
            # Always log metrics; optionally bypass gating when disabled
            if not getattr(self.config, "TOKEN_AGE_GATING_ENABLED", True):
                try:
                    # Emit what we would have done
                    decision = (
                        "would_keep_inactive"
                        if res.classification in (TokenAge.OLD, TokenAge.SUSPICIOUS)
                        else "would_activate"
                    )
                    token_age_pool_decisions.labels(decision=decision).inc()
                except Exception:
                    pass
                # Ensure pool is ACTIVE when gating disabled
                try:
                    self.pipeline.update_pool_status(pool.pool_id, "ACTIVE")
                except Exception:
                    pass
                if self.logger:
                    try:
                        self.logger.info(
                            f"Age gating disabled - pool {pool.pool_id} remains ACTIVE despite {res.classification.value}"
                        )
                    except Exception:
                        pass
                return

            # TODO(pump.fun): Revisit handling of SUSPICIOUS for bonding-curve launches
            # (e.g., pump.fun). For now, SUSPICIOUS is label-only (no status action here).
            if res.classification == TokenAge.OLD:
                try:
                    self.pipeline.update_pool_potentially_established(
                        pool.pool_id, True
                    )
                    if self.logger:
                        try:
                            self.logger.info(
                                f"Age-only enrichment: set potentially_established=true (OLD) pool={pool.pool_id}"
                            )
                        except Exception:
                            pass
                except Exception:
                    pass
            # Do not change status here; lifecycle manages transitions.
        except Exception as e:
            if self.logger:
                try:
                    self.logger.error(f"Age verification error for {pool.pool_id}: {e}")
                except Exception:
                    pass
            # Fail-open when gating disabled: ensure ACTIVE
            if not getattr(self.config, "TOKEN_AGE_GATING_ENABLED", True):
                try:
                    self.pipeline.update_pool_status(pool.pool_id, "ACTIVE")
                except Exception:
                    pass
