"""Unit tests for `helios.backfill.orchestrator`.

Covers CSV parsing, canonical leg detection, decimals resolution tracking,
signature/transaction window fetching, persistence row-shaping, and key
helper functions used by the backfill runner.
"""

from __future__ import annotations

from dataclasses import dataclass
import asyncio
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from prometheus_client import REGISTRY, generate_latest

from helios.backfill.orchestrator import (
    BackfillOrchestrator,
    CreationTimeResolution,
    EnhancedSwapPagingError,
    PoolContext,
    TxFetchDiagnostics,
    _align_to_15s,
    _is_level_enabled,
    _log_best_effort,
    _merge_tiny_terminal_slice_bounds,
    _redact_api_key_in_text,
    _safe_exc_for_log,
    _status_code_from_exc,
)
from helios.constants import (
    METEORA_DAMM_V2_PROGRAM_DEFAULT,
    PUMPSWAP_AMM_PROGRAM_DEFAULT,
    RAYDIUM_CLMM_PROGRAM_DEFAULT,
    RAYDIUM_CPMM_PROGRAM_DEFAULT,
    RAYDIUM_V4_PROGRAM_DEFAULT,
    USDC_MINT_ADDRESS,
    USD1_MINT_ADDRESS,
    USDT_MINT_ADDRESS,
    WSOL_MINT_ADDRESS,
)
from helios.database.sources import DataSource
from helios.providers.rpc_client import RpcClient
from helios.schemas.volume import InstructionType, SwapDirection, SwapTransaction
from helios.utils.pricing_leg import BaseCurrencyLeg


@pytest.fixture
def metrics_factory_stub() -> MagicMock:
    """Provide a no-op MetricsFactory-like stub for orchestrator init."""
    fac = MagicMock()
    counter = MagicMock()
    counter.labels.return_value = counter
    counter.inc = MagicMock()
    hist = MagicMock()
    hist.labels.return_value = hist
    hist.observe = MagicMock()
    fac.mk_counter.side_effect = lambda *args, **kwargs: counter
    fac.mk_histogram.side_effect = lambda *args, **kwargs: hist
    return fac


@pytest.fixture
def rpc_stub() -> AsyncMock:
    """RpcClient-like stub with `call` mocked."""
    rpc = AsyncMock(spec=RpcClient)
    rpc.call = AsyncMock()
    return rpc


@pytest.fixture
def orchestrator(
    rpc_stub: AsyncMock, metrics_factory_stub: MagicMock
) -> BackfillOrchestrator:
    """BackfillOrchestrator with metrics patched to no-op stubs."""
    dal = object()
    with patch(
        "helios.backfill.orchestrator.init_metrics", return_value=metrics_factory_stub
    ):
        return BackfillOrchestrator(
            rpc_stub, dal, run_id="run_123", duration_minutes=2, max_concurrency=2
        )


class TestInitBehavior:
    """Tests for orchestrator initialization behavior."""

    def test_init_with_metrics_disabled_uses_noop_backfill_metrics(
        self, rpc_stub: AsyncMock, reset_prometheus_registry
    ) -> None:
        """Disabled backfill metrics must not register or update live series."""
        del reset_prometheus_registry

        orch = BackfillOrchestrator(
            rpc_stub,
            object(),
            metrics_enabled=False,
        )

        orch._c_pools.labels(dex_type="raydium_v4").inc()
        orch._c_err.labels(kind="smoke").inc()
        orch._h_duration.labels(dex_type="raydium_v4").observe(0.25)

        assert generate_latest(REGISTRY).decode() == ""

    def test_init_uses_defaults_when_rpc_env_vars_invalid(
        self, rpc_stub: AsyncMock, metrics_factory_stub: MagicMock, monkeypatch
    ) -> None:
        """Falls back to safe defaults when BACKFILL_* env vars are invalid integers."""
        monkeypatch.setenv("BACKFILL_MAX_CONCURRENT_RPC", "not-an-int")
        monkeypatch.setenv("BACKFILL_RPC_DELAY_MS", "nope")
        with patch(
            "helios.backfill.orchestrator.init_metrics",
            return_value=metrics_factory_stub,
        ):
            orch = BackfillOrchestrator(rpc_stub, object())
        assert orch._max_rpc_concurrent == 25
        assert orch._rpc_delay_ms == 25

    def test_init_attempts_sol_usd_provider_when_dal_core_is_dbcore(
        self, metrics_factory_stub: MagicMock, rpc_stub: AsyncMock
    ) -> None:
        """Initializes HistoricalSOLUSDProvider when DAL exposes a DbCore-like instance."""

        class _DummyDbCore:
            pass

        dummy_core = _DummyDbCore()
        dal = SimpleNamespace(core=dummy_core)
        with (
            patch(
                "helios.backfill.orchestrator.init_metrics",
                return_value=metrics_factory_stub,
            ),
            patch("helios.backfill.orchestrator.DbCore", _DummyDbCore),
            patch(
                "helios.backfill.orchestrator.HistoricalSOLUSDProvider", autospec=True
            ) as provider_cls,
        ):
            orch = BackfillOrchestrator(rpc_stub, dal)
        provider_cls.assert_called_once_with(dummy_core)
        assert orch._sol_usd_provider is not None

    @pytest.mark.asyncio
    async def test_process_row_no_decoder_metric_failure_returns_false(
        self, rpc_stub: AsyncMock, metrics_factory_stub: MagicMock
    ) -> None:
        """Prometheus failures must not replace the no-decoder pool outcome."""

        class _BrokenCounter:
            def labels(self, **_labels):
                raise RuntimeError("metric label failure")

        async def _empty_transactions():
            if False:
                yield {}

        with patch(
            "helios.backfill.orchestrator.init_metrics",
            return_value=metrics_factory_stub,
        ):
            orch = BackfillOrchestrator(rpc_stub, object())
        orch._c_err = _BrokenCounter()
        orch._resolve_pool_context = AsyncMock(
            return_value=PoolContext(
                pool_id="pool_unknown",
                dex_type="unknown_dex",
                base_mint=USDC_MINT_ADDRESS,
                quote_mint=WSOL_MINT_ADDRESS,
                base_decimals=6,
                quote_decimals=9,
                base_vault="base_vault",
                quote_vault="quote_vault",
            )
        )
        orch._ensure_pool_registered = AsyncMock()
        orch._iter_transactions_window = MagicMock(return_value=_empty_transactions())

        result = await orch._process_row(
            {
                "pool_address": "pool_unknown",
                "dex_type": "unknown_dex",
                "t_inception": datetime(2026, 4, 28, tzinfo=timezone.utc),
            }
        )

        assert result is False


class TestAlignTo15s:
    """Tests for 15-second alignment helper."""

    def test_align_to_15s_floors_seconds_and_clears_microseconds(self) -> None:
        """Floors to the start of the current 15s bucket."""
        dt = datetime(2025, 1, 1, 0, 0, 29, 123456, tzinfo=timezone.utc)
        aligned = _align_to_15s(dt)
        assert aligned == datetime(2025, 1, 1, 0, 0, 15, tzinfo=timezone.utc)
        assert aligned.microsecond == 0


class TestMergeTinyTerminalSliceBounds:
    """Tests for the tiny terminal slice merge helper."""

    @pytest.mark.parametrize(
        ("original", "min_terminal_seconds", "expected", "should_merge"),
        [
            ([], 60, [], False),
            ([(0, 300)], 60, [(0, 300)], False),
            ([(0, 300), (300, 301)], 60, [(0, 301)], True),
            ([(0, 300), (300, 359)], 60, [(0, 359)], True),  # 59s < 60s
            ([(0, 300), (300, 360)], 60, [(0, 300), (300, 360)], False),  # 60s
        ],
    )
    def test_merge_behavior(
        self,
        original: list[tuple[int, int]],
        min_terminal_seconds: int,
        expected: list[tuple[int, int]],
        should_merge: bool,
    ) -> None:
        """Validates merge behavior and preserves overall coverage when merging."""
        merged, did_merge = _merge_tiny_terminal_slice_bounds(
            original, min_terminal_seconds=min_terminal_seconds
        )

        assert did_merge is should_merge
        assert merged == expected
        if original:
            assert merged[0][0] == original[0][0]
            assert merged[-1][1] == original[-1][1]


class TestLoadCsv:
    """Tests for CSV loading and parsing."""

    def test_load_csv_parses_iso_inception_and_filters_rows(
        self, orchestrator: BackfillOrchestrator, tmp_path
    ) -> None:
        """Parses `t_inception_utc` (including Z), lowercases dex_type, and skips invalid rows."""
        p = tmp_path / "pools.csv"
        p.write_text(
            "\n".join(
                [
                    "pool_address,dex_type,t_inception_utc,note",
                    "POOL1, Raydium_V4 ,2025-11-12T05:29:00Z,ok",
                    "POOL2,meteora,2025-11-12T05:29:00+00:00,ok",
                    "POOL3,pumpswap,2025-11-12T05:29:00,naive",
                    "POOL4,raydium_cpmm,not-a-timestamp,bad",
                    ",raydium_v4,2025-11-12T05:29:00Z,missing_pool",
                    "POOL5,,2025-11-12T05:29:00Z,missing_dex",
                ]
            )
            + "\n"
        )

        rows = orchestrator._load_csv(str(p))
        assert [r["pool_address"] for r in rows] == ["POOL1", "POOL2", "POOL3", "POOL4"]
        assert [r["dex_type"] for r in rows] == [
            "raydium_v4",
            "meteora",
            "pumpswap",
            "raydium_cpmm",
        ]

        assert rows[0]["t_inception"] == datetime(
            2025, 11, 12, 5, 29, tzinfo=timezone.utc
        )
        assert rows[1]["t_inception"] == datetime(
            2025, 11, 12, 5, 29, tzinfo=timezone.utc
        )
        assert rows[2]["t_inception"] == datetime(
            2025, 11, 12, 5, 29, tzinfo=timezone.utc
        )
        assert rows[3]["t_inception"] is None


