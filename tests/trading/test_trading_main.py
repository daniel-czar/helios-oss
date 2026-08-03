# tests/trading/test_trading_main.py

"""
Trading Service main entry point tests.

Clean implementation with essential functionality only and simple, reliable mocking.
Avoids complex async operations and database connections to prevent hanging issues.
"""

import pytest
import asyncio
import base58
import logging
import signal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call
from solders.keypair import Keypair

from helios.trading import main
from helios.constants import USDC_MINT_ADDRESS, USD1_MINT_ADDRESS
from helios.trading.main import TradingService


@pytest.fixture(autouse=True)
def _mock_honest_bankroll_bootstrap(mocker):
    """Keep service-initialization tests isolated from bootstrap/startup internals."""
    mocker.patch(
        "helios.trading.main.ensure_honest_bankroll_bootstrap",
        new_callable=AsyncMock,
    )
    mocker.patch(
        "helios.trading.main.validate_phase0_pool_role_runtime",
        new_callable=AsyncMock,
        return_value=SimpleNamespace(
            committee_rows_checked=0,
            active_tradable_rows_checked=0,
            active_tradable_unresolved_rows=0,
            active_tradable_inconsistent_rows=0,
            requires_resolved_read_gate=False,
        ),
    )
    mocker.patch(
        "helios.trading.main.validate_usd1_settlement_runtime_routes",
        new_callable=AsyncMock,
    )
    return mocker.patch(
        "helios.trading.main.verify_stable_atas",
        new_callable=AsyncMock,
    )


class TestWalletConfiguration:
    """Test wallet configuration and validation."""

    @pytest.fixture
    def mock_env_without_key(self, mocker):
        """Mock environment without wallet key."""
        # Don't clear all env vars, just remove the wallet key
        mocker.patch.dict("os.environ", {"TRADING_WALLET_PRIVATE_KEY": ""}, clear=False)

    @pytest.fixture
    def mock_env_with_invalid_key(self, mocker):
        """Mock environment with invalid wallet key."""
        mocker.patch.dict("os.environ", {"TRADING_WALLET_PRIVATE_KEY": "invalid_key"})

    @pytest.fixture
    def mock_env_with_valid_key(self, mocker):
        """Mock environment with valid wallet key."""
        # Generate a real keypair for testing
        keypair = Keypair()
        private_key_b58 = base58.b58encode(bytes(keypair)).decode("utf-8")
        mocker.patch.dict("os.environ", {"TRADING_WALLET_PRIVATE_KEY": private_key_b58})
        return keypair

    def test_missing_wallet_private_key(self, mock_env_without_key, mocker):
        """Missing wallet key should raise ValueError."""
        # Mock all dependencies to isolate wallet validation
        mocker.patch("helios.trading.main.setup_logging")
        mocker.patch("helios.trading.main._preflight_db", new_callable=AsyncMock)

        service = TradingService()

        with pytest.raises(
            ValueError, match="TRADING_WALLET_PRIVATE_KEY not configured"
        ):
            asyncio.run(service.initialize())

    def test_invalid_base58_wallet_key(self, mock_env_with_invalid_key, mocker):
        """Invalid base58 key should raise error."""
        mocker.patch("helios.trading.main.setup_logging")
        mocker.patch("helios.trading.main._preflight_db", new_callable=AsyncMock)

        service = TradingService()

        with pytest.raises(Exception):  # base58 decode error or ValueError
            asyncio.run(service.initialize())

    def test_valid_wallet_initialization_succeeds(
        self, mock_env_with_valid_key, mocker
    ):
        """Valid wallet should allow service initialization to succeed."""
        # Mock all dependencies so we only test wallet loading
        mocker.patch("helios.trading.main.setup_logging")
        mocker.patch("helios.trading.main._preflight_db", new_callable=AsyncMock)
        mocker.patch("helios.trading.main.DbCore")
        mocker.patch("helios.trading.main.TradingDataAccess")
        mocker.patch("helios.trading.main.BankrollManager")
        mocker.patch("helios.trading.main.TradingMetricsManager")
        mocker.patch("helios.trading.main.PriceOracle")
        mocker.patch("helios.trading.main.OpenPositionRegistry")
        mocker.patch("helios.trading.main.JupiterExecutor")
        mocker.patch(
            "helios.trading.main.validate_usd1_settlement_runtime_routes",
            new_callable=AsyncMock,
        )
        mocker.patch("helios.trading.main.ExecutedTradesLogger")
        mocker.patch("helios.trading.main.DecisionAndRiskEngine")
        mocker.patch("helios.trading.main.TradingWorker")
        mocker.patch("helios.trading.main.PositionEnrichmentTask")
        mocker.patch("helios.trading.main.PriceMonitorTask")
        mocker.patch("helios.trading.main.setup_http_server", new_callable=AsyncMock)

        service = TradingService()
        # Should not raise exception with valid wallet
        asyncio.run(service.initialize())

        # Service should have components initialized
        assert service.config is not None
        assert service.worker_id is not None


class TestMainEntryPoints:
    """Test main() and _main_async() entry points."""

    def test_main_keyboard_interrupt(self, mocker, capsys):
        """main() should handle KeyboardInterrupt gracefully."""

        def _fake_main_async():
            return object()

        mocker.patch("helios.trading.main._main_async", new=_fake_main_async)
        mocker.patch("helios.trading.main.asyncio.run", side_effect=KeyboardInterrupt())

        main.main()

        captured = capsys.readouterr()
        assert "Trading Service stopped by user" in captured.out

    def test_main_fatal_error(self, mocker, capsys):
        """main() should handle exceptions and exit with code 1."""
        error_msg = "Service initialization failed"

        def _fake_main_async():
            return object()

        mocker.patch("helios.trading.main._main_async", new=_fake_main_async)
        mocker.patch(
            "helios.trading.main.asyncio.run", side_effect=RuntimeError(error_msg)
        )
        mock_sys_exit = mocker.patch("helios.trading.main.sys.exit")

        main.main()

        captured = capsys.readouterr()
        assert f"Fatal error: {error_msg}" in captured.out
        mock_sys_exit.assert_called_once_with(1)

    @pytest.mark.asyncio
    async def test_main_async_critical_error_calls_sys_exit(self, mocker):
        """_main_async should call sys.exit(1) on critical errors."""
        # Mock sys.exit to prevent actual exit
        mock_sys_exit = mocker.patch("helios.trading.main.sys.exit")

        # Mock TradingService to fail during initialization
        mock_service = MagicMock(spec=TradingService)
        mock_service.initialize = AsyncMock(side_effect=RuntimeError("Critical error"))
        mock_service.shutdown = AsyncMock()
        mocker.patch("helios.trading.main.TradingService", return_value=mock_service)

        # Run _main_async
        await main._main_async()

        # Should call sys.exit(1) on critical error
        mock_sys_exit.assert_called_once_with(1)
        # Should still call shutdown in finally block
        mock_service.shutdown.assert_called_once()


