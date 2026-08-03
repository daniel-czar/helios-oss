import pytest
import threading
from decimal import Decimal
from datetime import datetime, timezone, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from helios.trading.price_oracle import PriceOracle
from helios.orchestrator.rpc_pipeline_orchestrator import RpcPipelineOrchestrator
from helios.config import AppConfig
from helios.database.core import DbCore
from helios.database.pipeline import PipelineDataAccess


@pytest.fixture
def mock_config():
    # Use a real AppConfig instance so new config attributes
    # (e.g. DECODER_PROBE_TTL_SECONDS, REAPER_*) are present.
    conf = AppConfig()
    # Defaults for SOL/USD feed
    conf.SOL_USD_CANARY_TTL_SECONDS = 300
    conf.REFPRICE_SNAPSHOT_INTERVAL_SECONDS = 1
    conf.CANARY_STOP_DIFF_PCT = 0.05
    conf.CANARY_CLEAR_DIFF_PCT = 0.02
    conf.CANARY_STOP_SUSTAIN_SECONDS = 3  # keep small for tests
    conf.CANARY_CLEAR_SUSTAIN_SECONDS = 2
    conf.CANARY_GUARD_AUTO_CLEAR = True
    conf.CANARY_GUARD_DRY_RUN = True  # override per-test when needed
    conf.ENABLE_SOL_USD_CANARY = True
    conf.ENABLE_CANARY_TIMESERIES = True
    conf.ENABLE_SOL_USD_CANARY_GUARD = True
    conf.ENABLE_CANARY_ALERTS = False
    conf.COINGECKO_API_BASE_URL = "https://mock"
    conf.COINGECKO_CB_FAILURES = 3
    conf.COINGECKO_CB_RECOVERY_SECONDS = 5
    conf.CB_HALF_OPEN_MAX_SUCCESSES = 1
    conf.PRICE_ORACLE_CACHE_TTL_SECONDS = 60
    conf.SOL_USD_FALLBACK_PRICE = Decimal("200")
    conf.SOL_USD_FALLBACK_DISPLAY = 200.0
    conf.LAMPORTS_PER_SOL = 1_000_000_000
    # HTTP client timeout for price oracle
    conf.PRICE_ORACLE_API_TIMEOUT_SECONDS = 5
    # Required Helius fields for orchestrator construction in these tests
    conf.HELIUS_API_KEY = ""
    conf.HELIUS_RPC_URL = "https://dummy"
    conf.HELIUS_WSS_URL = "wss://dummy"
    conf.HELIUS_ENHANCED_API_BASE = "https://dummy"
    # Needed by orchestrator init paths
    conf.ENABLE_LIFECYCLE_PROCESSOR = False
    conf.REAPER_ENABLED = False
    conf.LABELLER_ENABLED = False
    conf.POOL_DISCOVERY_ENABLE = False
    conf.ENABLE_DISCOVERY_RAYDIUM_V4 = False
    conf.ENABLE_ENHANCED_DISCOVERY_RAYDIUM_V4 = False
    conf.ENABLE_VOLUME_TRACKING = False
    conf.ENABLE_UNIQUE_TRADERS = False
    conf.ENABLE_PER_STATUS_SAMPLING = True
    conf.SAMPLE_EARLY_EVERY_N = 4
    conf.SAMPLE_LATE_EVERY_M = 20
    conf.ENABLE_CYCLE_INDEX_PERSISTENCE = True
    conf.RAYDIUM_V4_PROGRAM = ""
    conf.RAYDIUM_CLMM_PROGRAM = ""
    return conf


@pytest.fixture
def mock_pipeline():
    return MagicMock(spec=PipelineDataAccess)


@pytest.fixture
def mock_core():
    return MagicMock(spec=DbCore)


