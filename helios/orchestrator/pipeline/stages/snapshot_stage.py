# helios/orchestrator/pipeline/stages/snapshot_stage.py
"""SnapshotStage: orchestrate pool decoding and snapshot computation.

Routes pools to decoders, prefetches state via RPC, and computes snapshots.
"""

from __future__ import annotations

import asyncio
import base64
from json import JSONDecodeError
import logging
import time
from collections.abc import Callable
from decimal import Decimal
from typing import Any, Dict, List, Literal, Optional, Tuple

import aiohttp

from helios.config import AppConfig
from helios.constants import (
    HeliusRPC,
    RAYDIUM_V4_PROGRAM_DEFAULT,
    RAYDIUM_CPMM_PROGRAM_DEFAULT,
    RAYDIUM_CLMM_PROGRAM_DEFAULT,
    METEORA_DAMM_V2_PROGRAM_DEFAULT,
    PUMPSWAP_AMM_PROGRAM_DEFAULT,
    ORCA_WHIRLPOOL_PROGRAM_DEFAULT,
)
from helios.providers.rpc_client import RpcClient, RpcResponseError
from helios.orchestrator.state.decoder_probe_cache import DecoderProbeCache
from helios.collectors.pool_snapshotter import PoolSnapshotter, PoolContext
from helios.decoders.raydium_amm import parse_amm_pool_state_b64
from helios.decoders.raydium_clmm import parse_clmm_pool_state_b64
from helios.decoders.pumpswap_amm import parse_pumpswap_pool_state_b64
from helios.decoders.raydium_layouts import RAYDIUM_CLMM_LAYOUT
from helios.decoders.raydium_cpmm import parse_raydium_cpmm_pool_state_b64
from helios.decoders.meteora_damm import parse_meteora_pool_state_b64
from helios.decoders.orca_whirlpool import parse_whirlpool_pool_state_b64
from helios.decoders.orca_layouts import ORCA_WHIRLPOOL_LAYOUT
from helios.pricing.price_resolver import PriceResolver
from helios.trading.price_oracle import PriceOracle
from helios.lifecycle_module import PoolStatus
from helios.domain.pool_roles import PAIR_ROLE_VERSION_V1
from helios.orchestrator.pipeline.interfaces import (
    Stage,
    StageManifest,
    CycleContext,
    PoolRecord,
)
from helios.monitoring.metrics_base import (
    CounterMetricProtocol,
    HistogramMetricProtocol,
    RPC_BUCKETS,
    init_metrics,
)
from helios.utils.price_liquidity import total_value_in_target_side
from helios.utils.token_decimals import coalesce_decimals


logger = logging.getLogger(__name__)


def _log_best_effort(
    log_call: Callable[..., object], message: str, *args: object
) -> None:
    try:
        log_call(message, *args)
    except Exception:
        pass


def _is_transient_probe_error(exc: BaseException) -> bool:
    """Return whether a snapshot probe failure should be retried next cycle.

    These errors indicate transport/provider instability rather than a genuinely
    unsupported pool layout, so poisoning DecoderProbeCache would be incorrect.
    """
    if isinstance(
        exc,
        (
            asyncio.TimeoutError,
            aiohttp.ClientConnectorError,
            aiohttp.ServerDisconnectedError,
            aiohttp.ClientOSError,
            aiohttp.ClientPayloadError,
            aiohttp.ContentTypeError,
            JSONDecodeError,
        ),
    ):
        return True
    if isinstance(exc, aiohttp.ClientResponseError):
        return exc.status in {429, 502, 503, 504}
    if isinstance(exc, RpcResponseError):
        return exc.retryable
    return False