class TestServiceLifecycle:
    """Test TradingService initialization and shutdown."""

    @pytest.mark.asyncio
    async def test_successful_initialization(self, mocker):
        """Service should initialize all components successfully."""
        # Mock environment
        keypair = Keypair()
        private_key_b58 = base58.b58encode(bytes(keypair)).decode("utf-8")
        mocker.patch.dict("os.environ", {"TRADING_WALLET_PRIVATE_KEY": private_key_b58})

        # Mock all components
        mocker.patch("helios.trading.main.setup_logging")
        mocker.patch("helios.trading.main._preflight_db", new_callable=AsyncMock)
        mock_db_core = mocker.patch("helios.trading.main.DbCore")
        mock_trading_data = mocker.patch("helios.trading.main.TradingDataAccess")
        mock_bankroll = mocker.patch("helios.trading.main.BankrollManager")
        mock_metrics = mocker.patch("helios.trading.main.TradingMetricsManager")
        mock_price_oracle = mocker.patch("helios.trading.main.PriceOracle")
        mock_registry = mocker.patch("helios.trading.main.OpenPositionRegistry")
        mock_executor = mocker.patch("helios.trading.main.JupiterExecutor")
        mock_trade_logger = mocker.patch("helios.trading.main.ExecutedTradesLogger")
        mock_risk_engine = mocker.patch("helios.trading.main.DecisionAndRiskEngine")
        mock_trading_worker = mocker.patch("helios.trading.main.TradingWorker")
        mock_enrichment = mocker.patch("helios.trading.main.PositionEnrichmentTask")
        mock_price_monitor = mocker.patch("helios.trading.main.PriceMonitorTask")
        mock_http_server = mocker.patch(
            "helios.trading.main.setup_http_server", new_callable=AsyncMock
        )

        service = TradingService()
        await service.initialize()

        # Verify all key components were created
        mock_db_core.assert_called_once()
        mock_trading_data.assert_called_once()
        mock_bankroll.assert_called_once()
        mock_metrics.assert_called_once()
        mock_price_oracle.assert_called_once()
        _, price_oracle_kwargs = mock_price_oracle.call_args
        assert price_oracle_kwargs["committee_snapshot_reader"] is (
            mock_trading_data.return_value
        )
        mock_registry.assert_called_once()
        mock_executor.assert_called_once()
        mock_trade_logger.assert_called_once()
        mock_risk_engine.assert_called_once()
        mock_trading_worker.assert_called_once()
        mock_enrichment.assert_not_called()
        mock_price_monitor.assert_called_once()
        mock_http_server.assert_called_once()

    @pytest.mark.asyncio
    async def test_initialize_logger_failures_are_best_effort(self, mocker):
        """Startup info/warning logging must not abort trading-service initialization."""
        keypair = Keypair()
        private_key_b58 = base58.b58encode(bytes(keypair)).decode("utf-8")
        mocker.patch.dict("os.environ", {"TRADING_WALLET_PRIVATE_KEY": private_key_b58})

        fake_config = SimpleNamespace(
            DATABASE_URL="postgresql://example",
            METRICS_ENABLED=True,
            WALLET_BALANCE_CACHE_TTL_SECONDS=1,
            LIVE_BUY_CAPITAL_SOURCE="ledger",
            TRADING_ENABLED=False,
            TRADING_USE_LEGACY_EXIT_ENRICHMENT=False,
            WORKER_ID="",
        )
        mocker.patch("helios.trading.main.AppConfig", return_value=fake_config)

        mocker.patch("helios.trading.main.setup_logging")
        mocker.patch("helios.trading.main._preflight_db", new_callable=AsyncMock)
        mocker.patch("helios.trading.main.DbCore")
        mocker.patch("helios.trading.main.TradingDataAccess")
        mock_metrics = mocker.patch("helios.trading.main.TradingMetricsManager")
        mocker.patch("helios.trading.main.BankrollManager")
        mocker.patch("helios.trading.main.PriceOracle")
        mocker.patch("helios.trading.main.OpenPositionRegistry")
        mocker.patch("helios.trading.main.JupiterExecutor")
        mocker.patch("helios.trading.main.ExecutedTradesLogger")
        mocker.patch("helios.trading.main.DecisionAndRiskEngine")
        mocker.patch("helios.trading.main.TradingWorker")
        mocker.patch("helios.trading.main.PositionEnrichmentTask")
        mock_price_monitor = mocker.patch("helios.trading.main.PriceMonitorTask")
        mock_http_server = mocker.patch(
            "helios.trading.main.setup_http_server", new_callable=AsyncMock
        )
        mocker.patch.object(
            main.logger, "info", side_effect=RuntimeError("logger down")
        )
        mocker.patch.object(
            main.logger, "warning", side_effect=RuntimeError("logger down")
        )

        service = TradingService()
        await service.initialize()

        assert service.http_server is mock_http_server.return_value
        assert len(service.worker_coroutines) == 2
        mock_metrics.assert_called_once()
        mock_price_monitor.assert_called_once()

    @pytest.mark.asyncio
    async def test_decision_funnel_runtime_ignores_legacy_exit_enrichment_request(
        self, mocker
    ):
        """Decision funnel must not start the unsupported legacy enrichment task."""
        keypair = Keypair()
        private_key_b58 = base58.b58encode(bytes(keypair)).decode("utf-8")
        mocker.patch.dict("os.environ", {"TRADING_WALLET_PRIVATE_KEY": private_key_b58})

        fake_config = SimpleNamespace(
            DATABASE_URL="postgresql://example",
            METRICS_ENABLED=True,
            WALLET_BALANCE_CACHE_TTL_SECONDS=1,
            LIVE_BUY_CAPITAL_SOURCE="ledger",
            TRADING_ENABLED=False,
            TRADING_USE_LEGACY_EXIT_ENRICHMENT=True,
            FRONTIER_RUNTIME_FAMILY="decision_funnel_v1",
            WORKER_ID="",
        )
        mocker.patch("helios.trading.main.AppConfig", return_value=fake_config)

        mocker.patch("helios.trading.main.setup_logging")
        mocker.patch("helios.trading.main._preflight_db", new_callable=AsyncMock)
        mocker.patch("helios.trading.main.DbCore")
        mocker.patch("helios.trading.main.TradingDataAccess")
        mock_metrics = mocker.patch("helios.trading.main.TradingMetricsManager")
        mocker.patch("helios.trading.main.BankrollManager")
        mocker.patch("helios.trading.main.PriceOracle")
        mocker.patch("helios.trading.main.OpenPositionRegistry")
        mocker.patch("helios.trading.main.JupiterExecutor")
        mocker.patch("helios.trading.main.ExecutedTradesLogger")
        mocker.patch("helios.trading.main.DecisionAndRiskEngine")
        mocker.patch("helios.trading.main.TradingWorker")
        mock_enrichment = mocker.patch("helios.trading.main.PositionEnrichmentTask")
        mock_price_monitor = mocker.patch("helios.trading.main.PriceMonitorTask")
        mocker.patch("helios.trading.main.setup_http_server", new_callable=AsyncMock)

        service = TradingService()
        await service.initialize()

        mock_enrichment.assert_not_called()
        assert len(service.worker_coroutines) == 2
        mock_metrics.assert_called_once()
        mock_price_monitor.assert_called_once()

    @pytest.mark.asyncio
    async def test_initialize_http_server_failure_is_warning_only(self, mocker):
        """HTTP metrics startup failures should warn and still leave service initialized."""
        keypair = Keypair()
        private_key_b58 = base58.b58encode(bytes(keypair)).decode("utf-8")
        mocker.patch.dict("os.environ", {"TRADING_WALLET_PRIVATE_KEY": private_key_b58})

        fake_config = SimpleNamespace(
            DATABASE_URL="postgresql://example",
            METRICS_ENABLED=True,
            ENABLE_USD1_SETTLEMENT=False,
            ENABLED_STABLE_SETTLEMENT_MINTS=(USDC_MINT_ADDRESS,),
            SWAP_PROVIDER="direct",
            WALLET_BALANCE_CACHE_TTL_SECONDS=1,
            LIVE_BUY_CAPITAL_SOURCE="ledger",
            TRADING_ENABLED=True,
            TRADING_USE_LEGACY_EXIT_ENRICHMENT=False,
            WORKER_ID="",
        )
        mocker.patch("helios.trading.main.AppConfig", return_value=fake_config)

        mocker.patch("helios.trading.main.setup_logging")
        mocker.patch("helios.trading.main._preflight_db", new_callable=AsyncMock)
        mocker.patch("helios.trading.main.DbCore")
        mocker.patch("helios.trading.main.TradingDataAccess")
        mock_metrics = mocker.patch("helios.trading.main.TradingMetricsManager")
        mocker.patch("helios.trading.main.BankrollManager")
        mocker.patch("helios.trading.main.PriceOracle")
        mocker.patch("helios.trading.main.OpenPositionRegistry")
        mocker.patch("helios.trading.main.JupiterExecutor")
        mocker.patch("helios.trading.main.ExecutedTradesLogger")
        mocker.patch("helios.trading.main.DecisionAndRiskEngine")
        mock_trading_worker = mocker.patch("helios.trading.main.TradingWorker")
        mock_price_monitor = mocker.patch("helios.trading.main.PriceMonitorTask")
        mock_init_metrics = mocker.patch("helios.trading.main.init_metrics")
        http_error = RuntimeError("metrics down")
        mock_http_server = mocker.patch(
            "helios.trading.main.setup_http_server",
            new_callable=AsyncMock,
            side_effect=http_error,
        )
        mock_warning = mocker.patch.object(main.logger, "warning")

        service = TradingService()
        await service.initialize()

        assert service.http_server is None
        assert len(service.worker_coroutines) == 3
        mock_metrics.assert_called_once()
        mock_trading_worker.return_value.run.assert_called_once()
        mock_price_monitor.return_value.run.assert_called_once()
        assert mock_init_metrics.call_args_list == [
            call("rpc", enabled=True),
            call("jito", enabled=True),
            call("direct_swap", enabled=True),
        ]
        mock_http_server.assert_awaited_once()
        mock_warning.assert_called_once_with(
            "Trading metrics HTTP server failed to start: %s",
            http_error,
            exc_info=True,
        )

    @pytest.mark.asyncio
    async def test_graceful_shutdown(self, mocker):
        """Service should shutdown gracefully."""
        service = TradingService()

        # Mock worker objects with stop and cleanup methods
        mock_worker1 = MagicMock()
        mock_worker1.stop = MagicMock()
        mock_worker1.cleanup = AsyncMock()

        mock_worker2 = MagicMock()
        mock_worker2.stop = MagicMock()
        mock_worker2.cleanup = AsyncMock()

        service.worker_objs = [mock_worker1, mock_worker2]
        service.worker_tasks = []

        # Mock cleanup components
        mock_executor = MagicMock()
        mock_executor.close = AsyncMock()
        service.executor = mock_executor

        mock_price_oracle = MagicMock()
        mock_price_oracle.close = AsyncMock()
        service.price_oracle = mock_price_oracle

        mock_http_server = MagicMock()
        mock_http_server.shutdown = AsyncMock()
        service.http_server = mock_http_server

        mock_core = MagicMock()
        mock_core.close_pool = MagicMock()
        service.core = mock_core

        # Run shutdown
        await service.shutdown()

        # Verify all workers were stopped and cleaned up
        mock_worker1.stop.assert_called_once()
        mock_worker1.cleanup.assert_called_once()
        mock_worker2.stop.assert_called_once()
        mock_worker2.cleanup.assert_called_once()

        # Verify all components were cleaned up
        mock_executor.close.assert_called_once()
        mock_price_oracle.close.assert_called_once()
        mock_http_server.shutdown.assert_called_once()
        mock_core.close_pool.assert_called_once()

    @pytest.mark.asyncio
    async def test_shutdown_continues_despite_cleanup_errors(self, mocker, caplog):
        """Shutdown should continue even if individual cleanup fails."""
        service = TradingService()
        service.worker_objs = []
        service.worker_tasks = []

        # Mock components that will raise errors during cleanup
        mock_executor = MagicMock()
        mock_executor.close = AsyncMock(
            side_effect=Exception("Executor cleanup failed")
        )
        service.executor = mock_executor

        mock_price_oracle = MagicMock()
        mock_price_oracle.close = AsyncMock(
            side_effect=Exception("Price oracle cleanup failed")
        )
        service.price_oracle = mock_price_oracle

        mock_core = MagicMock()
        mock_core.close_pool = MagicMock()  # This one should succeed
        service.core = mock_core

        # Run shutdown - should not raise exception
        await service.shutdown()

        # Should log errors but continue cleanup
        assert "Executor cleanup failed" in caplog.text
        assert "Price oracle cleanup failed" in caplog.text

        # Should still attempt all cleanup operations
        mock_executor.close.assert_called_once()
        mock_price_oracle.close.assert_called_once()
        mock_core.close_pool.assert_called_once()