@pytest.mark.asyncio
class TestPriceOracleLogic:
    async def test_fail_safe_returns_none(self, mock_config):
        """When canary is unavailable, best_effort returns None; display uses fallback."""
        oracle = PriceOracle(mock_config)

        # In the current implementation, best-effort only consults the canary
        # and does not perform any external refresh.
        price = await oracle.get_best_effort_sol_usd()
        assert price is None

        display_price = await oracle.get_sol_usd_display()
        assert display_price == Decimal("200.0")

    async def test_best_effort_uses_canary_only(self, mock_config):
        """Best-effort SOL/USD returns the canary price when fresh."""
        oracle = PriceOracle(mock_config)

        now = datetime.now(timezone.utc)
        oracle.update_canary(Decimal("105.0"), now)

        price = await oracle.get_best_effort_sol_usd()
        assert price == Decimal("105.0")

    async def test_update_canary_coerces_price_and_tz_aware_timestamp(
        self, mock_config
    ) -> None:
        """Canary updates coerce non-Decimal prices and make naive timestamps UTC."""
        logger = MagicMock()
        oracle = PriceOracle(mock_config, logger=logger)

        oracle.update_canary(105.0, datetime.now())
        canary = oracle.get_canary()
        assert canary is not None
        price, ts = canary
        assert price == Decimal("105.0")
        assert ts.tzinfo is not None

    async def test_canary_ttl_expiry_returns_none(self, mock_config) -> None:
        """Stale canary values are treated as unavailable after TTL."""
        mock_config.SOL_USD_CANARY_TTL_SECONDS = 1
        oracle = PriceOracle(mock_config)
        oracle.update_canary(
            Decimal("105.0"), datetime.now(timezone.utc) - timedelta(seconds=2)
        )
        assert oracle.get_canary() is None
        assert await oracle.get_best_effort_sol_usd() is None

    async def test_lamports_to_usd_uses_fallback_when_canary_missing(
        self, mock_config
    ) -> None:
        """Fee-calculation conversion falls back to display price when canary is missing."""
        logger = MagicMock()
        oracle = PriceOracle(mock_config, logger=logger)

        out = await oracle.lamports_to_usd(500_000_000)
        assert out == Decimal("100.0")
        assert logger.warning.called

    async def test_lamports_to_usd_negative_lamports_returns_zero(
        self, mock_config
    ) -> None:
        """Negative lamports are rejected with a zero value."""
        logger = MagicMock()
        oracle = PriceOracle(mock_config, logger=logger)

        out = await oracle.lamports_to_usd(-1)
        assert out == Decimal("0")
        logger.warning.assert_called()

    async def test_best_effort_increments_unavailable_metric(self, mock_config) -> None:
        """When canary is missing, best-effort increments the unavailable counter (if present)."""
        metrics = MagicMock()
        metrics.c_sol_usd_unavailable_total.inc = MagicMock()
        oracle = PriceOracle(mock_config, metrics=metrics)

        assert await oracle.get_best_effort_sol_usd() is None
        metrics.c_sol_usd_unavailable_total.inc.assert_called_once()

    async def test_get_canary_with_confidence_returns_pools_used_copy(
        self, mock_config
    ) -> None:
        """Canary-with-confidence includes pools_used and does not retain caller list reference."""
        oracle = PriceOracle(mock_config)
        pools = ["P1", "P2"]
        now = datetime.now(timezone.utc)
        oracle.update_canary(Decimal("123.0"), now, confidence="HIGH", pools_used=pools)
        pools.append("P3")

        out = oracle.get_canary_with_confidence()
        assert out is not None
        price, ts, confidence, pools_used = out
        assert price == Decimal("123.0") and ts == now and confidence == "HIGH"
        assert pools_used == ["P1", "P2"]

    async def test_lamports_to_usd_uses_canary_when_fresh(self, mock_config) -> None:
        """Fee conversion uses canary price when available (no fallback warning)."""
        logger = MagicMock()
        oracle = PriceOracle(mock_config, logger=logger)
        oracle.update_canary(Decimal("150.0"), datetime.now(timezone.utc))

        out = await oracle.lamports_to_usd(1_000_000_000)
        assert out == Decimal("150.0")
        logger.warning.assert_not_called()

    async def test_update_canary_invalid_price_does_not_override_existing(
        self, mock_config
    ) -> None:
        """Invalid price input does not clobber a previously stored canary."""
        oracle = PriceOracle(mock_config)
        now = datetime.now(timezone.utc)
        oracle.update_canary(Decimal("111.0"), now)

        class _BadStr:
            def __str__(self) -> str:  # noqa: D401
                raise RuntimeError("nope")

        oracle.update_canary(_BadStr(), datetime.now(timezone.utc))  # type: ignore[arg-type]
        assert oracle.get_canary() == (Decimal("111.0"), now)

    async def test_get_canary_with_confidence_stale_returns_none(
        self, mock_config
    ) -> None:
        """Confidence canary respects TTL and returns None when stale."""
        mock_config.SOL_USD_CANARY_TTL_SECONDS = 1
        oracle = PriceOracle(mock_config)
        oracle.update_canary(
            Decimal("100.0"),
            datetime.now(timezone.utc) - timedelta(seconds=2),
            confidence="HIGH",
        )
        assert oracle.get_canary_with_confidence() is None