class SnapshotStage(Stage):
    """Orchestrate pool state fetch/compute and build snapshot rows."""

    def __init__(
        self,
        config: AppConfig,
        rpc: RpcClient,
        snapshotter: PoolSnapshotter,
        probe_cache: DecoderProbeCache,
        *,
        price_oracle: Optional[PriceOracle] = None,
    ) -> None:
        self._config = config
        self._rpc = rpc
        self._snap = snapshotter
        self._probe_cache = probe_cache
        self._price_oracle = price_oracle

        # Decoder registry (can be extended/configured)
        self._decoder_registry: Dict[str, Dict[str, Any]] = {
            RAYDIUM_V4_PROGRAM_DEFAULT: {
                "kind": "AMM",
                "state_decoder": parse_amm_pool_state_b64,
                "layout": None,
            },
            RAYDIUM_CPMM_PROGRAM_DEFAULT: {
                "kind": "CPMM",
                "state_decoder": parse_raydium_cpmm_pool_state_b64,
                "layout": None,
            },
            RAYDIUM_CLMM_PROGRAM_DEFAULT: {
                "kind": "CLMM",
                "state_decoder": parse_clmm_pool_state_b64,
                "layout": RAYDIUM_CLMM_LAYOUT,
            },
            METEORA_DAMM_V2_PROGRAM_DEFAULT: {
                "kind": "AMM",
                "state_decoder": parse_meteora_pool_state_b64,
                "layout": None,
            },
            PUMPSWAP_AMM_PROGRAM_DEFAULT: {
                "kind": "AMM",
                "state_decoder": parse_pumpswap_pool_state_b64,
                "layout": None,
            },
            ORCA_WHIRLPOOL_PROGRAM_DEFAULT: {
                "kind": "CLMM",  # CRITICAL: Must be "CLMM" not "AMM"!
                "state_decoder": parse_whirlpool_pool_state_b64,
                "layout": ORCA_WHIRLPOOL_LAYOUT,
            },
        }

        # Best-effort metrics for snapshot errors
        self._c_snap_err: CounterMetricProtocol | None
        self._c_decimals_unknown: CounterMetricProtocol | None
        self._c_decoder_probe: CounterMetricProtocol | None
        self._c_decode_attempts: CounterMetricProtocol | None
        self._c_decode_success: CounterMetricProtocol | None
        self._c_decode_failure: CounterMetricProtocol | None
        self._h_decode_latency: HistogramMetricProtocol | None
        try:
            fac = init_metrics("rpc")
            self._c_snap_err = fac.mk_counter(
                "snapshot_errors_total", "Snapshot errors", labelnames=("reason",)
            )
            self._c_decimals_unknown = fac.mk_counter(
                "decimals_unknown_total",
                "Unknown/invalid decimals encountered",
                labelnames=("component",),
            )
            # Decoder metrics (per-program)
            self._c_decoder_probe = fac.mk_counter(
                "decode_probe_total",
                "Decoder probe outcomes",
                labelnames=("program", "decoder_kind", "outcome"),
            )
            self._c_decode_attempts = fac.mk_counter(
                "decode_attempts_total",
                "Decode attempts",
                labelnames=("program", "decoder_kind"),
            )
            self._c_decode_success = fac.mk_counter(
                "decode_success_total",
                "Decode successes",
                labelnames=("program", "decoder_kind"),
            )
            self._c_decode_failure = fac.mk_counter(
                "decode_failure_total",
                "Decode failures",
                labelnames=("program", "decoder_kind", "reason"),
            )
            self._h_decode_latency = fac.mk_histogram(
                "decode_latency_seconds",
                "Decode latency (fetch+decode)",
                buckets=RPC_BUCKETS,
                labelnames=("program", "decoder_kind"),
            )
        except Exception:
            self._c_snap_err = None
            self._c_decimals_unknown = None
            self._c_decoder_probe = None
            self._c_decode_attempts = None
            self._c_decode_success = None
            self._c_decode_failure = None
            self._h_decode_latency = None

    @property
    def name(self) -> str:  # pragma: no cover - trivial accessor
        return "snapshot"

    @property
    def manifest(self) -> StageManifest:  # pragma: no cover - trivial accessor
        return StageManifest(
            name=self.name,
            requires=["pools_sampled", "decimals_map", "slot"],
            provides=["snapshots"],
            critical=False,  # Skip persist if none; cycle continues
        )

    async def process(self, ctx: CycleContext) -> CycleContext:
        if not ctx.pools_sampled:
            return ctx.with_updates(snapshots=[])

        # Housekeeping: purge expired UNSUPPORTED entries (memory hygiene only)
        try:
            self._probe_cache.purge_expired()
        except Exception:
            pass

        # 1) Build contexts (decode vaults via registry; consult probe cache)
        pool_contexts = await self._build_pool_contexts(
            ctx.pools_sampled, ctx.decimals_map
        )
        if not pool_contexts:
            return ctx.with_updates(snapshots=[])

        # 2) Prefetch + compute snapshots
        snapshots = await self._execute_snapshots(
            pool_contexts, ctx.slot, ctx.tx_counts, ctx.slot_time
        )
        return ctx.with_updates(snapshots=snapshots)

    async def _build_pool_contexts(
        self, pools: List[PoolRecord], decimals_map: Dict[str, int]
    ) -> List[Tuple[PoolRecord, PoolContext]]:
        async def _decode_one(p: PoolRecord) -> Optional[PoolContext]:
            # Probe cache check
            if not self._probe_cache.should_probe(p.pool_address):
                return None
            program = p.program_id
            spec = self._decoder_registry.get(program)
            kind = spec.get("kind", "unknown") if spec else "unknown"

            start = time.perf_counter()
            # Decode attempt (even if no spec) — early visibility for unknown programs
            try:
                if self._c_decode_attempts is not None:
                    self._c_decode_attempts.labels(
                        program=program, decoder_kind=kind
                    ).inc()
            except Exception:
                pass

            if not spec:
                try:
                    if self._c_decoder_probe is not None:
                        self._c_decoder_probe.labels(
                            program=program, decoder_kind=kind, outcome="unsupported"
                        ).inc()
                    if self._c_decode_failure is not None:
                        self._c_decode_failure.labels(
                            program=program, decoder_kind=kind, reason="no_spec"
                        ).inc()
                    if self._h_decode_latency is not None:
                        self._h_decode_latency.labels(
                            program=program, decoder_kind=kind
                        ).observe(time.perf_counter() - start)
                    if self._c_snap_err is not None:
                        self._c_snap_err.labels(reason="decode").inc()
                except Exception:
                    pass
                self._probe_cache.mark_unsupported(p.pool_address)
                return None
            try:
                # Fetch state in base64
                resp = await self._rpc.call(
                    "getAccountInfo", [p.pool_address, {"encoding": "base64"}]
                )
                if not resp or not resp.get("value"):
                    try:
                        if self._c_decoder_probe is not None:
                            self._c_decoder_probe.labels(
                                program=program,
                                decoder_kind=kind,
                                outcome="unsupported",
                            ).inc()
                        if self._c_decode_failure is not None:
                            self._c_decode_failure.labels(
                                program=program,
                                decoder_kind=kind,
                                reason="empty_account",
                            ).inc()
                        if self._h_decode_latency is not None:
                            self._h_decode_latency.labels(
                                program=program, decoder_kind=kind
                            ).observe(time.perf_counter() - start)
                        if self._c_snap_err is not None:
                            self._c_snap_err.labels(reason="decode").inc()
                    except Exception:
                        pass
                    self._probe_cache.mark_unsupported(p.pool_address)
                    return None
                data_list = resp["value"].get("data")
                if not isinstance(data_list, list) or not data_list:
                    try:
                        if self._c_decoder_probe is not None:
                            self._c_decoder_probe.labels(
                                program=program,
                                decoder_kind=kind,
                                outcome="unsupported",
                            ).inc()
                        if self._c_decode_failure is not None:
                            self._c_decode_failure.labels(
                                program=program,
                                decoder_kind=kind,
                                reason="empty_account",
                            ).inc()
                        if self._h_decode_latency is not None:
                            self._h_decode_latency.labels(
                                program=program, decoder_kind=kind
                            ).observe(time.perf_counter() - start)
                        if self._c_snap_err is not None:
                            self._c_snap_err.labels(reason="decode").inc()
                    except Exception:
                        pass
                    self._probe_cache.mark_unsupported(p.pool_address)
                    return None
                b64 = data_list[0]
                # Validate base64 encoding quickly for bad_encoding path
                try:
                    _raw = base64.b64decode(b64)
                except Exception:
                    try:
                        if self._c_decoder_probe is not None:
                            self._c_decoder_probe.labels(
                                program=program,
                                decoder_kind=kind,
                                outcome="unsupported",
                            ).inc()
                        if self._c_decode_failure is not None:
                            self._c_decode_failure.labels(
                                program=program,
                                decoder_kind=kind,
                                reason="bad_encoding",
                            ).inc()
                        if self._h_decode_latency is not None:
                            self._h_decode_latency.labels(
                                program=program, decoder_kind=kind
                            ).observe(time.perf_counter() - start)
                        if self._c_snap_err is not None:
                            self._c_snap_err.labels(reason="decode").inc()
                    except Exception:
                        pass
                    self._probe_cache.mark_unsupported(p.pool_address)
                    return None

                kind = spec.get("kind")
                pool_kind: Literal["AMM", "CPMM", "CLMM"] | None = None
                decoder = spec.get("state_decoder")
                if kind == "AMM":
                    pool_kind = "AMM"
                    try:
                        state = decoder(p.pool_address, b64)  # type: ignore[misc]
                    except Exception as e:
                        try:
                            if self._c_decoder_probe is not None:
                                self._c_decoder_probe.labels(
                                    program=program,
                                    decoder_kind=kind or "unknown",
                                    outcome="unsupported",
                                ).inc()
                            if self._c_decode_failure is not None:
                                self._c_decode_failure.labels(
                                    program=program,
                                    decoder_kind=kind or "unknown",
                                    reason="exception",
                                ).inc()
                            if self._h_decode_latency is not None:
                                self._h_decode_latency.labels(
                                    program=program, decoder_kind=kind or "unknown"
                                ).observe(time.perf_counter() - start)
                            if self._c_snap_err is not None:
                                self._c_snap_err.labels(reason="decode").inc()
                        except Exception:
                            pass
                        _log_best_effort(
                            logger.warning,
                            "Decode failed for %s: %s",
                            p.pool_address,
                            type(e).__name__,
                        )
                        self._probe_cache.mark_unsupported(p.pool_address)
                        return None
                    base_vault = getattr(state, "base_vault", None)
                    quote_vault = getattr(state, "quote_vault", None)
                    # Optional orientation guard: if decoder exposes mints and they
                    # are inverted relative to discovered token1/token2, swap vaults.
                    try:
                        dec_base_mint = getattr(state, "base_mint", None)
                        dec_quote_mint = getattr(state, "quote_mint", None)
                        if dec_base_mint and dec_quote_mint:
                            if (
                                dec_base_mint == p.token2_address
                                and dec_quote_mint == p.token1_address
                            ):
                                base_vault, quote_vault = quote_vault, base_vault
                    except Exception:
                        pass
                elif kind == "CPMM":
                    pool_kind = "CPMM"
                    try:
                        state = decoder(p.pool_address, b64)  # type: ignore[misc]
                    except Exception as e:
                        try:
                            if self._c_decoder_probe is not None:
                                self._c_decoder_probe.labels(
                                    program=program,
                                    decoder_kind=kind or "unknown",
                                    outcome="unsupported",
                                ).inc()
                            if self._c_decode_failure is not None:
                                self._c_decode_failure.labels(
                                    program=program,
                                    decoder_kind=kind or "unknown",
                                    reason="exception",
                                ).inc()
                            if self._h_decode_latency is not None:
                                self._h_decode_latency.labels(
                                    program=program, decoder_kind=kind or "unknown"
                                ).observe(time.perf_counter() - start)
                            if self._c_snap_err is not None:
                                self._c_snap_err.labels(reason="decode").inc()
                        except Exception:
                            pass
                        _log_best_effort(
                            logger.warning,
                            "Decode failed for %s: %s",
                            p.pool_address,
                            type(e).__name__,
                        )
                        self._probe_cache.mark_unsupported(p.pool_address)
                        return None
                    base_vault = getattr(state, "base_vault", None)
                    quote_vault = getattr(state, "quote_vault", None)
                    try:
                        dec_base_mint = getattr(state, "base_mint", None)
                        dec_quote_mint = getattr(state, "quote_mint", None)
                        if dec_base_mint and dec_quote_mint:
                            if (
                                dec_base_mint == p.token2_address
                                and dec_quote_mint == p.token1_address
                            ):
                                base_vault, quote_vault = quote_vault, base_vault
                    except Exception:
                        pass
                elif kind == "CLMM":
                    pool_kind = "CLMM"
                    layout = spec.get("layout")
                    offsets = None
                    if layout is not None:
                        # Raydium CLMM-style layout
                        if hasattr(layout, "token_vault_0_off") and hasattr(
                            layout, "token_vault_1_off"
                        ):
                            offsets = {
                                "token_vault_0_off": layout.token_vault_0_off,
                                "token_vault_1_off": layout.token_vault_1_off,
                            }
                        # Orca Whirlpool-style layout
                        elif hasattr(layout, "token_vault_a_offset") and hasattr(
                            layout, "token_vault_b_offset"
                        ):
                            offsets = {
                                "token_vault_0_off": layout.token_vault_a_offset,
                                "token_vault_1_off": layout.token_vault_b_offset,
                            }
                    try:
                        state = decoder(p.pool_address, b64, offsets=offsets)  # type: ignore[misc]
                    except Exception as e:
                        try:
                            if self._c_decoder_probe is not None:
                                self._c_decoder_probe.labels(
                                    program=program,
                                    decoder_kind=kind or "unknown",
                                    outcome="unsupported",
                                ).inc()
                            if self._c_decode_failure is not None:
                                self._c_decode_failure.labels(
                                    program=program,
                                    decoder_kind=kind or "unknown",
                                    reason="exception",
                                ).inc()
                            if self._h_decode_latency is not None:
                                self._h_decode_latency.labels(
                                    program=program, decoder_kind=kind or "unknown"
                                ).observe(time.perf_counter() - start)
                            if self._c_snap_err is not None:
                                self._c_snap_err.labels(reason="decode").inc()
                        except Exception:
                            pass
                        _log_best_effort(
                            logger.warning,
                            "Decode failed for %s: %s",
                            p.pool_address,
                            type(e).__name__,
                        )
                        self._probe_cache.mark_unsupported(p.pool_address)
                        return None
                    base_vault = getattr(state, "base_vault", None)
                    quote_vault = getattr(state, "quote_vault", None)
                else:
                    base_vault = None
                    quote_vault = None

                if base_vault and quote_vault and pool_kind is not None:
                    base_dec = coalesce_decimals(
                        p.token1_address, decimals_map.get(p.token1_address)
                    )
                    quote_dec = coalesce_decimals(
                        p.token2_address, decimals_map.get(p.token2_address)
                    )
                    if base_dec is None or quote_dec is None:
                        try:
                            if self._c_decimals_unknown is not None:
                                self._c_decimals_unknown.labels(
                                    component="snapshot_stage"
                                ).inc()
                        except Exception:
                            pass
                        _log_best_effort(
                            logger.warning,
                            "Skipping snapshot due to unknown decimals: pool=%s base_mint=%s base_dec=%s quote_mint=%s quote_dec=%s",
                            p.pool_address,
                            p.token1_address,
                            base_dec,
                            p.token2_address,
                            quote_dec,
                        )
                        return None
                    self._probe_cache.mark_supported(p.pool_address)
                    try:
                        if self._c_decoder_probe is not None:
                            self._c_decoder_probe.labels(
                                program=program,
                                decoder_kind=kind or "unknown",
                                outcome="supported",
                            ).inc()
                        if self._c_decode_success is not None:
                            self._c_decode_success.labels(
                                program=program, decoder_kind=kind or "unknown"
                            ).inc()
                        if self._h_decode_latency is not None:
                            self._h_decode_latency.labels(
                                program=program, decoder_kind=kind or "unknown"
                            ).observe(time.perf_counter() - start)
                    except Exception:
                        pass
                    return PoolContext(
                        pool_id=p.pool_address,
                        kind=pool_kind,
                        pool_state=p.pool_address,
                        base_vault=base_vault,
                        quote_vault=quote_vault,
                        base_mint=p.token1_address,
                        quote_mint=p.token2_address,
                        base_decimals=int(base_dec),
                        quote_decimals=int(quote_dec),
                        state_decoder=decoder if pool_kind == "CLMM" else None,
                        program_id=program,
                    )
                try:
                    self._probe_cache.mark_unsupported(p.pool_address)
                    if self._c_decoder_probe is not None:
                        self._c_decoder_probe.labels(
                            program=program,
                            decoder_kind=kind or "unknown",
                            outcome="unsupported",
                        ).inc()
                    if self._c_decode_failure is not None:
                        self._c_decode_failure.labels(
                            program=program,
                            decoder_kind=kind or "unknown",
                            reason="missing_fields",
                        ).inc()
                    if self._h_decode_latency is not None:
                        self._h_decode_latency.labels(
                            program=program, decoder_kind=kind or "unknown"
                        ).observe(time.perf_counter() - start)
                    if self._c_snap_err is not None:
                        self._c_snap_err.labels(reason="decode").inc()
                except Exception:
                    pass
                return None
            except Exception as exc:
                transient_probe_error = _is_transient_probe_error(exc)
                try:
                    if self._c_decoder_probe is not None:
                        self._c_decoder_probe.labels(
                            program=program,
                            decoder_kind=kind or "unknown",
                            outcome=(
                                "transient" if transient_probe_error else "unsupported"
                            ),
                        ).inc()
                    if self._c_decode_failure is not None:
                        self._c_decode_failure.labels(
                            program=program,
                            decoder_kind=kind or "unknown",
                            reason=(
                                "transient_exception"
                                if transient_probe_error
                                else "exception"
                            ),
                        ).inc()
                    if self._h_decode_latency is not None:
                        self._h_decode_latency.labels(
                            program=program, decoder_kind=kind or "unknown"
                        ).observe(time.perf_counter() - start)
                    if self._c_snap_err is not None:
                        self._c_snap_err.labels(reason="decode").inc()
                except Exception:
                    pass
                if not transient_probe_error:
                    self._probe_cache.mark_unsupported(p.pool_address)
                if transient_probe_error:
                    _log_best_effort(
                        logger.warning,
                        "Transient snapshot probe failed for %s: %s",
                        p.pool_address,
                        type(exc).__name__,
                    )
                else:
                    _log_best_effort(
                        logger.warning,
                        "Decode failed for %s: unexpected error",
                        p.pool_address,
                    )
                return None

        results = await asyncio.gather(
            *[_decode_one(p) for p in pools], return_exceptions=False
        )
        out: List[Tuple[PoolRecord, PoolContext]] = []
        for p, ctx in zip(pools, results):
            if isinstance(ctx, PoolContext):
                out.append((p, ctx))
        return out

    async def _execute_snapshots(
        self,
        contexts: List[Tuple[PoolRecord, PoolContext]],
        slot: int,
        tx_counts: Dict[str, int],
        slot_time: Any,
    ) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []
        batch_size = max(
            1, int(getattr(HeliusRPC, "GET_MULTIPLE_ACCOUNTS_BATCH", 100)) // 3
        )

        for i in range(0, len(contexts), batch_size):
            batch = contexts[i : i + batch_size]

            # 1) Prefetch pool_state + vaults
            addrs: List[str] = []
            for _, c in batch:
                addrs.extend([c.pool_state, c.base_vault, c.quote_vault])
            prefetched: Dict[str, Any] = {}
            try:
                resp = await self._rpc.get_multiple_accounts(
                    addrs,
                    commitment="finalized",
                    encoding="base64",
                    min_context_slot=slot,
                )
                vals = resp.get("value") if isinstance(resp, dict) else None
                if not isinstance(vals, list):
                    vals = []
                for j, (p, _) in enumerate(batch):
                    off = j * 3
                    subvals = vals[off : off + 3]
                    prefetched[p.pool_address] = {
                        "context": resp.get("context", {}),
                        "value": subvals,
                    }
            except Exception:
                # Prefetch failed — fall back to individual snapshotter calls below
                prefetched = {}

            # 2) Compute snapshots concurrently
            async def _one(p: PoolRecord, c: PoolContext) -> Optional[Dict[str, Any]]:
                try:
                    pre = prefetched.get(p.pool_address)
                    if pre is not None:
                        res = await self._snap.tick_with_prefetched(
                            c, [], current_slot=slot, prefetched=pre
                        )
                    else:
                        res = await self._snap.tick(c, [], current_slot=slot)
                    res["tx_count_15s"] = int(tx_counts.get(p.pool_address, 0) or 0)
                    return self._to_timeseries_row(p, res, slot_time)
                except Exception:
                    if self._c_snap_err is not None:
                        try:
                            self._c_snap_err.labels(reason="decode").inc()
                        except Exception:
                            pass
                    return None

            results = await asyncio.gather(
                *[_one(p, c) for p, c in batch], return_exceptions=False
            )
            for r in results:
                if isinstance(r, dict):
                    rows.append(r)

        return rows

    def _to_timeseries_row(
        self, p: PoolRecord, snap: Dict[str, Any], slot_time: Any
    ) -> Dict[str, Any]:
        price = snap.get("price")
        inv_price = (
            (Decimal(1) / price)
            if (isinstance(price, Decimal) and price and price > 0)
            else None
        )

        # Best-effort liquidity USD via shared calculator
        liquidity_usd = None
        try:
            sol_price = None
            if self._price_oracle is not None:
                try:
                    canary = self._price_oracle.get_canary()
                    if canary:
                        sol_price = canary[0]
                except Exception:
                    sol_price = None
            if sol_price is None and bool(
                getattr(self._config, "VALIDATION_HARNESS_MODE", False)
            ):
                try:
                    sol_price = Decimal(str(self._config.SOL_USD_FALLBACK_DISPLAY))
                except Exception:
                    sol_price = None
            if getattr(
                self._config, "SNAPSHOT_LIQUIDITY_USE_RESOLVED_QUOTE_MINT", False
            ):
                calc_in = self._build_resolved_liquidity_calc_input(p, snap)
            else:
                calc_in = self._build_legacy_liquidity_calc_input(p, snap)
            if calc_in is not None:
                metrics = PriceResolver.calculate_usd_metrics(calc_in, sol_price)
                liquidity_usd = metrics.get("liquidity_usd")
        except Exception:
            liquidity_usd = None

        try:
            lifecycle_code = PoolStatus.get_stage_code(p.status)
        except Exception:
            lifecycle_code = None

        return {
            "pool_address": p.pool_address,
            "timestamp": slot_time,
            "token1_price_vs_token2": snap.get("price"),
            "token2_price_vs_token1": inv_price,
            "liquidity_usd": liquidity_usd,
            "volume_24h": None,
            "transaction_count_24h": None,
            "lifecycle_stage": lifecycle_code,
            "slot": snap.get("slot"),
            "tx_count_15s": int(snap.get("tx_count_15s", 0) or 0),
            "unique_traders_15s": 0,
        }

    def _build_legacy_liquidity_calc_input(
        self, p: PoolRecord, snap: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Return the pre-phase-1 token2-denominated liquidity input."""

        return {
            "tvl_quote": snap.get("tvl_quote"),
            "quote_mint": p.token2_address,
        }

    def _build_resolved_liquidity_calc_input(
        self, p: PoolRecord, snap: Dict[str, Any]
    ) -> Dict[str, Any] | None:
        """Return settlement-side liquidity input when the phase-1 flag is enabled."""

        if p.is_reference_pool:
            return self._build_legacy_liquidity_calc_input(p, snap)
        if p.pair_role_version != PAIR_ROLE_VERSION_V1:
            return None

        settlement_mint = p.settlement_mint
        settlement_side = p.settlement_side
        if not settlement_mint or settlement_side not in ("token1", "token2"):
            return None

        expected_settlement_mint = (
            p.token1_address if settlement_side == "token1" else p.token2_address
        )
        if settlement_mint != expected_settlement_mint:
            return None

        if settlement_side == "token2":
            settlement_total = snap.get("tvl_quote")
        else:
            price = snap.get("price")
            token1_reserve = snap.get("base_reserve")
            token2_reserve = snap.get("quote_reserve")
            if not (
                isinstance(price, Decimal)
                and isinstance(token1_reserve, Decimal)
                and isinstance(token2_reserve, Decimal)
            ):
                return None
            try:
                settlement_total = total_value_in_target_side(
                    token1_reserve_ui=token1_reserve,
                    token2_reserve_ui=token2_reserve,
                    price_token2_per_token1=price,
                    target_side=settlement_side,
                )
            except Exception:
                return None

        return {
            "tvl_quote": settlement_total,
            "quote_mint": settlement_mint,
        }