class TestPreflightDb:
    """Test TradingService DB preflight checks."""

    @pytest.mark.asyncio
    async def test_preflight_db_raises_when_table_missing(self):
        core = MagicMock()

        async def _exec(query, params=None, fetch=None):  # noqa: ANN001
            if "to_regclass" in query:
                # Missing first required table
                return {"r": None}
            return {"cnt": 1}

        core._execute_query_async = AsyncMock(side_effect=_exec)

        with pytest.raises(RuntimeError, match="Missing required tables"):
            await main._preflight_db(core, logging.getLogger("test"))

    @pytest.mark.asyncio
    async def test_preflight_db_raises_when_unique_constraint_missing(self):
        core = MagicMock()

        async def _exec(query, params=None, fetch=None):  # noqa: ANN001
            if "to_regclass" in query:
                return {"r": "public.ok"}
            if "information_schema.columns" in query and "open_positions" in query:
                return [
                    {"column_name": "settlement_mint"},
                    {"column_name": "target_multiple"},
                    {"column_name": "max_hold_hours"},
                ]
            if "information_schema.columns" in query and "predictions_outbox" in query:
                return [
                    {"column_name": "entry_liquidity_usd"},
                    {"column_name": "queue_disposition"},
                ]
            if "predictions_outbox" in query and "pool_address" in query:
                return {"cnt": 0}
            return {"cnt": 1}

        core._execute_query_async = AsyncMock(side_effect=_exec)

        with pytest.raises(
            RuntimeError,
            match="Unique constraint missing: predictions_outbox.pool_address",
        ):
            await main._preflight_db(core, logging.getLogger("test"))

    @pytest.mark.asyncio
    async def test_preflight_db_succeeds_when_schema_ok(self):
        core = MagicMock()

        async def _exec(query, params=None, fetch=None):  # noqa: ANN001
            if "to_regclass" in query:
                return {"r": "public.ok"}
            if "information_schema.columns" in query and "open_positions" in query:
                return [
                    {"column_name": "settlement_mint"},
                    {"column_name": "target_multiple"},
                    {"column_name": "max_hold_hours"},
                ]
            if "information_schema.columns" in query and "predictions_outbox" in query:
                return [
                    {"column_name": "entry_liquidity_usd"},
                    {"column_name": "queue_disposition"},
                ]
            if "WHERE table_name = %s" in query:
                table_name = params[0]
                if table_name == "execution_intents":
                    return [
                        {"column_name": "settlement_mint"},
                        {"column_name": "intent_scope"},
                    ]
                if table_name == "executed_trades":
                    return [
                        {"column_name": "input_mint"},
                        {"column_name": "output_mint"},
                    ]
                if table_name == "trading_inventory_log":
                    return [
                        {"column_name": "usd1_balance_lamports"},
                        {"column_name": "aggregate_stable_nav_usd"},
                        {"column_name": "stablecoin_operational_floor_usd"},
                        {"column_name": "usdc_floor_ratio"},
                        {"column_name": "usd1_floor_ratio"},
                    ]
            return {"cnt": 1}

        core._execute_query_async = AsyncMock(side_effect=_exec)

        await main._preflight_db(core, logging.getLogger("test"))

    @pytest.mark.asyncio
    async def test_preflight_db_passes_without_token_timeseries_table(self, caplog):
        """Trading preflight uses the canonical pool-centric dependency set."""
        core = MagicMock()
        seen_tables: list[str] = []

        async def _exec(query, params=None, fetch=None):  # noqa: ANN001
            if "to_regclass" in query:
                table_name = params[0]
                if table_name == "public.token_timeseries":
                    raise AssertionError("token_timeseries should not be required")
                seen_tables.append(table_name)
                return {"r": "public.ok"}
            if "information_schema.columns" in query and "open_positions" in query:
                return [
                    {"column_name": "settlement_mint"},
                    {"column_name": "target_multiple"},
                    {"column_name": "max_hold_hours"},
                ]
            if "information_schema.columns" in query and "predictions_outbox" in query:
                return [
                    {"column_name": "entry_liquidity_usd"},
                    {"column_name": "queue_disposition"},
                ]
            if "WHERE table_name = %s" in query:
                table_name = params[0]
                if table_name == "execution_intents":
                    return [
                        {"column_name": "settlement_mint"},
                        {"column_name": "intent_scope"},
                    ]
                if table_name == "executed_trades":
                    return [
                        {"column_name": "input_mint"},
                        {"column_name": "output_mint"},
                    ]
                if table_name == "trading_inventory_log":
                    return [
                        {"column_name": "usd1_balance_lamports"},
                        {"column_name": "aggregate_stable_nav_usd"},
                        {"column_name": "stablecoin_operational_floor_usd"},
                        {"column_name": "usdc_floor_ratio"},
                        {"column_name": "usd1_floor_ratio"},
                    ]
            return {"cnt": 1}

        core._execute_query_async = AsyncMock(side_effect=_exec)

        caplog.set_level(logging.INFO)
        await main._preflight_db(core, logging.getLogger("test"))

        assert "public.token_timeseries" not in seen_tables
        assert "public.pool_timeseries" in seen_tables
        assert "public.predictions_outbox" in seen_tables
        assert "public.execution_intents" in seen_tables
        assert any(
            "canonical trading tables and constraints present" in rec.message
            for rec in caplog.records
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("table_name", "column_name", "expected_error"),
        [
            (
                "open_positions",
                "tx_sig_entry",
                "Unique constraint missing: open_positions.tx_sig_entry",
            ),
            (
                "executed_trades",
                "tx_sig",
                "Unique constraint missing: executed_trades.tx_sig",
            ),
            (
                "execution_intents",
                "intent_id",
                "Unique constraint missing: execution_intents.intent_id",
            ),
        ],
    )
    async def test_preflight_db_raises_for_other_missing_unique_constraints(
        self,
        table_name: str,
        column_name: str,
        expected_error: str,
    ):
        core = MagicMock()

        async def _exec(query, params=None, fetch=None):  # noqa: ANN001
            if "to_regclass" in query:
                return {"r": "public.ok"}
            if "information_schema.columns" in query and "open_positions" in query:
                return [
                    {"column_name": "target_multiple"},
                    {"column_name": "max_hold_hours"},
                    {"column_name": "settlement_mint"},
                ]
            if "information_schema.columns" in query and "predictions_outbox" in query:
                return [
                    {"column_name": "entry_liquidity_usd"},
                    {"column_name": "queue_disposition"},
                ]
            if (
                f"tc.table_name = '{table_name}'" in query
                and f"ccu.column_name = '{column_name}'" in query
            ):
                return {"cnt": 0}
            return {"cnt": 1}

        core._execute_query_async = AsyncMock(side_effect=_exec)

        with pytest.raises(RuntimeError, match=expected_error):
            await main._preflight_db(core, logging.getLogger("test"))

    @pytest.mark.asyncio
    async def test_preflight_db_raises_when_required_columns_missing(self):
        core = MagicMock()

        async def _exec(query, params=None, fetch=None):  # noqa: ANN001
            if "to_regclass" in query:
                return {"r": "public.ok"}
            if "information_schema.columns" in query and "open_positions" in query:
                return [{"column_name": "max_hold_hours"}]  # missing target_multiple
            if "information_schema.columns" in query and "predictions_outbox" in query:
                return [
                    {"column_name": "entry_liquidity_usd"},
                    {"column_name": "queue_disposition"},
                ]
            return {"cnt": 1}

        core._execute_query_async = AsyncMock(side_effect=_exec)

        with pytest.raises(
            RuntimeError,
            match="Missing required columns on open_positions: target_multiple",
        ):
            await main._preflight_db(core, logging.getLogger("test"))

    @pytest.mark.asyncio
    async def test_preflight_db_requires_prediction_queue_disposition(self):
        """Trading startup fails before claiming from a stale outbox schema."""
        core = MagicMock()

        async def _exec(query, params=None, fetch=None):  # noqa: ANN001
            if "to_regclass" in query:
                return {"r": "public.ok"}
            if "information_schema.columns" in query and "open_positions" in query:
                return [
                    {"column_name": "target_multiple"},
                    {"column_name": "max_hold_hours"},
                    {"column_name": "settlement_mint"},
                ]
            if "information_schema.columns" in query and "predictions_outbox" in query:
                return [{"column_name": "entry_liquidity_usd"}]
            return {"cnt": 1}

        core._execute_query_async = AsyncMock(side_effect=_exec)

        with pytest.raises(
            RuntimeError,
            match="Missing required columns on predictions_outbox: queue_disposition",
        ):
            await main._preflight_db(core, logging.getLogger("test"))

    @pytest.mark.asyncio
    async def test_preflight_db_requires_settlement_foundation_columns(self):
        core = MagicMock()

        async def _exec(query, params=None, fetch=None):  # noqa: ANN001
            if "to_regclass" in query:
                return {"r": "public.ok"}
            if "information_schema.columns" in query and "open_positions" in query:
                return [
                    {"column_name": "target_multiple"},
                    {"column_name": "max_hold_hours"},
                    {"column_name": "settlement_mint"},
                ]
            if "information_schema.columns" in query and "predictions_outbox" in query:
                return [
                    {"column_name": "entry_liquidity_usd"},
                    {"column_name": "queue_disposition"},
                ]
            if "WHERE table_name = %s" in query:
                table_name = params[0]
                if table_name == "execution_intents":
                    return [
                        {"column_name": "settlement_mint"},
                        {"column_name": "intent_scope"},
                    ]
                if table_name == "executed_trades":
                    return [
                        {"column_name": "input_mint"},
                        {"column_name": "output_mint"},
                    ]
                if table_name == "trading_inventory_log":
                    return [
                        {"column_name": "usd1_balance_lamports"},
                        {"column_name": "aggregate_stable_nav_usd"},
                    ]
            if "settlement_mint IS NULL" in query:
                return {"cnt": 0}
            return {"cnt": 1}

        core._execute_query_async = AsyncMock(side_effect=_exec)

        with pytest.raises(
            RuntimeError,
            match=(
                "Missing required settlement foundation columns on "
                "trading_inventory_log: stablecoin_operational_floor_usd, "
                "usdc_floor_ratio, usd1_floor_ratio"
            ),
        ):
            await main._preflight_db(core, logging.getLogger("test"))

    @pytest.mark.asyncio
    async def test_preflight_db_requires_executed_trade_mint_columns(self):
        core = MagicMock()

        async def _exec(query, params=None, fetch=None):  # noqa: ANN001
            if "to_regclass" in query:
                return {"r": "public.ok"}
            if "information_schema.columns" in query and "open_positions" in query:
                return [
                    {"column_name": "target_multiple"},
                    {"column_name": "max_hold_hours"},
                    {"column_name": "settlement_mint"},
                ]
            if "information_schema.columns" in query and "predictions_outbox" in query:
                return [
                    {"column_name": "entry_liquidity_usd"},
                    {"column_name": "queue_disposition"},
                ]
            if "WHERE table_name = %s" in query:
                table_name = params[0]
                if table_name == "execution_intents":
                    return [
                        {"column_name": "settlement_mint"},
                        {"column_name": "intent_scope"},
                    ]
                if table_name == "executed_trades":
                    return [{"column_name": "input_mint"}]
                if table_name == "trading_inventory_log":
                    return [
                        {"column_name": "usd1_balance_lamports"},
                        {"column_name": "aggregate_stable_nav_usd"},
                        {"column_name": "stablecoin_operational_floor_usd"},
                        {"column_name": "usdc_floor_ratio"},
                        {"column_name": "usd1_floor_ratio"},
                    ]
            if "settlement_mint IS NULL" in query:
                return {"cnt": 0}
            return {"cnt": 1}

        core._execute_query_async = AsyncMock(side_effect=_exec)

        with pytest.raises(
            RuntimeError,
            match=(
                "Missing required settlement foundation columns on "
                "executed_trades: output_mint"
            ),
        ):
            await main._preflight_db(core, logging.getLogger("test"))

    @pytest.mark.asyncio
    async def test_preflight_db_accepts_ws2_schema_when_usd1_settlement_enabled(self):
        core = MagicMock()
        config = SimpleNamespace(ENABLE_USD1_SETTLEMENT=True)

        async def _exec(query, params=None, fetch=None):  # noqa: ANN001
            if "to_regclass" in query:
                return {"r": "public.ok"}
            if "information_schema.columns" in query and "open_positions" in query:
                return [
                    {"column_name": "target_multiple"},
                    {"column_name": "max_hold_hours"},
                    {"column_name": "settlement_mint"},
                ]
            if "information_schema.columns" in query and "predictions_outbox" in query:
                return [
                    {"column_name": "entry_liquidity_usd"},
                    {"column_name": "queue_disposition"},
                ]
            if "WHERE table_name = %s" in query:
                table_name = params[0]
                if table_name == "execution_intents":
                    return [
                        {"column_name": "settlement_mint"},
                        {"column_name": "intent_scope"},
                    ]
                if table_name == "executed_trades":
                    return [
                        {"column_name": "input_mint"},
                        {"column_name": "output_mint"},
                    ]
                if table_name == "trading_inventory_log":
                    return [
                        {"column_name": "usd1_balance_lamports"},
                        {"column_name": "aggregate_stable_nav_usd"},
                        {"column_name": "stablecoin_operational_floor_usd"},
                        {"column_name": "usdc_floor_ratio"},
                        {"column_name": "usd1_floor_ratio"},
                    ]
            if "settlement_mint IS NULL" in query:
                return {"cnt": 0}
            return {"cnt": 1}

        core._execute_query_async = AsyncMock(side_effect=_exec)

        await main._preflight_db(core, logging.getLogger("test"), config=config)

    @pytest.mark.asyncio
    async def test_preflight_db_rejects_unreconciled_intents_missing_settlement_mint(
        self,
    ):
        core = MagicMock()
        config = SimpleNamespace(ENABLE_USD1_SETTLEMENT=True)

        async def _exec(query, params=None, fetch=None):  # noqa: ANN001
            if "to_regclass" in query:
                return {"r": "public.ok"}
            if "information_schema.columns" in query and "open_positions" in query:
                return [
                    {"column_name": "target_multiple"},
                    {"column_name": "max_hold_hours"},
                    {"column_name": "settlement_mint"},
                ]
            if "information_schema.columns" in query and "predictions_outbox" in query:
                return [
                    {"column_name": "entry_liquidity_usd"},
                    {"column_name": "queue_disposition"},
                ]
            if "WHERE table_name = %s" in query:
                table_name = params[0]
                if table_name == "execution_intents":
                    return [
                        {"column_name": "settlement_mint"},
                        {"column_name": "intent_scope"},
                    ]
                if table_name == "executed_trades":
                    return [
                        {"column_name": "input_mint"},
                        {"column_name": "output_mint"},
                    ]
                if table_name == "trading_inventory_log":
                    return [
                        {"column_name": "usd1_balance_lamports"},
                        {"column_name": "aggregate_stable_nav_usd"},
                        {"column_name": "stablecoin_operational_floor_usd"},
                        {"column_name": "usdc_floor_ratio"},
                        {"column_name": "usd1_floor_ratio"},
                    ]
            if "settlement_mint IS NULL" in query:
                return {"cnt": 1}
            return {"cnt": 1}

        core._execute_query_async = AsyncMock(side_effect=_exec)

        with pytest.raises(
            RuntimeError,
            match=r"requires all pending or unreconciled execution_intents to have settlement_mint populated",
        ):
            await main._preflight_db(core, logging.getLogger("test"), config=config)