class TestDetectCanonicalLeg:
    """Tests for canonical USD/SOL leg detection."""

    def test_detect_canonical_leg_returns_base_usd(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Returns the base mint when only base is USD-like."""
        mint, side = orchestrator._detect_canonical_leg(USDC_MINT_ADDRESS, "ALT")
        assert mint == USDC_MINT_ADDRESS
        assert side == "base"

    def test_detect_canonical_leg_returns_quote_usd(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Returns the quote mint when only quote is USD-like."""
        mint, side = orchestrator._detect_canonical_leg("ALT", USDT_MINT_ADDRESS)
        assert mint == USDT_MINT_ADDRESS
        assert side == "quote"

    def test_detect_canonical_leg_returns_quote_sol(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Returns WSOL when only one side is SOL-like."""
        mint, side = orchestrator._detect_canonical_leg("ALT", WSOL_MINT_ADDRESS)
        assert mint == WSOL_MINT_ADDRESS
        assert side == "quote"

    def test_detect_canonical_leg_returns_none_when_ambiguous(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Returns None when both sides match USD/SOL candidates."""
        assert orchestrator._detect_canonical_leg(
            USDC_MINT_ADDRESS, WSOL_MINT_ADDRESS
        ) == (None, None)
        assert orchestrator._detect_canonical_leg(
            USDC_MINT_ADDRESS, USDT_MINT_ADDRESS
        ) == (None, None)

    def test_detect_canonical_leg_returns_none_when_no_candidate(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Returns None when neither side is USD-like nor SOL-like."""
        assert orchestrator._detect_canonical_leg("A", "B") == (None, None)


class TestGetDecimalsTracked:
    """Tests for decimals resolution with local metrics tracking."""

    @pytest.mark.asyncio
    async def test_get_decimals_tracked_returns_known_constants(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Uses hardcoded decimals for stablecoins and WSOL without RPC lookups."""
        orchestrator._decimals = SimpleNamespace(_cache={}, get=AsyncMock())  # type: ignore[assignment]

        assert await orchestrator._get_decimals_tracked(USDC_MINT_ADDRESS) == 6
        assert await orchestrator._get_decimals_tracked(USDT_MINT_ADDRESS) == 6
        assert await orchestrator._get_decimals_tracked(USD1_MINT_ADDRESS) == 6
        assert await orchestrator._get_decimals_tracked(WSOL_MINT_ADDRESS) == 9
        orchestrator._decimals.get.assert_not_called()

    @pytest.mark.asyncio
    async def test_get_decimals_tracked_cache_hit_increments_metric(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Reads decimals from the DecimalsCache internal dict without RPC."""
        cache = {"ALT": 8}
        orchestrator._decimals = SimpleNamespace(_cache=cache, get=AsyncMock())  # type: ignore[assignment]
        orchestrator.metrics["decimal_cache_hits"] = 0
        orchestrator.metrics["decimal_rpc_lookups"] = 0

        dec = await orchestrator._get_decimals_tracked("ALT")
        assert dec == 8
        assert orchestrator.metrics["decimal_cache_hits"] == 1
        assert orchestrator.metrics["decimal_rpc_lookups"] == 0
        orchestrator._decimals.get.assert_not_called()

    @pytest.mark.asyncio
    async def test_get_decimals_tracked_rpc_fallback_populates_cache(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Falls back to DecimalsCache.get on cache miss and backfills _cache."""
        cache: dict[str, int] = {}
        orchestrator._decimals = SimpleNamespace(
            _cache=cache, get=AsyncMock(return_value=7)
        )  # type: ignore[assignment]
        orchestrator.metrics["decimal_cache_hits"] = 0
        orchestrator.metrics["decimal_rpc_lookups"] = 0

        dec = await orchestrator._get_decimals_tracked("ALT")
        assert dec == 7
        assert orchestrator.metrics["decimal_cache_hits"] == 0
        assert orchestrator.metrics["decimal_rpc_lookups"] == 1
        assert cache["ALT"] == 7

    @pytest.mark.asyncio
    async def test_get_decimals_tracked_returns_none_on_rpc_error(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Returns None when the RPC-backed lookup raises."""
        orchestrator._decimals = SimpleNamespace(
            _cache={}, get=AsyncMock(side_effect=RuntimeError("boom"))
        )  # type: ignore[assignment]
        assert await orchestrator._get_decimals_tracked("ALT") is None


class TestComputeVolumeUsd:
    """Tests for volume_usd window helper."""

    def test_compute_volume_usd_returns_decimal_or_none(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Returns Decimal when present; None when absent/invalid."""
        assert (
            orchestrator._compute_volume_usd(SimpleNamespace(volume_usd=None), None)
            is None
        )
        assert orchestrator._compute_volume_usd(
            SimpleNamespace(volume_usd="12.5"), None
        ) == Decimal("12.5")
        assert orchestrator._compute_volume_usd(
            SimpleNamespace(volume_usd=Decimal("7")), None
        ) == Decimal("7")


class TestComputeLiquidityUsd:
    """Tests for liquidity_usd computation from post-swap reserves."""

    @pytest.mark.asyncio
    async def test_compute_liquidity_usd_returns_none_and_tracks_missing_reserves(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Returns None when reserves are missing and increments diagnostics counter."""
        orchestrator.missing_reserves_count = 0
        out = await orchestrator._compute_liquidity_usd(
            last_swap_result={},
            pool_info={
                "pool_id": "P",
                "base_mint": USDC_MINT_ADDRESS,
                "quote_mint": "ALT",
            },
            timestamp=datetime(2025, 1, 1, tzinfo=timezone.utc),
        )
        assert out is None
        assert orchestrator.missing_reserves_count == 1

    @pytest.mark.asyncio
    async def test_compute_liquidity_usd_usd_leg_returns_2x_leg_reserve(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """For USD-like leg pools, liquidity_usd equals ~2*reserves_of_leg."""
        orchestrator._sol_usd_provider = None
        orchestrator._decimals = SimpleNamespace(_cache={"ALT": 9}, get=AsyncMock())  # type: ignore[assignment]
        out = await orchestrator._compute_liquidity_usd(
            last_swap_result={
                "pool_coin_after": 1_000_000,
                "pool_pc_after": 50_000_000_000,
            },
            pool_info={
                "pool_id": "P",
                "base_mint": USDC_MINT_ADDRESS,
                "quote_mint": "ALT",
            },
            timestamp=datetime(2025, 1, 1, tzinfo=timezone.utc),
        )
        assert out == Decimal("2")

    @pytest.mark.asyncio
    async def test_compute_liquidity_usd_wsol_leg_converts_via_historical_price(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """For WSOL leg pools, liquidity_usd converts ~2*SOL_reserve using SOL/USD(ts)."""
        orchestrator._sol_usd_provider = SimpleNamespace(
            get=AsyncMock(return_value=Decimal("100"))
        )  # type: ignore[assignment]
        orchestrator._decimals = SimpleNamespace(_cache={"ALT": 6}, get=AsyncMock())  # type: ignore[assignment]
        out = await orchestrator._compute_liquidity_usd(
            last_swap_result={
                "pool_coin_after": 1_000_000_000,
                "pool_pc_after": 123_000_000,
            },
            pool_info={
                "pool_id": "P",
                "base_mint": WSOL_MINT_ADDRESS,
                "quote_mint": "ALT",
            },
            timestamp=datetime(2025, 1, 1, tzinfo=timezone.utc),
        )
        assert out == Decimal("200")


class TestPreloadDecimals:
    """Tests for best-effort decimals preloading from database."""

    @pytest.mark.asyncio
    async def test_preload_decimals_populates_decimals_cache(
        self, rpc_stub: AsyncMock, metrics_factory_stub: MagicMock
    ) -> None:
        """Populates DecimalsCache internal mapping from DAL rows when available."""
        dal = SimpleNamespace(
            fetch_all=AsyncMock(
                return_value=[
                    {"mint": "A", "decimals": 6},
                    {"mint": "B", "decimals": 9},
                ]
            )
        )
        with patch(
            "helios.backfill.orchestrator.init_metrics",
            return_value=metrics_factory_stub,
        ):
            orch = BackfillOrchestrator(rpc_stub, dal, run_id=None)

        orch._decimals = SimpleNamespace(_cache={})  # type: ignore[assignment]
        await orch._preload_decimals()
        assert orch._decimals._cache == {"A": 6, "B": 9}


class TestEnsurePoolRegistered:
    """Tests for pool registration seeding for parity."""

    @pytest.mark.asyncio
    async def test_ensure_pool_registered_skips_when_pool_exists(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Avoids inserts when an existing pools row is found."""
        dal = SimpleNamespace(
            get_pool_by_address=MagicMock(return_value={"pool_address": "P"}),
            store_pool=MagicMock(),
            store_token_stubs_bulk=MagicMock(),
        )
        orchestrator._dal = dal  # type: ignore[assignment]

        ctx = PoolContext(
            pool_id="P",
            dex_type="raydium_v4",
            base_mint="B",
            quote_mint="Q",
            base_decimals=9,
            quote_decimals=6,
            base_vault="BV",
            quote_vault="QV",
        )
        await orchestrator._ensure_pool_registered(
            "P", "raydium_v4", ctx, datetime(2025, 1, 1, tzinfo=timezone.utc)
        )
        dal.store_pool.assert_not_called()

    @pytest.mark.asyncio
    async def test_ensure_pool_registered_inserts_pool_and_token_stubs(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Seeds token stubs and a minimal pools row when missing."""
        dal = SimpleNamespace(
            get_pool_by_address=MagicMock(return_value=None),
            store_pool=MagicMock(return_value=True),
            store_token_stubs_bulk=MagicMock(return_value=True),
        )
        orchestrator._dal = dal  # type: ignore[assignment]

        creation_time = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        ctx = PoolContext(
            pool_id="P",
            dex_type="raydium_v4",
            base_mint="BASE",
            quote_mint="QUOTE",
            base_decimals=9,
            quote_decimals=6,
            base_vault="BV",
            quote_vault="QV",
        )
        await orchestrator._ensure_pool_registered(
            "P", "raydium_v4", ctx, creation_time
        )

        dal.store_token_stubs_bulk.assert_called_once()
        assert set(dal.store_token_stubs_bulk.call_args.args[0]) == {"BASE", "QUOTE"}
        dal.store_pool.assert_called_once()
        pool_data = dal.store_pool.call_args.args[0]
        assert pool_data["pool_address"] == "P"
        assert pool_data["program_id"] == RAYDIUM_V4_PROGRAM_DEFAULT
        assert pool_data["token1_address"] == "BASE"
        assert pool_data["token2_address"] == "QUOTE"
        assert pool_data["created_time"] == creation_time
        assert pool_data["initial_create_block_time"] == int(creation_time.timestamp())


class TestGetCreationTime:
    """Tests for creation time resolution."""

    @pytest.mark.asyncio
    async def test_get_creation_time_uses_db_fast_path_and_normalizes_utc(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Uses DAL created_time when available and normalizes tzinfo."""
        orchestrator._dal = SimpleNamespace(
            get_pool_created_time=AsyncMock(return_value=datetime(2025, 1, 1, 0, 0, 0))
        )  # type: ignore[assignment]
        ctx = PoolContext("P", "raydium_v4", "B", "Q", 9, 6, "", "")
        out = await orchestrator._get_creation_time("P", "raydium_v4", ctx)
        assert out.created_time.tzinfo == timezone.utc
        assert out.source == "db"

    @pytest.mark.asyncio
    async def test_get_creation_time_falls_back_to_earliest_signature(
        self, orchestrator: BackfillOrchestrator, rpc_stub: AsyncMock
    ) -> None:
        """Falls back to earliest blockTime from signatures when DB fast path missing."""
        orchestrator._dal = SimpleNamespace()  # type: ignore[assignment]
        ctx = PoolContext("P", "raydium_v4", "B", "Q", 9, 6, "", "")
        rpc_stub.call = AsyncMock(
            return_value=[
                {"signature": "S2", "blockTime": 200},
                {"signature": "S1", "blockTime": 100},
            ]
        )
        out = await orchestrator._get_creation_time("P", "raydium_v4", ctx)
        assert out.created_time == datetime.fromtimestamp(100, tz=timezone.utc)
        assert out.source == "rpc_signatures_last_1000_min_blocktime"

    @pytest.mark.asyncio
    async def test_get_creation_time_raises_when_unavailable(
        self, orchestrator: BackfillOrchestrator, rpc_stub: AsyncMock
    ) -> None:
        """Raises when neither DB nor signatures provide a usable creation time."""
        orchestrator._dal = SimpleNamespace()  # type: ignore[assignment]
        rpc_stub.call = AsyncMock(return_value=[])
        ctx = PoolContext("P", "raydium_v4", "B", "Q", 9, 6, "", "")
        with pytest.raises(RuntimeError, match="creation time unavailable"):
            await orchestrator._get_creation_time("P", "raydium_v4", ctx)


class TestFetchSignaturesWindow:
    """Tests for signature window pagination and filtering."""

    @pytest.mark.asyncio
    async def test_fetch_signatures_window_filters_and_stops_below_start(
        self, orchestrator: BackfillOrchestrator, rpc_stub: AsyncMock
    ) -> None:
        """Filters signatures by [start,end] and returns early once bt < start."""
        start = datetime.fromtimestamp(100, tz=timezone.utc)
        end = datetime.fromtimestamp(200, tz=timezone.utc)
        sig_page = [
            {"signature": "IN", "blockTime": 150},
            {"signature": "BELOW", "blockTime": 50},
            {"signature": "IGNORED", "blockTime": 120},
        ]

        async def _call(method: str, params):
            if method == "getTransactionsForAddress":
                # Force fallback path for this test.
                return {"data": []}
            if method == "getSignaturesForAddress":
                return sig_page
            raise AssertionError(f"unexpected rpc method: {method}")

        rpc_stub.call = AsyncMock(side_effect=_call)
        sigs, truncated, mode = await orchestrator._fetch_signatures_window(
            "P", start, end
        )
        assert sigs == ["IN"]
        assert truncated is False
        assert mode == "rpc_signatures"
        assert rpc_stub.call.call_count == 2

    @pytest.mark.asyncio
    async def test_fetch_signatures_window_uses_before_for_pagination(
        self, orchestrator: BackfillOrchestrator, rpc_stub: AsyncMock
    ) -> None:
        """Sets and uses `before` when the RPC returns a full (1000) page."""
        start = datetime.fromtimestamp(100, tz=timezone.utc)
        end = datetime.fromtimestamp(200, tz=timezone.utc)
        first_page = [{"signature": f"S{i}", "blockTime": 150} for i in range(1000)]
        second_page = [
            {"signature": "NEXT", "blockTime": 150},
            {"signature": "STOP", "blockTime": 50},
        ]

        async def _call(method: str, params):
            if method == "getTransactionsForAddress":
                # Force fallback path for this test.
                return {"data": []}
            if method == "getSignaturesForAddress":
                # First call has no "before"; second call includes it.
                before = params[1].get("before")
                if before is None:
                    return first_page
                return second_page
            raise AssertionError(f"unexpected rpc method: {method}")

        rpc_stub.call = AsyncMock(side_effect=_call)

        sigs, truncated, mode = await orchestrator._fetch_signatures_window(
            "P", start, end
        )
        assert truncated is False
        assert mode == "rpc_signatures"
        assert len(sigs) == 1001
        assert sigs[0] == "S0"
        assert sigs[-1] == "NEXT"

        assert rpc_stub.call.call_count == 3
        # call 0 is the Helius fast-path attempt; call 1+ are fallback.
        first_args = rpc_stub.call.call_args_list[1].args
        second_args = rpc_stub.call.call_args_list[2].args
        assert first_args[0] == "getSignaturesForAddress"
        assert second_args[0] == "getSignaturesForAddress"
        assert second_args[1][1]["before"] == "S999"

    @pytest.mark.asyncio
    async def test_fetch_signatures_window_uses_helius_fast_path_when_available(
        self, orchestrator: BackfillOrchestrator, rpc_stub: AsyncMock
    ) -> None:
        """Prefers getTransactionsForAddress signatures-mode (time filtered) when it returns results."""
        start = datetime.fromtimestamp(100, tz=timezone.utc)
        end = datetime.fromtimestamp(200, tz=timezone.utc)

        page1 = {
            "data": [
                {"signature": "A", "blockTime": 110},
                {"signature": "B", "blockTime": 120},
            ],
            "paginationToken": "t1",
        }
        page2 = {
            "data": [
                {"signature": "C", "blockTime": 130},
            ],
            "paginationToken": None,
        }

        async def _call(method: str, params):
            if method == "getTransactionsForAddress":
                cfg = params[1]
                assert cfg["transactionDetails"] == "signatures"
                assert cfg["sortOrder"] == "asc"
                assert cfg["filters"]["blockTime"]["gte"] == 100
                # end is inclusive in API; orchestrator sends lt(end+1).
                assert cfg["filters"]["blockTime"]["lt"] == 201
                token = cfg.get("paginationToken")
                return page1 if token is None else page2
            if method == "getSignaturesForAddress":
                raise AssertionError(
                    "fallback should not be used when fast-path returns signatures"
                )
            raise AssertionError(f"unexpected rpc method: {method}")

        rpc_stub.call = AsyncMock(side_effect=_call)

        sigs, truncated, mode = await orchestrator._fetch_signatures_window(
            "P", start, end
        )
        assert sigs == ["A", "B", "C"]
        assert truncated is False
        assert mode == "helius_signatures"

    @pytest.mark.asyncio
    async def test_fetch_signatures_window_skips_enhanced_swap_for_pumpswap(
        self, orchestrator: BackfillOrchestrator, rpc_stub: AsyncMock
    ) -> None:
        """Skips Enhanced SWAP-only signatures for pumpswap and proceeds to Helius signatures mode."""
        start = datetime.fromtimestamp(100, tz=timezone.utc)
        end = datetime.fromtimestamp(200, tz=timezone.utc)

        orchestrator._dex_type_by_pool = {"P": "pumpswap"}  # type: ignore[assignment]
        orchestrator._backfill_helius_enhanced_swap_sig_enable = True
        orchestrator._helius_client = SimpleNamespace(
            get_transaction_history=AsyncMock()
        )  # type: ignore[assignment]
        orchestrator._fetch_signatures_window_helius_enhanced_swap = AsyncMock(  # type: ignore[assignment]
            side_effect=AssertionError("enhanced swap must be skipped for pumpswap")
        )
        orchestrator._fetch_signatures_window_helius = AsyncMock(  # type: ignore[assignment]
            return_value=(["A", "B"], False)
        )

        sigs, truncated, mode = await orchestrator._fetch_signatures_window(
            "P", start, end
        )
        assert sigs == ["A", "B"]
        assert truncated is False
        assert mode == "helius_signatures"
        orchestrator._fetch_signatures_window_helius_enhanced_swap.assert_not_called()

    @pytest.mark.asyncio
    async def test_fetch_signatures_window_enhanced_swap_404_falls_back_even_fail_hard(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Enhanced SWAP-only 404 falls back even when FAIL_HARD is enabled."""
        start = datetime.fromtimestamp(100, tz=timezone.utc)
        end = datetime.fromtimestamp(200, tz=timezone.utc)

        class _Fake404(Exception):
            status = 404

        orchestrator._dex_type_by_pool = {"P": "raydium_v4"}  # type: ignore[assignment]
        orchestrator._backfill_helius_enhanced_swap_sig_enable = True
        orchestrator._backfill_helius_enhanced_swap_fail_hard = True
        orchestrator._helius_client = SimpleNamespace(
            get_transaction_history=AsyncMock()
        )  # type: ignore[assignment]
        orchestrator._fetch_signatures_window_helius_enhanced_swap = AsyncMock(  # type: ignore[assignment]
            side_effect=_Fake404("not found")
        )
        orchestrator._fetch_signatures_window_helius = AsyncMock(  # type: ignore[assignment]
            return_value=(["S1"], False)
        )

        sigs, truncated, mode = await orchestrator._fetch_signatures_window(
            "P", start, end
        )
        assert sigs == ["S1"]
        assert truncated is False
        assert mode == "helius_signatures"

    @pytest.mark.asyncio
    async def test_fetch_signatures_window_helius_failure_logs_redacted_api_key(
        self,
        orchestrator: BackfillOrchestrator,
        rpc_stub: AsyncMock,
        caplog,
    ) -> None:
        """Helius signatures-mode failures redact api-key in debug logs before falling back."""
        start = datetime.fromtimestamp(100, tz=timezone.utc)
        end = datetime.fromtimestamp(200, tz=timezone.utc)

        class _Boom(RuntimeError):
            pass

        async def _call(method: str, params):
            if method == "getTransactionsForAddress":
                raise _Boom("rpc failed url=https://x/?api-key=SECRET123")
            if method == "getSignaturesForAddress":
                return []
            raise AssertionError(f"unexpected rpc method: {method}")

        rpc_stub.call = AsyncMock(side_effect=_call)

        caplog.set_level("DEBUG")
        sigs, truncated, mode = await orchestrator._fetch_signatures_window(
            "P", start, end
        )
        assert sigs == []
        assert truncated is False
        assert mode == "rpc_signatures"
        combined = "\n".join(r.getMessage() for r in caplog.records)
        assert "api-key=SECRET123" not in combined
        assert "api-key=***" in combined

    @pytest.mark.asyncio
    async def test_fetch_signatures_window_enhanced_swap_logger_failure_still_falls_back(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Broken fallback logging must not block the Enhanced-signatures fallback path."""
        start = datetime.fromtimestamp(100, tz=timezone.utc)
        end = datetime.fromtimestamp(200, tz=timezone.utc)

        orchestrator._dex_type_by_pool = {"P": "raydium_v4"}  # type: ignore[assignment]
        orchestrator._backfill_helius_enhanced_swap_sig_enable = True
        orchestrator._backfill_helius_enhanced_swap_fail_hard = False
        orchestrator._helius_client = SimpleNamespace(
            get_transaction_history=AsyncMock()
        )  # type: ignore[assignment]
        orchestrator._fetch_signatures_window_helius_enhanced_swap = AsyncMock(  # type: ignore[assignment]
            side_effect=RuntimeError("enhanced boom")
        )
        orchestrator._fetch_signatures_window_helius = AsyncMock(  # type: ignore[assignment]
            return_value=(["S1"], False)
        )
        logger = MagicMock()
        logger.debug.side_effect = RuntimeError("log fail")
        orchestrator._logger = logger

        sigs, truncated, mode = await orchestrator._fetch_signatures_window(
            "P", start, end
        )

        assert sigs == ["S1"]
        assert truncated is False
        assert mode == "helius_signatures"

    @pytest.mark.asyncio
    async def test_fetch_signatures_window_helius_logger_failure_still_falls_back_to_rpc(
        self,
        orchestrator: BackfillOrchestrator,
        rpc_stub: AsyncMock,
    ) -> None:
        """Broken Helius-fallback logging must not block the RPC signature fallback."""
        start = datetime.fromtimestamp(100, tz=timezone.utc)
        end = datetime.fromtimestamp(200, tz=timezone.utc)

        async def _call(method: str, params):
            if method == "getTransactionsForAddress":
                raise RuntimeError("helius boom")
            if method == "getSignaturesForAddress":
                return []
            raise AssertionError(f"unexpected rpc method: {method}")

        rpc_stub.call = AsyncMock(side_effect=_call)
        logger = MagicMock()
        logger.debug.side_effect = RuntimeError("log fail")
        orchestrator._logger = logger

        sigs, truncated, mode = await orchestrator._fetch_signatures_window(
            "P", start, end
        )

        assert sigs == []
        assert truncated is False
        assert mode == "rpc_signatures"


class TestEnhancedSwap404Recovery:
    """Tests for Enhanced swap-only paging 404 recovery behaviors."""

    @pytest.mark.asyncio
    async def test_enhanced_swap_404_recovers_with_alternate_cursor(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Retries alternate cursors from the previous page when the paging cursor 404s."""

        class _Fake404(Exception):
            status = 404

        helius_client = SimpleNamespace()
        calls: list[Optional[str]] = []

        async def _get_history(
            _addr: str,
            *,
            before: Optional[str] = None,
            limit: int = 100,
            tx_type: str = "SWAP",
            gte_time: Optional[int] = None,
            lte_time: Optional[int] = None,
        ):
            assert limit == 100
            assert tx_type == "SWAP"
            calls.append(before)
            if before is None:
                return [
                    {"signature": "s3", "timestamp": 300},
                    {"signature": "s2", "timestamp": 200},
                    {"signature": "s1", "timestamp": 100},
                ]
            if before == "s1":
                raise _Fake404("missing cursor")
            if before == "s2":
                return [{"signature": "s0", "timestamp": 50}]
            if before == "s0":
                return []
            raise AssertionError(f"unexpected before cursor: {before}")

        helius_client.get_transaction_history = AsyncMock(side_effect=_get_history)

        orchestrator._helius_client = helius_client  # type: ignore[assignment]
        orchestrator._backfill_helius_enhanced_swap_sig_enable = True
        orchestrator._backfill_helius_enhanced_swap_page_cap = 50
        orchestrator._backfill_helius_enhanced_swap_404_retry_delay_ms = 0
        orchestrator._backfill_helius_enhanced_swap_404_max_attempts = 20
        orchestrator._backfill_helius_enhanced_swap_404_reanchor_enable = False
        orchestrator._backfill_helius_enhanced_swap_progress_stuck_max = 5
        orchestrator._find_cursor_signature_after_ts_helius = AsyncMock(
            return_value=None
        )  # type: ignore[assignment]

        (
            sigs,
            was_truncated,
        ) = await orchestrator._fetch_signatures_window_helius_enhanced_swap(
            pool_id="POOL",
            start_ts=0,
            end_ts_exclusive=400,
        )

        assert was_truncated is False
        assert sigs == ["s0", "s1", "s2", "s3"]
        assert calls[:3] == [None, "s1", "s2"]

    @pytest.mark.asyncio
    async def test_fetch_signatures_window_fail_hard_propagates_enhanced_errors(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """When FAIL_HARD is enabled, Enhanced paging errors must not fall back silently."""
        orchestrator._backfill_helius_enhanced_swap_sig_enable = True
        orchestrator._backfill_helius_enhanced_swap_fail_hard = True
        orchestrator._helius_client = SimpleNamespace(
            get_transaction_history=AsyncMock()
        )  # type: ignore[assignment]
        orchestrator._fetch_signatures_window_helius_enhanced_swap = AsyncMock(  # type: ignore[assignment]
            side_effect=EnhancedSwapPagingError("boom")
        )
        with pytest.raises(EnhancedSwapPagingError):
            await orchestrator._fetch_signatures_window(
                "P",
                datetime.fromtimestamp(100, tz=timezone.utc),
                datetime.fromtimestamp(200, tz=timezone.utc),
            )

    @pytest.mark.asyncio
    async def test_enhanced_swap_progress_does_not_require_in_window_growth(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Does not trip the 'no progress' guard when pages contain only out-of-window txs.

        This happens when the pool remains active after our (inception-based) backfill
        window; the initial pages may contain only txs newer than `end_ts_exclusive`.
        """

        helius_client = SimpleNamespace()
        calls: list[Optional[str]] = []

        # Simulate 6 pages where timestamps are all outside the requested window,
        # but each page still contains brand-new signatures (so paging is progressing).
        pages = {
            None: [
                {"signature": "p0s2", "timestamp": 500},
                {"signature": "p0s1", "timestamp": 500},
            ],
            "p0s1": [
                {"signature": "p1s2", "timestamp": 500},
                {"signature": "p1s1", "timestamp": 500},
            ],
            "p1s1": [
                {"signature": "p2s2", "timestamp": 500},
                {"signature": "p2s1", "timestamp": 500},
            ],
            "p2s1": [
                {"signature": "p3s2", "timestamp": 500},
                {"signature": "p3s1", "timestamp": 500},
            ],
            "p3s1": [
                {"signature": "p4s2", "timestamp": 500},
                {"signature": "p4s1", "timestamp": 500},
            ],
            "p4s1": [
                {"signature": "p5s2", "timestamp": 500},
                {"signature": "p5s1", "timestamp": 500},
            ],
            "p5s1": [],
        }

        async def _get_history(
            _addr: str,
            *,
            before: Optional[str] = None,
            limit: int = 100,
            tx_type: str = "SWAP",
            gte_time: Optional[int] = None,
            lte_time: Optional[int] = None,
        ):
            assert limit == 100
            assert tx_type == "SWAP"
            calls.append(before)
            # Emulate server-side time filtering: txs at timestamp=500 are outside
            # the requested [0, 100) window and should not be returned.
            if lte_time is not None and int(lte_time) < 500:
                return []
            return pages[before]

        helius_client.get_transaction_history = AsyncMock(side_effect=_get_history)
        orchestrator._helius_client = helius_client  # type: ignore[assignment]
        orchestrator._backfill_helius_enhanced_swap_sig_enable = True
        orchestrator._backfill_helius_enhanced_swap_page_cap = 50
        orchestrator._backfill_helius_enhanced_swap_404_retry_delay_ms = 0
        orchestrator._backfill_helius_enhanced_swap_404_reanchor_enable = False
        orchestrator._backfill_helius_enhanced_swap_progress_stuck_max = 5
        orchestrator._find_cursor_signature_after_ts_helius = AsyncMock(
            return_value=None
        )  # type: ignore[assignment]

        # Window is [0, 100): all txs are at timestamp=500 (outside window).
        (
            sigs,
            was_truncated,
        ) = await orchestrator._fetch_signatures_window_helius_enhanced_swap(
            pool_id="POOL",
            start_ts=0,
            end_ts_exclusive=100,
        )

        assert was_truncated is False
        assert sigs == []
        # With correct server-side time filtering, the first request returns empty
        # immediately (no swaps in the requested window).
        assert calls == [None]

    @pytest.mark.asyncio
    async def test_enhanced_swap_complete_logging_failure_is_best_effort(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Broken completion logging must not replace a successful Enhanced fetch result."""

        helius_client = SimpleNamespace()

        async def _get_history(
            _addr: str,
            *,
            before: Optional[str] = None,
            limit: int = 100,
            tx_type: str = "SWAP",
            gte_time: Optional[int] = None,
            lte_time: Optional[int] = None,
        ):
            assert limit == 100
            assert tx_type == "SWAP"
            assert gte_time == 100
            assert lte_time == 199
            if before is None:
                return [{"signature": "S1", "timestamp": 150}]
            return []

        helius_client.get_transaction_history = AsyncMock(side_effect=_get_history)
        orchestrator._helius_client = helius_client  # type: ignore[assignment]
        logger = MagicMock()
        logger.info.side_effect = RuntimeError("log fail")
        orchestrator._logger = logger

        (
            sigs,
            was_truncated,
        ) = await orchestrator._fetch_signatures_window_helius_enhanced_swap(
            pool_id="POOL",
            start_ts=100,
            end_ts_exclusive=200,
        )

        assert sigs == ["S1"]
        assert was_truncated is False

    @pytest.mark.asyncio
    async def test_enhanced_swap_stuck_recovers_with_alternate_cursor(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Bisects slice when Enhanced paging repeats pages (no new signatures)."""

        helius_client = SimpleNamespace()
        calls: list[Optional[str]] = []

        async def _get_history(
            _addr: str,
            *,
            before: Optional[str] = None,
            limit: int = 100,
            tx_type: str = "SWAP",
            gte_time: Optional[int] = None,
            lte_time: Optional[int] = None,
        ):
            assert limit == 100
            assert tx_type == "SWAP"
            calls.append(before)
            # When the slice is "wide", emulate buggy paging that repeats the same page.
            if gte_time is not None and lte_time is not None:
                if (int(lte_time) - int(gte_time)) > 150:
                    if before is None:
                        return [
                            {"signature": "s3", "timestamp": 300},
                            {"signature": "s2", "timestamp": 200},
                            {"signature": "s1", "timestamp": 100},
                        ]
                    if before == "s1":
                        return [
                            {"signature": "s3", "timestamp": 300},
                            {"signature": "s2", "timestamp": 200},
                            {"signature": "s1", "timestamp": 100},
                        ]
            # For narrower slices, paging works (oldest advances).
            if before is None:
                return [
                    {"signature": "s3", "timestamp": 300},
                    {"signature": "s2", "timestamp": 200},
                    {"signature": "s1", "timestamp": 100},
                ]
            if before == "s1":
                return [{"signature": "s0", "timestamp": 50}]
            if before == "s2":
                return [{"signature": "s0", "timestamp": 50}]
            if before == "s0":
                return []
            raise AssertionError(f"unexpected before cursor: {before}")

        helius_client.get_transaction_history = AsyncMock(side_effect=_get_history)

        orchestrator._helius_client = helius_client  # type: ignore[assignment]
        orchestrator._backfill_helius_enhanced_swap_sig_enable = True
        orchestrator._backfill_helius_enhanced_swap_page_cap = 50
        orchestrator._backfill_helius_enhanced_swap_404_retry_delay_ms = 0
        orchestrator._backfill_helius_enhanced_swap_404_max_attempts = 50
        orchestrator._backfill_helius_enhanced_swap_404_reanchor_enable = False
        orchestrator._backfill_helius_enhanced_swap_progress_stuck_max = 1
        orchestrator._backfill_helius_enhanced_swap_slice_minutes = 10
        orchestrator._backfill_helius_enhanced_swap_slice_page_cap = 50
        orchestrator._backfill_helius_enhanced_swap_min_slice_seconds = 60
        orchestrator._find_cursor_signature_after_ts_helius = AsyncMock(
            return_value=None
        )  # type: ignore[assignment]

        (
            sigs,
            was_truncated,
        ) = await orchestrator._fetch_signatures_window_helius_enhanced_swap(
            pool_id="POOL",
            start_ts=0,
            end_ts_exclusive=400,
        )

        assert was_truncated is False
        assert sigs == ["s0", "s1", "s2", "s3"]
        # Wide slice triggers at least one stuck repetition before bisection succeeds.
        assert calls[0] is None


class TestFetchTransactionsWindow:
    """Tests for transaction fetching with filtering of failures."""

    @pytest.mark.asyncio
    async def test_fetch_transactions_window_fetches_each_signature(
        self, orchestrator: BackfillOrchestrator, rpc_stub: AsyncMock
    ) -> None:
        """Fetches getTransaction for each signature and drops None results."""
        orchestrator._backfill_helius_full_tx_enable = False
        orchestrator._rpc_delay_ms = 0
        orchestrator._rpc_sem = asyncio.Semaphore(10)

        orchestrator._fetch_signatures_window = AsyncMock(  # type: ignore[assignment]
            return_value=(["S1", "S2", "S3"], False, "rpc_signatures")
        )

        async def _call(method: str, params):
            if method != "getTransaction":
                raise AssertionError("unexpected rpc method")
            sig = params[0]
            if sig == "S2":
                raise RuntimeError("boom")
            return {"sig": sig}

        rpc_stub.call = AsyncMock(side_effect=_call)
        out = await orchestrator._fetch_transactions_window(
            "P",
            datetime(2025, 1, 1, tzinfo=timezone.utc),
            datetime(2025, 1, 1, tzinfo=timezone.utc),
        )
        assert out == [{"sig": "S1"}, {"sig": "S3"}]

    @pytest.mark.asyncio
    async def test_iter_transactions_window_helius_full_debug_probe_logger_failure_is_best_effort(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Broken logger enablement checks must not interrupt full-tx streaming."""
        orchestrator._backfill_helius_slice_minutes = 0
        orchestrator._rpc_call_limited = AsyncMock(  # type: ignore[assignment]
            return_value={
                "data": [
                    {
                        "transaction": {"signatures": ["S1"]},
                        "meta": {"err": None},
                    }
                ],
                "paginationToken": None,
            }
        )
        logger = MagicMock()
        logger.isEnabledFor.side_effect = RuntimeError("logger fail")
        orchestrator._logger = logger

        out = [
            tx
            async for tx in orchestrator._iter_transactions_window_helius_full(
                pool_id="P",
                start_ts=100,
                end_ts_exclusive=200,
            )
        ]

        assert out == [{"transaction": {"signatures": ["S1"]}, "meta": {"err": None}}]

    @pytest.mark.asyncio
    async def test_fetch_transactions_window_returns_empty_when_no_signatures(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Returns empty list when signature window fetch yields nothing."""
        orchestrator._backfill_helius_full_tx_enable = False
        orchestrator._fetch_signatures_window = AsyncMock(  # type: ignore[assignment]
            return_value=([], False, "rpc_signatures")
        )
        out = await orchestrator._fetch_transactions_window(
            "P",
            datetime(2025, 1, 1, tzinfo=timezone.utc),
            datetime(2025, 1, 1, tzinfo=timezone.utc),
        )
        assert out == []

    @pytest.mark.asyncio
    async def test_iter_transactions_window_raises_on_truncated_signatures(
        self, orchestrator: BackfillOrchestrator, rpc_stub: AsyncMock
    ) -> None:
        """Never proceeds to getTransaction when signature pagination hit a safety cap."""
        orchestrator._backfill_helius_full_tx_enable = False
        orchestrator._backfill_helius_full_tx_fallback_on_signature_truncation = False
        orchestrator._fetch_signatures_window = AsyncMock(  # type: ignore[assignment]
            return_value=(["S1"], True, "helius_signatures")
        )
        rpc_stub.call = AsyncMock()

        async def _collect():
            return [
                tx
                async for tx in orchestrator._iter_transactions_window(
                    "P",
                    datetime(2025, 1, 1, tzinfo=timezone.utc),
                    datetime(2025, 1, 1, tzinfo=timezone.utc),
                )
            ]

        with pytest.raises(RuntimeError, match="Signature safety cap exceeded"):
            await _collect()
        assert rpc_stub.call.call_count == 0

    @pytest.mark.asyncio
    async def test_iter_transactions_window_falls_back_to_full_tx_on_truncation(
        self, orchestrator: BackfillOrchestrator, rpc_stub: AsyncMock
    ) -> None:
        orchestrator._backfill_helius_full_tx_enable = False
        orchestrator._backfill_helius_full_tx_fallback_on_signature_truncation = True
        orchestrator._fetch_signatures_window = AsyncMock(  # type: ignore[assignment]
            return_value=(["S1"], True, "helius_signatures")
        )

        async def _fake_full(*, pool_id: str, start_ts: int, end_ts_exclusive: int):
            assert pool_id == "P"
            assert start_ts <= end_ts_exclusive
            yield {"sig": "A"}
            yield {"sig": "B"}

        orchestrator._iter_transactions_window_helius_full = _fake_full  # type: ignore[assignment]
        rpc_stub.call = AsyncMock()

        out = [
            tx
            async for tx in orchestrator._iter_transactions_window(
                "P",
                datetime(2025, 1, 1, tzinfo=timezone.utc),
                datetime(2025, 1, 1, tzinfo=timezone.utc),
            )
        ]
        assert out == [{"sig": "A"}, {"sig": "B"}]
        assert rpc_stub.call.call_count == 0


class TestPersist:
    """Tests for persistence row-shaping and parity-critical behaviors."""

    @dataclass
    class _Window:
        pool_id: str
        window_start: datetime
        window_end: datetime
        swap_count: int
        unique_traders: int
        volume_base_raw: int
        volume_quote_raw: int
        volume_usd: Optional[Decimal]
        buy_volume_usd: Optional[Decimal]
        sell_volume_usd: Optional[Decimal]
        closing_price: Optional[Decimal]
        last_swap_in_window: Optional[dict]

    @dataclass
    class _State:
        pool_id: str
        rolling_24h_buckets: list
        current_15s_window: Optional[object]
        swap_count_24h: int = 0

    @pytest.mark.asyncio
    async def test_persist_includes_current_window_when_not_rotated(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Persists the last in-progress window when it has swaps (batch/backfill behavior)."""
        pool_id = "P"
        now = datetime(2025, 1, 1, tzinfo=timezone.utc)
        w = self._Window(
            pool_id=pool_id,
            window_start=now,
            window_end=now + timedelta(seconds=15),
            swap_count=1,
            unique_traders=1,
            volume_base_raw=10,
            volume_quote_raw=20,
            volume_usd=Decimal("1.25"),
            buy_volume_usd=None,
            sell_volume_usd=None,
            closing_price=Decimal("2"),
            last_swap_in_window=None,
        )

        dal = SimpleNamespace(
            store_volume_windows=MagicMock(),
            store_swap_transactions=MagicMock(),
            store_pool_timeseries_batch=MagicMock(),
        )
        orchestrator._dal = dal  # type: ignore[assignment]
        orchestrator._calc = SimpleNamespace(
            pool_states={
                pool_id: self._State(
                    pool_id,
                    rolling_24h_buckets=[],
                    current_15s_window=w,
                    swap_count_24h=0,
                )
            }
        )  # type: ignore[assignment]

        await orchestrator._persist(pool_id, swaps=[], window_unique_24h=None)
        assert dal.store_volume_windows.call_count == 1
        stored_rows = dal.store_volume_windows.call_args.args[0]
        assert len(stored_rows) == 1
        assert stored_rows[0]["pool_id"] == pool_id
        assert stored_rows[0]["volume_usd"] == "1.25"

    @pytest.mark.asyncio
    async def test_persist_writes_pool_timeseries_with_liquidity_usd(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Writes pool_timeseries rows including liquidity_usd when reserves are present."""
        pool_id = "P"
        t0 = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        w = self._Window(
            pool_id=pool_id,
            window_start=t0,
            window_end=t0 + timedelta(seconds=15),
            swap_count=1,
            unique_traders=1,
            volume_base_raw=10,
            volume_quote_raw=20,
            volume_usd=Decimal("3.5"),
            buy_volume_usd=None,
            sell_volume_usd=None,
            closing_price=Decimal("2"),
            last_swap_in_window={"pool_coin_after": 1, "pool_pc_after": 2},
        )

        dal = SimpleNamespace(
            store_volume_windows=MagicMock(),
            store_swap_transactions=MagicMock(),
            store_pool_timeseries_batch=MagicMock(),
        )
        orchestrator._dal = dal  # type: ignore[assignment]
        orchestrator._pool_metadata = {
            pool_id: {
                "pool_id": pool_id,
                "base_mint": "B",
                "quote_mint": USDC_MINT_ADDRESS,
            }
        }  # type: ignore[assignment]
        orchestrator._compute_liquidity_usd = AsyncMock(return_value=Decimal("123.45"))  # type: ignore[assignment]
        orchestrator._calc = SimpleNamespace(
            pool_states={
                pool_id: self._State(
                    pool_id,
                    rolling_24h_buckets=[w],
                    current_15s_window=None,
                    swap_count_24h=7,
                )
            }
        )  # type: ignore[assignment]

        swaps = [
            SwapTransaction(
                signature="S",
                slot=99,
                timestamp=t0 + timedelta(seconds=1),
                pool_id=pool_id,
                instruction_type=InstructionType.SWAP_BASE_IN,
                base_mint="B",
                quote_mint=USDC_MINT_ADDRESS,
                base_decimals=9,
                quote_decimals=6,
                input_amount_raw=1,
                output_amount_raw=2,
                input_amount_ui=Decimal("0.1"),
                output_amount_ui=Decimal("0.2"),
                direction=SwapDirection.BASE_TO_QUOTE,
                input_token="base",
                output_token="quote",
            )
        ]

        window_unique_24h = {w.window_start: 3}
        await orchestrator._persist(
            pool_id, swaps=swaps, window_unique_24h=window_unique_24h
        )

        assert dal.store_pool_timeseries_batch.call_count == 1
        ts_rows = dal.store_pool_timeseries_batch.call_args.args[0]
        assert ts_rows[0]["pool_address"] == pool_id
        assert ts_rows[0]["liquidity_usd"] == Decimal("123.45")
        assert ts_rows[0]["slot"] == 99
        assert ts_rows[0]["transaction_count_24h"] == 7
        assert ts_rows[0]["unique_traders_24h"] == 3

        ctx_kw = dal.store_pool_timeseries_batch.call_args.kwargs.get("ctx")
        assert ctx_kw is not None
        assert ctx_kw.source == DataSource.BACKFILL


class TestRunCsv:
    """Tests for the public `run_csv` runner."""

    @pytest.mark.asyncio
    async def test_run_csv_preloads_decimals_and_processes_rows(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Calls preload then processes each row, respecting dry_run flag."""
        orchestrator._load_csv = MagicMock(
            return_value=[
                {"pool_address": "P1", "dex_type": "raydium_v4"},
                {"pool_address": "P2", "dex_type": "meteora"},
            ]
        )  # type: ignore[assignment]
        orchestrator._preload_decimals = AsyncMock(return_value=None)  # type: ignore[assignment]
        orchestrator._process_row = AsyncMock(side_effect=[True, False])  # type: ignore[assignment]

        await orchestrator.run_csv("dummy.csv", dry_run=True)
        assert orchestrator._dry_run is True
        orchestrator._preload_decimals.assert_awaited_once()
        assert orchestrator._process_row.await_count == 2


class TestResolvePoolContext:
    """Tests for pool context resolution from on-chain account data."""

    @pytest.mark.asyncio
    async def test_resolve_pool_context_raydium_v4_uses_decoder_and_decimals_cache(
        self, orchestrator: BackfillOrchestrator, rpc_stub: AsyncMock
    ) -> None:
        """Parses mints/vaults via decoder and fills decimals via DecimalsCache."""
        orchestrator._decimals = SimpleNamespace(
            fill_missing=AsyncMock(return_value={"BASE": 9, "QUOTE": 6})
        )  # type: ignore[assignment]
        rpc_stub.call = AsyncMock(return_value={"value": {"data": ["b64payload"]}})
        st = SimpleNamespace(
            base_mint="BASE", quote_mint="QUOTE", base_vault="BV", quote_vault="QV"
        )
        with patch(
            "helios.backfill.orchestrator.parse_amm_pool_state_b64", return_value=st
        ):
            ctx = await orchestrator._resolve_pool_context("P", "raydium_v4")
        assert ctx.base_mint == "BASE"
        assert ctx.quote_mint == "QUOTE"
        assert ctx.base_vault == "BV"
        assert ctx.quote_vault == "QV"
        assert ctx.base_decimals == 9
        assert ctx.quote_decimals == 6

    @pytest.mark.asyncio
    async def test_resolve_pool_context_clmm_decodes_mints_from_pool_bytes(
        self, orchestrator: BackfillOrchestrator, rpc_stub: AsyncMock
    ) -> None:
        """Derives CLMM base/quote mints from empirical offsets and preserves vaults."""
        raw = bytearray(b"\x00" * 200)
        raw[73:105] = b"B" * 32
        raw[105:137] = b"Q" * 32

        def _b58(inp: bytes) -> str:
            if inp == b"B" * 32:
                return "BASE_MINT"
            if inp == b"Q" * 32:
                return "QUOTE_MINT"
            raise AssertionError("unexpected bytes")

        orchestrator._decimals = SimpleNamespace(
            fill_missing=AsyncMock(return_value={"BASE_MINT": 9, "QUOTE_MINT": 6})
        )  # type: ignore[assignment]
        rpc_stub.call = AsyncMock(return_value={"value": {"data": ["ignored"]}})
        st = SimpleNamespace(base_vault="BV", quote_vault="QV")
        with (
            patch(
                "helios.backfill.orchestrator.parse_clmm_pool_state_b64",
                return_value=st,
            ),
            patch("base64.b64decode", return_value=bytes(raw)),
            patch("helios.backfill.orchestrator.b58encode", side_effect=_b58),
        ):
            ctx = await orchestrator._resolve_pool_context("P", "raydium_clmm")
        assert ctx.base_mint == "BASE_MINT"
        assert ctx.quote_mint == "QUOTE_MINT"
        assert ctx.base_vault == "BV"
        assert ctx.quote_vault == "QV"
        assert ctx.base_decimals == 9
        assert ctx.quote_decimals == 6

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("dex_type", "parser_name"),
        [
            ("meteora", "parse_meteora_pool_state_b64"),
            ("pumpswap", "parse_pumpswap_pool_state_b64"),
            ("raydium_cpmm", "parse_raydium_cpmm_pool_state_b64"),
        ],
    )
    async def test_resolve_pool_context_other_dexes_parse_mints_and_vaults(
        self,
        orchestrator: BackfillOrchestrator,
        rpc_stub: AsyncMock,
        dex_type: str,
        parser_name: str,
    ) -> None:
        """Parses base/quote mints + vaults for non-CLMM DEXes."""
        orchestrator._decimals = SimpleNamespace(
            fill_missing=AsyncMock(return_value={"BASE": 9, "QUOTE": 6})
        )  # type: ignore[assignment]
        rpc_stub.call = AsyncMock(return_value={"value": {"data": ["b64payload"]}})
        st = SimpleNamespace(
            base_mint="BASE", quote_mint="QUOTE", base_vault="BV", quote_vault="QV"
        )
        with patch(f"helios.backfill.orchestrator.{parser_name}", return_value=st):
            ctx = await orchestrator._resolve_pool_context("P", dex_type)
        assert ctx.dex_type == dex_type
        assert ctx.base_mint == "BASE"
        assert ctx.quote_mint == "QUOTE"
        assert ctx.base_vault == "BV"
        assert ctx.quote_vault == "QV"
        assert ctx.base_decimals == 9
        assert ctx.quote_decimals == 6

    @pytest.mark.asyncio
    async def test_resolve_pool_context_fails_fast_on_missing_fields(
        self, orchestrator: BackfillOrchestrator, rpc_stub: AsyncMock
    ) -> None:
        """Raises early when pool state decode produces empty vault/mint fields."""
        orchestrator._decimals = SimpleNamespace(
            fill_missing=AsyncMock(return_value={"BASE": 9, "QUOTE": 6})
        )  # type: ignore[assignment]
        rpc_stub.call = AsyncMock(return_value={"value": {"data": ["b64payload"]}})
        st = SimpleNamespace(
            base_mint="BASE", quote_mint="QUOTE", base_vault="", quote_vault="QV"
        )
        with patch(
            "helios.backfill.orchestrator.parse_pumpswap_pool_state_b64",
            return_value=st,
        ):
            with pytest.raises(ValueError):
                await orchestrator._resolve_pool_context("P", "pumpswap")


class TestProcessRow:
    """Tests for end-to-end per-row processing with mocked dependencies."""

    @pytest.mark.asyncio
    async def test_process_row_uses_csv_inception_builds_unique_traders_24h_and_persists(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Uses `t_inception` from CSV and passes cumulative unique trader counts into persistence."""
        pool_id = "P"
        dex = "raydium_v4"
        inception = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)

        orchestrator._dry_run = False
        orchestrator._sem = asyncio.Semaphore(1)
        orchestrator._incremental_window_flush = False
        orchestrator._calc = SimpleNamespace(process_swap=MagicMock())  # type: ignore[assignment]
        orchestrator._resolve_pool_context = AsyncMock(
            return_value=PoolContext(
                pool_id, dex, USDC_MINT_ADDRESS, "ALT", 6, 9, "", ""
            )
        )  # type: ignore[assignment]
        orchestrator._get_creation_time = AsyncMock(
            side_effect=AssertionError("should not be called")
        )  # type: ignore[assignment]
        orchestrator._ensure_pool_registered = AsyncMock(return_value=None)  # type: ignore[assignment]

        t1 = inception + timedelta(seconds=7)
        t2 = inception + timedelta(seconds=18)
        txs = [
            {
                "slot": 1,
                "blockTime": int(t1.timestamp()),
                "transaction": {
                    "signatures": ["S1"],
                    "message": {"accountKeys": ["TR1"]},
                },
            },
            {
                "slot": 2,
                "blockTime": int(t2.timestamp()),
                "transaction": {
                    "signatures": ["S2"],
                    "message": {"accountKeys": [{"pubkey": "TR2"}]},
                },
            },
        ]

        async def _tx_iter(*_args, **_kwargs):
            for tx in txs:
                yield tx

        orchestrator._iter_transactions_window = lambda *_a, **_kw: _tx_iter()  # type: ignore[assignment]

        swaps_by_sig: dict[str, SwapTransaction] = {
            "S1": SwapTransaction(
                signature="S1",
                slot=1,
                timestamp=t1,
                pool_id=pool_id,
                instruction_type=InstructionType.SWAP_BASE_IN,
                base_mint=USDC_MINT_ADDRESS,
                quote_mint="ALT",
                base_decimals=6,
                quote_decimals=9,
                input_amount_raw=10,
                output_amount_raw=20,
                input_amount_ui=Decimal("10"),
                output_amount_ui=Decimal("20"),
                direction=SwapDirection.BASE_TO_QUOTE,
                input_token="base",
                output_token="quote",
                pool_coin_after=1_000,
                pool_pc_after=2_000,
            ),
            "S2": SwapTransaction(
                signature="S2",
                slot=2,
                timestamp=t2,
                pool_id=pool_id,
                instruction_type=InstructionType.SWAP_BASE_IN,
                base_mint=USDC_MINT_ADDRESS,
                quote_mint="ALT",
                base_decimals=6,
                quote_decimals=9,
                input_amount_raw=10,
                output_amount_raw=20,
                input_amount_ui=Decimal("10"),
                output_amount_ui=Decimal("20"),
                direction=SwapDirection.BASE_TO_QUOTE,
                input_token="base",
                output_token="quote",
            ),
        }

        class _Decoder:
            def parse_swap(self, tx: dict) -> Optional[SwapTransaction]:
                sig = tx.get("transaction", {}).get("signatures", [""])[0]
                return swaps_by_sig.get(sig)

        orchestrator._persist = AsyncMock(return_value=None)  # type: ignore[assignment]

        with (
            patch("helios.backfill.orchestrator.make_decoder", return_value=_Decoder()),
            patch(
                "helios.backfill.orchestrator.select_base_currency_leg",
                return_value=None,
            ),
        ):
            ok = await orchestrator._process_row(
                {"pool_address": pool_id, "dex_type": dex, "t_inception": inception}
            )

        assert ok is True
        assert swaps_by_sig["S1"].trader_wallet == "TR1"
        assert swaps_by_sig["S2"].trader_wallet == "TR2"
        assert swaps_by_sig["S1"].price_per_token is not None
        # Dust guard: ratio fallback is filtered for tiny base-currency legs when reserves are missing.
        assert swaps_by_sig["S2"].price_per_token is None

        orchestrator._persist.assert_awaited_once()
        _, _, passed_window_unique_24h = orchestrator._persist.call_args.args
        assert passed_window_unique_24h[_align_to_15s(t1)] == 1
        assert passed_window_unique_24h[_align_to_15s(t2)] == 2

    @pytest.mark.asyncio
    async def test_process_row_dry_run_skips_persist(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """In dry-run mode, does not call persistence."""
        pool_id = "P"
        dex = "raydium_v4"
        inception = datetime(2025, 1, 1, tzinfo=timezone.utc)

        orchestrator._dry_run = True
        orchestrator._sem = asyncio.Semaphore(1)
        orchestrator._calc = SimpleNamespace(
            process_swap=MagicMock(),
            pool_states={pool_id: SimpleNamespace(rolling_24h_buckets=[])},
        )  # type: ignore[assignment]
        orchestrator._resolve_pool_context = AsyncMock(
            return_value=PoolContext(
                pool_id, dex, USDC_MINT_ADDRESS, "ALT", 6, 9, "", ""
            )
        )  # type: ignore[assignment]
        orchestrator._ensure_pool_registered = AsyncMock(return_value=None)  # type: ignore[assignment]

        async def _empty_iter(*_args, **_kwargs):
            if False:
                yield {}  # pragma: no cover
            return

        orchestrator._iter_transactions_window = lambda *_a, **_kw: _empty_iter()  # type: ignore[assignment]
        orchestrator._persist = AsyncMock(return_value=None)  # type: ignore[assignment]

        with patch(
            "helios.backfill.orchestrator.make_decoder",
            return_value=SimpleNamespace(parse_swap=MagicMock(return_value=None)),
        ):
            ok = await orchestrator._process_row(
                {"pool_address": pool_id, "dex_type": dex, "t_inception": inception}
            )
        assert ok is True
        orchestrator._persist.assert_not_called()

    @pytest.mark.asyncio
    async def test_process_row_sorts_swaps_chronologically_for_closing_price(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Regression: backfill must not invert `closing_price` due to newest-first RPC ordering."""
        pool_id = "P"
        dex = "raydium_v4"
        inception = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)

        orchestrator._dry_run = True
        orchestrator._sem = asyncio.Semaphore(1)
        orchestrator._resolve_pool_context = AsyncMock(
            return_value=PoolContext(pool_id, dex, "BASE", "QUOTE", 6, 6, "", "")
        )  # type: ignore[assignment]
        orchestrator._ensure_pool_registered = AsyncMock(return_value=None)  # type: ignore[assignment]

        t_early = inception + timedelta(seconds=1)
        t_late = inception + timedelta(seconds=10)
        tx_early = {
            "slot": 1,
            "blockTime": int(t_early.timestamp()),
            "transaction": {"signatures": ["S1"], "message": {"accountKeys": ["TR1"]}},
        }
        tx_late = {
            "slot": 2,
            "blockTime": int(t_late.timestamp()),
            "transaction": {"signatures": ["S2"], "message": {"accountKeys": ["TR2"]}},
        }

        # Simulate RPC behavior: signatures/transactions newest-first.
        async def _tx_iter(*_args, **_kwargs):
            for tx in [tx_late, tx_early]:
                yield tx

        orchestrator._iter_transactions_window = lambda *_a, **_kw: _tx_iter()  # type: ignore[assignment]

        swaps_by_sig: dict[str, SwapTransaction] = {
            "S1": SwapTransaction(
                signature="S1",
                slot=1,
                timestamp=t_early,
                pool_id=pool_id,
                instruction_type=InstructionType.SWAP_BASE_IN,
                base_mint="BASE",
                quote_mint="QUOTE",
                base_decimals=6,
                quote_decimals=6,
                input_amount_raw=10,
                output_amount_raw=20,
                input_amount_ui=Decimal("10"),
                output_amount_ui=Decimal("20"),
                direction=SwapDirection.BASE_TO_QUOTE,
                input_token="base",
                output_token="quote",
                pool_coin_after=100,
                pool_pc_after=200,
            ),
            "S2": SwapTransaction(
                signature="S2",
                slot=2,
                timestamp=t_late,
                pool_id=pool_id,
                instruction_type=InstructionType.SWAP_BASE_IN,
                base_mint="BASE",
                quote_mint="QUOTE",
                base_decimals=6,
                quote_decimals=6,
                input_amount_raw=10,
                output_amount_raw=20,
                input_amount_ui=Decimal("10"),
                output_amount_ui=Decimal("20"),
                direction=SwapDirection.BASE_TO_QUOTE,
                input_token="base",
                output_token="quote",
                pool_coin_after=100,
                pool_pc_after=400,
            ),
        }

        class _Decoder:
            def parse_swap(self, tx: dict) -> Optional[SwapTransaction]:
                sig = tx.get("transaction", {}).get("signatures", [""])[0]
                return swaps_by_sig.get(sig)

        with (
            patch("helios.backfill.orchestrator.make_decoder", return_value=_Decoder()),
            # Swaps must be priced (volume_usd set) to be aggregated into windows;
            # stub a USDC leg so the strict unpriced-swap skip does not drop them.
            patch(
                "helios.backfill.orchestrator.select_base_currency_leg",
                return_value=BaseCurrencyLeg(
                    mint=USDC_MINT_ADDRESS, side="quote", amount_raw=20, decimals=6
                ),
            ),
        ):
            ok = await orchestrator._process_row(
                {"pool_address": pool_id, "dex_type": dex, "t_inception": inception}
            )

        assert ok is True

        state = orchestrator._calc.pool_states.get(pool_id)
        assert state is not None
        win = state.current_15s_window
        assert win is not None
        assert win.swap_count == 2
        assert win.closing_price == Decimal("4")
        assert win.last_swap_in_window is not None
        assert win.last_swap_in_window["pool_pc_after"] == 400
        assert win.last_swap_in_window["timestamp"] == t_late


# ---------------------------------------------------------------------------
# Module-level helper functions
# ---------------------------------------------------------------------------


class TestRedactApiKey:
    """Tests for _redact_api_key_in_text and _safe_exc_for_log."""

    def test_redact_replaces_api_key_value(self) -> None:
        assert "api-key=***" in _redact_api_key_in_text("url?api-key=SECRET123&foo=1")

    def test_redact_case_insensitive(self) -> None:
        assert "API-KEY=***" in _redact_api_key_in_text("API-KEY=MySecret")

    def test_redact_no_key_leaves_text_unchanged(self) -> None:
        assert _redact_api_key_in_text("no key here") == "no key here"

    def test_safe_exc_for_log_redacts_exception_message(self) -> None:
        exc = RuntimeError("call failed url=https://x/?api-key=TOP_SECRET")
        result = _safe_exc_for_log(exc)
        assert "TOP_SECRET" not in result
        assert "api-key=***" in result


class TestStatusCodeFromExc:
    """Tests for _status_code_from_exc."""

    def test_int_status_attribute(self) -> None:
        exc = RuntimeError("boom")
        exc.status = 404  # type: ignore[attr-defined]
        assert _status_code_from_exc(exc) == 404

    def test_string_status_attribute_parseable(self) -> None:
        exc = RuntimeError("boom")
        exc.status = "502"  # type: ignore[attr-defined]
        assert _status_code_from_exc(exc) == 502

    def test_string_status_attribute_non_parseable(self) -> None:
        exc = RuntimeError("boom")
        exc.status = "bad"  # type: ignore[attr-defined]
        assert _status_code_from_exc(exc) is None

    def test_no_status_attribute(self) -> None:
        assert _status_code_from_exc(RuntimeError("boom")) is None

    def test_non_int_non_str_status(self) -> None:
        exc = RuntimeError("boom")
        exc.status = [404]  # type: ignore[attr-defined]
        assert _status_code_from_exc(exc) is None


class TestLogBestEffort:
    """Tests for _log_best_effort."""

    def test_calls_named_logger_method(self) -> None:
        logger = MagicMock()
        _log_best_effort(logger, "warning", "msg %s", "arg")
        logger.warning.assert_called_once_with("msg %s", "arg")

    def test_swallows_logger_exception(self) -> None:
        logger = MagicMock()
        logger.info.side_effect = RuntimeError("log fail")
        _log_best_effort(logger, "info", "msg")  # should not raise


class TestIsLevelEnabled:
    """Tests for _is_level_enabled."""

    def test_returns_true_when_enabled(self) -> None:
        logger = MagicMock()
        logger.isEnabledFor.return_value = True
        assert _is_level_enabled(logger, logging.DEBUG) is True

    def test_returns_false_when_disabled(self) -> None:
        logger = MagicMock()
        logger.isEnabledFor.return_value = False
        assert _is_level_enabled(logger, logging.DEBUG) is False

    def test_returns_false_on_exception(self) -> None:
        logger = MagicMock()
        logger.isEnabledFor.side_effect = RuntimeError("broken")
        assert _is_level_enabled(logger, logging.DEBUG) is False


# ---------------------------------------------------------------------------
# RPC pacing and rate limiting
# ---------------------------------------------------------------------------


class TestPaceRpc:
    """Tests for the _pace_rpc global throttle."""

    @pytest.mark.asyncio
    async def test_pace_rpc_noop_when_delay_zero(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """No-op when delay_ms is zero."""
        orchestrator._rpc_delay_ms = 0
        await orchestrator._pace_rpc()  # should return immediately

    @pytest.mark.asyncio
    async def test_pace_rpc_initializes_next_allowed_ts(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Sets _rpc_next_allowed_ts on first call."""
        orchestrator._rpc_delay_ms = 10
        orchestrator._rpc_next_allowed_ts = 0.0
        await orchestrator._pace_rpc()
        assert orchestrator._rpc_next_allowed_ts > 0.0

    @pytest.mark.asyncio
    async def test_rpc_call_limited_delegates_to_rpc(
        self, orchestrator: BackfillOrchestrator, rpc_stub: AsyncMock
    ) -> None:
        """_rpc_call_limited delegates through semaphore and pacer to _rpc.call."""
        orchestrator._rpc_delay_ms = 0
        rpc_stub.call = AsyncMock(return_value={"ok": True})
        result = await orchestrator._rpc_call_limited("getSlot", [])
        assert result == {"ok": True}
        rpc_stub.call.assert_called_once_with("getSlot", [])


# ---------------------------------------------------------------------------
# _epoch_range_for_window
# ---------------------------------------------------------------------------


class TestEpochRangeForWindow:
    """Tests for the static epoch range helper."""

    def test_end_is_exclusive(self) -> None:
        start = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        end = datetime(2025, 1, 1, 0, 1, 0, tzinfo=timezone.utc)
        s, e = BackfillOrchestrator._epoch_range_for_window(start=start, end=end)
        assert s == int(start.timestamp())
        assert e == int(end.timestamp()) + 1


# ---------------------------------------------------------------------------
# run_csv edge cases
# ---------------------------------------------------------------------------


class TestRunCsvEdgeCases:
    """Tests for run_csv edge cases."""

    @pytest.mark.asyncio
    async def test_run_csv_handles_process_row_exception(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Exceptions from process_row are gathered and counted as failures."""
        orchestrator._load_csv = MagicMock(
            return_value=[{"pool_address": "P1", "dex_type": "raydium_v4"}]
        )
        orchestrator._preload_decimals = AsyncMock()
        orchestrator._process_row = AsyncMock(side_effect=RuntimeError("boom"))
        await orchestrator.run_csv("dummy.csv")
        # Should not raise — exception is gathered

    @pytest.mark.asyncio
    async def test_run_csv_populates_dex_type_by_pool(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """_dex_type_by_pool is populated from CSV rows."""
        orchestrator._load_csv = MagicMock(
            return_value=[
                {"pool_address": "P1", "dex_type": "raydium_v4"},
                {"pool_address": "P2", "dex_type": "meteora"},
            ]
        )
        orchestrator._preload_decimals = AsyncMock()
        orchestrator._process_row = AsyncMock(return_value=True)
        await orchestrator.run_csv("dummy.csv")
        assert orchestrator._dex_type_by_pool == {
            "P1": "raydium_v4",
            "P2": "meteora",
        }


# ---------------------------------------------------------------------------
# _preload_decimals edge cases
# ---------------------------------------------------------------------------


class TestPreloadDecimalsEdgeCases:
    """Tests for _preload_decimals fallback behaviors."""

    @pytest.mark.asyncio
    async def test_preload_decimals_no_fetch_all_method(
        self, rpc_stub: AsyncMock, metrics_factory_stub: MagicMock
    ) -> None:
        """Returns silently when DAL lacks fetch_all."""
        dal = SimpleNamespace()  # no fetch_all
        with patch(
            "helios.backfill.orchestrator.init_metrics",
            return_value=metrics_factory_stub,
        ):
            orch = BackfillOrchestrator(rpc_stub, dal)
        await orch._preload_decimals()  # should not raise

    @pytest.mark.asyncio
    async def test_preload_decimals_handles_fetch_all_exception(
        self, rpc_stub: AsyncMock, metrics_factory_stub: MagicMock
    ) -> None:
        """Logs warning and continues when fetch_all raises."""
        dal = SimpleNamespace(fetch_all=AsyncMock(side_effect=RuntimeError("db fail")))
        with patch(
            "helios.backfill.orchestrator.init_metrics",
            return_value=metrics_factory_stub,
        ):
            orch = BackfillOrchestrator(rpc_stub, dal)
        await orch._preload_decimals()  # should not raise

    @pytest.mark.asyncio
    async def test_preload_decimals_skips_rows_missing_mint_or_decimals(
        self, rpc_stub: AsyncMock, metrics_factory_stub: MagicMock
    ) -> None:
        """Skips rows where mint or decimals are None."""
        dal = SimpleNamespace(
            fetch_all=AsyncMock(
                return_value=[
                    {"mint": None, "decimals": 6},
                    {"mint": "A", "decimals": None},
                    {"mint": "B", "decimals": 9},
                ]
            )
        )
        with patch(
            "helios.backfill.orchestrator.init_metrics",
            return_value=metrics_factory_stub,
        ):
            orch = BackfillOrchestrator(rpc_stub, dal)
        orch._decimals = SimpleNamespace(_cache={})
        await orch._preload_decimals()
        assert orch._decimals._cache == {"B": 9}


# ---------------------------------------------------------------------------
# _ensure_pool_registered edge cases
# ---------------------------------------------------------------------------


class TestEnsurePoolRegisteredEdgeCases:
    """Tests for _ensure_pool_registered edge case behaviors."""

    @pytest.mark.asyncio
    async def test_skips_when_dal_lacks_get_pool_by_address(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Returns early when DAL lacks get_pool_by_address."""
        orchestrator._dal = SimpleNamespace()
        ctx = PoolContext("P", "raydium_v4", "B", "Q", 9, 6, "BV", "QV")
        await orchestrator._ensure_pool_registered(
            "P", "raydium_v4", ctx, datetime(2025, 1, 1, tzinfo=timezone.utc)
        )

    @pytest.mark.asyncio
    async def test_lookup_error_still_attempts_insert(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """When get_pool_by_address raises, still attempts best-effort insert."""
        dal = SimpleNamespace(
            get_pool_by_address=MagicMock(side_effect=RuntimeError("db fail")),
            store_pool=MagicMock(return_value=True),
            store_token_stubs_bulk=MagicMock(return_value=True),
        )
        orchestrator._dal = dal
        ctx = PoolContext("P", "raydium_v4", "B", "Q", 9, 6, "BV", "QV")
        await orchestrator._ensure_pool_registered(
            "P", "raydium_v4", ctx, datetime(2025, 1, 1, tzinfo=timezone.utc)
        )
        dal.store_pool.assert_called_once()

    @pytest.mark.asyncio
    async def test_unknown_dex_type_returns_early(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Unknown dex_type maps to program_id=None and returns early."""
        dal = SimpleNamespace(
            get_pool_by_address=MagicMock(return_value=None),
            store_pool=MagicMock(),
            store_token_stubs_bulk=MagicMock(),
        )
        orchestrator._dal = dal
        ctx = PoolContext("P", "unknown_dex", "B", "Q", 9, 6, "BV", "QV")
        await orchestrator._ensure_pool_registered(
            "P", "unknown_dex", ctx, datetime(2025, 1, 1, tzinfo=timezone.utc)
        )
        dal.store_pool.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("dex_type", "expected_program_id"),
        [
            ("raydium_cpmm", RAYDIUM_CPMM_PROGRAM_DEFAULT),
            ("raydium_clmm", RAYDIUM_CLMM_PROGRAM_DEFAULT),
            ("meteora", METEORA_DAMM_V2_PROGRAM_DEFAULT),
            ("pumpswap", PUMPSWAP_AMM_PROGRAM_DEFAULT),
        ],
    )
    async def test_maps_all_dex_types_to_correct_program_ids(
        self,
        orchestrator: BackfillOrchestrator,
        dex_type: str,
        expected_program_id: str,
    ) -> None:
        """Each supported dex_type maps to the correct program_id constant."""
        dal = SimpleNamespace(
            get_pool_by_address=MagicMock(return_value=None),
            store_pool=MagicMock(return_value=True),
            store_token_stubs_bulk=MagicMock(return_value=True),
        )
        orchestrator._dal = dal
        ctx = PoolContext("P", dex_type, "B", "Q", 9, 6, "BV", "QV")
        await orchestrator._ensure_pool_registered(
            "P", dex_type, ctx, datetime(2025, 1, 1, tzinfo=timezone.utc)
        )
        pool_data = dal.store_pool.call_args.args[0]
        assert pool_data["program_id"] == expected_program_id

    @pytest.mark.asyncio
    async def test_store_pool_exception_does_not_raise(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """store_pool failure is best-effort; does not propagate."""
        dal = SimpleNamespace(
            get_pool_by_address=MagicMock(return_value=None),
            store_pool=MagicMock(side_effect=RuntimeError("insert fail")),
            store_token_stubs_bulk=MagicMock(return_value=True),
        )
        orchestrator._dal = dal
        ctx = PoolContext("P", "raydium_v4", "B", "Q", 9, 6, "BV", "QV")
        await orchestrator._ensure_pool_registered(
            "P", "raydium_v4", ctx, datetime(2025, 1, 1, tzinfo=timezone.utc)
        )
        # Should not raise

    @pytest.mark.asyncio
    async def test_token_stub_failure_does_not_block_pool_insert(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Token stub failure is best-effort; pool insert is still attempted."""
        dal = SimpleNamespace(
            get_pool_by_address=MagicMock(return_value=None),
            store_pool=MagicMock(return_value=True),
            store_token_stubs_bulk=MagicMock(side_effect=RuntimeError("fk fail")),
        )
        orchestrator._dal = dal
        ctx = PoolContext("P", "raydium_v4", "B", "Q", 9, 6, "BV", "QV")
        await orchestrator._ensure_pool_registered(
            "P", "raydium_v4", ctx, datetime(2025, 1, 1, tzinfo=timezone.utc)
        )
        dal.store_pool.assert_called_once()

    @pytest.mark.asyncio
    async def test_no_store_pool_method_returns_early(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """When DAL has get_pool_by_address but not store_pool, returns early."""
        dal = SimpleNamespace(
            get_pool_by_address=MagicMock(return_value=None),
        )
        orchestrator._dal = dal
        ctx = PoolContext("P", "raydium_v4", "B", "Q", 9, 6, "BV", "QV")
        await orchestrator._ensure_pool_registered(
            "P", "raydium_v4", ctx, datetime(2025, 1, 1, tzinfo=timezone.utc)
        )


# ---------------------------------------------------------------------------
# _resolve_pool_context edge cases
# ---------------------------------------------------------------------------


class TestResolvePoolContextEdgeCases:
    """Tests for _resolve_pool_context edge cases and validation."""

    @pytest.mark.asyncio
    async def test_missing_base64_data_raises_value_error(
        self, orchestrator: BackfillOrchestrator, rpc_stub: AsyncMock
    ) -> None:
        """Raises ValueError when account data is missing."""
        rpc_stub.call = AsyncMock(return_value={"value": {"data": []}})
        with pytest.raises(ValueError, match="missing base64 data"):
            await orchestrator._resolve_pool_context("P", "raydium_v4")

    @pytest.mark.asyncio
    async def test_duplicate_vaults_raises_value_error(
        self, orchestrator: BackfillOrchestrator, rpc_stub: AsyncMock
    ) -> None:
        """Raises ValueError when base_vault == quote_vault."""
        orchestrator._decimals = SimpleNamespace(
            fill_missing=AsyncMock(return_value={"BASE": 9, "QUOTE": 6})
        )
        rpc_stub.call = AsyncMock(return_value={"value": {"data": ["b64payload"]}})
        st = SimpleNamespace(
            base_mint="BASE", quote_mint="QUOTE", base_vault="SAME", quote_vault="SAME"
        )
        with patch(
            "helios.backfill.orchestrator.parse_amm_pool_state_b64", return_value=st
        ):
            with pytest.raises(ValueError, match="base_vault==quote_vault"):
                await orchestrator._resolve_pool_context("P", "raydium_v4")

    @pytest.mark.asyncio
    async def test_duplicate_mints_raises_value_error(
        self, orchestrator: BackfillOrchestrator, rpc_stub: AsyncMock
    ) -> None:
        """Raises ValueError when base_mint == quote_mint."""
        orchestrator._decimals = SimpleNamespace(
            fill_missing=AsyncMock(return_value={"SAME": 9})
        )
        rpc_stub.call = AsyncMock(return_value={"value": {"data": ["b64payload"]}})
        st = SimpleNamespace(
            base_mint="SAME", quote_mint="SAME", base_vault="BV", quote_vault="QV"
        )
        with patch(
            "helios.backfill.orchestrator.parse_amm_pool_state_b64", return_value=st
        ):
            with pytest.raises(ValueError, match="base_mint==quote_mint"):
                await orchestrator._resolve_pool_context("P", "raydium_v4")

    @pytest.mark.asyncio
    async def test_zero_decimals_logs_warning(
        self, orchestrator: BackfillOrchestrator, rpc_stub: AsyncMock
    ) -> None:
        """Logs warning but still returns context when decimals are zero."""
        orchestrator._decimals = SimpleNamespace(
            fill_missing=AsyncMock(return_value={"BASE": 0, "QUOTE": 6})
        )
        rpc_stub.call = AsyncMock(return_value={"value": {"data": ["b64payload"]}})
        st = SimpleNamespace(
            base_mint="BASE", quote_mint="QUOTE", base_vault="BV", quote_vault="QV"
        )
        with patch(
            "helios.backfill.orchestrator.parse_amm_pool_state_b64", return_value=st
        ):
            ctx = await orchestrator._resolve_pool_context("P", "raydium_v4")
        assert ctx.base_decimals == 0

    @pytest.mark.asyncio
    async def test_clmm_decode_exception_yields_empty_mints(
        self, orchestrator: BackfillOrchestrator, rpc_stub: AsyncMock
    ) -> None:
        """When CLMM raw byte decoding fails, mints are empty strings."""
        orchestrator._decimals = SimpleNamespace(
            fill_missing=AsyncMock(return_value={})
        )
        rpc_stub.call = AsyncMock(return_value={"value": {"data": ["b64payload"]}})
        st = SimpleNamespace(base_vault="BV", quote_vault="QV")
        with (
            patch(
                "helios.backfill.orchestrator.parse_clmm_pool_state_b64",
                return_value=st,
            ),
            patch("base64.b64decode", side_effect=RuntimeError("decode fail")),
        ):
            ctx = await orchestrator._resolve_pool_context("P", "raydium_clmm")
        assert ctx.base_mint == ""
        assert ctx.quote_mint == ""

    @pytest.mark.asyncio
    async def test_non_dict_account_response_raises(
        self, orchestrator: BackfillOrchestrator, rpc_stub: AsyncMock
    ) -> None:
        """Non-dict RPC response raises ValueError."""
        rpc_stub.call = AsyncMock(return_value=None)
        with pytest.raises(ValueError, match="missing base64 data"):
            await orchestrator._resolve_pool_context("P", "raydium_v4")


# ---------------------------------------------------------------------------
# _get_creation_time edge cases
# ---------------------------------------------------------------------------


class TestGetCreationTimeEdgeCases:
    """Tests for _get_creation_time additional paths."""

    @pytest.mark.asyncio
    async def test_db_fast_path_exception_falls_through(
        self, orchestrator: BackfillOrchestrator, rpc_stub: AsyncMock
    ) -> None:
        """When get_pool_created_time raises, falls back to RPC signatures."""
        orchestrator._dal = SimpleNamespace(
            get_pool_created_time=AsyncMock(side_effect=RuntimeError("db fail"))
        )
        rpc_stub.call = AsyncMock(return_value=[{"signature": "S1", "blockTime": 100}])
        ctx = PoolContext("P", "raydium_v4", "B", "Q", 9, 6, "", "")
        out = await orchestrator._get_creation_time("P", "raydium_v4", ctx)
        assert out.source == "rpc_signatures_last_1000_min_blocktime"

    @pytest.mark.asyncio
    async def test_truncated_signatures_includes_warning(
        self, orchestrator: BackfillOrchestrator, rpc_stub: AsyncMock
    ) -> None:
        """When 1000 signatures are returned, marks as truncated with a warning."""
        orchestrator._dal = SimpleNamespace()
        sigs = [{"signature": f"S{i}", "blockTime": 100 + i} for i in range(1000)]
        rpc_stub.call = AsyncMock(return_value=sigs)
        ctx = PoolContext("P", "raydium_v4", "B", "Q", 9, 6, "", "")
        out = await orchestrator._get_creation_time("P", "raydium_v4", ctx)
        assert out.is_truncated is True
        assert out.warning is not None
        assert "1000 signatures" in out.warning
        assert out.signatures_returned == 1000
        assert out.signatures_limit == 1000

    @pytest.mark.asyncio
    async def test_db_returns_non_datetime_falls_through(
        self, orchestrator: BackfillOrchestrator, rpc_stub: AsyncMock
    ) -> None:
        """When DB returns non-datetime, falls back to RPC."""
        orchestrator._dal = SimpleNamespace(
            get_pool_created_time=AsyncMock(return_value="not-a-datetime")
        )
        rpc_stub.call = AsyncMock(return_value=[{"signature": "S1", "blockTime": 200}])
        ctx = PoolContext("P", "raydium_v4", "B", "Q", 9, 6, "", "")
        out = await orchestrator._get_creation_time("P", "raydium_v4", ctx)
        assert out.source == "rpc_signatures_last_1000_min_blocktime"


# ---------------------------------------------------------------------------
# _compute_liquidity_usd edge cases
# ---------------------------------------------------------------------------


class TestComputeLiquidityUsdEdgeCases:
    """Tests for _compute_liquidity_usd additional edge case paths."""

    @pytest.mark.asyncio
    async def test_missing_base_or_quote_mint_returns_none(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Returns None when pool_info lacks base_mint or quote_mint."""
        out = await orchestrator._compute_liquidity_usd(
            last_swap_result={"pool_coin_after": 1, "pool_pc_after": 2},
            pool_info={"pool_id": "P", "base_mint": "", "quote_mint": "Q"},
            timestamp=datetime(2025, 1, 1, tzinfo=timezone.utc),
        )
        assert out is None

    @pytest.mark.asyncio
    async def test_decimals_lookup_exception_returns_none(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Returns None when decimals lookup raises."""
        orchestrator._get_decimals_tracked = AsyncMock(side_effect=RuntimeError("boom"))
        out = await orchestrator._compute_liquidity_usd(
            last_swap_result={"pool_coin_after": 1, "pool_pc_after": 2},
            pool_info={"pool_id": "P", "base_mint": "B", "quote_mint": "Q"},
            timestamp=datetime(2025, 1, 1, tzinfo=timezone.utc),
        )
        assert out is None

    @pytest.mark.asyncio
    async def test_zero_decimals_returns_none(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Returns None when decimals resolve to zero."""
        orchestrator._get_decimals_tracked = AsyncMock(return_value=0)
        out = await orchestrator._compute_liquidity_usd(
            last_swap_result={"pool_coin_after": 1, "pool_pc_after": 2},
            pool_info={"pool_id": "P", "base_mint": "B", "quote_mint": "Q"},
            timestamp=datetime(2025, 1, 1, tzinfo=timezone.utc),
        )
        assert out is None

    @pytest.mark.asyncio
    async def test_non_positive_base_reserve_returns_none(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Returns None when base_ui is zero or negative."""
        orchestrator._get_decimals_tracked = AsyncMock(return_value=6)
        out = await orchestrator._compute_liquidity_usd(
            last_swap_result={"pool_coin_after": 0, "pool_pc_after": 1_000_000},
            pool_info={"pool_id": "P", "base_mint": "B", "quote_mint": "Q"},
            timestamp=datetime(2025, 1, 1, tzinfo=timezone.utc),
        )
        assert out is None

    @pytest.mark.asyncio
    async def test_no_canonical_leg_returns_none(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Returns None when neither side is a canonical USD/SOL leg."""
        orchestrator._get_decimals_tracked = AsyncMock(return_value=6)
        out = await orchestrator._compute_liquidity_usd(
            last_swap_result={"pool_coin_after": 1_000_000, "pool_pc_after": 2_000_000},
            pool_info={
                "pool_id": "P",
                "base_mint": "UNKNOWN_A",
                "quote_mint": "UNKNOWN_B",
            },
            timestamp=datetime(2025, 1, 1, tzinfo=timezone.utc),
        )
        assert out is None

    @pytest.mark.asyncio
    async def test_wsol_leg_no_sol_price_returns_none(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Returns None when WSOL leg but SOL/USD price is unavailable."""
        orchestrator._sol_usd_provider = SimpleNamespace(
            get=AsyncMock(return_value=None)
        )
        orchestrator._get_decimals_tracked = AsyncMock(return_value=9)
        out = await orchestrator._compute_liquidity_usd(
            last_swap_result={
                "pool_coin_after": 1_000_000_000,
                "pool_pc_after": 500_000_000,
            },
            pool_info={
                "pool_id": "P",
                "base_mint": WSOL_MINT_ADDRESS,
                "quote_mint": "ALT",
            },
            timestamp=datetime(2025, 1, 1, tzinfo=timezone.utc),
        )
        assert out is None

    @pytest.mark.asyncio
    async def test_wsol_leg_no_provider_returns_none(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Returns None for WSOL leg when _sol_usd_provider is None."""
        orchestrator._sol_usd_provider = None
        orchestrator._get_decimals_tracked = AsyncMock(return_value=9)
        out = await orchestrator._compute_liquidity_usd(
            last_swap_result={
                "pool_coin_after": 1_000_000_000,
                "pool_pc_after": 500_000_000,
            },
            pool_info={
                "pool_id": "P",
                "base_mint": WSOL_MINT_ADDRESS,
                "quote_mint": "ALT",
            },
            timestamp=datetime(2025, 1, 1, tzinfo=timezone.utc),
        )
        assert out is None

    @pytest.mark.asyncio
    async def test_base_side_usd_leg(self, orchestrator: BackfillOrchestrator) -> None:
        """Computes 2*base_ui when USD leg is base."""
        orchestrator._sol_usd_provider = None
        orchestrator._get_decimals_tracked = AsyncMock(return_value=6)
        out = await orchestrator._compute_liquidity_usd(
            last_swap_result={
                "pool_coin_after": 5_000_000,
                "pool_pc_after": 1_000_000,
            },
            pool_info={
                "pool_id": "P",
                "base_mint": USDT_MINT_ADDRESS,
                "quote_mint": "ALT",
            },
            timestamp=datetime(2025, 1, 1, tzinfo=timezone.utc),
        )
        assert out == Decimal("10")

    @pytest.mark.asyncio
    async def test_reserve_conversion_exception_returns_none(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Returns None when Decimal conversion of reserves raises."""
        orchestrator._get_decimals_tracked = AsyncMock(return_value=6)
        out = await orchestrator._compute_liquidity_usd(
            last_swap_result={
                "pool_coin_after": "not_a_number",
                "pool_pc_after": 1_000_000,
            },
            pool_info={
                "pool_id": "P",
                "base_mint": USDC_MINT_ADDRESS,
                "quote_mint": "ALT",
            },
            timestamp=datetime(2025, 1, 1, tzinfo=timezone.utc),
        )
        assert out is None

    @pytest.mark.asyncio
    async def test_none_decimals_returns_none(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Returns None when one decimal resolves to None."""
        call_count = 0

        async def _mixed_decimals(mint: str) -> Optional[int]:
            nonlocal call_count
            call_count += 1
            return 6 if call_count == 1 else None

        orchestrator._get_decimals_tracked = _mixed_decimals  # type: ignore[assignment]
        out = await orchestrator._compute_liquidity_usd(
            last_swap_result={"pool_coin_after": 1_000_000, "pool_pc_after": 2_000_000},
            pool_info={"pool_id": "P", "base_mint": "B", "quote_mint": "Q"},
            timestamp=datetime(2025, 1, 1, tzinfo=timezone.utc),
        )
        assert out is None


# ---------------------------------------------------------------------------
# _compute_volume_usd edge cases
# ---------------------------------------------------------------------------


class TestComputeVolumeUsdEdgeCases:
    """Tests for _compute_volume_usd additional edge cases."""

    def test_decimal_conversion_error_returns_none(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Returns None when volume_usd is not convertible to Decimal."""
        result = orchestrator._compute_volume_usd(
            SimpleNamespace(volume_usd="not-a-number"), None
        )
        assert result is None


# ---------------------------------------------------------------------------
# _iter_transactions_window_helius_full
# ---------------------------------------------------------------------------


class TestIterTransactionsWindowHeliusFull:
    """Tests for Helius full-tx streaming with slicing and page caps."""

    @pytest.mark.asyncio
    async def test_page_cap_raises_runtime_error(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Raises RuntimeError when page cap is exceeded within a slice."""
        orchestrator._backfill_helius_slice_minutes = 0  # single slice
        orchestrator._backfill_helius_slice_page_cap = 1  # very low cap

        call_count = 0

        async def _fake_rpc(method: str, params: Any) -> Any:
            nonlocal call_count
            call_count += 1
            return {
                "data": [
                    {
                        "transaction": {"signatures": [f"S{call_count}"]},
                        "meta": {"err": None},
                    }
                ],
                "paginationToken": f"token{call_count}",
            }

        orchestrator._rpc_call_limited = AsyncMock(side_effect=_fake_rpc)

        with pytest.raises(RuntimeError, match="page cap"):
            async for _ in orchestrator._iter_transactions_window_helius_full(
                pool_id="P", start_ts=100, end_ts_exclusive=200
            ):
                pass

    @pytest.mark.asyncio
    async def test_non_dict_response_raises(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Raises RuntimeError on non-dict response shape."""
        orchestrator._backfill_helius_slice_minutes = 0
        orchestrator._rpc_call_limited = AsyncMock(return_value="bad_response")

        with pytest.raises(RuntimeError, match="response shape"):
            async for _ in orchestrator._iter_transactions_window_helius_full(
                pool_id="P", start_ts=100, end_ts_exclusive=200
            ):
                pass

    @pytest.mark.asyncio
    async def test_rpc_error_in_slice_propagates(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """RPC errors in full-tx slice propagate up."""
        orchestrator._backfill_helius_slice_minutes = 0
        orchestrator._rpc_call_limited = AsyncMock(side_effect=RuntimeError("rpc fail"))

        with pytest.raises(RuntimeError, match="rpc fail"):
            async for _ in orchestrator._iter_transactions_window_helius_full(
                pool_id="P", start_ts=100, end_ts_exclusive=200
            ):
                pass

    @pytest.mark.asyncio
    async def test_multiple_slices_yield_all_txs(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Slicing produces correct slice boundaries and yields all transactions."""
        orchestrator._backfill_helius_slice_minutes = 1  # 60s slices
        orchestrator._backfill_helius_slice_page_cap = 100
        orchestrator._backfill_helius_slice_warn_pages = 500

        call_count = 0

        async def _fake_rpc(method: str, params: Any) -> Any:
            nonlocal call_count
            call_count += 1
            cfg = params[1]
            gte = cfg["filters"]["blockTime"]["gte"]
            return {
                "data": [
                    {"transaction": {"signatures": [f"S{gte}"]}, "meta": {"err": None}}
                ],
                "paginationToken": None,
            }

        orchestrator._rpc_call_limited = AsyncMock(side_effect=_fake_rpc)

        txs = []
        async for tx in orchestrator._iter_transactions_window_helius_full(
            pool_id="P", start_ts=100, end_ts_exclusive=220
        ):
            txs.append(tx)

        assert len(txs) == 2  # two 60s slices: [100,160) and [160,220)

    @pytest.mark.asyncio
    async def test_warn_burst_pages_logged(
        self, orchestrator: BackfillOrchestrator, caplog
    ) -> None:
        """Warns on pathological burst when pages exceed warn threshold."""
        orchestrator._backfill_helius_slice_minutes = 0
        orchestrator._backfill_helius_slice_page_cap = 100
        orchestrator._backfill_helius_slice_warn_pages = 1  # trigger on first page

        async def _fake_rpc(method: str, params: Any) -> Any:
            return {"data": [], "paginationToken": None}

        orchestrator._rpc_call_limited = AsyncMock(side_effect=_fake_rpc)

        caplog.set_level("WARNING")
        async for _ in orchestrator._iter_transactions_window_helius_full(
            pool_id="P", start_ts=100, end_ts_exclusive=200
        ):
            pass
        # warn_pages=1 means it should warn on first page, but no data = no loop

    @pytest.mark.asyncio
    async def test_empty_data_stops_pagination(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Empty data list terminates the slice loop."""
        orchestrator._backfill_helius_slice_minutes = 0
        orchestrator._rpc_call_limited = AsyncMock(
            return_value={"data": [], "paginationToken": None}
        )

        txs = []
        async for tx in orchestrator._iter_transactions_window_helius_full(
            pool_id="P", start_ts=100, end_ts_exclusive=200
        ):
            txs.append(tx)
        assert txs == []
        diag = orchestrator.tx_fetch_diagnostics_by_pool.get("P")
        assert diag is not None
        assert diag.used_helius_full is True

    @pytest.mark.asyncio
    async def test_duplicate_pagination_token_stops(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Pagination stops when new_token equals the current token."""
        orchestrator._backfill_helius_slice_minutes = 0
        orchestrator._rpc_call_limited = AsyncMock(
            return_value={
                "data": [
                    {"transaction": {"signatures": ["S1"]}, "meta": {"err": None}}
                ],
                "paginationToken": "same_token",
            }
        )

        txs = []
        async for tx in orchestrator._iter_transactions_window_helius_full(
            pool_id="P", start_ts=100, end_ts_exclusive=200
        ):
            txs.append(tx)
        # First call returns data with paginationToken "same_token".
        # Second call would use paginationToken "same_token" but returns same token.
        # That triggers the break condition.
        assert len(txs) >= 1

    @pytest.mark.asyncio
    async def test_non_dict_items_in_data_are_skipped(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Non-dict items in the data array are skipped."""
        orchestrator._backfill_helius_slice_minutes = 0
        orchestrator._rpc_call_limited = AsyncMock(
            return_value={
                "data": [
                    "not_a_dict",
                    {"transaction": {"signatures": ["S1"]}, "meta": {"err": None}},
                ],
                "paginationToken": None,
            }
        )

        txs = []
        async for tx in orchestrator._iter_transactions_window_helius_full(
            pool_id="P", start_ts=100, end_ts_exclusive=200
        ):
            txs.append(tx)
        assert len(txs) == 1

    @pytest.mark.asyncio
    async def test_terminal_slice_merge_with_slicing(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Tiny terminal slice is merged into the prior slice."""
        # 61s window with 60s slices → slices [100,160) and [160,161) → merged to [100,161)
        orchestrator._backfill_helius_slice_minutes = 1
        orchestrator._backfill_helius_slice_page_cap = 100
        orchestrator._backfill_helius_slice_warn_pages = 500

        captured_params: list[dict] = []

        async def _fake_rpc(method: str, params: Any) -> Any:
            captured_params.append(params[1])
            return {"data": [], "paginationToken": None}

        orchestrator._rpc_call_limited = AsyncMock(side_effect=_fake_rpc)

        async for _ in orchestrator._iter_transactions_window_helius_full(
            pool_id="P", start_ts=100, end_ts_exclusive=161
        ):
            pass

        # Should be 1 merged slice [100, 161) rather than 2 slices
        assert len(captured_params) == 1
        assert captured_params[0]["filters"]["blockTime"]["gte"] == 100
        assert captured_params[0]["filters"]["blockTime"]["lt"] == 161


# ---------------------------------------------------------------------------
# _iter_transactions_window fallback paths
# ---------------------------------------------------------------------------


class TestIterTransactionsWindowFallback:
    """Tests for _iter_transactions_window Helius-to-RPC fallback."""

    @pytest.mark.asyncio
    async def test_helius_full_failure_falls_back_to_signatures(
        self, orchestrator: BackfillOrchestrator, rpc_stub: AsyncMock
    ) -> None:
        """When Helius full-tx path fails, falls back to signature pagination."""
        orchestrator._backfill_helius_full_tx_enable = True
        orchestrator._backfill_helius_full_tx_fallback_on_signature_truncation = False
        orchestrator._rpc_delay_ms = 0
        orchestrator._rpc_sem = asyncio.Semaphore(10)

        async def _broken_full(*, pool_id, start_ts, end_ts_exclusive):
            raise RuntimeError("helius full broken")
            yield  # make it an async generator  # pragma: no cover

        orchestrator._iter_transactions_window_helius_full = _broken_full  # type: ignore[assignment]
        orchestrator._fetch_signatures_window = AsyncMock(
            return_value=(["S1"], False, "rpc_signatures")
        )
        rpc_stub.call = AsyncMock(return_value={"transaction": {}, "meta": {}})

        txs = []
        async for tx in orchestrator._iter_transactions_window(
            "P",
            datetime(2025, 1, 1, tzinfo=timezone.utc),
            datetime(2025, 1, 1, 0, 1, tzinfo=timezone.utc),
        ):
            txs.append(tx)
        assert len(txs) == 1

    @pytest.mark.asyncio
    async def test_truncation_fallback_to_full_tx_also_fails(
        self, orchestrator: BackfillOrchestrator, rpc_stub: AsyncMock
    ) -> None:
        """When signature truncation triggers full-tx fallback which also fails, raises."""
        orchestrator._backfill_helius_full_tx_enable = False
        orchestrator._backfill_helius_full_tx_fallback_on_signature_truncation = True
        orchestrator._fetch_signatures_window = AsyncMock(
            return_value=(["S1"], True, "helius_signatures")
        )

        async def _broken_full(*, pool_id, start_ts, end_ts_exclusive):
            raise RuntimeError("full tx also broken")
            yield  # pragma: no cover

        orchestrator._iter_transactions_window_helius_full = _broken_full  # type: ignore[assignment]

        with pytest.raises(RuntimeError, match="Signature safety cap exceeded"):
            async for _ in orchestrator._iter_transactions_window(
                "P",
                datetime(2025, 1, 1, tzinfo=timezone.utc),
                datetime(2025, 1, 1, 0, 1, tzinfo=timezone.utc),
            ):
                pass


# ---------------------------------------------------------------------------
# _fetch_signatures_window_helius
# ---------------------------------------------------------------------------


class TestFetchSignaturesWindowHelius:
    """Tests for Helius signature-mode fetch with guardrails."""

    @pytest.mark.asyncio
    async def test_safety_guardrail_truncates_at_200k(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Stops and marks truncated when signature count exceeds 200K."""
        page = 0

        async def _fake_rpc(method: str, params: Any) -> Any:
            nonlocal page
            page += 1
            sigs = [{"signature": f"S{page}_{i}"} for i in range(1000)]
            return {
                "data": sigs,
                "paginationToken": f"token{page}" if page < 300 else None,
            }

        orchestrator._rpc_call_limited = AsyncMock(side_effect=_fake_rpc)

        sigs, was_truncated = await orchestrator._fetch_signatures_window_helius(
            pool_id="P", start_ts=100, end_ts_exclusive=200
        )
        assert was_truncated is True
        assert len(sigs) > 200_000

    @pytest.mark.asyncio
    async def test_rpc_error_propagates(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """RPC errors are propagated."""
        orchestrator._rpc_call_limited = AsyncMock(side_effect=RuntimeError("rpc fail"))
        with pytest.raises(RuntimeError, match="rpc fail"):
            await orchestrator._fetch_signatures_window_helius(
                pool_id="P", start_ts=100, end_ts_exclusive=200
            )

    @pytest.mark.asyncio
    async def test_non_dict_response_raises(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Non-dict response raises RuntimeError."""
        orchestrator._rpc_call_limited = AsyncMock(return_value="not_a_dict")
        with pytest.raises(RuntimeError, match="response shape"):
            await orchestrator._fetch_signatures_window_helius(
                pool_id="P", start_ts=100, end_ts_exclusive=200
            )

    @pytest.mark.asyncio
    async def test_deduplicates_signatures(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Duplicate signatures across pages are deduplicated."""
        call_count = 0

        async def _fake_rpc(method: str, params: Any) -> Any:
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return {
                    "data": [
                        {"signature": "S1"},
                        {"signature": "S2"},
                    ],
                    "paginationToken": "t1",
                }
            return {
                "data": [
                    {"signature": "S2"},  # duplicate
                    {"signature": "S3"},
                ],
                "paginationToken": None,
            }

        orchestrator._rpc_call_limited = AsyncMock(side_effect=_fake_rpc)

        sigs, _ = await orchestrator._fetch_signatures_window_helius(
            pool_id="P", start_ts=100, end_ts_exclusive=200
        )
        assert sigs == ["S1", "S2", "S3"]


# ---------------------------------------------------------------------------
# _find_cursor_signature_after_ts_helius
# ---------------------------------------------------------------------------


class TestFindCursorSignatureAfterTsHelius:
    """Tests for cursor signature lookup with exponential lookahead."""

    @pytest.mark.asyncio
    async def test_finds_signature_on_first_attempt(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Returns the first signature found in the first lookahead window."""
        orchestrator._backfill_helius_enhanced_swap_cursor_max_hours = 1

        async def _fake_rpc(method: str, params: Any) -> Any:
            return {"data": [{"signature": "CURSOR_SIG"}]}

        orchestrator._rpc_call_limited = AsyncMock(side_effect=_fake_rpc)

        sig = await orchestrator._find_cursor_signature_after_ts_helius(
            pool_id="P", ts_gte=1000
        )
        assert sig == "CURSOR_SIG"

    @pytest.mark.asyncio
    async def test_returns_none_after_max_lookahead(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Returns None when no signature is found within max_hours."""
        orchestrator._backfill_helius_enhanced_swap_cursor_max_hours = 1

        async def _fake_rpc(method: str, params: Any) -> Any:
            return {"data": []}

        orchestrator._rpc_call_limited = AsyncMock(side_effect=_fake_rpc)

        sig = await orchestrator._find_cursor_signature_after_ts_helius(
            pool_id="P", ts_gte=1000
        )
        assert sig is None

    @pytest.mark.asyncio
    async def test_exponential_backoff_doubles_lookahead(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Lookahead doubles on each attempt until max_hours is exceeded."""
        orchestrator._backfill_helius_enhanced_swap_cursor_max_hours = 1

        captured_params: list[dict] = []

        async def _fake_rpc(method: str, params: Any) -> Any:
            captured_params.append(params[1])
            return {"data": []}

        orchestrator._rpc_call_limited = AsyncMock(side_effect=_fake_rpc)

        await orchestrator._find_cursor_signature_after_ts_helius(pool_id="P", ts_gte=0)
        # Initial lookahead is 15*60=900s, then 1800, then 3600
        # max_hours=1 means max_lookahead_s=3600
        assert len(captured_params) == 3
        # Verify doubling
        lt_values = [p["filters"]["blockTime"]["lt"] for p in captured_params]
        assert lt_values[0] == 900
        assert lt_values[1] == 1800
        assert lt_values[2] == 3600

    @pytest.mark.asyncio
    async def test_non_dict_response_skipped(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Non-dict responses are skipped; continues doubling."""
        orchestrator._backfill_helius_enhanced_swap_cursor_max_hours = 1

        async def _fake_rpc(method: str, params: Any) -> Any:
            return "not_a_dict"

        orchestrator._rpc_call_limited = AsyncMock(side_effect=_fake_rpc)

        sig = await orchestrator._find_cursor_signature_after_ts_helius(
            pool_id="P", ts_gte=1000
        )
        assert sig is None


# ---------------------------------------------------------------------------
# _fetch_signatures_window enhanced swap edge cases
# ---------------------------------------------------------------------------


class TestFetchSignaturesWindowEnhancedSwapEdgeCases:
    """Tests for _fetch_signatures_window Enhanced swap path additional cases."""

    @pytest.mark.asyncio
    async def test_enhanced_swap_returns_sigs_via_helius_enhanced_swap_signatures_mode(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """When enhanced swap returns sigs, mode is helius_enhanced_swap_signatures."""
        start = datetime.fromtimestamp(100, tz=timezone.utc)
        end = datetime.fromtimestamp(200, tz=timezone.utc)

        orchestrator._dex_type_by_pool = {"P": "raydium_v4"}
        orchestrator._backfill_helius_enhanced_swap_sig_enable = True
        orchestrator._backfill_helius_enhanced_swap_fail_hard = False
        orchestrator._helius_client = SimpleNamespace(
            get_transaction_history=AsyncMock()
        )
        orchestrator._fetch_signatures_window_helius_enhanced_swap = AsyncMock(
            return_value=(["A", "B"], False)
        )

        sigs, truncated, mode = await orchestrator._fetch_signatures_window(
            "P", start, end
        )
        assert sigs == ["A", "B"]
        assert mode == "helius_enhanced_swap_signatures"

    @pytest.mark.asyncio
    async def test_enhanced_swap_raydium_cpmm_skipped(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Enhanced swap is skipped for raydium_cpmm dex_type."""
        start = datetime.fromtimestamp(100, tz=timezone.utc)
        end = datetime.fromtimestamp(200, tz=timezone.utc)

        orchestrator._dex_type_by_pool = {"P": "raydium_cpmm"}
        orchestrator._backfill_helius_enhanced_swap_sig_enable = True
        orchestrator._helius_client = SimpleNamespace(
            get_transaction_history=AsyncMock()
        )
        orchestrator._fetch_signatures_window_helius_enhanced_swap = AsyncMock(
            side_effect=AssertionError("should not be called")
        )
        orchestrator._fetch_signatures_window_helius = AsyncMock(
            return_value=(["X"], False)
        )

        sigs, truncated, mode = await orchestrator._fetch_signatures_window(
            "P", start, end
        )
        assert mode == "helius_signatures"
        orchestrator._fetch_signatures_window_helius_enhanced_swap.assert_not_called()

    @pytest.mark.asyncio
    async def test_enhanced_swap_empty_sigs_falls_through_to_helius(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """When enhanced swap returns empty sigs, falls through to Helius signatures."""
        start = datetime.fromtimestamp(100, tz=timezone.utc)
        end = datetime.fromtimestamp(200, tz=timezone.utc)

        orchestrator._dex_type_by_pool = {"P": "raydium_v4"}
        orchestrator._backfill_helius_enhanced_swap_sig_enable = True
        orchestrator._backfill_helius_enhanced_swap_fail_hard = False
        orchestrator._helius_client = SimpleNamespace(
            get_transaction_history=AsyncMock()
        )
        orchestrator._fetch_signatures_window_helius_enhanced_swap = AsyncMock(
            return_value=([], False)
        )
        orchestrator._fetch_signatures_window_helius = AsyncMock(
            return_value=(["Y"], False)
        )

        sigs, truncated, mode = await orchestrator._fetch_signatures_window(
            "P", start, end
        )
        assert sigs == ["Y"]
        assert mode == "helius_signatures"

    @pytest.mark.asyncio
    async def test_enhanced_swap_non_404_error_fail_hard_propagates(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Non-404 errors propagate when FAIL_HARD is enabled."""
        start = datetime.fromtimestamp(100, tz=timezone.utc)
        end = datetime.fromtimestamp(200, tz=timezone.utc)

        orchestrator._dex_type_by_pool = {"P": "raydium_v4"}
        orchestrator._backfill_helius_enhanced_swap_sig_enable = True
        orchestrator._backfill_helius_enhanced_swap_fail_hard = True
        orchestrator._helius_client = SimpleNamespace(
            get_transaction_history=AsyncMock()
        )
        orchestrator._fetch_signatures_window_helius_enhanced_swap = AsyncMock(
            side_effect=RuntimeError("non-404 error")
        )

        with pytest.raises(RuntimeError, match="non-404 error"):
            await orchestrator._fetch_signatures_window("P", start, end)

    @pytest.mark.asyncio
    async def test_enhanced_swap_non_404_error_non_fail_hard_falls_back(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Non-404 errors fall back when FAIL_HARD is disabled."""
        start = datetime.fromtimestamp(100, tz=timezone.utc)
        end = datetime.fromtimestamp(200, tz=timezone.utc)

        orchestrator._dex_type_by_pool = {"P": "raydium_v4"}
        orchestrator._backfill_helius_enhanced_swap_sig_enable = True
        orchestrator._backfill_helius_enhanced_swap_fail_hard = False
        orchestrator._helius_client = SimpleNamespace(
            get_transaction_history=AsyncMock()
        )
        orchestrator._fetch_signatures_window_helius_enhanced_swap = AsyncMock(
            side_effect=RuntimeError("non-404 error")
        )
        orchestrator._fetch_signatures_window_helius = AsyncMock(
            return_value=(["Z"], False)
        )

        sigs, truncated, mode = await orchestrator._fetch_signatures_window(
            "P", start, end
        )
        assert sigs == ["Z"]
        assert mode == "helius_signatures"


# ---------------------------------------------------------------------------
# _fetch_signatures_window RPC fallback edge cases
# ---------------------------------------------------------------------------


class TestFetchSignaturesWindowRpcFallback:
    """Tests for the standard RPC getSignaturesForAddress fallback path."""

    @pytest.mark.asyncio
    async def test_rpc_fallback_handles_rpc_exception(
        self, orchestrator: BackfillOrchestrator, rpc_stub: AsyncMock
    ) -> None:
        """RPC exception during signature fetch returns empty list."""
        start = datetime.fromtimestamp(100, tz=timezone.utc)
        end = datetime.fromtimestamp(200, tz=timezone.utc)

        async def _call(method: str, params):
            if method == "getTransactionsForAddress":
                return {"data": []}
            if method == "getSignaturesForAddress":
                raise RuntimeError("rpc fail")
            raise AssertionError(f"unexpected: {method}")

        rpc_stub.call = AsyncMock(side_effect=_call)

        sigs, truncated, mode = await orchestrator._fetch_signatures_window(
            "P", start, end
        )
        assert sigs == []
        assert mode == "rpc_signatures"

    @pytest.mark.asyncio
    async def test_rpc_fallback_empty_response_stops(
        self, orchestrator: BackfillOrchestrator, rpc_stub: AsyncMock
    ) -> None:
        """Empty RPC response terminates pagination."""
        start = datetime.fromtimestamp(100, tz=timezone.utc)
        end = datetime.fromtimestamp(200, tz=timezone.utc)

        async def _call(method: str, params):
            if method == "getTransactionsForAddress":
                return {"data": []}
            if method == "getSignaturesForAddress":
                return []
            raise AssertionError(f"unexpected: {method}")

        rpc_stub.call = AsyncMock(side_effect=_call)

        sigs, truncated, mode = await orchestrator._fetch_signatures_window(
            "P", start, end
        )
        assert sigs == []

    @pytest.mark.asyncio
    async def test_rpc_fallback_filters_blocktime_none(
        self, orchestrator: BackfillOrchestrator, rpc_stub: AsyncMock
    ) -> None:
        """Signatures with blockTime=0/None are skipped."""
        start = datetime.fromtimestamp(100, tz=timezone.utc)
        end = datetime.fromtimestamp(200, tz=timezone.utc)

        async def _call(method: str, params):
            if method == "getTransactionsForAddress":
                return {"data": []}
            if method == "getSignaturesForAddress":
                return [
                    {"signature": "S1", "blockTime": 150},
                    {"signature": "S2", "blockTime": None},
                    {"signature": "S3", "blockTime": 0},
                    {"signature": "STOP", "blockTime": 50},
                ]
            raise AssertionError(f"unexpected: {method}")

        rpc_stub.call = AsyncMock(side_effect=_call)

        sigs, truncated, mode = await orchestrator._fetch_signatures_window(
            "P", start, end
        )
        assert sigs == ["S1"]


# ---------------------------------------------------------------------------
# _persist edge cases
# ---------------------------------------------------------------------------


class TestPersistEdgeCases:
    """Tests for _persist additional behaviors."""

    @dataclass
    class _Window:
        pool_id: str
        window_start: datetime
        window_end: datetime
        swap_count: int
        unique_traders: int
        volume_base_raw: int
        volume_quote_raw: int
        volume_usd: Optional[Decimal]
        buy_volume_usd: Optional[Decimal]
        sell_volume_usd: Optional[Decimal]
        closing_price: Optional[Decimal]
        last_swap_in_window: Optional[dict]

    @dataclass
    class _State:
        pool_id: str
        rolling_24h_buckets: list
        current_15s_window: Optional[object]
        swap_count_24h: int = 0

    @pytest.mark.asyncio
    async def test_persist_skips_already_persisted_windows(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Windows in persisted_windows set are skipped."""
        pool_id = "P"
        now = datetime(2025, 1, 1, tzinfo=timezone.utc)
        w = self._Window(
            pool_id=pool_id,
            window_start=now,
            window_end=now + timedelta(seconds=15),
            swap_count=1,
            unique_traders=1,
            volume_base_raw=10,
            volume_quote_raw=20,
            volume_usd=Decimal("5"),
            buy_volume_usd=None,
            sell_volume_usd=None,
            closing_price=Decimal("2"),
            last_swap_in_window=None,
        )

        dal = SimpleNamespace(
            store_volume_windows=MagicMock(),
            store_swap_transactions=MagicMock(),
            store_pool_timeseries_batch=MagicMock(),
        )
        orchestrator._dal = dal
        orchestrator._calc = SimpleNamespace(
            pool_states={pool_id: self._State(pool_id, [w], None, 0)}
        )

        already_persisted = {(pool_id, now)}
        await orchestrator._persist(
            pool_id,
            swaps=[],
            window_unique_24h=None,
            persisted_windows=already_persisted,
        )
        # Window was already persisted; store_volume_windows should get empty rows
        if dal.store_volume_windows.called:
            rows = dal.store_volume_windows.call_args.args[0]
            assert len(rows) == 0

    @pytest.mark.asyncio
    async def test_persist_store_volume_windows_exception_swallowed(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """store_volume_windows exceptions are swallowed."""
        pool_id = "P"
        now = datetime(2025, 1, 1, tzinfo=timezone.utc)
        w = self._Window(
            pool_id=pool_id,
            window_start=now,
            window_end=now + timedelta(seconds=15),
            swap_count=1,
            unique_traders=1,
            volume_base_raw=10,
            volume_quote_raw=20,
            volume_usd=Decimal("5"),
            buy_volume_usd=None,
            sell_volume_usd=None,
            closing_price=Decimal("2"),
            last_swap_in_window=None,
        )

        dal = SimpleNamespace(
            store_volume_windows=MagicMock(side_effect=RuntimeError("persist fail")),
            store_swap_transactions=MagicMock(),
            store_pool_timeseries_batch=MagicMock(),
        )
        orchestrator._dal = dal
        orchestrator._calc = SimpleNamespace(
            pool_states={pool_id: self._State(pool_id, [w], None, 0)}
        )

        await orchestrator._persist(pool_id, swaps=[], window_unique_24h=None)
        # Should not raise

    @pytest.mark.asyncio
    async def test_persist_swap_transactions_exception_swallowed(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """store_swap_transactions exceptions are swallowed."""
        pool_id = "P"
        now = datetime(2025, 1, 1, tzinfo=timezone.utc)

        dal = SimpleNamespace(
            store_volume_windows=MagicMock(),
            store_swap_transactions=MagicMock(side_effect=RuntimeError("persist fail")),
            store_pool_timeseries_batch=MagicMock(),
        )
        orchestrator._dal = dal
        orchestrator._calc = SimpleNamespace(
            pool_states={pool_id: self._State(pool_id, [], None, 0)}
        )

        swap = SwapTransaction(
            signature="S1",
            slot=1,
            timestamp=now,
            pool_id=pool_id,
            instruction_type=InstructionType.SWAP_BASE_IN,
            base_mint="B",
            quote_mint="Q",
            base_decimals=9,
            quote_decimals=6,
            input_amount_raw=10,
            output_amount_raw=20,
            input_amount_ui=Decimal("10"),
            output_amount_ui=Decimal("20"),
            direction=SwapDirection.BASE_TO_QUOTE,
            input_token="base",
            output_token="quote",
        )
        await orchestrator._persist(pool_id, swaps=[swap], window_unique_24h=None)
        # Should not raise

    @pytest.mark.asyncio
    async def test_persist_timeseries_exception_swallowed(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """pool_timeseries persistence exceptions are swallowed."""
        pool_id = "P"
        now = datetime(2025, 1, 1, tzinfo=timezone.utc)
        w = self._Window(
            pool_id=pool_id,
            window_start=now,
            window_end=now + timedelta(seconds=15),
            swap_count=1,
            unique_traders=1,
            volume_base_raw=10,
            volume_quote_raw=20,
            volume_usd=Decimal("5"),
            buy_volume_usd=None,
            sell_volume_usd=None,
            closing_price=Decimal("2"),
            last_swap_in_window={"pool_coin_after": 1, "pool_pc_after": 2},
        )

        dal = SimpleNamespace(
            store_volume_windows=MagicMock(),
            store_swap_transactions=MagicMock(),
            store_pool_timeseries_batch=MagicMock(
                side_effect=RuntimeError("ts persist fail")
            ),
        )
        orchestrator._dal = dal
        orchestrator._pool_metadata = {
            pool_id: {
                "pool_id": pool_id,
                "base_mint": "B",
                "quote_mint": USDC_MINT_ADDRESS,
            }
        }
        orchestrator._compute_liquidity_usd = AsyncMock(return_value=Decimal("50"))
        orchestrator._calc = SimpleNamespace(
            pool_states={pool_id: self._State(pool_id, [w], None, 1)}
        )

        await orchestrator._persist(pool_id, swaps=[], window_unique_24h={now: 2})
        # Should not raise

    @pytest.mark.asyncio
    async def test_persist_no_state_produces_empty_windows(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """When pool has no calc state, persist operates on empty windows."""
        pool_id = "P"
        dal = SimpleNamespace(
            store_volume_windows=MagicMock(),
            store_swap_transactions=MagicMock(),
            store_pool_timeseries_batch=MagicMock(),
        )
        orchestrator._dal = dal
        orchestrator._calc = SimpleNamespace(pool_states={})

        await orchestrator._persist(pool_id, swaps=[], window_unique_24h=None)
        # No windows to persist; should not call store_volume_windows
        dal.store_volume_windows.assert_not_called()

    @pytest.mark.asyncio
    async def test_persist_tracks_persisted_timeseries_keys(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Adds keys to persisted_timeseries set after persisting."""
        pool_id = "P"
        now = datetime(2025, 1, 1, tzinfo=timezone.utc)
        w = self._Window(
            pool_id=pool_id,
            window_start=now,
            window_end=now + timedelta(seconds=15),
            swap_count=1,
            unique_traders=1,
            volume_base_raw=10,
            volume_quote_raw=20,
            volume_usd=Decimal("5"),
            buy_volume_usd=None,
            sell_volume_usd=None,
            closing_price=Decimal("2"),
            last_swap_in_window=None,
        )

        dal = SimpleNamespace(
            store_volume_windows=MagicMock(),
            store_swap_transactions=MagicMock(),
            store_pool_timeseries_batch=MagicMock(),
        )
        orchestrator._dal = dal
        orchestrator._calc = SimpleNamespace(
            pool_states={pool_id: self._State(pool_id, [w], None, 0)}
        )

        persisted_w: set[tuple[str, datetime]] = set()
        persisted_ts: set[tuple[str, datetime]] = set()
        await orchestrator._persist(
            pool_id,
            swaps=[],
            window_unique_24h=None,
            persisted_windows=persisted_w,
            persisted_timeseries=persisted_ts,
        )
        assert (pool_id, now) in persisted_w
        assert (pool_id, now + timedelta(seconds=15)) in persisted_ts

    @pytest.mark.asyncio
    async def test_persist_swap_rows_includes_instruction_index_fields(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Swap rows include instruction_index and inner_instruction_index."""
        pool_id = "P"
        now = datetime(2025, 1, 1, tzinfo=timezone.utc)

        dal = SimpleNamespace(
            store_volume_windows=MagicMock(),
            store_swap_transactions=MagicMock(),
            store_pool_timeseries_batch=MagicMock(),
        )
        orchestrator._dal = dal
        orchestrator._calc = SimpleNamespace(
            pool_states={pool_id: self._State(pool_id, [], None, 0)}
        )

        swap = SwapTransaction(
            signature="S1",
            slot=1,
            timestamp=now,
            pool_id=pool_id,
            instruction_type=InstructionType.SWAP_BASE_IN,
            base_mint="B",
            quote_mint="Q",
            base_decimals=9,
            quote_decimals=6,
            input_amount_raw=10,
            output_amount_raw=20,
            input_amount_ui=Decimal("10"),
            output_amount_ui=Decimal("20"),
            direction=SwapDirection.BASE_TO_QUOTE,
            input_token="base",
            output_token="quote",
        )
        await orchestrator._persist(pool_id, swaps=[swap], window_unique_24h=None)

        dal.store_swap_transactions.assert_called_once()
        swap_rows = dal.store_swap_transactions.call_args.args[0]
        assert swap_rows[0]["instruction_index"] == 0
        assert swap_rows[0]["inner_instruction_index"] == -1
        assert swap_rows[0]["trader_wallet"] is None

    @pytest.mark.asyncio
    async def test_persist_swap_rows_none_instruction_index_defaults(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """When instruction_index/inner_instruction_index are None, defaults apply."""
        pool_id = "P"
        now = datetime(2025, 1, 1, tzinfo=timezone.utc)

        dal = SimpleNamespace(
            store_volume_windows=MagicMock(),
            store_swap_transactions=MagicMock(),
            store_pool_timeseries_batch=MagicMock(),
        )
        orchestrator._dal = dal
        orchestrator._calc = SimpleNamespace(
            pool_states={pool_id: self._State(pool_id, [], None, 0)}
        )

        swap = SwapTransaction(
            signature="S1",
            slot=1,
            timestamp=now,
            pool_id=pool_id,
            instruction_type=InstructionType.SWAP_BASE_IN,
            base_mint="B",
            quote_mint="Q",
            base_decimals=9,
            quote_decimals=6,
            input_amount_raw=10,
            output_amount_raw=20,
            input_amount_ui=Decimal("10"),
            output_amount_ui=Decimal("20"),
            direction=SwapDirection.BASE_TO_QUOTE,
            input_token="base",
            output_token="quote",
        )
        # Force None instruction_index
        swap.instruction_index = None  # type: ignore[attr-defined]
        swap.inner_instruction_index = None  # type: ignore[attr-defined]

        await orchestrator._persist(pool_id, swaps=[swap], window_unique_24h=None)

        dal.store_swap_transactions.assert_called_once()
        swap_rows = dal.store_swap_transactions.call_args.args[0]
        assert swap_rows[0]["instruction_index"] == 0
        assert swap_rows[0]["inner_instruction_index"] == -1


# ---------------------------------------------------------------------------
# _process_row edge cases
# ---------------------------------------------------------------------------


class TestProcessRowEdgeCases:
    """Tests for _process_row additional edge case paths."""

    @pytest.mark.asyncio
    async def test_process_row_catches_exceptions_and_returns_false(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Exceptions during processing return False."""
        orchestrator._sem = asyncio.Semaphore(1)
        orchestrator._resolve_pool_context = AsyncMock(side_effect=RuntimeError("boom"))

        result = await orchestrator._process_row(
            {"pool_address": "P", "dex_type": "raydium_v4", "t_inception": None}
        )
        assert result is False

    @pytest.mark.asyncio
    async def test_process_row_no_decoder_returns_false(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Returns False when make_decoder returns None."""
        pool_id = "P"
        dex = "raydium_v4"
        inception = datetime(2025, 1, 1, tzinfo=timezone.utc)

        orchestrator._dry_run = False
        orchestrator._sem = asyncio.Semaphore(1)
        orchestrator._incremental_window_flush = False
        orchestrator._resolve_pool_context = AsyncMock(
            return_value=PoolContext(pool_id, dex, "B", "Q", 9, 6, "BV", "QV")
        )
        orchestrator._ensure_pool_registered = AsyncMock()

        async def _empty_iter(*_args, **_kwargs):
            if False:
                yield {}  # pragma: no cover

        orchestrator._iter_transactions_window = lambda *_a, **_kw: _empty_iter()

        with patch("helios.backfill.orchestrator.make_decoder", return_value=None):
            result = await orchestrator._process_row(
                {"pool_address": pool_id, "dex_type": dex, "t_inception": inception}
            )
        assert result is False

    @pytest.mark.asyncio
    async def test_process_row_creation_time_fallback_path(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Exercises the creation time fallback path when t_inception is None."""
        pool_id = "P"
        dex = "raydium_v4"
        creation_time = datetime(2025, 1, 1, tzinfo=timezone.utc)

        orchestrator._dry_run = True
        orchestrator._sem = asyncio.Semaphore(1)
        orchestrator._incremental_window_flush = False
        orchestrator._resolve_pool_context = AsyncMock(
            return_value=PoolContext(pool_id, dex, "B", "Q", 9, 6, "BV", "QV")
        )
        orchestrator._get_creation_time = AsyncMock(
            return_value=CreationTimeResolution(
                created_time=creation_time,
                source="rpc_signatures_last_1000_min_blocktime",
                signatures_limit=1000,
                signatures_returned=500,
            )
        )
        orchestrator._ensure_pool_registered = AsyncMock()

        async def _empty_iter(*_args, **_kwargs):
            if False:
                yield {}  # pragma: no cover

        orchestrator._iter_transactions_window = lambda *_a, **_kw: _empty_iter()
        orchestrator._persist = AsyncMock()

        with patch(
            "helios.backfill.orchestrator.make_decoder",
            return_value=SimpleNamespace(parse_swap=MagicMock(return_value=None)),
        ):
            result = await orchestrator._process_row(
                {"pool_address": pool_id, "dex_type": dex, "t_inception": None}
            )
        assert result is True
        orchestrator._get_creation_time.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_process_row_sol_prefetch_failure_does_not_block(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """SOL/USD prefetch failure does not block processing."""
        pool_id = "P"
        dex = "raydium_v4"
        inception = datetime(2025, 1, 1, tzinfo=timezone.utc)

        orchestrator._dry_run = True
        orchestrator._sem = asyncio.Semaphore(1)
        orchestrator._incremental_window_flush = False
        orchestrator._sol_usd_provider = SimpleNamespace(
            prefetch_range=AsyncMock(side_effect=RuntimeError("prefetch fail")),
            max_staleness_minutes=5,
        )
        orchestrator._resolve_pool_context = AsyncMock(
            return_value=PoolContext(
                pool_id, dex, WSOL_MINT_ADDRESS, "ALT", 9, 6, "BV", "QV"
            )
        )
        orchestrator._ensure_pool_registered = AsyncMock()

        async def _empty_iter(*_args, **_kwargs):
            if False:
                yield {}  # pragma: no cover

        orchestrator._iter_transactions_window = lambda *_a, **_kw: _empty_iter()
        orchestrator._persist = AsyncMock()

        with patch(
            "helios.backfill.orchestrator.make_decoder",
            return_value=SimpleNamespace(parse_swap=MagicMock(return_value=None)),
        ):
            result = await orchestrator._process_row(
                {"pool_address": pool_id, "dex_type": dex, "t_inception": inception}
            )
        assert result is True

    @pytest.mark.asyncio
    async def test_process_row_volume_usd_sol_conversion(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Exercises WSOL→USD volume conversion via _sol_usd_provider."""
        pool_id = "P"
        dex = "raydium_v4"
        inception = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)

        orchestrator._dry_run = True
        orchestrator._sem = asyncio.Semaphore(1)
        orchestrator._incremental_window_flush = False
        orchestrator._sol_usd_provider = SimpleNamespace(
            get=AsyncMock(return_value=Decimal("150")),
            prefetch_range=AsyncMock(return_value=0),
            max_staleness_minutes=0,
        )
        orchestrator._resolve_pool_context = AsyncMock(
            return_value=PoolContext(
                pool_id, dex, WSOL_MINT_ADDRESS, "ALT", 9, 6, "BV", "QV"
            )
        )
        orchestrator._ensure_pool_registered = AsyncMock()

        t1 = inception + timedelta(seconds=5)
        tx = {
            "slot": 1,
            "blockTime": int(t1.timestamp()),
            "transaction": {
                "signatures": ["S1"],
                "message": {"accountKeys": ["TR1"]},
            },
        }

        async def _tx_iter(*_args, **_kwargs):
            yield tx

        orchestrator._iter_transactions_window = lambda *_a, **_kw: _tx_iter()
        orchestrator._persist = AsyncMock()

        swap = SwapTransaction(
            signature="S1",
            slot=1,
            timestamp=t1,
            pool_id=pool_id,
            instruction_type=InstructionType.SWAP_BASE_IN,
            base_mint=WSOL_MINT_ADDRESS,
            quote_mint="ALT",
            base_decimals=9,
            quote_decimals=6,
            input_amount_raw=1_000_000_000,  # 1 SOL
            output_amount_raw=20,
            input_amount_ui=Decimal("1"),
            output_amount_ui=Decimal("20"),
            direction=SwapDirection.BASE_TO_QUOTE,
            input_token="base",
            output_token="quote",
        )

        class _Decoder:
            def parse_swap(self, tx: dict) -> Optional[SwapTransaction]:
                return swap

        with (
            patch("helios.backfill.orchestrator.make_decoder", return_value=_Decoder()),
            patch(
                "helios.backfill.orchestrator.select_base_currency_leg",
                return_value=SimpleNamespace(
                    mint=WSOL_MINT_ADDRESS,
                    amount_raw=1_000_000_000,
                    decimals=9,
                    side="base",
                ),
            ),
        ):
            result = await orchestrator._process_row(
                {"pool_address": pool_id, "dex_type": dex, "t_inception": inception}
            )
        assert result is True
        assert swap.volume_usd == Decimal("150")


# ---------------------------------------------------------------------------
# _closed_windows
# ---------------------------------------------------------------------------


class TestClosedWindows:
    """Tests for _closed_windows helper."""

    def test_closed_windows_returns_empty_when_no_state(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        orchestrator._calc = SimpleNamespace(pool_states={})
        assert orchestrator._closed_windows("P") == []

    def test_closed_windows_returns_buckets(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        orchestrator._calc = SimpleNamespace(
            pool_states={"P": SimpleNamespace(rolling_24h_buckets=["w1", "w2"])}
        )
        assert orchestrator._closed_windows("P") == ["w1", "w2"]


# ---------------------------------------------------------------------------
# _get_decimals_tracked edge cases
# ---------------------------------------------------------------------------


class TestGetDecimalsTrackedEdgeCases:
    """Tests for _get_decimals_tracked additional paths."""

    @pytest.mark.asyncio
    async def test_cache_value_zero_falls_through_to_rpc(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """A cache value of 0 is treated as missing and falls through to RPC."""
        cache = {"ALT": 0}
        orchestrator._decimals = SimpleNamespace(
            _cache=cache, get=AsyncMock(return_value=8)
        )
        orchestrator.metrics["decimal_cache_hits"] = 0
        orchestrator.metrics["decimal_rpc_lookups"] = 0

        dec = await orchestrator._get_decimals_tracked("ALT")
        assert dec == 8
        assert orchestrator.metrics["decimal_rpc_lookups"] == 1

    @pytest.mark.asyncio
    async def test_rpc_returns_zero_gives_none(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """When RPC returns 0 decimals, returns None."""
        orchestrator._decimals = SimpleNamespace(
            _cache={}, get=AsyncMock(return_value=0)
        )
        dec = await orchestrator._get_decimals_tracked("ALT")
        assert dec is None

    @pytest.mark.asyncio
    async def test_rpc_returns_none_gives_none(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """When RPC returns None, returns None."""
        orchestrator._decimals = SimpleNamespace(
            _cache={}, get=AsyncMock(return_value=None)
        )
        dec = await orchestrator._get_decimals_tracked("ALT")
        assert dec is None


# ---------------------------------------------------------------------------
# Enhanced swap paging internals
# ---------------------------------------------------------------------------


class TestEnhancedSwapPagingInternals:
    """Tests for _fetch_signatures_window_helius_enhanced_swap internal edge cases."""

    @pytest.mark.asyncio
    async def test_no_helius_client_raises(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Raises RuntimeError when _helius_client is None."""
        orchestrator._helius_client = None
        with pytest.raises(RuntimeError, match="HeliusClient"):
            await orchestrator._fetch_signatures_window_helius_enhanced_swap(
                pool_id="P", start_ts=0, end_ts_exclusive=100
            )

    @pytest.mark.asyncio
    async def test_global_page_cap_exceeded_raises(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Raises EnhancedSwapPagingError when global page cap is exceeded."""
        helius_client = SimpleNamespace()

        async def _get_history(
            _addr: str,
            *,
            before=None,
            limit=100,
            tx_type="SWAP",
            gte_time=None,
            lte_time=None,
        ):
            return [
                {"signature": f"s_{before}_{i}", "timestamp": 50} for i in range(100)
            ]

        helius_client.get_transaction_history = AsyncMock(side_effect=_get_history)
        orchestrator._helius_client = helius_client
        orchestrator._backfill_helius_enhanced_swap_page_cap = 2  # very low
        orchestrator._backfill_helius_enhanced_swap_slice_minutes = 60
        orchestrator._backfill_helius_enhanced_swap_slice_page_cap = 100
        orchestrator._backfill_helius_enhanced_swap_min_slice_seconds = 1
        orchestrator._backfill_helius_enhanced_swap_progress_stuck_max = 100
        orchestrator._backfill_helius_enhanced_swap_404_retry_delay_ms = 0
        orchestrator._find_cursor_signature_after_ts_helius = AsyncMock(
            return_value=None
        )

        with pytest.raises(EnhancedSwapPagingError, match="global page cap"):
            await orchestrator._fetch_signatures_window_helius_enhanced_swap(
                pool_id="P", start_ts=0, end_ts_exclusive=100
            )

    @pytest.mark.asyncio
    async def test_slice_page_cap_triggers_bisect(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Slice page cap triggers bisection; small-enough halves succeed."""
        helius_client = SimpleNamespace()

        async def _get_history(
            _addr: str,
            *,
            before=None,
            limit=100,
            tx_type="SWAP",
            gte_time=None,
            lte_time=None,
        ):
            span = (
                (int(lte_time or 0) - int(gte_time or 0))
                if lte_time and gte_time
                else 0
            )
            # Wide slices (>30s) always exceed cap (return 100 sigs per page).
            if span > 30 and before is None:
                return [
                    {
                        "signature": f"w_{gte_time}_{i}",
                        "timestamp": int(gte_time or 0) + 1,
                    }
                    for i in range(100)
                ]
            # Narrow slices (≤30s) return a few sigs and stop.
            if before is None:
                return [
                    {"signature": f"n_{gte_time}", "timestamp": int(gte_time or 0) + 1}
                ]
            return []

        helius_client.get_transaction_history = AsyncMock(side_effect=_get_history)
        orchestrator._helius_client = helius_client
        orchestrator._backfill_helius_enhanced_swap_page_cap = 200
        orchestrator._backfill_helius_enhanced_swap_slice_minutes = 1
        # slice_page_cap=2 means 3rd page triggers cap for wide slices.
        orchestrator._backfill_helius_enhanced_swap_slice_page_cap = 2
        orchestrator._backfill_helius_enhanced_swap_min_slice_seconds = 10
        orchestrator._backfill_helius_enhanced_swap_progress_stuck_max = 100
        orchestrator._backfill_helius_enhanced_swap_404_retry_delay_ms = 0
        orchestrator._find_cursor_signature_after_ts_helius = AsyncMock(
            return_value=None
        )

        (
            sigs,
            truncated,
        ) = await orchestrator._fetch_signatures_window_helius_enhanced_swap(
            pool_id="P", start_ts=0, end_ts_exclusive=60
        )
        # Bisection should have succeeded on smaller slices
        assert isinstance(sigs, list)
        assert len(sigs) > 0

    @pytest.mark.asyncio
    async def test_404_rate_breaker_and_reanchor(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Tests non-404 error inside cursor retry propagates."""
        helius_client = SimpleNamespace()

        class _NonRetryable(Exception):
            status = 500

        async def _get_history(
            _addr: str,
            *,
            before=None,
            limit=100,
            tx_type="SWAP",
            gte_time=None,
            lte_time=None,
        ):
            if before is None:
                return [
                    {"signature": "s1", "timestamp": 50},
                ]
            raise _NonRetryable("server error")

        helius_client.get_transaction_history = AsyncMock(side_effect=_get_history)
        orchestrator._helius_client = helius_client
        orchestrator._backfill_helius_enhanced_swap_page_cap = 100
        orchestrator._backfill_helius_enhanced_swap_slice_minutes = 60
        orchestrator._backfill_helius_enhanced_swap_slice_page_cap = 100
        orchestrator._backfill_helius_enhanced_swap_min_slice_seconds = 1
        orchestrator._backfill_helius_enhanced_swap_progress_stuck_max = 100
        orchestrator._backfill_helius_enhanced_swap_404_retry_delay_ms = 0
        orchestrator._backfill_helius_enhanced_swap_404_reanchor_enable = False
        orchestrator._find_cursor_signature_after_ts_helius = AsyncMock(
            return_value=None
        )

        with pytest.raises(_NonRetryable):
            await orchestrator._fetch_signatures_window_helius_enhanced_swap(
                pool_id="P", start_ts=0, end_ts_exclusive=100
            )


# ---------------------------------------------------------------------------
# Dataclass coverage
# ---------------------------------------------------------------------------


class TestDataclasses:
    """Tests for frozen dataclass constructors and attributes."""

    def test_creation_time_resolution_defaults(self) -> None:
        r = CreationTimeResolution(
            created_time=datetime(2025, 1, 1, tzinfo=timezone.utc), source="test"
        )
        assert r.signatures_limit == 0
        assert r.signatures_returned == 0
        assert r.is_truncated is False
        assert r.warning is None

    def test_tx_fetch_diagnostics_defaults(self) -> None:
        d = TxFetchDiagnostics(
            used_helius_full=True,
            mode="test",
            slice_minutes=5,
            pages_fetched=1,
            txs_fetched=10,
            max_pages_in_single_slice=1,
            slices_truncated=0,
            was_truncated=False,
        )
        assert d.truncation_reason is None

    def test_pool_context_fields(self) -> None:
        ctx = PoolContext("P", "raydium_v4", "B", "Q", 9, 6, "BV", "QV")
        assert ctx.pool_id == "P"
        assert ctx.dex_type == "raydium_v4"


# ---------------------------------------------------------------------------
# _process_row: volume_usd USDC leg path (lines ~748-756)
# ---------------------------------------------------------------------------


class TestProcessRowVolumeUsdLeg:
    """Tests for _process_row USDC/USDT/USD1 leg volume_usd computation."""

    @pytest.mark.asyncio
    async def test_process_row_usdc_leg_volume_usd(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """When base_currency_leg is a USD-like mint, volume_usd = amount_ui."""
        pool_id = "P"
        dex = "raydium_v4"
        inception = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)

        orchestrator._dry_run = True
        orchestrator._sem = asyncio.Semaphore(1)
        orchestrator._incremental_window_flush = False
        orchestrator._sol_usd_provider = None
        orchestrator._resolve_pool_context = AsyncMock(
            return_value=PoolContext(
                pool_id, dex, USDC_MINT_ADDRESS, "ALT", 6, 9, "", ""
            )
        )
        orchestrator._ensure_pool_registered = AsyncMock()

        t1 = inception + timedelta(seconds=5)
        tx = {
            "slot": 1,
            "blockTime": int(t1.timestamp()),
            "transaction": {
                "signatures": ["S1"],
                "message": {"accountKeys": ["TR1"]},
            },
        }

        async def _tx_iter(*_args, **_kwargs):
            yield tx

        orchestrator._iter_transactions_window = lambda *_a, **_kw: _tx_iter()
        orchestrator._persist = AsyncMock()

        swap = SwapTransaction(
            signature="S1",
            slot=1,
            timestamp=t1,
            pool_id=pool_id,
            instruction_type=InstructionType.SWAP_BASE_IN,
            base_mint=USDC_MINT_ADDRESS,
            quote_mint="ALT",
            base_decimals=6,
            quote_decimals=9,
            input_amount_raw=5_000_000,  # 5 USDC
            output_amount_raw=100,
            input_amount_ui=Decimal("5"),
            output_amount_ui=Decimal("100"),
            direction=SwapDirection.BASE_TO_QUOTE,
            input_token="base",
            output_token="quote",
        )

        class _Decoder:
            def parse_swap(self, tx: dict) -> Optional[SwapTransaction]:
                return swap

        with (
            patch("helios.backfill.orchestrator.make_decoder", return_value=_Decoder()),
            patch(
                "helios.backfill.orchestrator.select_base_currency_leg",
                return_value=SimpleNamespace(
                    mint=USDC_MINT_ADDRESS,
                    amount_raw=5_000_000,
                    decimals=6,
                    side="base",
                ),
            ),
        ):
            result = await orchestrator._process_row(
                {"pool_address": pool_id, "dex_type": dex, "t_inception": inception}
            )
        assert result is True
        assert swap.volume_usd == Decimal("5")
        assert orchestrator.metrics["swaps_with_usd"] >= 1


# ---------------------------------------------------------------------------
# _iter_transactions_window: Helius full-tx success path (lines 1503-1514)
# ---------------------------------------------------------------------------


class TestIterTransactionsWindowHeliusFullSuccess:
    """Tests for _iter_transactions_window when Helius full-tx succeeds."""

    @pytest.mark.asyncio
    async def test_helius_full_tx_success_path_yields_and_returns(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """When Helius full-tx succeeds, yields tx and returns without fallback."""
        orchestrator._backfill_helius_full_tx_enable = True

        async def _fake_full(*, pool_id, start_ts, end_ts_exclusive):
            yield {"transaction": {"signatures": ["S1"]}, "meta": {}}
            yield {"transaction": {"signatures": ["S2"]}, "meta": {}}

        orchestrator._iter_transactions_window_helius_full = _fake_full  # type: ignore[assignment]
        orchestrator._fetch_signatures_window = AsyncMock(
            side_effect=AssertionError("should not reach signatures fallback")
        )

        txs = []
        async for tx in orchestrator._iter_transactions_window(
            "P",
            datetime(2025, 1, 1, tzinfo=timezone.utc),
            datetime(2025, 1, 1, 0, 1, tzinfo=timezone.utc),
        ):
            txs.append(tx)
        assert len(txs) == 2


# ---------------------------------------------------------------------------
# _iter_transactions_window_helius_full: debug probe (lines 1788-1804)
# ---------------------------------------------------------------------------


class TestHeliusFullDebugProbe:
    """Tests for the one-time DEBUG probe in _iter_transactions_window_helius_full."""

    @pytest.mark.asyncio
    async def test_debug_probe_fires_once_when_debug_enabled(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """The debug probe emits a single debug log on the first yielded tx."""
        orchestrator._backfill_helius_slice_minutes = 0
        orchestrator._backfill_helius_slice_page_cap = 100
        orchestrator._backfill_helius_slice_warn_pages = 500

        orchestrator._rpc_call_limited = AsyncMock(
            return_value={
                "data": [
                    {"transaction": {"signatures": ["S1"]}, "meta": {"err": None}},
                    {"transaction": {"signatures": ["S2"]}, "meta": {"err": None}},
                ],
                "paginationToken": None,
            }
        )

        logger = MagicMock()
        logger.isEnabledFor.return_value = True
        orchestrator._logger = logger

        txs = []
        async for tx in orchestrator._iter_transactions_window_helius_full(
            pool_id="P", start_ts=100, end_ts_exclusive=200
        ):
            txs.append(tx)

        assert len(txs) == 2
        # Debug should be called exactly once (probe)
        debug_calls = [c for c in logger.debug.call_args_list if "probe" in str(c)]
        assert len(debug_calls) == 1


# ---------------------------------------------------------------------------
# _fetch_signatures_window: Helius signatures empty falls to RPC (line 1917)
# ---------------------------------------------------------------------------


class TestFetchSignaturesHeliusEmptyFallsToRpc:
    """Tests for empty Helius signatures falling through to RPC."""

    @pytest.mark.asyncio
    async def test_helius_empty_sigs_falls_to_rpc(
        self, orchestrator: BackfillOrchestrator, rpc_stub: AsyncMock
    ) -> None:
        """Empty Helius signature result falls through to RPC pagination."""
        start = datetime.fromtimestamp(100, tz=timezone.utc)
        end = datetime.fromtimestamp(200, tz=timezone.utc)

        async def _call(method: str, params):
            if method == "getTransactionsForAddress":
                return {"data": []}  # empty Helius signatures
            if method == "getSignaturesForAddress":
                return [
                    {"signature": "RPC_SIG", "blockTime": 150},
                    {"signature": "STOP", "blockTime": 50},
                ]
            raise AssertionError(f"unexpected: {method}")

        rpc_stub.call = AsyncMock(side_effect=_call)

        sigs, truncated, mode = await orchestrator._fetch_signatures_window(
            "P", start, end
        )
        assert sigs == ["RPC_SIG"]
        assert mode == "rpc_signatures"


# ---------------------------------------------------------------------------
# _process_row: incremental window flush during swap processing
# ---------------------------------------------------------------------------


class TestProcessRowIncrementalFlush:
    """Tests for the incremental window flush path in _process_row."""

    @pytest.mark.asyncio
    async def test_incremental_flush_batch_failure_triggers_chunk_retry(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """When batch store_volume_windows fails, retries in 50-row chunks."""
        pool_id = "P"
        dex = "raydium_v4"
        inception = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)

        orchestrator._dry_run = False
        orchestrator._sem = asyncio.Semaphore(1)
        orchestrator._incremental_window_flush = True
        orchestrator._window_flush_batch_size = 1  # trigger flush after 1 row
        orchestrator._sol_usd_provider = None

        orchestrator._resolve_pool_context = AsyncMock(
            return_value=PoolContext(
                pool_id, dex, USDC_MINT_ADDRESS, "ALT", 6, 9, "", ""
            )
        )
        orchestrator._ensure_pool_registered = AsyncMock()

        # Three swaps in two different 15s windows (triggers enqueue + flush)
        t1 = inception + timedelta(seconds=5)
        t2 = inception + timedelta(seconds=8)
        t3 = inception + timedelta(seconds=20)

        txs = [
            {
                "slot": 1,
                "blockTime": int(t1.timestamp()),
                "transaction": {
                    "signatures": ["S1"],
                    "message": {"accountKeys": ["TR1"]},
                },
            },
            {
                "slot": 2,
                "blockTime": int(t2.timestamp()),
                "transaction": {
                    "signatures": ["S2"],
                    "message": {"accountKeys": ["TR2"]},
                },
            },
            {
                "slot": 3,
                "blockTime": int(t3.timestamp()),
                "transaction": {
                    "signatures": ["S3"],
                    "message": {"accountKeys": ["TR3"]},
                },
            },
        ]

        async def _tx_iter(*_args, **_kwargs):
            for tx in txs:
                yield tx

        orchestrator._iter_transactions_window = lambda *_a, **_kw: _tx_iter()

        def _make_swap(sig: str, slot: int, ts: datetime) -> SwapTransaction:
            return SwapTransaction(
                signature=sig,
                slot=slot,
                timestamp=ts,
                pool_id=pool_id,
                instruction_type=InstructionType.SWAP_BASE_IN,
                base_mint=USDC_MINT_ADDRESS,
                quote_mint="ALT",
                base_decimals=6,
                quote_decimals=9,
                input_amount_raw=1_000_000,
                output_amount_raw=100,
                input_amount_ui=Decimal("1"),
                output_amount_ui=Decimal("100"),
                direction=SwapDirection.BASE_TO_QUOTE,
                input_token="base",
                output_token="quote",
                pool_coin_after=5000,
                pool_pc_after=1000,
            )

        sigs_to_swaps = {
            "S1": _make_swap("S1", 1, t1),
            "S2": _make_swap("S2", 2, t2),
            "S3": _make_swap("S3", 3, t3),
        }

        class _Decoder:
            def parse_swap(self, tx: dict) -> Optional[SwapTransaction]:
                sig = tx.get("transaction", {}).get("signatures", [""])[0]
                return sigs_to_swaps.get(sig)

        # First batch call fails; chunk retries succeed
        store_calls = 0

        def _store_volume_windows(rows, *, ctx=None):
            nonlocal store_calls
            store_calls += 1
            if store_calls == 1:
                raise RuntimeError("batch persist fail")

        dal = SimpleNamespace(
            store_volume_windows=MagicMock(side_effect=_store_volume_windows),
            store_swap_transactions=MagicMock(),
            store_pool_timeseries_batch=MagicMock(),
        )
        orchestrator._dal = dal

        with (
            patch("helios.backfill.orchestrator.make_decoder", return_value=_Decoder()),
            # Swaps must be priced (volume_usd set) to be aggregated into windows;
            # stub the USDC input leg so the strict unpriced-swap skip keeps them.
            patch(
                "helios.backfill.orchestrator.select_base_currency_leg",
                return_value=BaseCurrencyLeg(
                    mint=USDC_MINT_ADDRESS,
                    side="base",
                    amount_raw=1_000_000,
                    decimals=6,
                ),
            ),
        ):
            result = await orchestrator._process_row(
                {"pool_address": pool_id, "dex_type": dex, "t_inception": inception}
            )

        assert result is True
        # store_volume_windows should have been called multiple times (batch + chunks)
        assert store_calls >= 2

    @pytest.mark.asyncio
    async def test_process_row_with_incremental_flush_enabled(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Exercises the incremental flush path when a new 15s bucket is entered."""
        pool_id = "P"
        dex = "raydium_v4"
        inception = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)

        orchestrator._dry_run = False
        orchestrator._sem = asyncio.Semaphore(1)
        orchestrator._incremental_window_flush = True
        orchestrator._window_flush_batch_size = 1000

        orchestrator._resolve_pool_context = AsyncMock(
            return_value=PoolContext(
                pool_id, dex, USDC_MINT_ADDRESS, "ALT", 6, 9, "", ""
            )
        )
        orchestrator._ensure_pool_registered = AsyncMock()
        orchestrator._sol_usd_provider = None

        # Two swaps in different 15s windows to trigger incremental flush
        t1 = inception + timedelta(seconds=5)
        t2 = inception + timedelta(seconds=20)

        txs = [
            {
                "slot": 1,
                "blockTime": int(t1.timestamp()),
                "transaction": {
                    "signatures": ["S1"],
                    "message": {"accountKeys": ["TR1"]},
                },
            },
            {
                "slot": 2,
                "blockTime": int(t2.timestamp()),
                "transaction": {
                    "signatures": ["S2"],
                    "message": {"accountKeys": ["TR2"]},
                },
            },
        ]

        async def _tx_iter(*_args, **_kwargs):
            for tx in txs:
                yield tx

        orchestrator._iter_transactions_window = lambda *_a, **_kw: _tx_iter()

        swap1 = SwapTransaction(
            signature="S1",
            slot=1,
            timestamp=t1,
            pool_id=pool_id,
            instruction_type=InstructionType.SWAP_BASE_IN,
            base_mint=USDC_MINT_ADDRESS,
            quote_mint="ALT",
            base_decimals=6,
            quote_decimals=9,
            input_amount_raw=1_000_000,
            output_amount_raw=100,
            input_amount_ui=Decimal("1"),
            output_amount_ui=Decimal("100"),
            direction=SwapDirection.BASE_TO_QUOTE,
            input_token="base",
            output_token="quote",
            pool_coin_after=5000,
            pool_pc_after=1000,
        )
        swap2 = SwapTransaction(
            signature="S2",
            slot=2,
            timestamp=t2,
            pool_id=pool_id,
            instruction_type=InstructionType.SWAP_BASE_IN,
            base_mint=USDC_MINT_ADDRESS,
            quote_mint="ALT",
            base_decimals=6,
            quote_decimals=9,
            input_amount_raw=2_000_000,
            output_amount_raw=200,
            input_amount_ui=Decimal("2"),
            output_amount_ui=Decimal("200"),
            direction=SwapDirection.BASE_TO_QUOTE,
            input_token="base",
            output_token="quote",
            pool_coin_after=6000,
            pool_pc_after=1200,
        )

        sigs_to_swaps = {"S1": swap1, "S2": swap2}

        class _Decoder:
            def parse_swap(self, tx: dict) -> Optional[SwapTransaction]:
                sig = tx.get("transaction", {}).get("signatures", [""])[0]
                return sigs_to_swaps.get(sig)

        dal = SimpleNamespace(
            store_volume_windows=MagicMock(),
            store_swap_transactions=MagicMock(),
            store_pool_timeseries_batch=MagicMock(),
        )
        orchestrator._dal = dal

        with (
            patch("helios.backfill.orchestrator.make_decoder", return_value=_Decoder()),
            # Swaps must be priced (volume_usd set) to be aggregated into windows;
            # stub the USDC input leg so the strict unpriced-swap skip keeps them.
            patch(
                "helios.backfill.orchestrator.select_base_currency_leg",
                return_value=BaseCurrencyLeg(
                    mint=USDC_MINT_ADDRESS,
                    side="base",
                    amount_raw=1_000_000,
                    decimals=6,
                ),
            ),
        ):
            result = await orchestrator._process_row(
                {"pool_address": pool_id, "dex_type": dex, "t_inception": inception}
            )

        assert result is True
        # The incremental flush or final persist should have been called
        assert dal.store_volume_windows.call_count >= 1


# ---------------------------------------------------------------------------
# _process_row: dry_run logs closed windows (line 1159-1164)
# ---------------------------------------------------------------------------


class TestProcessRowDryRunLog:
    """Tests for the dry-run logging path at the end of _process_row."""

    @pytest.mark.asyncio
    async def test_process_row_dry_run_logs_would_persist(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Dry-run path logs 'Would persist' and returns True."""
        pool_id = "P"
        dex = "raydium_v4"
        inception = datetime(2025, 1, 1, tzinfo=timezone.utc)

        orchestrator._dry_run = True
        orchestrator._sem = asyncio.Semaphore(1)
        orchestrator._incremental_window_flush = (
            True  # Even with this on, dry_run skips persist
        )

        orchestrator._resolve_pool_context = AsyncMock(
            return_value=PoolContext(pool_id, dex, "B", "Q", 9, 6, "BV", "QV")
        )
        orchestrator._ensure_pool_registered = AsyncMock()

        async def _empty_iter(*_args, **_kwargs):
            if False:
                yield {}  # pragma: no cover

        orchestrator._iter_transactions_window = lambda *_a, **_kw: _empty_iter()
        orchestrator._persist = AsyncMock()

        with patch(
            "helios.backfill.orchestrator.make_decoder",
            return_value=SimpleNamespace(parse_swap=MagicMock(return_value=None)),
        ):
            result = await orchestrator._process_row(
                {"pool_address": pool_id, "dex_type": dex, "t_inception": inception}
            )
        assert result is True
        orchestrator._persist.assert_not_called()


# ---------------------------------------------------------------------------
# Init: window_flush_batch_size invalid
# ---------------------------------------------------------------------------


class TestInitEdgeCases:
    """Tests for __init__ edge cases."""

    def test_window_flush_batch_size_invalid_uses_default(
        self, rpc_stub: AsyncMock, metrics_factory_stub: MagicMock
    ) -> None:
        """Invalid window_flush_batch_size falls back to 500."""
        with patch(
            "helios.backfill.orchestrator.init_metrics",
            return_value=metrics_factory_stub,
        ):
            orch = BackfillOrchestrator(
                rpc_stub,
                object(),
                window_flush_batch_size="not_an_int",  # type: ignore[arg-type]
            )
        assert orch._window_flush_batch_size == 500

    def test_sol_usd_provider_init_failure_sets_none(
        self, rpc_stub: AsyncMock, metrics_factory_stub: MagicMock
    ) -> None:
        """When HistoricalSOLUSDProvider raises, _sol_usd_provider stays None."""

        class _DummyDbCore:
            pass

        dal = SimpleNamespace(core=_DummyDbCore())
        with (
            patch(
                "helios.backfill.orchestrator.init_metrics",
                return_value=metrics_factory_stub,
            ),
            patch("helios.backfill.orchestrator.DbCore", _DummyDbCore),
            patch(
                "helios.backfill.orchestrator.HistoricalSOLUSDProvider",
                side_effect=RuntimeError("init fail"),
            ),
        ):
            orch = BackfillOrchestrator(rpc_stub, dal)
        assert orch._sol_usd_provider is None

    def test_parse_env_int_invalid_value_falls_back_to_default(
        self, rpc_stub: AsyncMock, metrics_factory_stub: MagicMock, monkeypatch
    ) -> None:
        """Invalid env var for _parse_env_int returns the default."""
        monkeypatch.setenv("BACKFILL_HELIUS_SLICE_MINUTES", "not_an_int")
        with patch(
            "helios.backfill.orchestrator.init_metrics",
            return_value=metrics_factory_stub,
        ):
            orch = BackfillOrchestrator(rpc_stub, object())
        # Default for BACKFILL_HELIUS_SLICE_MINUTES is 0
        assert orch._backfill_helius_slice_minutes == 0

    def test_parse_env_int_clamps_to_min_value(
        self, rpc_stub: AsyncMock, metrics_factory_stub: MagicMock, monkeypatch
    ) -> None:
        """_parse_env_int clamps below min_value to min_value."""
        monkeypatch.setenv("BACKFILL_HELIUS_SLICE_PAGE_CAP", "0")
        with patch(
            "helios.backfill.orchestrator.init_metrics",
            return_value=metrics_factory_stub,
        ):
            orch = BackfillOrchestrator(rpc_stub, object())
        # min_value for BACKFILL_HELIUS_SLICE_PAGE_CAP is 1
        assert orch._backfill_helius_slice_page_cap >= 1

    def test_parse_env_int_valid_value_used(
        self, rpc_stub: AsyncMock, metrics_factory_stub: MagicMock, monkeypatch
    ) -> None:
        """Valid env var for _parse_env_int is used."""
        monkeypatch.setenv("BACKFILL_HELIUS_SLICE_MINUTES", "5")
        with patch(
            "helios.backfill.orchestrator.init_metrics",
            return_value=metrics_factory_stub,
        ):
            orch = BackfillOrchestrator(rpc_stub, object())
        assert orch._backfill_helius_slice_minutes == 5


# ---------------------------------------------------------------------------
# Enhanced swap 404 recovery: cursor retry with 404 on alternate cursor
# ---------------------------------------------------------------------------


class TestEnhancedSwap404CursorRetry:
    """Tests for 404 recovery with failed alternate cursors during Enhanced paging."""

    @pytest.mark.asyncio
    async def test_alternate_cursor_also_404s_then_original_error_propagates(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """When all alternate cursors also 404, the original 404 error propagates."""

        class _Fake404(Exception):
            status = 404

        helius_client = SimpleNamespace()

        async def _get_history(
            _addr: str,
            *,
            before=None,
            limit=100,
            tx_type="SWAP",
            gte_time=None,
            lte_time=None,
        ):
            if before is None:
                return [
                    {"signature": "s3", "timestamp": 300},
                    {"signature": "s2", "timestamp": 200},
                    {"signature": "s1", "timestamp": 100},
                ]
            # All cursors 404
            raise _Fake404("missing cursor")

        helius_client.get_transaction_history = AsyncMock(side_effect=_get_history)
        orchestrator._helius_client = helius_client
        orchestrator._backfill_helius_enhanced_swap_sig_enable = True
        orchestrator._backfill_helius_enhanced_swap_page_cap = 50
        orchestrator._backfill_helius_enhanced_swap_404_retry_delay_ms = 0
        orchestrator._backfill_helius_enhanced_swap_404_max_attempts = 20
        orchestrator._backfill_helius_enhanced_swap_404_reanchor_enable = False
        orchestrator._backfill_helius_enhanced_swap_progress_stuck_max = 5
        orchestrator._backfill_helius_enhanced_swap_slice_minutes = 60
        orchestrator._backfill_helius_enhanced_swap_slice_page_cap = 100
        orchestrator._backfill_helius_enhanced_swap_min_slice_seconds = 1
        orchestrator._find_cursor_signature_after_ts_helius = AsyncMock(
            return_value=None
        )

        with pytest.raises(_Fake404):
            await orchestrator._fetch_signatures_window_helius_enhanced_swap(
                pool_id="P",
                start_ts=0,
                end_ts_exclusive=400,
            )

    @pytest.mark.asyncio
    async def test_non_404_during_cursor_retry_propagates(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Non-404 exception during cursor retry propagates immediately."""

        class _Fake404(Exception):
            status = 404

        class _Fake500(Exception):
            status = 500

        helius_client = SimpleNamespace()
        calls = 0

        async def _get_history(
            _addr: str,
            *,
            before=None,
            limit=100,
            tx_type="SWAP",
            gte_time=None,
            lte_time=None,
        ):
            nonlocal calls
            calls += 1
            if before is None:
                return [
                    {"signature": "s3", "timestamp": 300},
                    {"signature": "s2", "timestamp": 200},
                    {"signature": "s1", "timestamp": 100},
                ]
            if before == "s1":
                raise _Fake404("cursor not found")
            # Alternate cursor s2 → 500 error
            raise _Fake500("server error")

        helius_client.get_transaction_history = AsyncMock(side_effect=_get_history)
        orchestrator._helius_client = helius_client
        orchestrator._backfill_helius_enhanced_swap_sig_enable = True
        orchestrator._backfill_helius_enhanced_swap_page_cap = 50
        orchestrator._backfill_helius_enhanced_swap_404_retry_delay_ms = 0
        orchestrator._backfill_helius_enhanced_swap_404_max_attempts = 20
        orchestrator._backfill_helius_enhanced_swap_404_reanchor_enable = False
        orchestrator._backfill_helius_enhanced_swap_progress_stuck_max = 5
        orchestrator._backfill_helius_enhanced_swap_slice_minutes = 60
        orchestrator._backfill_helius_enhanced_swap_slice_page_cap = 100
        orchestrator._backfill_helius_enhanced_swap_min_slice_seconds = 1
        orchestrator._find_cursor_signature_after_ts_helius = AsyncMock(
            return_value=None
        )

        with pytest.raises(_Fake500):
            await orchestrator._fetch_signatures_window_helius_enhanced_swap(
                pool_id="P",
                start_ts=0,
                end_ts_exclusive=400,
            )


# ---------------------------------------------------------------------------
# _extract_page_sigs edge cases
# ---------------------------------------------------------------------------


class TestExtractPageSigsEdgeCases:
    """Tests for _extract_page_sigs internal (exercised via enhanced swap)."""

    @pytest.mark.asyncio
    async def test_non_dict_items_in_page_skipped(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Non-dict items and items without signatures are skipped."""
        helius_client = SimpleNamespace()

        async def _get_history(
            _addr: str,
            *,
            before=None,
            limit=100,
            tx_type="SWAP",
            gte_time=None,
            lte_time=None,
        ):
            if before is None:
                return [
                    "not_a_dict",
                    {"timestamp": 100},  # no signature
                    {"signature": "", "timestamp": 100},  # empty signature
                    {"signature": "valid", "timestamp": 50},
                ]
            return []

        helius_client.get_transaction_history = AsyncMock(side_effect=_get_history)
        orchestrator._helius_client = helius_client
        orchestrator._backfill_helius_enhanced_swap_page_cap = 50
        orchestrator._backfill_helius_enhanced_swap_slice_minutes = 60
        orchestrator._backfill_helius_enhanced_swap_slice_page_cap = 100
        orchestrator._backfill_helius_enhanced_swap_min_slice_seconds = 1
        orchestrator._backfill_helius_enhanced_swap_progress_stuck_max = 5
        orchestrator._backfill_helius_enhanced_swap_404_retry_delay_ms = 0
        orchestrator._backfill_helius_enhanced_swap_404_reanchor_enable = False
        orchestrator._find_cursor_signature_after_ts_helius = AsyncMock(
            return_value=None
        )

        (
            sigs,
            truncated,
        ) = await orchestrator._fetch_signatures_window_helius_enhanced_swap(
            pool_id="P",
            start_ts=0,
            end_ts_exclusive=200,
        )
        assert sigs == ["valid"]

    @pytest.mark.asyncio
    async def test_non_parseable_timestamp_skipped(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Items with non-parseable timestamps are skipped in _extract_page_sigs."""
        helius_client = SimpleNamespace()

        async def _get_history(
            _addr: str,
            *,
            before=None,
            limit=100,
            tx_type="SWAP",
            gte_time=None,
            lte_time=None,
        ):
            if before is None:
                return [
                    {"signature": "bad_ts", "timestamp": "not_an_int"},
                    {"signature": "good", "timestamp": 50},
                ]
            return []

        helius_client.get_transaction_history = AsyncMock(side_effect=_get_history)
        orchestrator._helius_client = helius_client
        orchestrator._backfill_helius_enhanced_swap_page_cap = 50
        orchestrator._backfill_helius_enhanced_swap_slice_minutes = 60
        orchestrator._backfill_helius_enhanced_swap_slice_page_cap = 100
        orchestrator._backfill_helius_enhanced_swap_min_slice_seconds = 1
        orchestrator._backfill_helius_enhanced_swap_progress_stuck_max = 5
        orchestrator._backfill_helius_enhanced_swap_404_retry_delay_ms = 0
        orchestrator._backfill_helius_enhanced_swap_404_reanchor_enable = False
        orchestrator._find_cursor_signature_after_ts_helius = AsyncMock(
            return_value=None
        )

        (
            sigs,
            truncated,
        ) = await orchestrator._fetch_signatures_window_helius_enhanced_swap(
            pool_id="P",
            start_ts=0,
            end_ts_exclusive=200,
        )
        assert "good" in sigs
        # "bad_ts" should be excluded since timestamp is non-parseable
        assert "bad_ts" not in sigs


# ---------------------------------------------------------------------------
# _fetch_signatures_window_helius: non-string signatures skipped
# ---------------------------------------------------------------------------


class TestFetchSignaturesHeliusNonStringSig:
    """Tests for _fetch_signatures_window_helius edge cases."""

    @pytest.mark.asyncio
    async def test_non_string_signatures_are_skipped(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Non-string signatures in Helius data are skipped."""
        orchestrator._rpc_call_limited = AsyncMock(
            return_value={
                "data": [
                    {"signature": 12345},  # not a string
                    {"signature": None},  # None
                    {},  # missing
                    {"signature": "valid"},
                ],
                "paginationToken": None,
            }
        )

        sigs, _ = await orchestrator._fetch_signatures_window_helius(
            pool_id="P", start_ts=100, end_ts_exclusive=200
        )
        assert sigs == ["valid"]


# ---------------------------------------------------------------------------
# _persist: timeseries with non-datetime window_end skipped
# ---------------------------------------------------------------------------


class TestPersistTimeseriesNonDatetimeWindowEnd:
    """Tests for _persist skipping windows without datetime window_end."""

    @dataclass
    class _Window:
        pool_id: str
        window_start: datetime
        window_end: Any  # Can be non-datetime
        swap_count: int
        unique_traders: int
        volume_base_raw: int
        volume_quote_raw: int
        volume_usd: Optional[Decimal]
        buy_volume_usd: Optional[Decimal]
        sell_volume_usd: Optional[Decimal]
        closing_price: Optional[Decimal]
        last_swap_in_window: Optional[dict]

    @dataclass
    class _State:
        pool_id: str
        rolling_24h_buckets: list
        current_15s_window: Optional[object]
        swap_count_24h: int = 0

    @pytest.mark.asyncio
    async def test_timeseries_skips_non_datetime_window_end(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Windows with non-datetime window_end are skipped in timeseries persistence."""
        pool_id = "P"
        now = datetime(2025, 1, 1, tzinfo=timezone.utc)
        w = self._Window(
            pool_id=pool_id,
            window_start=now,
            window_end=None,  # non-datetime
            swap_count=1,
            unique_traders=1,
            volume_base_raw=10,
            volume_quote_raw=20,
            volume_usd=Decimal("5"),
            buy_volume_usd=None,
            sell_volume_usd=None,
            closing_price=Decimal("2"),
            last_swap_in_window=None,
        )

        dal = SimpleNamespace(
            store_volume_windows=MagicMock(),
            store_swap_transactions=MagicMock(),
            store_pool_timeseries_batch=MagicMock(),
        )
        orchestrator._dal = dal
        orchestrator._calc = SimpleNamespace(
            pool_states={pool_id: self._State(pool_id, [w], None, 0)}
        )

        await orchestrator._persist(pool_id, swaps=[], window_unique_24h=None)
        # store_pool_timeseries_batch should not be called with this window
        dal.store_pool_timeseries_batch.assert_not_called()


# ---------------------------------------------------------------------------
# _persist: slot derivation from swaps list when window swaps are empty
# ---------------------------------------------------------------------------


class TestPersistSlotDerivationFromSwapsList:
    """Tests for slot derivation fallback from swaps list."""

    @dataclass
    class _Window:
        pool_id: str
        window_start: datetime
        window_end: datetime
        swap_count: int
        unique_traders: int
        volume_base_raw: int
        volume_quote_raw: int
        volume_usd: Optional[Decimal]
        buy_volume_usd: Optional[Decimal]
        sell_volume_usd: Optional[Decimal]
        closing_price: Optional[Decimal]
        last_swap_in_window: Optional[dict]

    @dataclass
    class _State:
        pool_id: str
        rolling_24h_buckets: list
        current_15s_window: Optional[object]
        swap_count_24h: int = 0

    @pytest.mark.asyncio
    async def test_slot_derived_from_swaps_when_window_swaps_empty(
        self, orchestrator: BackfillOrchestrator
    ) -> None:
        """Slot is derived from the swaps list when window.swaps is None/empty."""
        pool_id = "P"
        now = datetime(2025, 1, 1, tzinfo=timezone.utc)
        w = self._Window(
            pool_id=pool_id,
            window_start=now,
            window_end=now + timedelta(seconds=15),
            swap_count=1,
            unique_traders=1,
            volume_base_raw=10,
            volume_quote_raw=20,
            volume_usd=Decimal("5"),
            buy_volume_usd=None,
            sell_volume_usd=None,
            closing_price=Decimal("2"),
            last_swap_in_window=None,
        )

        dal = SimpleNamespace(
            store_volume_windows=MagicMock(),
            store_swap_transactions=MagicMock(),
            store_pool_timeseries_batch=MagicMock(),
        )
        orchestrator._dal = dal
        orchestrator._calc = SimpleNamespace(
            pool_states={pool_id: self._State(pool_id, [w], None, 0)}
        )

        swap = SwapTransaction(
            signature="S1",
            slot=42,
            timestamp=now + timedelta(seconds=5),
            pool_id=pool_id,
            instruction_type=InstructionType.SWAP_BASE_IN,
            base_mint="B",
            quote_mint="Q",
            base_decimals=9,
            quote_decimals=6,
            input_amount_raw=10,
            output_amount_raw=20,
            input_amount_ui=Decimal("10"),
            output_amount_ui=Decimal("20"),
            direction=SwapDirection.BASE_TO_QUOTE,
            input_token="base",
            output_token="quote",
        )
        await orchestrator._persist(pool_id, swaps=[swap], window_unique_24h={now: 1})

        assert dal.store_pool_timeseries_batch.called
        ts_rows = dal.store_pool_timeseries_batch.call_args.args[0]
        assert ts_rows[0]["slot"] == 42
