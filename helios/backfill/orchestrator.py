# helios/backfill/orchestrator.py
"""Backfill orchestrator for historical pool swap data collection and aggregation."""

from __future__ import annotations

import asyncio
import csv
from dataclasses import dataclass
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import (
    TYPE_CHECKING,
    Any,
    AsyncIterator,
    Dict,
    List,
    Literal,
    Mapping,
    Optional,
    Set,
    Tuple,
)

from helios.providers.rpc_client import RpcClient
from helios.orchestrator.state.decimals_cache import DecimalsCache
from helios.monitoring.metrics_base import init_metrics, RPC_BUCKETS
from helios.decoders.raydium_amm import parse_amm_pool_state_b64
from helios.decoders.meteora_damm import parse_meteora_pool_state_b64
from helios.decoders.pumpswap_amm import parse_pumpswap_pool_state_b64
from helios.decoders.raydium_cpmm import parse_raydium_cpmm_pool_state_b64
from helios.decoders.raydium_clmm import parse_clmm_pool_state_b64
from helios.decoders.common import b58encode
from helios.calculators.volume_calculator import VolumeCalculator
from helios.schemas.volume import SwapTransaction
from helios.database.sources import WriteContext, DataSource
from helios.database.core import DbCore
from helios.backfill.historical_sol_usd_provider import HistoricalSOLUSDProvider
from helios.constants import (
    USDC_MINT_ADDRESS,
    USDT_MINT_ADDRESS,
    WSOL_MINT_ADDRESS,
    USD1_MINT_ADDRESS,
    RAYDIUM_V4_PROGRAM_DEFAULT,
    RAYDIUM_CLMM_PROGRAM_DEFAULT,
    RAYDIUM_CPMM_PROGRAM_DEFAULT,
    METEORA_DAMM_V2_PROGRAM_DEFAULT,
    PUMPSWAP_AMM_PROGRAM_DEFAULT,
)
from helios.utils.pricing_leg import select_base_currency_leg
from helios.utils.swap_pricing import calculate_swap_price
from helios.utils.token_decimals import coalesce_decimals, get_known_decimals
from .registry import make_decoder

if TYPE_CHECKING:
    from helios.providers.helius_client import HeliusClient


_API_KEY_RE = re.compile(r"(api-key=)([^&'\s]+)", re.IGNORECASE)


def _redact_api_key_in_text(text: str) -> str:
    try:
        return _API_KEY_RE.sub(r"\1***", text)
    except Exception:
        return text


def _safe_exc_for_log(exc: BaseException) -> str:
    return _redact_api_key_in_text(str(exc))


def _status_code_from_exc(exc: BaseException) -> Optional[int]:
    status = getattr(exc, "status", None)
    if isinstance(status, int):
        return status
    if isinstance(status, str):
        try:
            return int(status)
        except ValueError:
            return None
    return None


def _log_best_effort(
    logger: logging.Logger, method_name: str, message: str, *args: object
) -> None:
    """Emit log messages without letting logger failures alter control flow."""

    try:
        method = getattr(logger, method_name)
        method(message, *args)
    except Exception:
        pass


def _is_level_enabled(logger: logging.Logger, level: int) -> bool:
    """Check logger level without letting logger failures alter control flow."""

    try:
        return bool(logger.isEnabledFor(level))
    except Exception:
        return False