class TestTradingEnabledGate:
    """Test TradingService TRADING_ENABLED entry gate behavior."""

    @pytest.mark.asyncio
    async def test_initialize_allows_supported_usd1_settlement_runtime(self, mocker):
        keypair = Keypair()
        private_key_b58 = base58.b58encode(bytes(keypair)).decode("utf-8")
        mocker.patch.dict("os.environ", {"TRADING_WALLET_PRIVATE_KEY": private_key_b58})

        fake_config = SimpleNamespace(
            DATABASE_URL="postgresql://example",
            METRICS_ENABLED=True,
            ENABLE_USD1_SETTLEMENT=True,
            ENABLED_STABLE_SETTLEMENT_MINTS=(
                USDC_MINT_ADDRESS,
                USD1_MINT_ADDRESS,
            ),
            SWAP_PROVIDER="jupiter",
            JUP_PROVIDER="JUP_V1",
            WALLET_BALANCE_CACHE_TTL_SECONDS=1,
            LIVE_BUY_CAPITAL_SOURCE="ledger",
            TRADING_ENABLED=False,
            TRADING_USE_LEGACY_EXIT_ENRICHMENT=False,
            WORKER_ID="",
        )
        mocker.patch("helios.trading.main.AppConfig", return_value=fake_config)
        mocker.patch("helios.trading.main.setup_logging")
        mocker.patch("helios.trading.main.DbCore")
        mocker.patch("helios.trading.main._preflight_db", new_callable=AsyncMock)
        mocker.patch("helios.trading.main.TradingDataAccess")
        mocker.patch("helios.trading.main.BankrollManager")
        mocker.patch("helios.trading.main.TradingMetricsManager")
        mocker.patch("helios.trading.main.PriceOracle")
        mocker.patch("helios.trading.main.OpenPositionRegistry")
        mocker.patch("helios.trading.main.JupiterExecutor")
        mocker.patch(
            "helios.trading.main.validate_usd1_settlement_runtime_routes",
            new_callable=AsyncMock,
        )
        mocker.patch(
            "helios.trading.main.verify_stable_atas",
            new_callable=AsyncMock,
        )
        mocker.patch("helios.trading.main.ExecutedTradesLogger")
        mocker.patch("helios.trading.main.DecisionAndRiskEngine")
        mocker.patch("helios.trading.main.TradingWorker")
        mocker.patch("helios.trading.main.PositionEnrichmentTask")
        mocker.patch("helios.trading.main.PriceMonitorTask")
        mocker.patch("helios.trading.main.setup_http_server", new_callable=AsyncMock)

        service = TradingService()
        await service.initialize()

    @pytest.mark.asyncio
    async def test_initialize_skips_sol_route_proof_during_production_startup(
        self, mocker
    ):
        keypair = Keypair()
        private_key_b58 = base58.b58encode(bytes(keypair)).decode("utf-8")
        mocker.patch.dict("os.environ", {"TRADING_WALLET_PRIVATE_KEY": private_key_b58})

        fake_config = SimpleNamespace(
            DATABASE_URL="postgresql://example",
            METRICS_ENABLED=True,
            ENABLE_USD1_SETTLEMENT=False,
            ENABLE_SOL_INPUT=True,
            SOL_QUOTED_TRADING_USE_DIRECT_EXITS=True,
            SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING=True,
            SWAP_PROVIDER="direct",
            ENABLE_DISCOVERY_RAYDIUM_V4=True,
            ENABLE_ENHANCED_DISCOVERY_RAYDIUM_V4=False,
            ENABLE_DISCOVERY_RAYDIUM_CPMM=False,
            ENABLE_ENHANCED_DISCOVERY_RAYDIUM_CPMM=False,
            ENABLE_DISCOVERY_PUMPSWAP_AMM=False,
            ENABLE_ENHANCED_DISCOVERY_PUMPSWAP_AMM=False,
            SOL_MIN_TRADE_LAMPORTS=100_000_000,
            ENABLED_STABLE_SETTLEMENT_MINTS=(USDC_MINT_ADDRESS,),
            WALLET_BALANCE_CACHE_TTL_SECONDS=1,
            LIVE_BUY_CAPITAL_SOURCE="ledger",
            TRADING_ENABLED=False,
            TRADING_USE_LEGACY_EXIT_ENRICHMENT=False,
            WORKER_ID="",
        )
        mocker.patch("helios.trading.main.AppConfig", return_value=fake_config)
        mocker.patch("helios.trading.main.setup_logging")
        mocker.patch("helios.trading.main._preflight_db", new_callable=AsyncMock)
        mocker.patch(
            "helios.trading.startup_checks._is_supported_direct_exit_program",
            return_value=True,
        )
        mocker.patch("helios.trading.main.DbCore")
        mocker.patch("helios.trading.main.TradingDataAccess")
        mocker.patch("helios.trading.main.BankrollManager")
        mocker.patch("helios.trading.main.TradingMetricsManager")
        mocker.patch("helios.trading.main.PriceOracle")
        mocker.patch("helios.trading.main.OpenPositionRegistry")
        mock_executor_cls = mocker.patch("helios.trading.main.JupiterExecutor")
        mock_executor_cls.return_value.rpc_client = MagicMock()
        mocker.patch(
            "helios.trading.main.validate_sol_quoted_runtime_routes",
            new_callable=AsyncMock,
            create=True,
        )
        mocker.patch(
            "helios.trading.main.verify_stable_atas",
            new_callable=AsyncMock,
        )
        mocker.patch("helios.trading.main.ExecutedTradesLogger")
        mocker.patch("helios.trading.main.WalletBalanceCache")
        mocker.patch("helios.trading.main.LiveBuyCapitalProvider")
        mocker.patch("helios.trading.main.DecisionAndRiskEngine")
        mocker.patch("helios.trading.main.TradingWorker")
        mocker.patch("helios.trading.main.PriceResolver")
        mocker.patch("helios.trading.main.PriceMonitorTask")
        mocker.patch("helios.trading.main.PositionEnrichmentTask")
        mocker.patch("helios.trading.main.setup_http_server", new_callable=AsyncMock)

        service = TradingService()
        await service.initialize()

        main.validate_sol_quoted_runtime_routes.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_initialization_adds_entry_worker_when_trading_enabled(self, mocker):
        keypair = Keypair()
        private_key_b58 = base58.b58encode(bytes(keypair)).decode("utf-8")
        mocker.patch.dict("os.environ", {"TRADING_WALLET_PRIVATE_KEY": private_key_b58})

        fake_config = SimpleNamespace(
            DATABASE_URL="postgresql://example",
            METRICS_ENABLED=True,
            WALLET_BALANCE_CACHE_TTL_SECONDS=1,
            LIVE_BUY_CAPITAL_SOURCE="ledger",
            TRADING_ENABLED=True,
            TRADING_USE_LEGACY_EXIT_ENRICHMENT=False,
            WORKER_ID="",
        )
        mocker.patch("helios.trading.main.AppConfig", return_value=fake_config)

        mocker.patch("helios.trading.main.setup_logging")
        mocker.patch("helios.trading.main._preflight_db", new_callable=AsyncMock)
        mocker.patch("helios.trading.main.DbCore")
        mocker.patch("helios.trading.main.TradingDataAccess")
        mocker.patch("helios.trading.main.BankrollManager")
        mock_metrics = mocker.patch("helios.trading.main.TradingMetricsManager")
        mocker.patch("helios.trading.main.PriceOracle")
        mocker.patch("helios.trading.main.OpenPositionRegistry")
        mocker.patch("helios.trading.main.JupiterExecutor")
        mocker.patch("helios.trading.main.ExecutedTradesLogger")
        mocker.patch("helios.trading.main.DecisionAndRiskEngine")
        mock_trading_worker = mocker.patch("helios.trading.main.TradingWorker")
        mocker.patch("helios.trading.main.PositionEnrichmentTask")
        mocker.patch("helios.trading.main.PriceMonitorTask")
        mocker.patch("helios.trading.main.setup_http_server", new_callable=AsyncMock)

        service = TradingService()
        await service.initialize()

        mock_trading_worker.return_value.run.assert_called_once()
        assert len(service.worker_coroutines) == 3
        mock_metrics.assert_called_once()