def test_thread_safety(mock_config):
    oracle = PriceOracle(mock_config)
    errors = []

    def writer():
        for i in range(200):
            oracle.update_canary(Decimal(f"{i}.0"), datetime.now(timezone.utc))

    def reader():
        for _ in range(200):
            try:
                res = oracle.get_canary()
                if res:
                    assert isinstance(res[0], Decimal)
            except Exception as e:
                errors.append(e)

    t1 = threading.Thread(target=writer)
    t2 = threading.Thread(target=reader)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert not errors


@pytest.mark.asyncio
class TestOpsGuardLoop:
    async def test_persist_last_values_and_timeseries_dry_run(
        self, mock_config, mock_pipeline, mock_core, mock_reaper_dal
    ):
        """Ops loop persists oracle last-values; does not write `trading:paused`."""
        orch = RpcPipelineOrchestrator(
            mock_config, mock_pipeline, mock_core, mock_reaper_dal
        )
        orch._running = True
        # Stub oracle values
        now = datetime.now(timezone.utc)
        orch._price_oracle = MagicMock()
        orch._price_oracle.get_canary_with_confidence = MagicMock(
            return_value=(Decimal("98"), now, "HIGH", ["P1"])
        )

        async def fake_sleep(_sec: float) -> None:
            orch._running = False  # stop after first iteration

        async def fake_to_thread(fn, /, *args, **kwargs):
            return fn(*args, **kwargs)

        with (
            patch("asyncio.sleep", new=fake_sleep),
            patch("asyncio.to_thread", new=fake_to_thread),
        ):
            await orch._run_ops_guard_loop()

        # pipeline_state writes for oracle last values
        keys = [
            call_args[0][0]
            for call_args in mock_pipeline.set_pipeline_state_value.call_args_list
        ]
        assert "sol_usd_oracle_price" in keys
        assert "sol_usd_oracle_timestamp" in keys
        assert "sol_usd_oracle_confidence" in keys
        assert "sol_usd_oracle_pools_used" in keys

        assert "trading:paused" not in keys


@pytest.mark.asyncio
class TestStartupSafety:
    async def test_start_sets_reference_pool_none_when_missing(
        self, mock_config, mock_pipeline, mock_core, mock_reaper_dal
    ):
        orch = RpcPipelineOrchestrator(
            mock_config, mock_pipeline, mock_core, mock_reaper_dal
        )

        mock_pipeline.get_pools_by_status.return_value = [
            {
                "pool_address": "addr1",
                "program_id": "pid",
                "token1_address": "t1",
                "token2_address": "t2",
                "token1_account": "a",
                "token2_account": "b",
                "status": "ACTIVE",
                "is_reference_pool": False,
            }
        ]

        # Patch network-bound resources with async mocks
        orch._helius = MagicMock()
        orch._helius.__aenter__ = AsyncMock(return_value=None)
        orch._ws = MagicMock()
        orch._ws.connect = AsyncMock(return_value=None)
        orch._ws.close = AsyncMock(return_value=None)
        orch._pool_log_mux = MagicMock()
        orch._pool_log_mux.connect = AsyncMock(return_value=None)
        orch._pool_log_mux.close = AsyncMock(return_value=None)
        orch._slots = MagicMock()
        orch._slots.initialize = AsyncMock(return_value=None)
        orch._tx = MagicMock()
        orch._tx.start = AsyncMock(return_value=None)
        orch._tx.stop = AsyncMock(return_value=None)
        orch._cycle_state = MagicMock()
        orch._cycle_state.initialize = AsyncMock(return_value=None)
        orch._build_pipeline = MagicMock(return_value=MagicMock())

        await orch.start()
        mock_pipeline.get_pools_by_status.assert_called_once()
        assert orch._reference_pool is None