def _align_to_15s(dt: datetime) -> datetime:
    """Align timestamp to 15-second window start."""
    seconds = (dt.second // 15) * 15
    return dt.replace(second=seconds, microsecond=0)


def _merge_tiny_terminal_slice_bounds(
    slice_bounds: list[tuple[int, int]], *, min_terminal_seconds: int
) -> tuple[list[tuple[int, int]], bool]:
    """Merge a tiny final slice into the prior slice.

    This is primarily a guard against provider-side edge cases that reject
    very small (e.g. 1-second) `blockTime` ranges.
    """
    if len(slice_bounds) < 2:
        return slice_bounds, False

    last_start, last_end = slice_bounds[-1]
    last_len = int(last_end) - int(last_start)
    if last_len >= int(min_terminal_seconds):
        return slice_bounds, False

    prev_start, _prev_end = slice_bounds[-2]
    merged = list(slice_bounds)
    merged[-2] = (int(prev_start), int(last_end))
    merged.pop()
    return merged, True


@dataclass
class PoolContext:
    pool_id: str
    dex_type: str
    base_mint: str
    quote_mint: str
    base_decimals: int
    quote_decimals: int
    base_vault: str
    quote_vault: str


@dataclass(frozen=True)
class CreationTimeResolution:
    created_time: datetime
    source: str
    signatures_limit: int = 0
    signatures_returned: int = 0
    is_truncated: bool = False
    warning: Optional[str] = None


@dataclass(frozen=True)
class TxFetchDiagnostics:
    used_helius_full: bool
    mode: str
    slice_minutes: int
    pages_fetched: int
    txs_fetched: int
    max_pages_in_single_slice: int
    slices_truncated: int
    was_truncated: bool
    truncation_reason: Optional[str] = None


class EnhancedSwapPagingError(RuntimeError):
    """Raised when Helius Enhanced swap-only paging cannot be continued safely."""


class BackfillOrchestrator:
    """Offline backfill orchestrator for curated winner pools.

    This is a self-contained runner that fetches transactions via RPC, parses
    swaps with per-DEX decoders, aggregates 15-second windows, and persists with
    provenance. Existing pipeline tables are reused.
    """

    def __init__(
        self,
        rpc: RpcClient,
        dal: Any,
        *,
        helius_client: Optional["HeliusClient"] = None,
        run_id: Optional[str] = None,
        duration_minutes: int = 45,
        max_concurrency: int = 25,
        incremental_window_flush: bool = True,
        window_flush_batch_size: int = 500,
        metrics_enabled: Optional[bool] = None,
    ) -> None:
        self._rpc = rpc
        self._dal = dal
        self._helius_client = helius_client
        self._run_id = run_id
        self._duration = max(1, int(duration_minutes))
        self._sem = asyncio.Semaphore(max(1, int(max_concurrency)))
        self._decimals = DecimalsCache(self._rpc, max_size=10_000)
        self._incremental_window_flush = bool(incremental_window_flush)
        try:
            self._window_flush_batch_size = max(1, int(window_flush_batch_size))
        except Exception:
            self._window_flush_batch_size = 500

        # Metrics under the backfill namespace. The central seam owns disabled
        # no-op behavior; backfill only passes the runtime mode through.
        fac = init_metrics("backfill", enabled=metrics_enabled)
        self._c_pools = fac.mk_counter(
            "pools_processed_total", "Pools processed", labelnames=("dex_type",)
        )
        self._c_swaps = fac.mk_counter(
            "swaps_parsed_total", "Swaps parsed", labelnames=("dex_type",)
        )
        self._c_err = fac.mk_counter("errors_total", "Errors", labelnames=("kind",))
        self._h_duration = fac.mk_histogram(
            "pool_duration_seconds",
            "Pool backfill duration",
            buckets=RPC_BUCKETS,
            labelnames=("dex_type",),
        )
        self._c_decimals_unknown = fac.mk_counter(
            "decimals_unknown_total",
            "Unknown/invalid decimals encountered",
            labelnames=("component",),
        )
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

        # Volume calculator for 15s windows (config-lite)
        self._vol_cfg = type("_C", (), {"VOLUME_ALIGN_TO_BLOCKTIME": True})()
        self._calc = VolumeCalculator(self._vol_cfg)
        self._logger = logging.getLogger(__name__)
        self._dry_run = False
        # Historical SOL/USD provider for USD conversions in backfill
        self._sol_usd_provider: Optional[HistoricalSOLUSDProvider] = None
        db_core = getattr(self._dal, "core", None)
        if isinstance(db_core, DbCore):
            try:
                self._sol_usd_provider = HistoricalSOLUSDProvider(db_core)
            except Exception:
                self._sol_usd_provider = None
        # Lightweight pool metadata cache for TVL calculations (base/quote mints)
        self._pool_metadata: Dict[str, Dict[str, Any]] = {}
        # Diagnostics: count windows where post-swap reserves were missing
        self.missing_reserves_count: int = 0
        # Local metrics for backfill parity / performance
        self.metrics: Dict[str, int] = {
            "pools_processed": 0,
            "windows_processed": 0,
            "windows_skipped_no_reserves": 0,
            "swaps_with_usd": 0,
            "swaps_without_usd": 0,
            "decimal_cache_hits": 0,
            "decimal_rpc_lookups": 0,
            "swaps_skipped_bad_decimals": 0,
        }

        from decimal import Decimal as _D

        self._ratio_min_usd: Decimal = _D("1")
        self._ratio_min_sol: Decimal = _D("0.01")

        # RPC rate limiting for backfill (Developer tier-safe defaults).
        try:
            max_rpc = int(os.getenv("BACKFILL_MAX_CONCURRENT_RPC", "25"))
        except ValueError:
            max_rpc = 25
        try:
            delay_ms = int(os.getenv("BACKFILL_RPC_DELAY_MS", "25"))
        except ValueError:
            delay_ms = 25
        self._max_rpc_concurrent = max(1, max_rpc)
        self._rpc_delay_ms = max(0, delay_ms)
        self._rpc_sem = asyncio.Semaphore(self._max_rpc_concurrent)
        # Global pacing lock to enforce a minimum interval between RPC requests
        # across *all* concurrent tasks (prevents bursty behavior under semaphore concurrency).
        self._rpc_pace_lock = asyncio.Lock()
        self._rpc_next_allowed_ts: float = 0.0

        # Per-pool diagnostics to aid reproducibility and post-run summaries.
        # Populated during `_process_row` after creation time is resolved.
        self.creation_time_resolution_by_pool: Dict[str, Dict[str, Any]] = {}
        self.tx_fetch_diagnostics_by_pool: Dict[str, TxFetchDiagnostics] = {}
        self._dex_type_by_pool: Dict[str, str] = {}

        # Helius full-tx streaming fetch (backfill-only; avoids N+1 getTransaction).
        self._backfill_helius_full_tx_enable = str(
            os.getenv("BACKFILL_HELIUS_FULL_TX_ENABLE", "true")
        ).strip().lower() not in {"0", "false", "no", "off"}
        self._backfill_helius_full_tx_fallback_on_signature_truncation = str(
            os.getenv(
                "BACKFILL_HELIUS_FULL_TX_FALLBACK_ON_SIGNATURE_TRUNCATION",
                "true",
            )
        ).strip().lower() not in {"0", "false", "no", "off"}
        # Optional: use Helius Enhanced `type=SWAP` history to fetch only swap
        # signatures for an address (avoids pathological non-swap "address noise").
        self._backfill_helius_enhanced_swap_sig_enable = str(
            os.getenv("BACKFILL_HELIUS_ENHANCED_SWAP_SIGNATURES_ENABLE", "false")
        ).strip().lower() in {"1", "true", "yes", "y", "on"}

        def _parse_env_int(name: str, default: int, *, min_value: int) -> int:
            raw = os.getenv(name)
            if raw is None:
                return default
            try:
                value = int(raw)
            except (TypeError, ValueError):
                return default
            return max(min_value, value)

        # `slice_minutes=0` disables slicing (single [start,end) window).
        self._backfill_helius_slice_minutes = _parse_env_int(
            "BACKFILL_HELIUS_SLICE_MINUTES", 0, min_value=0
        )
        self._backfill_helius_slice_page_cap = _parse_env_int(
            "BACKFILL_HELIUS_SLICE_PAGE_CAP", 100_000, min_value=1
        )
        self._backfill_helius_slice_warn_pages = _parse_env_int(
            "BACKFILL_HELIUS_SLICE_WARN_PAGES", 500, min_value=1
        )
        self._backfill_helius_enhanced_swap_page_cap = _parse_env_int(
            "BACKFILL_HELIUS_ENHANCED_SWAP_PAGE_CAP", 50_000, min_value=1
        )
        self._backfill_helius_enhanced_swap_cursor_max_hours = _parse_env_int(
            "BACKFILL_HELIUS_ENHANCED_SWAP_CURSOR_MAX_HOURS", 24, min_value=1
        )
        self._backfill_helius_enhanced_swap_404_max_attempts = _parse_env_int(
            "BACKFILL_HELIUS_ENHANCED_SWAP_404_MAX_ATTEMPTS", 200, min_value=1
        )
        self._backfill_helius_enhanced_swap_404_retry_delay_ms = _parse_env_int(
            "BACKFILL_HELIUS_ENHANCED_SWAP_404_RETRY_DELAY_MS", 75, min_value=0
        )
        self._backfill_helius_enhanced_swap_404_reanchor_enable = str(
            os.getenv("BACKFILL_HELIUS_ENHANCED_SWAP_404_REANCHOR_ENABLE", "true")
        ).strip().lower() in {"1", "true", "yes", "y", "on"}
        self._backfill_helius_enhanced_swap_404_reanchor_max_attempts = _parse_env_int(
            "BACKFILL_HELIUS_ENHANCED_SWAP_404_REANCHOR_MAX_ATTEMPTS", 5, min_value=0
        )
        self._backfill_helius_enhanced_swap_progress_stuck_max = _parse_env_int(
            "BACKFILL_HELIUS_ENHANCED_SWAP_PROGRESS_STUCK_MAX", 5, min_value=1
        )
        self._backfill_helius_enhanced_swap_404_rate_breaker_pct = _parse_env_int(
            "BACKFILL_HELIUS_ENHANCED_SWAP_404_RATE_BREAKER_PCT", 50, min_value=0
        )
        self._backfill_helius_enhanced_swap_404_rate_breaker_min_pages = _parse_env_int(
            "BACKFILL_HELIUS_ENHANCED_SWAP_404_RATE_BREAKER_MIN_PAGES", 10, min_value=1
        )
        self._backfill_helius_enhanced_swap_fail_hard = str(
            os.getenv("BACKFILL_HELIUS_ENHANCED_SWAP_FAIL_HARD", "true")
        ).strip().lower() in {"1", "true", "yes", "y", "on"}
        self._backfill_gettransaction_batch_size = _parse_env_int(
            "BACKFILL_GETTRANSACTION_BATCH_SIZE", 250, min_value=1
        )
        self._backfill_helius_enhanced_swap_slice_minutes = _parse_env_int(
            "BACKFILL_HELIUS_ENHANCED_SWAP_SLICE_MINUTES", 30, min_value=1
        )
        self._backfill_helius_enhanced_swap_slice_page_cap = _parse_env_int(
            "BACKFILL_HELIUS_ENHANCED_SWAP_SLICE_PAGE_CAP", 200, min_value=1
        )
        self._backfill_helius_enhanced_swap_min_slice_seconds = _parse_env_int(
            "BACKFILL_HELIUS_ENHANCED_SWAP_MIN_SLICE_SECONDS", 60, min_value=1
        )

        try:
            self._logger.info(
                "Backfill RPC pacing configured: max_concurrent=%d delay_ms=%d",
                self._max_rpc_concurrent,
                self._rpc_delay_ms,
            )
        except Exception:
            pass

        try:
            self._logger.info(
                "Backfill tx fetch configured: full_tx=%s slice_minutes=%d slice_page_cap=%d slice_warn_pages=%d enhanced_swap_sigs=%s enhanced_swap_page_cap=%d 404_max_attempts=%d 404_reanchor_max_attempts=%d getTransaction_batch_size=%d",
                str(self._backfill_helius_full_tx_enable).lower(),
                int(self._backfill_helius_slice_minutes),
                int(self._backfill_helius_slice_page_cap),
                int(self._backfill_helius_slice_warn_pages),
                str(self._backfill_helius_enhanced_swap_sig_enable).lower(),
                int(self._backfill_helius_enhanced_swap_page_cap),
                int(self._backfill_helius_enhanced_swap_404_max_attempts),
                int(self._backfill_helius_enhanced_swap_404_reanchor_max_attempts),
                int(self._backfill_gettransaction_batch_size),
            )
        except Exception:
            pass

    def _inc_metric(
        self,
        metric: Any,
        *,
        labels: Mapping[str, str] | None = None,
        amount: int | float = 1,
    ) -> None:
        """Increment a Prometheus metric without affecting backfill flow."""
        try:
            target = metric.labels(**labels) if labels else metric
            target.inc(amount)
        except Exception:
            try:
                self._logger.debug("Backfill metric increment failed", exc_info=True)
            except Exception:
                pass

    def _observe_metric(
        self,
        metric: Any,
        value: float,
        *,
        labels: Mapping[str, str] | None = None,
    ) -> None:
        """Observe a Prometheus metric without affecting backfill flow."""
        try:
            target = metric.labels(**labels) if labels else metric
            target.observe(value)
        except Exception:
            try:
                self._logger.debug("Backfill metric observe failed", exc_info=True)
            except Exception:
                pass

    async def _pace_rpc(self) -> None:
        """Enforce a global minimum interval between RPC calls.

        This turns BACKFILL_RPC_DELAY_MS into an actual cross-task throttle.
        Without a shared pacer, `await sleep(delay)` inside concurrent tasks
        causes bursts (all tasks sleep in parallel then fire together).
        """
        if self._rpc_delay_ms <= 0:
            return
        interval_s = self._rpc_delay_ms / 1000.0
        loop = asyncio.get_running_loop()
        now = loop.time()

        wait_s = 0.0
        async with self._rpc_pace_lock:
            if self._rpc_next_allowed_ts <= 0.0:
                self._rpc_next_allowed_ts = now

            if now < self._rpc_next_allowed_ts:
                wait_s = self._rpc_next_allowed_ts - now
                self._rpc_next_allowed_ts += interval_s
            else:
                wait_s = 0.0
                self._rpc_next_allowed_ts = now + interval_s

        if wait_s > 0:
            await asyncio.sleep(wait_s)

    async def _rpc_call_limited(self, method: str, params: Any) -> Any:
        """RPC call guarded by global concurrency and pacing."""
        async with self._rpc_sem:
            await self._pace_rpc()
            return await self._rpc.call(method, params)

    async def run_csv(self, csv_path: str, *, dry_run: bool = False) -> None:
        self._dry_run = bool(dry_run)
        rows = self._load_csv(csv_path)
        try:
            self._dex_type_by_pool = {
                str(r.get("pool_address")): str(r.get("dex_type"))
                for r in rows
                if r.get("pool_address") and r.get("dex_type")
            }
        except Exception:
            self._dex_type_by_pool = {}
        # Pre-load token decimals from DB for better cache hit rates
        await self._preload_decimals()
        results = await asyncio.gather(
            *[self._process_row(r) for r in rows], return_exceptions=True
        )
        succeeded = sum(1 for r in results if r is True)
        failed = sum(1 for r in results if r is False or isinstance(r, Exception))
        try:
            self._logger.info(
                f"Backfill complete. Succeeded: {succeeded}/{len(rows)}, Failed: {failed}"
            )
        except Exception:
            pass

        # Log final local metrics snapshot
        try:
            self._logger.info("Backfill metrics snapshot: %s", self.metrics)
        except Exception:
            pass

    def _load_csv(self, path: str) -> List[Dict[str, Any]]:
        """Load backfill pool definitions from CSV.

        Expected columns (at least):
            - pool_address
            - dex_type
            - inception timestamp (ISO8601, e.g. 2025-11-12T05:29:00+00:00)

        The inception column name is flexible to support workspace CSVs:
        first match wins from:
          t_inception_utc, inception_time, inception_time_utc, inception, approx_inception,
          created_time, created_time_utc, creation_time, creation_time_utc
        """
        out: List[Dict[str, Any]] = []

        def _first_nonempty(raw_row: Dict[str, Any], keys: List[str]) -> str:
            for k in keys:
                v = (raw_row.get(k) or "").strip()
                if v:
                    return v
            return ""

        def _parse_utc_timestamp(value: str) -> Optional[datetime]:
            ts_str = value.strip()
            if not ts_str:
                return None
            if ts_str.endswith("Z"):
                ts_str = ts_str.replace("Z", "+00:00")
            try:
                dt = datetime.fromisoformat(ts_str)
            except ValueError:
                return None
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)

        with open(path, newline="") as f:
            for row in csv.DictReader(f):
                pa = (row.get("pool_address") or "").strip()
                dex = (row.get("dex_type") or "").strip().lower()
                inception_raw = _first_nonempty(
                    row,
                    [
                        "t_inception_utc",
                        "inception_time",
                        "inception_time_utc",
                        "inception",
                        "approx_inception",
                        "created_time",
                        "created_time_utc",
                        "creation_time",
                        "creation_time_utc",
                    ],
                )
                t_inception: Optional[datetime] = None
                if inception_raw:
                    # Leave t_inception as None on parse errors; fallback logic will apply.
                    t_inception = _parse_utc_timestamp(inception_raw)

                if pa and dex:
                    out.append(
                        {
                            "pool_address": pa,
                            "dex_type": dex,
                            "t_inception": t_inception,
                        }
                    )
        return out

    async def _preload_decimals(self) -> None:
        """Pre-populate decimals cache from the tokens table."""
        try:
            if not hasattr(self._dal, "fetch_all"):
                return
            query = """
                SELECT DISTINCT mint, decimals
                FROM tokens
                WHERE decimals IS NOT NULL
            """
            rows = await self._dal.fetch_all(query)
            count = 0
            for row in rows or []:
                mint = row.get("mint")
                decimals = row.get("decimals")
                if mint and decimals is not None:
                    try:
                        # DecimalsCache exposes an internal cache; best-effort population
                        cache = getattr(self._decimals, "_cache", None)
                        if isinstance(cache, dict):
                            cache[mint] = int(decimals)
                            count += 1
                    except Exception:
                        continue
            try:
                self._logger.info("Pre-loaded %d token decimals from database", count)
            except Exception:
                pass
        except Exception as e:
            try:
                self._logger.warning("Failed to pre-load decimals: %s", e)
            except Exception:
                pass

    async def _process_row(self, row: Dict[str, Any]) -> bool:
        async with self._sem:
            t0 = asyncio.get_event_loop().time()
            pool_id = row["pool_address"]
            dex = row["dex_type"]
            try:
                # Local metrics: count pools processed
                try:
                    self.metrics["pools_processed"] += 1
                    if (
                        self.metrics["pools_processed"] > 0
                        and self.metrics["pools_processed"] % 100 == 0
                    ):
                        self._logger.info("Backfill progress: %s", self.metrics)
                except Exception:
                    pass
                ctx = await self._resolve_pool_context(pool_id, dex)

                # For CSV-driven parity backfills, prefer the explicit inception
                # timestamp from the CSV. Fall back to dynamic creation time only
                # when inception is unavailable or unparsable.
                creation_time = row.get("t_inception")
                if isinstance(creation_time, datetime):
                    creation_resolution = CreationTimeResolution(
                        created_time=creation_time,
                        source="csv",
                    )
                else:
                    creation_resolution = await self._get_creation_time(
                        pool_id, dex, ctx
                    )
                    if creation_resolution.source != "csv":
                        try:
                            self._logger.warning(
                                "CREATION_TIME_FALLBACK pool=%s source=%s created_time=%s truncated=%s sigs=%d/%d warning=%s",
                                pool_id,
                                creation_resolution.source,
                                creation_resolution.created_time.isoformat(),
                                creation_resolution.is_truncated,
                                creation_resolution.signatures_returned,
                                creation_resolution.signatures_limit,
                                creation_resolution.warning or "",
                            )
                        except Exception:
                            pass

                creation_time = creation_resolution.created_time

                # Normalise to UTC
                if creation_time.tzinfo is None:
                    creation_time = creation_time.replace(tzinfo=timezone.utc)
                else:
                    creation_time = creation_time.astimezone(timezone.utc)

                # Record diagnostics for downstream runner/summarizer.
                try:
                    self.creation_time_resolution_by_pool[pool_id] = {
                        "created_time_utc": creation_time.isoformat(),
                        "source": creation_resolution.source,
                        "signatures_limit": int(
                            creation_resolution.signatures_limit or 0
                        ),
                        "signatures_returned": int(
                            creation_resolution.signatures_returned or 0
                        ),
                        "is_truncated": bool(creation_resolution.is_truncated),
                        "warning": creation_resolution.warning,
                    }
                except Exception:
                    pass

                # Ensure a pools row exists so that downstream writes (including pool_timeseries)
                # behave as if the live pipeline had discovered this pool.
                await self._ensure_pool_registered(pool_id, dex, ctx, creation_time)
                end_time = creation_time + timedelta(minutes=self._duration)

                # Prefetch SOL/USD minute prices once per pool to avoid per-swap/per-window
                # database round-trips in `HistoricalSOLUSDProvider.get()`.
                sol_prefetch_task: Optional[asyncio.Task[int]] = None
                if self._sol_usd_provider is not None and (
                    ctx.base_mint == WSOL_MINT_ADDRESS
                    or ctx.quote_mint == WSOL_MINT_ADDRESS
                ):
                    try:
                        pad_m = int(
                            getattr(self._sol_usd_provider, "max_staleness_minutes", 0)
                            or 0
                        )
                    except Exception:
                        pad_m = 0
                    prefetch_start = creation_time - timedelta(minutes=max(0, pad_m))
                    # get_range uses end-exclusive; add +1 minute to ensure the end minute is included.
                    prefetch_end = end_time + timedelta(minutes=max(1, pad_m + 1))
                    try:
                        sol_prefetch_task = asyncio.create_task(
                            self._sol_usd_provider.prefetch_range(
                                prefetch_start, prefetch_end
                            )
                        )
                    except Exception:
                        sol_prefetch_task = None

                tx_error: Optional[Exception] = None
                tx_iter: Optional[AsyncIterator[Dict[str, Any]]] = None
                try:
                    tx_iter = self._iter_transactions_window(
                        pool_id, creation_time, end_time
                    )
                except Exception as e:
                    tx_error = e
                    tx_iter = None

                if sol_prefetch_task is not None:
                    try:
                        loaded = await sol_prefetch_task
                        try:
                            self._logger.info(
                                "Backfill SOL/USD prefetch complete: pool=%s minutes=%d",
                                pool_id,
                                int(loaded),
                            )
                        except Exception:
                            pass
                    except Exception as e:
                        try:
                            self._logger.warning(
                                "Backfill SOL/USD prefetch failed: pool=%s err=%s",
                                pool_id,
                                e,
                            )
                        except Exception:
                            pass

                if tx_error is not None:
                    raise tx_error

                # Cache pool metadata for downstream TVL calculations
                try:
                    self._pool_metadata[pool_id] = {
                        "pool_id": pool_id,
                        "base_mint": ctx.base_mint,
                        "quote_mint": ctx.quote_mint,
                    }
                except Exception:
                    pass

                # Build decoder bound to pool context
                decoder = make_decoder(
                    dex,
                    pool_id=pool_id,
                    base_mint=ctx.base_mint,
                    quote_mint=ctx.quote_mint,
                    base_decimals=ctx.base_decimals,
                    quote_decimals=ctx.quote_decimals,
                    base_vault=ctx.base_vault,
                    quote_vault=ctx.quote_vault,
                )
                if decoder is None:
                    self._inc_metric(self._c_err, labels={"kind": "no_decoder"})
                    return False

                # Parse swaps (streaming over transactions to avoid huge in-memory tx lists).
                swaps: List[SwapTransaction] = []
                if tx_iter is not None:
                    async for tx in tx_iter:
                        s = decoder.parse_swap(tx)
                        if not s:
                            continue

                        # Direction-aware USD volume calculation using mint-aware leg selection
                        volume_usd: Optional[Decimal] = None
                        try:
                            leg = select_base_currency_leg(
                                base_mint=s.base_mint,
                                quote_mint=s.quote_mint,
                                direction=s.direction,
                                input_amount_raw=s.input_amount_raw,
                                output_amount_raw=s.output_amount_raw,
                            )
                            if leg is not None:
                                if leg.mint in (
                                    USDC_MINT_ADDRESS,
                                    USDT_MINT_ADDRESS,
                                    USD1_MINT_ADDRESS,
                                ):
                                    amount_ui = Decimal(leg.amount_raw) / Decimal(
                                        10**leg.decimals
                                    )
                                    volume_usd = amount_ui
                                elif (
                                    leg.mint == WSOL_MINT_ADDRESS
                                    and self._sol_usd_provider is not None
                                ):
                                    sol_price = await self._sol_usd_provider.get(
                                        s.timestamp
                                    )
                                    if sol_price is not None:
                                        amount_ui = Decimal(leg.amount_raw) / Decimal(
                                            10**leg.decimals
                                        )
                                        volume_usd = amount_ui * sol_price
                        except Exception:
                            # Leave volume_usd as None on any failure
                            pass

                        s.volume_usd = volume_usd
                        try:
                            if volume_usd is not None:
                                self.metrics["swaps_with_usd"] += 1
                            else:
                                self.metrics["swaps_without_usd"] += 1
                        except Exception:
                            pass

                        # Extract trader wallet (fee payer / first account key) for unique_traders
                        try:
                            keys = (
                                (tx.get("transaction") or {})
                                .get("message", {})
                                .get("accountKeys", [])
                            )
                            if isinstance(keys, list) and keys:
                                first = keys[0]
                                if isinstance(first, str):
                                    s.trader_wallet = first
                                elif isinstance(first, dict):
                                    s.trader_wallet = str(first.get("pubkey") or "")
                        except Exception:
                            pass

                        swaps.append(s)
                if swaps:
                    self._inc_metric(
                        self._c_swaps,
                        labels={"dex_type": dex},
                        amount=len(swaps),
                    )

                # RPC signature fetch returns newest-first; process swaps in
                # chronological order so that `closing_price` and
                # `last_swap_in_window` reflect the latest swap in the window.
                swaps.sort(key=lambda s: (s.timestamp, s.slot, s.signature))

                # Backfill-only incremental persistence: as windows close, persist their
                # rows before `rolling_24h_buckets` prunes them out of memory.
                cumulative_traders: set[str] = set()
                window_unique_24h: Dict[datetime, int] = {}
                seen_window_keys: set[tuple[str, datetime]] = set()
                seen_timeseries_keys: set[tuple[str, datetime]] = set()
                pending_window_rows: List[Dict[str, Any]] = []
                pending_timeseries_rows: List[Dict[str, Any]] = []
                windows_flushed_total = 0
                flush_batches = 0

                # Provenance for window/timeseries persistence (shared with _persist)
                price_provenance = (
                    "BITQUERY_DEX" if self._sol_usd_provider is not None else "NONE"
                )
                write_ctx = WriteContext(
                    source=DataSource.BACKFILL,
                    backfill_run_id=self._run_id,
                    price_provenance=price_provenance,
                    lp_parsing_status="SWAP_ONLY",
                )

                def _window_to_volume_row(w: Any) -> Dict[str, Any]:
                    return {
                        "pool_id": w.pool_id,
                        "window_start": w.window_start,
                        "window_end": w.window_end,
                        "swap_count": w.swap_count,
                        "unique_traders": w.unique_traders,
                        "volume_base_raw": w.volume_base_raw,
                        "volume_quote_raw": w.volume_quote_raw,
                        "volume_usd": (
                            str(w.volume_usd)
                            if getattr(w, "volume_usd", None) is not None
                            else None
                        ),
                        "buy_volume_usd": (
                            str(w.buy_volume_usd)
                            if getattr(w, "buy_volume_usd", None) is not None
                            else None
                        ),
                        "sell_volume_usd": (
                            str(w.sell_volume_usd)
                            if getattr(w, "sell_volume_usd", None) is not None
                            else None
                        ),
                        "closing_price": (
                            str(w.closing_price)
                            if getattr(w, "closing_price", None) is not None
                            else None
                        ),
                    }

                async def _window_to_timeseries_row(
                    w: Any, *, unique_traders_24h: int, swap_count_24h: int
                ) -> Dict[str, Any]:
                    price = getattr(w, "closing_price", None)
                    inv = (Decimal(1) / price) if (price and price != 0) else None
                    window_end = getattr(w, "window_end", None)
                    window_end_dt = (
                        window_end if isinstance(window_end, datetime) else None
                    )

                    # Prefer window's own swaps for slot derivation (O(1)).
                    last_slot = 0
                    try:
                        w_swaps = getattr(w, "swaps", None)
                        if isinstance(w_swaps, list) and w_swaps:
                            last_slot = int(getattr(w_swaps[-1], "slot", 0) or 0)
                    except Exception:
                        last_slot = 0

                    # USD conversions (best-effort)
                    liquidity_usd: Optional[Decimal] = None
                    pool_info = getattr(self, "_pool_metadata", {}).get(pool_id, None)
                    last_swap = getattr(w, "last_swap_in_window", None)
                    if (
                        pool_info
                        and isinstance(last_swap, dict)
                        and "pool_coin_after" in last_swap
                        and "pool_pc_after" in last_swap
                        and window_end_dt is not None
                    ):
                        try:
                            liquidity_usd = await self._compute_liquidity_usd(
                                last_swap,
                                pool_info,
                                window_end_dt,
                            )
                        except Exception:
                            liquidity_usd = None

                    volume_15s_usd = self._compute_volume_usd(w, window_end_dt)
                    try:
                        self.metrics["windows_processed"] += 1
                    except Exception:
                        pass

                    return {
                        "pool_address": pool_id,
                        "timestamp": window_end,
                        "token1_price_vs_token2": price,
                        "token2_price_vs_token1": inv,
                        "liquidity_usd": liquidity_usd,
                        "volume_24h": None,
                        "transaction_count_24h": int(swap_count_24h),
                        "lifecycle_stage": 1,  # ACTIVE for early window backfill
                        "slot": last_slot,
                        "tx_count_15s": int(getattr(w, "swap_count", 0) or 0),
                        "unique_traders_15s": int(getattr(w, "unique_traders", 0) or 0),
                        "collection_method": DataSource.BACKFILL.value,
                        "volume_15s_usd": volume_15s_usd,
                        "buy_volume_15s_usd": None,
                        "sell_volume_15s_usd": None,
                        "unique_traders_24h": int(unique_traders_24h),
                    }

                async def _flush_pending(*, reason: str) -> None:
                    nonlocal windows_flushed_total, flush_batches
                    if self._dry_run:
                        return
                    if not pending_window_rows and not pending_timeseries_rows:
                        return

                    flush_batches += 1

                    # 1) volume_windows_15s (best-effort batch, then chunk fallback)
                    if pending_window_rows and hasattr(
                        self._dal, "store_volume_windows"
                    ):
                        rows = list(pending_window_rows)
                        try:
                            await asyncio.to_thread(
                                self._dal.store_volume_windows, rows, ctx=write_ctx
                            )
                            pending_window_rows.clear()
                            windows_flushed_total += len(rows)
                            try:
                                self._logger.info(
                                    "WINDOW_PERSISTED type=backfill count=%d pool=%s reason=%s batches=%d",
                                    len(rows),
                                    pool_id,
                                    reason,
                                    flush_batches,
                                )
                            except Exception:
                                pass
                        except Exception:
                            # Retry in smaller chunks; keep failures pending.
                            self._inc_metric(
                                self._c_err, labels={"kind": "persist_windows"}
                            )
                            remaining: List[Dict[str, Any]] = []
                            chunk_size = 50
                            for i in range(0, len(rows), chunk_size):
                                chunk = rows[i : i + chunk_size]
                                try:
                                    await asyncio.to_thread(
                                        self._dal.store_volume_windows,
                                        chunk,
                                        ctx=write_ctx,
                                    )
                                    windows_flushed_total += len(chunk)
                                except Exception:
                                    remaining.extend(chunk)
                            pending_window_rows[:] = remaining

                    # 2) pool_timeseries (best-effort chunking)
                    if pending_timeseries_rows and hasattr(
                        self._dal, "store_pool_timeseries_batch"
                    ):
                        rows = list(pending_timeseries_rows)
                        remaining_ts: List[Dict[str, Any]] = []
                        chunk_size = 200
                        for i in range(0, len(rows), chunk_size):
                            chunk = rows[i : i + chunk_size]
                            try:
                                await asyncio.to_thread(
                                    self._dal.store_pool_timeseries_batch,
                                    chunk,
                                    ctx=write_ctx,
                                )
                            except Exception:
                                self._inc_metric(
                                    self._c_err,
                                    labels={"kind": "persist_timeseries"},
                                )
                                remaining_ts.extend(chunk)
                        pending_timeseries_rows[:] = remaining_ts

                    try:
                        self._logger.info(
                            "INCREMENTAL_PERSIST pool=%s windows_flushed=%d pending_windows=%d pending_ts=%d",
                            pool_id,
                            windows_flushed_total,
                            len(pending_window_rows),
                            len(pending_timeseries_rows),
                        )
                    except Exception:
                        pass

                    if (pending_window_rows or pending_timeseries_rows) and reason in {
                        "end_of_pool",
                        "post_end_of_pool",
                    }:
                        try:
                            self._logger.warning(
                                "INCREMENTAL_PERSIST_INCOMPLETE pool=%s reason=%s pending_windows=%d pending_ts=%d",
                                pool_id,
                                reason,
                                len(pending_window_rows),
                                len(pending_timeseries_rows),
                            )
                        except Exception:
                            pass

                async def _enqueue_closed_window(state: Any, w: Any) -> None:
                    window_start = getattr(w, "window_start", None)
                    if not isinstance(window_start, datetime):
                        return
                    key = (
                        str(getattr(w, "pool_id", pool_id)),
                        window_start,
                    )
                    if key in seen_window_keys:
                        return
                    # Note: keys are added at enqueue time to prevent re-enqueueing the
                    # same window within this run. On persistence failure, the buffered
                    # rows remain in `pending_*` and are retried on subsequent flushes.
                    seen_window_keys.add(key)

                    pending_window_rows.append(_window_to_volume_row(w))

                    window_end = getattr(w, "window_end", None)
                    if not isinstance(window_end, datetime):
                        return
                    ts_key = (pool_id, window_end)
                    if ts_key not in seen_timeseries_keys:
                        seen_timeseries_keys.add(ts_key)
                        unique_24h = window_unique_24h.get(
                            window_start, len(cumulative_traders)
                        )
                        swap_count_24h = int(getattr(state, "swap_count_24h", 0) or 0)
                        pending_timeseries_rows.append(
                            await _window_to_timeseries_row(
                                w,
                                unique_traders_24h=unique_24h,
                                swap_count_24h=swap_count_24h,
                            )
                        )

                    # Free per-window heavy fields now that the row is buffered.
                    try:
                        getattr(w, "swaps", []).clear()
                    except Exception:
                        pass
                    try:
                        getattr(w, "unique_trader_ids", set()).clear()
                    except Exception:
                        pass

                    if (
                        len(pending_window_rows) >= self._window_flush_batch_size
                        or len(pending_timeseries_rows) >= self._window_flush_batch_size
                    ):
                        await _flush_pending(reason="batch_threshold")

                # Aggregate 15s windows with price per swap from reserves when available
                for s in swaps:
                    # If the next swap belongs to a new 15s bucket, the current window is closed.
                    if (
                        self._incremental_window_flush
                        and not self._dry_run
                        and pool_id in self._calc.pool_states
                    ):
                        st = self._calc.pool_states.get(pool_id)
                        cur = getattr(st, "current_15s_window", None) if st else None
                        try:
                            next_ws = _align_to_15s(s.timestamp)
                        except Exception:
                            next_ws = None
                        if (
                            st
                            and cur
                            and getattr(cur, "swap_count", 0) > 0
                            and next_ws is not None
                            and getattr(cur, "window_start", None) != next_ws
                        ):
                            await _enqueue_closed_window(st, cur)

                    vault_source: Literal["postTokenBalances", "none"]
                    if s.pool_coin_after is not None and s.pool_pc_after is not None:
                        vault_source = "postTokenBalances"
                    else:
                        vault_source = "none"
                    pricing = calculate_swap_price(
                        base_mint=s.base_mint,
                        quote_mint=s.quote_mint,
                        base_decimals=s.base_decimals,
                        quote_decimals=s.quote_decimals,
                        direction=s.direction,
                        input_amount_raw=s.input_amount_raw,
                        output_amount_raw=s.output_amount_raw,
                        pool_coin_after=s.pool_coin_after,
                        pool_pc_after=s.pool_pc_after,
                        prefer_reserves=True,
                        ratio_min_usd=self._ratio_min_usd,
                        ratio_min_sol=self._ratio_min_sol,
                        vault_source=vault_source,
                    )
                    s.price_per_token = pricing.price
                    if pricing.status == "invalid_decimals":
                        try:
                            self.metrics["swaps_skipped_bad_decimals"] += 1
                        except Exception:
                            pass
                    labels = {
                        "component": "backfill",
                        "status": pricing.status,
                        "source": pricing.source,
                    }
                    self._inc_metric(self._c_pricing_events, labels=labels)
                    vol = s.volume_usd or Decimal(0)
                    self._inc_metric(
                        self._c_pricing_volume_usd,
                        labels=labels,
                        amount=float(vol),
                    )

                    # Maintain cumulative unique-trader counts (per pool) so we can
                    # snapshot `unique_traders_24h` at window close.
                    if s.trader_wallet:
                        cumulative_traders.add(s.trader_wallet)
                    window_key = _align_to_15s(s.timestamp)
                    window_unique_24h[window_key] = len(cumulative_traders)

                    self._calc.process_swap(s, s.timestamp)

                # Flush any remaining buffered rows before end-of-pool persistence.
                if self._incremental_window_flush and not self._dry_run:
                    await _flush_pending(reason="end_of_pool")

                # Persist closed 15s windows (idempotent) and optionally swaps
                if not self._dry_run:
                    await self._persist(
                        pool_id,
                        swaps,
                        window_unique_24h,
                        persisted_windows=seen_window_keys,
                        persisted_timeseries=seen_timeseries_keys,
                    )
                    # Final best-effort attempt for any buffered rows that failed earlier.
                    if self._incremental_window_flush:
                        await _flush_pending(reason="post_end_of_pool")
                else:
                    try:
                        self._logger.info(
                            f"[DRY-RUN] Would persist pool={pool_id} windows={len(self._closed_windows(pool_id))} swaps={len(swaps)}"
                        )
                    except Exception:
                        pass

                self._inc_metric(self._c_pools, labels={"dex_type": dex})
                self._observe_metric(
                    self._h_duration,
                    max(0.0, asyncio.get_event_loop().time() - t0),
                    labels={"dex_type": dex},
                )
                return True
            except Exception as e:
                try:
                    self._logger.error(
                        f"Failed to process pool {pool_id}: {e}", exc_info=True
                    )
                except Exception:
                    pass
                self._inc_metric(self._c_err, labels={"kind": "exception"})
                return False

    async def _ensure_pool_registered(
        self,
        pool_id: str,
        dex_type: str,
        ctx: PoolContext,
        creation_time: datetime,
    ) -> None:
        """Ensure a minimal pools row exists for the given pool.

        This is required for backfill parity: training backfill should behave
        as if the pipeline had discovered and registered the pool.
        """
        if not hasattr(self._dal, "get_pool_by_address"):
            return
        try:
            row = await asyncio.to_thread(self._dal.get_pool_by_address, pool_id)
            if row:
                return
        except Exception:
            # If lookup fails, attempt best-effort insert anyway.
            pass

        # Map dex_type to program_id
        if dex_type == "raydium_v4":
            program_id = RAYDIUM_V4_PROGRAM_DEFAULT
        elif dex_type == "raydium_cpmm":
            program_id = RAYDIUM_CPMM_PROGRAM_DEFAULT
        elif dex_type == "raydium_clmm":
            program_id = RAYDIUM_CLMM_PROGRAM_DEFAULT
        elif dex_type == "meteora":
            program_id = METEORA_DAMM_V2_PROGRAM_DEFAULT
        elif dex_type == "pumpswap":
            program_id = PUMPSWAP_AMM_PROGRAM_DEFAULT
        else:
            program_id = None

        if not program_id or not hasattr(self._dal, "store_pool"):
            return

        # Ensure token stubs exist to satisfy FK constraints on pools.token1_address/token2_address.
        try:
            if hasattr(self._dal, "store_token_stubs_bulk"):
                addrs: list[str] = []
                if ctx.base_mint:
                    addrs.append(ctx.base_mint)
                if ctx.quote_mint:
                    addrs.append(ctx.quote_mint)
                if addrs:
                    await asyncio.to_thread(self._dal.store_token_stubs_bulk, addrs)
        except Exception:
            # Best-effort; token FK issues will surface if this fails.
            try:
                self._logger.warning(
                    "Backfill failed to seed token stubs for pool %s", pool_id
                )
            except Exception:
                pass

        pool_data = {
            "pool_address": pool_id,
            "program_id": program_id,
            "token1_address": ctx.base_mint,
            "token1_account": ctx.base_vault,
            "token2_address": ctx.quote_mint,
            "token2_account": ctx.quote_vault,
            "created_time": creation_time,
            "status": "ACTIVE",
            "potentially_established": False,
            "creator": None,
            "lp_token_address": None,
            "initial_create_tx_hash": None,
            "initial_create_block_time": int(creation_time.timestamp()),
        }
        try:
            await asyncio.to_thread(self._dal.store_pool, pool_data)
            try:
                self._logger.info(
                    "Backfill registered pool %s (%s) for parity", pool_id, dex_type
                )
            except Exception:
                pass
        except Exception:
            # Best-effort; if this fails, FK on pool_timeseries will surface real issue.
            try:
                self._logger.warning(
                    "Backfill failed to register pool %s; parity may be incomplete",
                    pool_id,
                )
            except Exception:
                pass

    async def _resolve_pool_context(self, pool_id: str, dex_type: str) -> PoolContext:
        # Fetch account info base64
        acct = await self._rpc_call_limited(
            "getAccountInfo", [pool_id, {"encoding": "base64"}]
        )
        value = acct.get("value") if isinstance(acct, dict) else None
        data = value.get("data") if isinstance(value, dict) else None
        b64 = (
            data[0]
            if isinstance(data, list) and data and isinstance(data[0], str)
            else None
        )
        if b64 is None:
            raise ValueError(
                f"Pool account missing base64 data (pool={pool_id} dex={dex_type})"
            )
        base_mint = quote_mint = ""
        base_vault = quote_vault = ""
        if dex_type == "raydium_v4":
            amm_state = parse_amm_pool_state_b64(pool_id, b64)
            base_mint = amm_state.base_mint or ""
            quote_mint = amm_state.quote_mint or ""
            base_vault = amm_state.base_vault
            quote_vault = amm_state.quote_vault
        elif dex_type == "raydium_cpmm":
            cpmm_state = parse_raydium_cpmm_pool_state_b64(pool_id, b64)
            base_mint = cpmm_state.base_mint
            quote_mint = cpmm_state.quote_mint
            base_vault = cpmm_state.base_vault
            quote_vault = cpmm_state.quote_vault
        elif dex_type == "raydium_clmm":
            clmm_state = parse_clmm_pool_state_b64(pool_id, b64)
            base_vault = clmm_state.base_vault or ""
            quote_vault = clmm_state.quote_vault or ""
            # Decode base/quote mints directly from pool bytes using empirical offsets.
            try:
                import base64 as _b64

                raw = _b64.b64decode(b64) if isinstance(b64, str) else b""

                def _pk(off: int) -> str:
                    end = off + 32
                    if end > len(raw):
                        return ""
                    return b58encode(raw[off:end])

                base_mint = _pk(73)
                quote_mint = _pk(105)
            except Exception:
                base_mint = ""
                quote_mint = ""
        elif dex_type == "meteora":
            meteora_state = parse_meteora_pool_state_b64(pool_id, b64)
            base_mint = meteora_state.base_mint or ""
            quote_mint = meteora_state.quote_mint or ""
            base_vault = meteora_state.base_vault
            quote_vault = meteora_state.quote_vault
        elif dex_type == "pumpswap":
            pumpswap_state = parse_pumpswap_pool_state_b64(pool_id, b64)
            base_mint = pumpswap_state.base_mint or ""
            quote_mint = pumpswap_state.quote_mint or ""
            base_vault = pumpswap_state.base_vault
            quote_vault = pumpswap_state.quote_vault

        # Fail fast on decode drift. Empty/invalid vaults or mints will otherwise
        # manifest as "0 swaps" pools and are painful to debug after backfill.
        if dex_type in {"raydium_v4", "raydium_cpmm", "pumpswap"}:
            missing: list[str] = []
            for name, value in (
                ("base_mint", base_mint),
                ("quote_mint", quote_mint),
                ("base_vault", base_vault),
                ("quote_vault", quote_vault),
            ):
                if not value:
                    missing.append(name)
            if missing:
                raise ValueError(
                    f"Pool decode missing fields (pool={pool_id} dex={dex_type} missing={','.join(missing)})"
                )
            if base_vault == quote_vault:
                raise ValueError(
                    f"Pool decode invalid vaults (pool={pool_id} dex={dex_type} base_vault==quote_vault)"
                )
            if base_mint == quote_mint:
                raise ValueError(
                    f"Pool decode invalid mints (pool={pool_id} dex={dex_type} base_mint==quote_mint)"
                )
        # Resolve decimals
        dec_keys = [m for m in (base_mint, quote_mint) if m]
        decs = await self._decimals.fill_missing(dec_keys)
        base_dec_resolved: Optional[int] = None
        quote_dec_resolved: Optional[int] = None
        try:
            if base_mint:
                base_dec_resolved = int(decs.get(base_mint, 0) or 0)
        except Exception:
            base_dec_resolved = None
        try:
            if quote_mint:
                quote_dec_resolved = int(decs.get(quote_mint, 0) or 0)
        except Exception:
            quote_dec_resolved = None

        base_decimals = coalesce_decimals(base_mint, base_dec_resolved) or 0
        quote_decimals = coalesce_decimals(quote_mint, quote_dec_resolved) or 0

        if base_decimals <= 0 or quote_decimals <= 0:
            self._inc_metric(self._c_decimals_unknown, labels={"component": "backfill"})
            try:
                self._logger.warning(
                    "Pool has unknown decimals (pool=%s dex=%s base_mint=%s base_dec=%s quote_mint=%s quote_dec=%s)",
                    pool_id,
                    dex_type,
                    base_mint,
                    base_decimals,
                    quote_mint,
                    quote_decimals,
                )
            except Exception:
                pass
        return PoolContext(
            pool_id=pool_id,
            dex_type=dex_type,
            base_mint=base_mint,
            quote_mint=quote_mint,
            base_decimals=base_decimals,
            quote_decimals=quote_decimals,
            base_vault=base_vault,
            quote_vault=quote_vault,
        )

    async def _get_creation_time(
        self, pool_id: str, dex_type: str, ctx: PoolContext
    ) -> CreationTimeResolution:
        # 1) DB fast path
        try:
            if hasattr(self._dal, "get_pool_created_time"):
                t = await self._dal.get_pool_created_time(pool_id)
                if isinstance(t, datetime):
                    dt = t if t.tzinfo else t.replace(tzinfo=timezone.utc)
                    return CreationTimeResolution(created_time=dt, source="db")
        except Exception:
            pass

        # 2) On-chain state (Raydium AMM has open_time; Meteora decode may not expose)
        # Not implemented: rely on earliest tx fallback when open_time is unavailable.

        # 3) Earliest transaction fallback
        limit = 1000
        sigs = await self._rpc_call_limited(
            "getSignaturesForAddress", [pool_id, {"limit": limit}]
        )
        if isinstance(sigs, list) and sigs:
            times = [
                int(s.get("blockTime") or 0)
                for s in sigs
                if isinstance(s, dict) and int(s.get("blockTime") or 0) > 0
            ]
            if times:
                bt = min(times)
                dt = datetime.fromtimestamp(bt, tz=timezone.utc)
                returned = len(sigs)
                is_truncated = returned >= limit
                warning = None
                if is_truncated:
                    warning = (
                        "Derived from min blockTime among the newest 1000 signatures; "
                        "pool has >1000 transactions so this is not guaranteed to be true inception. "
                        "Provide an explicit inception timestamp in the CSV."
                    )
                return CreationTimeResolution(
                    created_time=dt,
                    source="rpc_signatures_last_1000_min_blocktime",
                    signatures_limit=limit,
                    signatures_returned=returned,
                    is_truncated=is_truncated,
                    warning=warning,
                )
        raise RuntimeError(f"creation time unavailable for {pool_id}")

    async def _fetch_transactions_window(
        self, pool_id: str, start: datetime, end: datetime
    ) -> List[Dict[str, Any]]:
        """Fetch transactions for a pool between start/end.

        Note: this retains the legacy list-returning contract. High-volume pools
        should prefer `_iter_transactions_window(...)` (streaming) to avoid large
        in-memory transaction lists.
        """
        out: List[Dict[str, Any]] = []
        async for tx in self._iter_transactions_window(pool_id, start, end):
            out.append(tx)
        return out

    @staticmethod
    def _epoch_range_for_window(*, start: datetime, end: datetime) -> Tuple[int, int]:
        start_ts = int(start.timestamp())
        end_ts = int(end.timestamp())
        # Make end inclusive by converting to end-exclusive in seconds.
        end_ts_exclusive = end_ts + 1
        return start_ts, end_ts_exclusive

    async def _iter_transactions_window(
        self, pool_id: str, start: datetime, end: datetime
    ) -> AsyncIterator[Dict[str, Any]]:
        """Stream transactions for a pool within a time window.

        Prefer Helius full-tx paging with server-side blockTime filters to avoid:
        - signature safety caps (silent truncation)
        - N+1 per-signature getTransaction calls (infeasible on high-volume pools)

        Always yields getTransaction-shaped dicts (keys: transaction/meta/slot/blockTime).
        """
        diagnostics = TxFetchDiagnostics(
            used_helius_full=False,
            mode="init",
            slice_minutes=int(self._backfill_helius_slice_minutes),
            pages_fetched=0,
            txs_fetched=0,
            max_pages_in_single_slice=0,
            slices_truncated=0,
            was_truncated=False,
            truncation_reason=None,
        )

        start_ts, end_ts_exclusive = self._epoch_range_for_window(start=start, end=end)

        if self._backfill_helius_full_tx_enable:
            try:
                async for tx in self._iter_transactions_window_helius_full(
                    pool_id=pool_id,
                    start_ts=start_ts,
                    end_ts_exclusive=end_ts_exclusive,
                ):
                    yield tx
                diagnostics = self.tx_fetch_diagnostics_by_pool.get(
                    pool_id, diagnostics
                )
                return
            except Exception as e:
                try:
                    self._logger.warning(
                        "Helius full-tx path failed; falling back to signature pagination: pool=%s window=[%d,%d) slice_minutes=%d err=%s",
                        pool_id,
                        int(start_ts),
                        int(end_ts_exclusive),
                        int(self._backfill_helius_slice_minutes),
                        _safe_exc_for_log(e),
                    )
                except Exception:
                    pass

        # Fallback: signatures + per-signature getTransaction (legacy).
        sigs, sigs_truncated, sig_mode = await self._fetch_signatures_window(
            pool_id, start, end
        )
        if not sigs:
            self.tx_fetch_diagnostics_by_pool[pool_id] = diagnostics
            return
        if sigs_truncated:
            # Never continue with a truncated signature set; this would silently
            # persist partial windows/swaps and can appear "successful".
            #
            # If full-tx mode is disabled, optionally fall back to Helius full-tx
            # streaming anyway (safer than proceeding with incomplete signatures).
            if self._backfill_helius_full_tx_fallback_on_signature_truncation:
                try:
                    async for tx in self._iter_transactions_window_helius_full(
                        pool_id=pool_id,
                        start_ts=start_ts,
                        end_ts_exclusive=end_ts_exclusive,
                    ):
                        yield tx
                    return
                except Exception as e:
                    try:
                        self._logger.warning(
                            "Helius full-tx fallback after signature truncation failed: pool=%s err=%s",
                            pool_id,
                            _safe_exc_for_log(e),
                        )
                    except Exception:
                        pass

            self.tx_fetch_diagnostics_by_pool[pool_id] = TxFetchDiagnostics(
                used_helius_full=False,
                mode=str(sig_mode),
                slice_minutes=int(self._backfill_helius_slice_minutes),
                pages_fetched=0,
                txs_fetched=0,
                max_pages_in_single_slice=0,
                slices_truncated=0,
                was_truncated=True,
                truncation_reason="signature_safety_cap_exceeded",
            )
            raise RuntimeError(
                "Signature safety cap exceeded (truncated signature set). "
                "Enable Helius full-tx mode for this pool."
            )

        async def _fetch_one(sig: str) -> Optional[Dict[str, Any]]:
            try:
                return await self._rpc_call_limited(
                    "getTransaction",
                    [
                        sig,
                        {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 0},
                    ],
                )
            except Exception as e:
                try:
                    self._logger.debug(
                        "Failed to fetch tx %s... for pool %s: %s",
                        sig[:16],
                        pool_id,
                        e,
                    )
                except Exception:
                    pass
                return None

        yielded = 0
        batch_size = int(self._backfill_gettransaction_batch_size)
        for i in range(0, len(sigs), batch_size):
            chunk = sigs[i : i + batch_size]
            results = await asyncio.gather(*[_fetch_one(s) for s in chunk])
            for r in results:
                if isinstance(r, dict):
                    yielded += 1
                    yield r

        self.tx_fetch_diagnostics_by_pool[pool_id] = TxFetchDiagnostics(
            used_helius_full=False,
            mode=str(sig_mode),
            slice_minutes=int(self._backfill_helius_slice_minutes),
            pages_fetched=0,
            txs_fetched=int(yielded),
            max_pages_in_single_slice=0,
            slices_truncated=0,
            was_truncated=bool(sigs_truncated),
            truncation_reason=(
                "signature_safety_cap_exceeded" if sigs_truncated else None
            ),
        )

    async def _iter_transactions_window_helius_full(
        self,
        *,
        pool_id: str,
        start_ts: int,
        end_ts_exclusive: int,
    ) -> AsyncIterator[Dict[str, Any]]:
        """Stream full tx payloads via Helius getTransactionsForAddress(full).

        Uses time slicing to bound bursty pools and emits explicit truncation
        diagnostics if any slice hits the page cap.
        """
        slice_minutes = int(self._backfill_helius_slice_minutes)
        slice_s = slice_minutes * 60
        page_cap = int(self._backfill_helius_slice_page_cap)
        warn_pages = int(self._backfill_helius_slice_warn_pages)

        pages_fetched = 0
        txs_fetched = 0
        max_pages_in_slice = 0
        slices_truncated = 0
        was_truncated = False
        trunc_reason: Optional[str] = None

        # One-time DEBUG probe to guard response-shape drift (signature path).
        did_debug_probe = False

        if slice_minutes <= 0:
            slice_bounds = [(int(start_ts), int(end_ts_exclusive))]
        else:
            slice_bounds = [
                (int(s), min(int(end_ts_exclusive), int(s + slice_s)))
                for s in range(int(start_ts), int(end_ts_exclusive), slice_s)
            ]
            terminal_slice = slice_bounds[-1] if len(slice_bounds) >= 2 else None
            slice_bounds, merged_terminal = _merge_tiny_terminal_slice_bounds(
                slice_bounds, min_terminal_seconds=60
            )
            if merged_terminal:
                try:
                    if terminal_slice is None:
                        old_start = None
                        old_end = None
                        old_len = None
                    else:
                        old_start, old_end = terminal_slice
                        old_len = int(old_end) - int(old_start)
                    new_start, new_end = slice_bounds[-1]
                    self._logger.debug(
                        "Merged tiny terminal slice into prior slice: pool=%s old_terminal=[%s,%s) old_len_s=%s new_final=[%d,%d) slice_minutes=%d threshold_s=%d",
                        pool_id,
                        str(old_start),
                        str(old_end),
                        str(old_len),
                        int(new_start),
                        int(new_end),
                        int(slice_minutes),
                        60,
                    )
                except Exception:
                    pass

        for slice_start, slice_end_excl in slice_bounds:
            pagination_token: Optional[str] = None
            pages_this_slice = 0
            warned_burst = False

            while True:
                pages_this_slice += 1
                pages_fetched += 1
                if pages_this_slice > page_cap:
                    slices_truncated += 1
                    was_truncated = True
                    trunc_reason = (
                        trunc_reason or f"slice_page_cap_exceeded cap={page_cap}"
                    )
                    try:
                        self._logger.warning(
                            "Backfill truncated slice (page cap): pool=%s slice=[%d,%d) pages=%d cap=%d",
                            pool_id,
                            int(slice_start),
                            int(slice_end_excl),
                            int(pages_this_slice),
                            int(page_cap),
                        )
                    except Exception:
                        pass
                    self.tx_fetch_diagnostics_by_pool[pool_id] = TxFetchDiagnostics(
                        used_helius_full=True,
                        mode="helius_full",
                        slice_minutes=int(slice_minutes),
                        pages_fetched=int(pages_fetched),
                        txs_fetched=int(txs_fetched),
                        max_pages_in_single_slice=int(
                            max(max_pages_in_slice, pages_this_slice)
                        ),
                        slices_truncated=int(slices_truncated),
                        was_truncated=True,
                        truncation_reason=trunc_reason,
                    )
                    raise RuntimeError(
                        "Backfill transaction fetch truncated (page cap). "
                        "Increase BACKFILL_HELIUS_SLICE_PAGE_CAP or reduce BACKFILL_HELIUS_SLICE_MINUTES."
                    )

                if (not warned_burst) and pages_this_slice >= warn_pages:
                    warned_burst = True
                    try:
                        self._logger.warning(
                            "Backfill pathological burst (many pages in slice): pool=%s slice=[%d,%d) pages=%d warn=%d",
                            pool_id,
                            int(slice_start),
                            int(slice_end_excl),
                            int(pages_this_slice),
                            int(warn_pages),
                        )
                    except Exception:
                        pass

                params: Dict[str, Any] = {
                    "transactionDetails": "full",
                    "sortOrder": "asc",
                    "limit": 100,
                    "filters": {
                        "blockTime": {
                            "gte": int(slice_start),
                            "lt": int(slice_end_excl),
                        },
                        "status": "succeeded",
                    },
                }
                if pagination_token:
                    params["paginationToken"] = pagination_token

                try:
                    res = await self._rpc_call_limited(
                        "getTransactionsForAddress", [pool_id, params]
                    )
                except Exception as e:
                    try:
                        self._logger.warning(
                            "Helius getTransactionsForAddress(full) failed: pool=%s slice=[%d,%d) page=%d has_token=%s err=%s",
                            pool_id,
                            int(slice_start),
                            int(slice_end_excl),
                            int(pages_this_slice),
                            bool(pagination_token),
                            _safe_exc_for_log(e),
                        )
                    except Exception:
                        pass
                    raise
                if not isinstance(res, dict):
                    raise RuntimeError(
                        "Unexpected getTransactionsForAddress(full) response shape"
                    )

                data = res.get("data")
                new_token = res.get("paginationToken")
                if not isinstance(data, list) or not data:
                    break

                for item in data:
                    if not isinstance(item, dict):
                        continue
                    tx = item
                    txs_fetched += 1
                    if (not did_debug_probe) and _is_level_enabled(
                        self._logger, logging.DEBUG
                    ):
                        did_debug_probe = True
                        try:
                            sig = (
                                (tx.get("transaction") or {}).get("signatures")
                                or [None]
                            )[0]
                            self._logger.debug(
                                "Helius full-tx probe: pool=%s item_keys=%s sig=%s",
                                pool_id,
                                sorted(list(tx.keys())),
                                sig,
                            )
                        except Exception:
                            pass

                    yield tx

                if not new_token or new_token == pagination_token:
                    break
                pagination_token = str(new_token)

            if pages_this_slice > max_pages_in_slice:
                max_pages_in_slice = pages_this_slice

        # Final diagnostics emission (also helps when no txs existed).
        self.tx_fetch_diagnostics_by_pool[pool_id] = TxFetchDiagnostics(
            used_helius_full=True,
            mode="helius_full",
            slice_minutes=int(self._backfill_helius_slice_minutes),
            pages_fetched=int(pages_fetched),
            txs_fetched=int(txs_fetched),
            max_pages_in_single_slice=int(max_pages_in_slice),
            slices_truncated=int(slices_truncated),
            was_truncated=bool(was_truncated),
            truncation_reason=trunc_reason,
        )

    async def _fetch_signatures_window(
        self, pool_id: str, start: datetime, end: datetime
    ) -> Tuple[List[str], bool, str]:
        """Fetch signatures for a pool within a time window.

        Prefer Helius-optimized paths when available:
          1) Enhanced API `type=SWAP` history (signatures only; filters out non-swap address noise)
          2) RPC `getTransactionsForAddress(transactionDetails="signatures", filters.blockTime)`

        This avoids scanning backwards from "now" for inception-based backfills and
        drastically reduces the number of RPC calls for historical pools.

        Returns:
            Tuple of (signatures, was_truncated, mode) where:
              - signatures: list of transaction signatures in chronological order
              - was_truncated: True if the result set hit a safety cap
              - mode: fetch mode used, one of:
                  "helius_enhanced_swap_signatures" - Enhanced API type=SWAP filtering
                  "helius_signatures" - RPC signatures mode with blockTime filter
                  "rpc_signatures" - standard getSignaturesForAddress fallback
        """
        # 1) Fast path: Helius getTransactionsForAddress with time filtering.
        start_ts = int(start.timestamp())
        end_ts = int(end.timestamp())
        # Existing fallback logic treats end as inclusive; Helius filters use lt, so
        # make the end bound inclusive by adding one second.
        end_ts_exclusive = end_ts + 1

        if (
            self._backfill_helius_enhanced_swap_sig_enable
            and self._helius_client is not None
        ):
            dex_type = (
                str(self._dex_type_by_pool.get(pool_id, "") or "").strip().lower()
            )
            if dex_type in {"pumpswap", "raydium_cpmm"}:
                try:
                    self._logger.info(
                        "Skipping Enhanced SWAP-only signatures for unsupported dex_type: pool=%s dex_type=%s",
                        pool_id,
                        dex_type,
                    )
                except Exception:
                    pass
            else:
                try:
                    self._logger.info(
                        "Using Enhanced SWAP-only signatures for pool %s", pool_id
                    )
                    (
                        sigs,
                        enhanced_truncated,
                    ) = await self._fetch_signatures_window_helius_enhanced_swap(
                        pool_id=pool_id,
                        start_ts=start_ts,
                        end_ts_exclusive=end_ts_exclusive,
                    )
                    if sigs:
                        self._logger.info(
                            "Enhanced SWAP-only signatures completed for pool %s: %d sigs",
                            pool_id,
                            len(sigs),
                        )
                        return (
                            sigs,
                            bool(enhanced_truncated),
                            "helius_enhanced_swap_signatures",
                        )
                except Exception as e:
                    is_404 = _status_code_from_exc(e) == 404
                    # Helius Enhanced uses 404 for "no matches / unsupported classification"
                    # in some environments; treat as non-fatal and fall back.
                    if self._backfill_helius_enhanced_swap_fail_hard and not is_404:
                        raise
                    # Best-effort: fall back to signatures mode / standard RPC pagination.
                    _log_best_effort(
                        self._logger,
                        "debug",
                        "Enhanced SWAP-only signatures failed for pool %s, falling back: %s",
                        pool_id,
                        _safe_exc_for_log(e),
                    )

        try:
            sigs, helius_truncated = await self._fetch_signatures_window_helius(
                pool_id=pool_id,
                start_ts=start_ts,
                end_ts_exclusive=end_ts_exclusive,
            )
            if sigs:
                return sigs, bool(helius_truncated), "helius_signatures"
        except Exception as e:
            # Best-effort: fall back to standard Solana RPC pagination.
            _log_best_effort(
                self._logger,
                "debug",
                "Helius signatures mode failed for pool %s, falling back to RPC: %s",
                pool_id,
                _safe_exc_for_log(e),
            )

        # 2) Fallback: standard Solana RPC getSignaturesForAddress (newest-first),
        # paginating backwards until we cross start_ts.
        all_sigs: List[str] = []
        before: Optional[str] = None
        while True:
            params: Dict[str, Any] = {"limit": 1000}
            if before:
                params["before"] = before
            try:
                res = await self._rpc_call_limited(
                    "getSignaturesForAddress", [pool_id, params]
                )
            except Exception as e:
                try:
                    self._logger.debug(
                        f"Failed to fetch signatures for pool {pool_id}: {e}"
                    )
                except Exception:
                    pass
                break
            if not res:
                break

            batch_sigs: List[str] = []
            for item in res:
                try:
                    bt = int(item.get("blockTime") or 0)
                    sig = item.get("signature") or ""
                    if bt and start_ts <= bt <= end_ts and sig:
                        batch_sigs.append(sig)
                    elif bt and bt < start_ts:
                        all_sigs.extend(batch_sigs)
                        return all_sigs, False, "rpc_signatures"
                except Exception:
                    continue
            all_sigs.extend(batch_sigs)
            if len(res) < 1000:
                break
            before = res[-1].get("signature")
        return all_sigs, False, "rpc_signatures"

    async def _find_cursor_signature_after_ts_helius(
        self,
        *,
        pool_id: str,
        ts_gte: int,
    ) -> Optional[str]:
        """Find a cursor signature after `ts_gte` using Helius signatures mode.

        The Helius Enhanced `before=<signature>` paging cursor is signature-based
        and can accept signatures of any type (including non-swap). We use this
        to avoid scanning swaps after our target window when the pool remains
        active long after inception.
        """
        max_hours = int(self._backfill_helius_enhanced_swap_cursor_max_hours)
        max_lookahead_s = max_hours * 3600
        lookahead_s = 15 * 60
        while lookahead_s <= max_lookahead_s:
            params: Dict[str, Any] = {
                "transactionDetails": "signatures",
                "sortOrder": "asc",
                "limit": 1,
                "filters": {
                    "blockTime": {"gte": int(ts_gte), "lt": int(ts_gte + lookahead_s)},
                    "status": "succeeded",
                },
            }
            res = await self._rpc_call_limited(
                "getTransactionsForAddress", [pool_id, params]
            )
            if isinstance(res, dict):
                data = res.get("data")
                if isinstance(data, list) and data:
                    first = data[0]
                    if isinstance(first, dict):
                        sig = first.get("signature")
                        if isinstance(sig, str) and sig:
                            return sig
            lookahead_s *= 2
        return None

    async def _fetch_signatures_window_helius_enhanced_swap(
        self,
        *,
        pool_id: str,
        start_ts: int,
        end_ts_exclusive: int,
    ) -> Tuple[List[str], bool]:
        """Fetch swap-only signatures for an address via Helius Enhanced API.

        Uses `/addresses/{address}/transactions?type=SWAP` and pages backwards.
        This intentionally *filters out* non-swap transactions that still mention
        the pool/vault address (e.g., read-only account references), which can
        otherwise lead to multi-million tx scans.
        """
        if self._helius_client is None:
            raise RuntimeError(
                "Helius Enhanced swap-signature mode requires HeliusClient"
            )
        helius_client = self._helius_client

        slice_minutes = int(self._backfill_helius_enhanced_swap_slice_minutes)
        slice_seconds = max(1, slice_minutes) * 60
        slice_page_cap = int(self._backfill_helius_enhanced_swap_slice_page_cap)
        min_slice_s = int(self._backfill_helius_enhanced_swap_min_slice_seconds)
        progress_stuck_max = int(self._backfill_helius_enhanced_swap_progress_stuck_max)

        http_404_events = 0
        http_404_attempts = 0
        total_pages = 0

        def _is_http_404(exc: BaseException) -> bool:
            return _status_code_from_exc(exc) == 404

        async def _sleep_retry() -> None:
            delay_ms = int(self._backfill_helius_enhanced_swap_404_retry_delay_ms)
            if delay_ms > 0:
                await asyncio.sleep(delay_ms / 1000.0)

        def _extract_page_sigs(
            txs: List[Dict[str, Any]],
        ) -> Tuple[List[Tuple[str, int]], Optional[int]]:
            items: List[Tuple[str, int]] = []
            oldest: Optional[int] = None
            for tx in txs:
                if not isinstance(tx, dict):
                    continue
                sig = tx.get("signature")
                ts = tx.get("timestamp")
                if not isinstance(sig, str) or not sig:
                    continue
                try:
                    ts_i = int(ts or 0)
                except Exception:
                    continue
                items.append((sig, ts_i))
                if oldest is None or ts_i < oldest:
                    oldest = ts_i
            return items, oldest

        async def _fetch_slice(
            slice_start: int, slice_end_exclusive: int
        ) -> Dict[str, int]:
            nonlocal http_404_events, http_404_attempts, total_pages
            before: Optional[str] = None
            pages_this_slice = 0
            seen: Dict[str, int] = {}
            seen_all: Set[str] = set()
            recent_pages: List[List[Tuple[str, int]]] = []
            failed_cursors: Set[str] = set()
            stuck_pages = 0

            while True:
                pages_this_slice += 1
                total_pages += 1
                if pages_this_slice > slice_page_cap:
                    raise EnhancedSwapPagingError(
                        f"Enhanced SWAP slice page cap exceeded cap={slice_page_cap} slice=[{slice_start},{slice_end_exclusive})"
                    )
                if total_pages > int(self._backfill_helius_enhanced_swap_page_cap):
                    raise EnhancedSwapPagingError(
                        "Enhanced SWAP paging exceeded global page cap; "
                        "increase BACKFILL_HELIUS_ENHANCED_SWAP_PAGE_CAP."
                    )

                try:
                    txs = await helius_client.get_transaction_history(
                        pool_id,
                        before=before,
                        limit=100,
                        tx_type="SWAP",
                        gte_time=int(slice_start),
                        lte_time=int(slice_end_exclusive - 1),
                    )
                except Exception as e:
                    if _is_http_404(e):
                        http_404_events += 1
                        failed_cursors.add(str(before or ""))
                        await _sleep_retry()
                        # Try a couple of "nearby" alternate cursors from recent pages.
                        candidates: List[str] = []
                        for page in reversed(recent_pages[-5:]):
                            # page is newest->oldest; try newer-than-oldest cursors first
                            for sig, _ts in reversed(page[:-1]):
                                if sig not in failed_cursors:
                                    candidates.append(sig)
                        recovered = False
                        for sig in candidates[:10]:
                            http_404_attempts += 1
                            await _sleep_retry()
                            try:
                                txs = await helius_client.get_transaction_history(
                                    pool_id,
                                    before=sig,
                                    limit=100,
                                    tx_type="SWAP",
                                    gte_time=int(slice_start),
                                    lte_time=int(slice_end_exclusive - 1),
                                )
                            except Exception as e2:
                                if _is_http_404(e2):
                                    failed_cursors.add(sig)
                                    continue
                                raise
                            recovered = True
                            before = sig
                            break
                        if not recovered:
                            raise
                    else:
                        raise

                if not isinstance(txs, list) or not txs:
                    break

                page_items, oldest_ts = _extract_page_sigs(txs)
                if not page_items:
                    break

                recent_pages.append(page_items)
                if len(recent_pages) > 10:
                    recent_pages = recent_pages[-10:]

                new_any = 0
                for sig, ts_i in page_items:
                    if sig not in seen_all:
                        seen_all.add(sig)
                        new_any += 1
                    seen[sig] = ts_i

                if new_any <= 0:
                    stuck_pages += 1
                else:
                    stuck_pages = 0

                if stuck_pages >= progress_stuck_max:
                    raise EnhancedSwapPagingError(
                        f"Enhanced SWAP paging stuck for {stuck_pages} pages slice=[{slice_start},{slice_end_exclusive})"
                    )

                before = page_items[-1][0]
                if oldest_ts is not None and oldest_ts < slice_start:
                    break

            return seen

        async def _fetch_slice_with_bisect(
            slice_start: int, slice_end_exclusive: int
        ) -> Dict[str, int]:
            duration = int(slice_end_exclusive - slice_start)
            try:
                return await _fetch_slice(slice_start, slice_end_exclusive)
            except EnhancedSwapPagingError:
                if duration <= min_slice_s:
                    raise
                mid = slice_start + (duration // 2)
                left = await _fetch_slice_with_bisect(slice_start, mid)
                right = await _fetch_slice_with_bisect(mid, slice_end_exclusive)
                left.update(right)
                return left

        # Build slices newest->oldest (for visibility), but each slice is
        # independently fetchable via time bounds.
        slice_bounds: List[Tuple[int, int]] = []
        cur = int(end_ts_exclusive)
        while cur > int(start_ts):
            nxt = max(int(start_ts), cur - int(slice_seconds))
            slice_bounds.append((nxt, cur))
            cur = nxt

        collected: Dict[str, int] = {}
        for slice_start, slice_end in slice_bounds:
            sigs_map = await _fetch_slice_with_bisect(slice_start, slice_end)
            for sig, ts in sigs_map.items():
                if start_ts <= ts < end_ts_exclusive:
                    collected[sig] = ts

        sigs = [
            s for s, _ts in sorted(collected.items(), key=lambda it: (it[1], it[0]))
        ]
        _log_best_effort(
            self._logger,
            "info",
            "ENHANCED_SWAP_COMPLETE pool=%s sigs=%d pages=%d 404_events=%d 404_attempts=%d",
            pool_id,
            len(sigs),
            int(total_pages),
            int(http_404_events),
            int(http_404_attempts),
        )
        return sigs, False

    async def _fetch_signatures_window_helius(
        self,
        *,
        pool_id: str,
        start_ts: int,
        end_ts_exclusive: int,
    ) -> Tuple[List[str], bool]:
        """Helius-only signature fetch with server-side blockTime filtering.

        Uses `getTransactionsForAddress` in signatures mode:
          - transactionDetails="signatures"
          - filters.blockTime.gte/lt
          - sortOrder="asc"
          - paginationToken paging

        Returns signatures in ascending blockTime order.
        """
        all_sigs: List[str] = []
        seen: Set[str] = set()
        pagination_token: Optional[str] = None
        page = 0
        was_truncated = False

        while True:
            page += 1
            params: Dict[str, Any] = {
                "transactionDetails": "signatures",
                "sortOrder": "asc",
                "limit": 1000,
                "filters": {
                    "blockTime": {"gte": int(start_ts), "lt": int(end_ts_exclusive)},
                    "status": "succeeded",
                },
            }
            if pagination_token:
                params["paginationToken"] = pagination_token

            try:
                res = await self._rpc_call_limited(
                    "getTransactionsForAddress", [pool_id, params]
                )
            except Exception as e:
                try:
                    self._logger.warning(
                        "Helius getTransactionsForAddress(signatures) failed: pool=%s window=[%d,%d) page=%d has_token=%s err=%s",
                        pool_id,
                        int(start_ts),
                        int(end_ts_exclusive),
                        int(page),
                        bool(pagination_token),
                        _safe_exc_for_log(e),
                    )
                except Exception:
                    pass
                raise
            if not isinstance(res, dict):
                raise RuntimeError(
                    "Unexpected getTransactionsForAddress response shape"
                )

            data = res.get("data")
            new_token = res.get("paginationToken")
            if not isinstance(data, list) or not data:
                break

            for item in data:
                if not isinstance(item, dict):
                    continue
                sig = item.get("signature")
                if isinstance(sig, str) and sig and sig not in seen:
                    seen.add(sig)
                    all_sigs.append(sig)

            # Safety guardrail
            if len(all_sigs) > 200_000:
                was_truncated = True
                try:
                    self._logger.warning(
                        "Signature safety limit reached: pool=%s sigs=%d",
                        pool_id,
                        len(all_sigs),
                    )
                except Exception:
                    pass
                break

            if not new_token or new_token == pagination_token:
                break
            pagination_token = str(new_token)

        try:
            if all_sigs:
                self._logger.info(
                    "Fetched %d signatures via Helius fast-path (pool=%s pages=%d)",
                    len(all_sigs),
                    pool_id,
                    page,
                )
        except Exception:
            pass

        return all_sigs, bool(was_truncated)

    async def _persist(
        self,
        pool_id: str,
        swaps: List[SwapTransaction],
        window_unique_24h: Optional[Dict[datetime, int]] = None,
        persisted_windows: Optional[set[tuple[str, datetime]]] = None,
        persisted_timeseries: Optional[set[tuple[str, datetime]]] = None,
    ) -> None:
        # Prepare windows from calculator state (may be empty when all windows were
        # incrementally flushed earlier).
        state = self._calc.pool_states.get(pool_id)
        windows: List[Any] = []
        if state:
            windows = list(state.rolling_24h_buckets)

        # Also persist the current window if it
        # has swaps. In batch/backfill mode, the final window never rotates to
        # rolling_24h_buckets because no subsequent swap triggers rotation.
        if (
            state
            and state.current_15s_window
            and state.current_15s_window.swap_count > 0
        ):
            windows.append(state.current_15s_window)

        # Build volume_window rows from closed 15s buckets
        rows: List[Dict[str, Any]] = []
        for w in windows:
            key = (w.pool_id, w.window_start)
            if persisted_windows is not None and key in persisted_windows:
                continue
            rows.append(
                {
                    "pool_id": w.pool_id,
                    "window_start": w.window_start,
                    "window_end": w.window_end,
                    "swap_count": w.swap_count,
                    "unique_traders": w.unique_traders,
                    "volume_base_raw": w.volume_base_raw,
                    "volume_quote_raw": w.volume_quote_raw,
                    "volume_usd": (
                        str(w.volume_usd) if w.volume_usd is not None else None
                    ),
                    "buy_volume_usd": (
                        str(w.buy_volume_usd) if w.buy_volume_usd is not None else None
                    ),
                    "sell_volume_usd": (
                        str(w.sell_volume_usd)
                        if w.sell_volume_usd is not None
                        else None
                    ),
                    "closing_price": (
                        str(w.closing_price) if w.closing_price is not None else None
                    ),
                }
            )

        # Provenance
        price_provenance = (
            "BITQUERY_DEX" if self._sol_usd_provider is not None else "NONE"
        )
        ctx = WriteContext(
            source=DataSource.BACKFILL,
            backfill_run_id=self._run_id,
            price_provenance=price_provenance,
            lp_parsing_status="SWAP_ONLY",
        )
        # Best-effort DAL persist (blocking in thread)
        try:
            if rows and hasattr(self._dal, "store_volume_windows"):
                await asyncio.to_thread(self._dal.store_volume_windows, rows, ctx=ctx)
                if persisted_windows is not None:
                    for r in rows:
                        persisted_windows.add((r["pool_id"], r["window_start"]))
        except Exception:
            self._inc_metric(self._c_err, labels={"kind": "persist_windows"})

        # Optional: persist individual swaps if DAL is available
        try:
            if swaps and hasattr(self._dal, "store_swap_transactions"):
                swap_rows: List[Dict[str, Any]] = []
                for s in swaps:
                    instruction_index = getattr(s, "instruction_index", 0)
                    if instruction_index is None:
                        instruction_index = 0
                    inner_instruction_index = getattr(s, "inner_instruction_index", -1)
                    if inner_instruction_index is None:
                        inner_instruction_index = -1
                    swap_rows.append(
                        {
                            "signature": s.signature,
                            "pool_id": s.pool_id,
                            "slot": s.slot,
                            "timestamp": s.timestamp,
                            "instruction_index": int(instruction_index),
                            "inner_instruction_index": int(inner_instruction_index),
                            "index_source": getattr(s, "index_source", None),
                            "instruction_type": int(
                                getattr(s, "instruction_type", 0) or 0
                            ),
                            "direction": int(getattr(s, "direction", 0) or 0),
                            "input_amount_raw": s.input_amount_raw,
                            "output_amount_raw": s.output_amount_raw,
                            "input_token": s.input_token,
                            "output_token": s.output_token,
                            "volume_usd": (
                                str(s.volume_usd) if s.volume_usd is not None else None
                            ),
                            "price_per_token": (
                                str(s.price_per_token)
                                if s.price_per_token is not None
                                else None
                            ),
                            "base_reserve_after_raw": s.pool_coin_after,
                            "quote_reserve_after_raw": s.pool_pc_after,
                            "trader_wallet": s.trader_wallet,
                            "fee_amount": None,
                        }
                    )
                await asyncio.to_thread(
                    self._dal.store_swap_transactions,
                    swap_rows,
                    ctx=ctx,
                )
        except Exception:
            self._inc_metric(self._c_err, labels={"kind": "persist_swaps"})

        # Also write pool_timeseries snapshots for each closed 15s window
        try:
            ts_rows: List[Dict[str, Any]] = []
            for w in windows:
                ts_key = (pool_id, getattr(w, "window_end", None))
                if (
                    persisted_timeseries is not None
                    and ts_key[1] is not None
                    and ts_key in persisted_timeseries
                ):
                    continue
                price = getattr(w, "closing_price", None)
                pri = price
                inv = (Decimal(1) / price) if (price and price != 0) else None
                # Derive slot from the last swap in this window (prefer O(1) window list)
                last_slot = 0
                try:
                    w_swaps = getattr(w, "swaps", None)
                    if isinstance(w_swaps, list) and w_swaps:
                        last_slot = int(getattr(w_swaps[-1], "slot", 0) or 0)
                    else:
                        window_swaps = [
                            s
                            for s in swaps
                            if getattr(s, "timestamp", None)
                            and w.window_start <= s.timestamp < w.window_end
                        ]
                        last_slot = int(window_swaps[-1].slot) if window_swaps else 0
                except Exception:
                    last_slot = 0
                window_end = getattr(w, "window_end", None)
                if not isinstance(window_end, datetime):
                    continue

                # USD conversions (best-effort)
                # Look up pool metadata for TVL calculation
                pool_info = getattr(self, "_pool_metadata", {}).get(pool_id, None)
                last_swap = getattr(w, "last_swap_in_window", None)
                if (
                    pool_info
                    and last_swap
                    and "pool_coin_after" in last_swap
                    and "pool_pc_after" in last_swap
                ):
                    try:
                        liquidity_usd = await self._compute_liquidity_usd(
                            last_swap,
                            pool_info,
                            window_end,
                        )
                    except Exception:
                        liquidity_usd = None
                        try:
                            self.metrics["windows_skipped_no_reserves"] += 1
                        except Exception:
                            pass
                else:
                    liquidity_usd = None

                volume_15s_usd = self._compute_volume_usd(w, window_end)
                try:
                    self.metrics["windows_processed"] += 1
                except Exception:
                    pass
                ts_rows.append(
                    {
                        "pool_address": pool_id,
                        "timestamp": window_end,
                        "token1_price_vs_token2": pri,
                        "token2_price_vs_token1": inv,
                        "liquidity_usd": liquidity_usd,
                        "volume_24h": None,
                        "transaction_count_24h": getattr(
                            self._calc.pool_states.get(pool_id), "swap_count_24h", 0
                        ),
                        "lifecycle_stage": 1,  # ACTIVE for early window backfill
                        "slot": last_slot,
                        "tx_count_15s": getattr(w, "swap_count", 0),
                        "unique_traders_15s": getattr(w, "unique_traders", 0),
                        "collection_method": DataSource.BACKFILL.value,
                        "volume_15s_usd": volume_15s_usd,
                        "buy_volume_15s_usd": None,
                        "sell_volume_15s_usd": None,
                        "unique_traders_24h": (window_unique_24h or {}).get(
                            w.window_start, 0
                        ),
                    }
                )
            if ts_rows and hasattr(self._dal, "store_pool_timeseries_batch"):
                await asyncio.to_thread(
                    self._dal.store_pool_timeseries_batch,
                    ts_rows,
                    ctx=ctx,
                )
                if persisted_timeseries is not None:
                    for r in ts_rows:
                        ts = r.get("timestamp")
                        if ts is not None:
                            persisted_timeseries.add((pool_id, ts))
        except Exception as e:
            try:
                self._logger.error(
                    f"Failed to persist pool_timeseries for {pool_id}: {e}",
                    exc_info=True,
                )
            except Exception:
                pass
            self._inc_metric(self._c_err, labels={"kind": "persist_timeseries"})

    def _closed_windows(self, pool_id: str) -> List[Any]:
        st = self._calc.pool_states.get(pool_id)
        return list(st.rolling_24h_buckets) if st else []

    def _detect_canonical_leg(
        self, base_mint: str, quote_mint: str
    ) -> tuple[Optional[str], Optional[str]]:
        """Detect which side acts as the canonical USD/SOL leg.

        Returns:
            (mint, side) where side is "base" or "quote", or (None, None) if no
            unambiguous USDC/USDT/WSOL leg can be identified.
        """
        usd_like = (USDC_MINT_ADDRESS, USDT_MINT_ADDRESS, USD1_MINT_ADDRESS)
        is_base_usd = base_mint in usd_like
        is_quote_usd = quote_mint in usd_like
        is_base_sol = base_mint == WSOL_MINT_ADDRESS
        is_quote_sol = quote_mint == WSOL_MINT_ADDRESS

        candidates: list[tuple[str, str]] = []
        if is_base_usd or is_base_sol:
            candidates.append((base_mint, "base"))
        if is_quote_usd or is_quote_sol:
            candidates.append((quote_mint, "quote"))

        # No USD/SOL leg detected
        if not candidates:
            return None, None
        # Ambiguous (e.g., USDC/WSOL or dual-stable); skip for now
        if len(candidates) > 1:
            return None, None
        return candidates[0]

    async def _get_decimals_tracked(self, mint: str) -> Optional[int]:
        """Get token decimals with metrics tracking and safe fallbacks.

        - Well-known mints (USDC/USDT/USD1/WSOL) use constants-backed values.
        - First check the DecimalsCache's internal cache (no RPC).
        - Fallback to asynchronous RPC lookup via DecimalsCache.get.
        """
        # Well-known mints: no lookup required
        known = get_known_decimals(mint)
        if known is not None:
            return known

        # Cache check
        cache = getattr(self._decimals, "_cache", None)
        if isinstance(cache, dict) and mint in cache:
            try:
                cached = int(cache.get(mint, 0) or 0)
            except Exception:
                cached = 0
            if cached > 0:
                try:
                    self.metrics["decimal_cache_hits"] += 1
                except Exception:
                    pass
                return cached

        # RPC fallback
        try:
            self.metrics["decimal_rpc_lookups"] += 1
        except Exception:
            pass
        try:
            decimals = await self._decimals.get(mint)
            try:
                dec_i = int(decimals) if decimals is not None else 0
            except Exception:
                dec_i = 0
            if dec_i <= 0:
                return None
            # Best-effort cache backfill
            if isinstance(cache, dict):
                cache[mint] = dec_i
            return dec_i
        except Exception as e:
            try:
                self._logger.warning("Failed to get decimals for %s: %s", mint, e)
            except Exception:
                pass
            return None

    async def _compute_liquidity_usd(
        self,
        last_swap_result: Dict[str, Any],
        pool_info: Dict[str, Any],
        timestamp: datetime,
    ) -> Optional[Decimal]:
        """Calculate liquidity_usd from post-swap reserves.

        This matches the pipeline's dual-reserve TVL logic:
        - Use post-swap reserves (pool_coin_after, pool_pc_after).
        - Convert to UI amounts using token decimals.
        - Compute price = quote_ui / base_ui.
        - TVL in quote terms = quote_ui + base_ui * price.
        - For USDC/USDT quote pools, liquidity_usd = TVL (already USD).
        - For WSOL quote pools, liquidity_usd = TVL * SOL/USD.
        """
        # Extract post-swap reserves from decoder output
        base_reserve_raw = last_swap_result.get("pool_coin_after")
        quote_reserve_raw = last_swap_result.get("pool_pc_after")

        if base_reserve_raw is None or quote_reserve_raw is None:
            # Track missing reserves for diagnostics
            try:
                self.missing_reserves_count += 1
            except Exception:
                pass
            try:
                self._logger.warning(
                    "Missing post-swap reserves for pool %s at %s",
                    pool_info.get("pool_id"),
                    timestamp,
                )
            except Exception:
                pass
            return None

        # Get decimals for both tokens
        base_mint = pool_info.get("base_mint")
        quote_mint = pool_info.get("quote_mint")
        if not base_mint or not quote_mint:
            try:
                self._logger.warning(
                    "Missing base/quote mint for pool %s, cannot compute liquidity_usd",
                    pool_info.get("pool_id"),
                )
            except Exception:
                pass
            return None

        try:
            base_decimals = await self._get_decimals_tracked(base_mint)
            quote_decimals = await self._get_decimals_tracked(quote_mint)
        except Exception as exc:
            try:
                self._logger.warning(
                    "Failed to load decimals for pool %s: %s",
                    pool_info.get("pool_id"),
                    exc,
                )
            except Exception:
                pass
            return None

        if (
            base_decimals is None
            or quote_decimals is None
            or int(base_decimals) <= 0
            or int(quote_decimals) <= 0
        ):
            try:
                self._logger.warning(
                    "Missing decimals for pool %s (base=%s, quote=%s)",
                    pool_info.get("pool_id"),
                    base_mint,
                    quote_mint,
                )
            except Exception:
                pass
            return None

        try:
            base_ui = Decimal(str(base_reserve_raw)) / Decimal(10 ** int(base_decimals))
            quote_ui = Decimal(str(quote_reserve_raw)) / Decimal(
                10 ** int(quote_decimals)
            )
        except Exception as exc:
            try:
                self._logger.warning(
                    "Failed to convert reserves to UI amounts for pool %s: %s",
                    pool_info.get("pool_id"),
                    exc,
                )
            except Exception:
                pass
            return None

        if base_ui <= 0 or quote_ui < 0:
            try:
                self._logger.warning(
                    "Non-positive reserves for pool %s (base_ui=%s, quote_ui=%s)",
                    pool_info.get("pool_id"),
                    base_ui,
                    quote_ui,
                )
            except Exception:
                pass
            return None

        # Identify which side acts as the USD/SOL leg.
        leg_mint, leg_side = self._detect_canonical_leg(base_mint, quote_mint)
        if not leg_mint or not leg_side:
            try:
                self._logger.warning(
                    "Unknown USD/SOL leg for pool %s (base_mint=%s, quote_mint=%s); cannot compute liquidity_usd",
                    pool_info.get("pool_id"),
                    base_mint,
                    quote_mint,
                )
            except Exception:
                pass
            return None

        # Symmetric TVL assumption: TVL in leg units is ~2 * reserves of that leg.
        if leg_side == "base":
            tvl_leg = base_ui * Decimal(2)
        else:
            tvl_leg = quote_ui * Decimal(2)

        # Convert TVL into USD depending on leg mint.
        if leg_mint in (USDC_MINT_ADDRESS, USDT_MINT_ADDRESS, USD1_MINT_ADDRESS):
            return tvl_leg

        if leg_mint == WSOL_MINT_ADDRESS and self._sol_usd_provider is not None:
            sol_price = await self._sol_usd_provider.get(timestamp)
            if sol_price is None:
                try:
                    self._logger.warning(
                        "No SOL price available for %s when computing liquidity_usd for pool %s",
                        timestamp,
                        pool_info.get("pool_id"),
                    )
                except Exception:
                    pass
                return None
            return tvl_leg * sol_price

        # Fallback: leg_mint should always be one of the above; guard defensively.
        try:
            self._logger.warning(
                "Canonical leg mint %s for pool %s is not USDC/USDT/WSOL; liquidity_usd unavailable",
                leg_mint,
                pool_info.get("pool_id"),
            )
        except Exception:
            pass
        return None

    def _compute_volume_usd(
        self, window: Any, ts: Optional[datetime]
    ) -> Optional[Decimal]:
        """Compute 15s volume in USD (best-effort).

        Backfill windows already aggregate per-swap USD volumes via
        `VolumeCalculator`, so this helper now simply returns the window's
        `volume_usd` field when available. The `ts` parameter is retained for
        interface compatibility.
        """
        try:
            vol = getattr(window, "volume_usd", None)
            if vol is None:
                return None
            # Ensure we always return a Decimal instance.
            return Decimal(vol)
        except Exception:
            return None