class TestTradingServiceRun:
    """Test TradingService.run operational loop behavior."""

    @pytest.mark.asyncio
    async def test_run_handles_cancelled_error(self, mocker, caplog):
        service = TradingService()
        service.worker_coroutines = [MagicMock(), MagicMock()]

        mocker.patch(
            "helios.trading.main.asyncio.create_task", return_value=MagicMock()
        )
        mocker.patch(
            "helios.trading.main.asyncio.gather", side_effect=asyncio.CancelledError()
        )

        caplog.set_level(logging.INFO)
        await service.run()

        assert "Trading Service shutting down" in caplog.text
        assert len(service.worker_tasks) == 2

    @pytest.mark.asyncio
    async def test_run_logs_and_raises_on_worker_exception(self, mocker, caplog):
        service = TradingService()
        service.worker_coroutines = [MagicMock()]

        mocker.patch(
            "helios.trading.main.asyncio.create_task", return_value=MagicMock()
        )
        mocker.patch(
            "helios.trading.main.asyncio.gather", side_effect=RuntimeError("boom")
        )

        caplog.set_level(logging.ERROR)
        with pytest.raises(RuntimeError, match="boom"):
            await service.run()

        assert "Trading Service error" in caplog.text


class TestTradingServiceShutdown:
    """Test TradingService.shutdown edge cases."""

    @pytest.mark.asyncio
    async def test_shutdown_is_idempotent(self, mocker):
        service = TradingService()
        service._shutting_down = True

        spy_set = mocker.spy(service._shutdown_event, "set")
        await service.shutdown()

        spy_set.assert_not_called()

    @pytest.mark.asyncio
    async def test_shutdown_waits_for_worker_tasks(self, caplog):
        service = TradingService()
        service.worker_objs = []
        service.worker_tasks = [asyncio.create_task(asyncio.sleep(0))]

        caplog.set_level(logging.INFO)
        await service.shutdown()

        assert "All workers stopped gracefully" in caplog.text

    @pytest.mark.asyncio
    async def test_shutdown_cancels_tasks_on_timeout(self, mocker):
        service = TradingService()
        service.worker_objs = []

        long_task = asyncio.create_task(asyncio.sleep(60))
        spy_cancel = mocker.patch.object(long_task, "cancel", wraps=long_task.cancel)
        service.worker_tasks = [long_task]

        mocker.patch(
            "helios.trading.main.asyncio.wait_for", side_effect=asyncio.TimeoutError()
        )

        await service.shutdown()
        spy_cancel.assert_called_once()

        await asyncio.gather(long_task, return_exceptions=True)

    @pytest.mark.asyncio
    async def test_shutdown_logs_cleanup_exceptions_and_continues(self, caplog):
        service = TradingService()

        bad_worker = MagicMock()
        bad_worker.stop = MagicMock()
        bad_worker.cleanup = AsyncMock(side_effect=RuntimeError("cleanup failed"))
        service.worker_objs = [bad_worker]
        service.worker_tasks = []

        service.executor = MagicMock(close=AsyncMock())
        service.price_oracle = MagicMock(close=AsyncMock())
        service.http_server = MagicMock(
            shutdown=AsyncMock(side_effect=RuntimeError("http shutdown failed"))
        )
        service.core = MagicMock(
            close_pool=MagicMock(side_effect=RuntimeError("db close failed"))
        )

        caplog.set_level(logging.ERROR)
        await service.shutdown()

        assert "Worker cleanup failed" in caplog.text
        assert "HTTP server cleanup failed" in caplog.text
        assert "Database pool cleanup failed" in caplog.text

    @pytest.mark.asyncio
    async def test_shutdown_logger_failures_do_not_abort_cleanup_sweep(self, mocker):
        """Cleanup-sweep logging must be best-effort so all shutdown steps still run."""
        service = TradingService()
        service.worker_objs = []
        service.worker_tasks = []

        service.executor = MagicMock(
            close=AsyncMock(side_effect=RuntimeError("executor boom"))
        )
        service.price_oracle = MagicMock(close=AsyncMock(return_value=None))
        service.http_server = MagicMock(
            shutdown=AsyncMock(side_effect=RuntimeError("http boom"))
        )
        service.core = MagicMock(
            close_pool=MagicMock(side_effect=RuntimeError("db boom"))
        )

        mocker.patch.object(
            main.logger, "info", side_effect=RuntimeError("logger down")
        )
        mocker.patch.object(
            main.logger, "warning", side_effect=RuntimeError("logger down")
        )
        mocker.patch.object(
            main.logger, "error", side_effect=RuntimeError("logger down")
        )

        await service.shutdown()

        assert service._shutdown_event.is_set()
        service.executor.close.assert_called_once()
        service.price_oracle.close.assert_called_once()
        service.http_server.shutdown.assert_called_once()
        service.core.close_pool.assert_called_once()


class TestMainAsyncSignals:
    """Test _main_async signal handler behavior."""

    @pytest.mark.asyncio
    async def test_main_async_installs_signal_handlers_and_dedupes_shutdown_tasks(
        self, mocker, caplog
    ):
        mock_service = MagicMock()
        mock_service.initialize = AsyncMock()
        mock_service.run = AsyncMock()
        mock_service.shutdown = AsyncMock()
        mocker.patch("helios.trading.main.TradingService", return_value=mock_service)

        captured_handlers: dict[int, object] = {}

        def _fake_signal(sig, handler):  # noqa: ANN001
            captured_handlers[sig] = handler

        mocker.patch("helios.trading.main.signal.signal", side_effect=_fake_signal)

        done_flag = {"done": False}
        created_tasks: list[MagicMock] = []

        def _fake_create_task(coro):  # noqa: ANN001
            coro.close()
            task = MagicMock()
            task.done.side_effect = lambda: done_flag["done"]
            created_tasks.append(task)
            return task

        mocker.patch(
            "helios.trading.main.asyncio.create_task", side_effect=_fake_create_task
        )

        async def _initialize_side_effect():
            handler = captured_handlers[signal.SIGINT]
            handler(signal.SIGINT, None)
            handler(signal.SIGINT, None)
            assert len(created_tasks) == 1

            done_flag["done"] = True
            handler(signal.SIGINT, None)
            assert len(created_tasks) == 2

        mock_service.initialize.side_effect = _initialize_side_effect

        caplog.set_level(logging.INFO)
        await main._main_async()

        assert signal.SIGINT in captured_handlers
        assert signal.SIGTERM in captured_handlers
        assert mock_service.run.await_count == 1
        assert mock_service.shutdown.await_count == 1
        assert "Received signal" in caplog.text
