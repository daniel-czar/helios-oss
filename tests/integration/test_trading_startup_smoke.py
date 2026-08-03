import os
import base58
import pytest
from types import SimpleNamespace

pytestmark = pytest.mark.integration


@pytest.mark.asyncio
async def test_trading_service_initialization_smoke(monkeypatch):
    """Lightweight startup smoke test for TradingService initialization.

    This avoids real DB, RPC, and HTTP by stubbing heavy components while
    exercising the wiring performed in TradingService.initialize().
    """
    # Minimal critical env expected by AppConfig/trading.main
    monkeypatch.setenv(
        "DATABASE_URL",
        os.getenv("DATABASE_URL", "postgresql://user:pass@localhost:5432/test"),
    )
    monkeypatch.setenv("TRADING_ENABLED", os.getenv("TRADING_ENABLED", "false"))
    # Provide a dummy wallet key (not used thanks to Keypair stub)
    monkeypatch.setenv(
        "TRADING_WALLET_PRIVATE_KEY", base58.b58encode(b"0" * 64).decode()
    )

    # Import trading.main after env is set
    from helios.trading import main as tm

    # --- Stubs for heavy components ---
    class FakeDbCore:
        def __init__(self, url, cfg):
            self.url = url
            self.cfg = cfg

        async def _execute_query_async(self, *args, **kwargs):
            # Not used because we stub _preflight_db, but return innocuous value
            return {"value": {"paused": False}}

        def close_pool(self):
            pass

    class FakeKeypair:
        @classmethod
        def from_bytes(cls, _b):
            return cls()

        def pubkey(self):
            return "FAKEPUBKEY"

    class FakeExecutor:
        def __init__(self, config, wallet, metrics):
            self.config = config
            self.wallet = wallet
            self.metrics = metrics
            # Minimal attribute used by WalletBalanceCache
            self.rpc_client = object()
            self.rpc_pool = object()
            self.rpc_clients = [self.rpc_client]
            self.rpc_endpoints = ["https://rpc.test.invalid"]
            self.closed = False

        def set_price_oracle(self, price_oracle):
            # No-op for smoke test; just satisfy the interface
            self.price_oracle = price_oracle

        def switch_rpc_endpoint(self, index):
            return None

        async def close(self):
            self.closed = True

    class FakePriceOracle:
        def __init__(self, config, metrics=None, committee_snapshot_reader=None):
            self.config = config
            self.metrics = metrics
            self.committee_snapshot_reader = committee_snapshot_reader

        async def close(self):
            pass

    class FakeHttpServer:
        async def shutdown(self):
            pass

    async def fake_setup_http_server(_metrics, _config):
        return FakeHttpServer()

    class FakeMetricsManager:
        def __init__(self, config, bankroll, shutdown_event):
            self.config = config
            self.bankroll = bankroll
            self.shutdown_event = shutdown_event
            self.live_buy_capital_provider = None

        def set_live_buy_capital_provider(self, provider):
            self.live_buy_capital_provider = provider

        async def run_heartbeat_loop(self):
            await self.shutdown_event.wait()

    async def fake_preflight_db(_core, _logger, config=None):
        return None

    async def fake_validate_phase0_pool_role_runtime(_core, _config):
        return SimpleNamespace(
            committee_rows_checked=0,
            active_tradable_rows_checked=0,
            active_tradable_unresolved_rows=0,
            active_tradable_inconsistent_rows=0,
            requires_resolved_read_gate=False,
        )

    async def fake_validate_usd1_settlement_runtime_routes(
        _config, _executor, *, assessment=None, db_core=None, live_trade_probe=None
    ):
        return assessment

    async def fake_verify_stable_atas(_config, _rpc_client, _wallet_pubkey):
        return None

    async def fake_ensure_honest_bankroll_bootstrap(
        *, trading_db, wallet_cache, price_reader, config, logger
    ):
        return None

    # Patch trading.main symbols to fakes
    monkeypatch.setattr(tm, "DbCore", FakeDbCore)
    monkeypatch.setattr(tm, "Keypair", FakeKeypair)
    monkeypatch.setattr(tm, "JupiterExecutor", FakeExecutor)
    monkeypatch.setattr(tm, "PriceOracle", FakePriceOracle)
    monkeypatch.setattr(tm, "TradingMetricsManager", FakeMetricsManager)
    monkeypatch.setattr(tm, "setup_http_server", fake_setup_http_server)
    monkeypatch.setattr(tm, "_preflight_db", fake_preflight_db)
    monkeypatch.setattr(
        tm,
        "validate_phase0_pool_role_runtime",
        fake_validate_phase0_pool_role_runtime,
    )
    monkeypatch.setattr(
        tm,
        "validate_usd1_settlement_runtime_routes",
        fake_validate_usd1_settlement_runtime_routes,
    )
    monkeypatch.setattr(tm, "verify_stable_atas", fake_verify_stable_atas)
    monkeypatch.setattr(
        tm, "ensure_honest_bankroll_bootstrap", fake_ensure_honest_bankroll_bootstrap
    )

    # Instantiate and initialize service
    service = tm.TradingService()
    await service.initialize()

    # Basic wiring assertions
    assert service.config is not None
    assert isinstance(service.core, FakeDbCore)
    assert isinstance(service.executor, FakeExecutor)
    assert isinstance(service.price_oracle, FakePriceOracle)
    assert service.http_server is not None
    # With TRADING_ENABLED=false and legacy exit enrichment off, only monitor and
    # heartbeat coroutines should be scheduled.
    assert len(service.worker_coroutines) == 2
    # Close un-awaited coroutines to avoid warnings
    for coro in service.worker_coroutines:
        try:
            coro.close()
        except Exception:
            pass

    # Cleanup
    await service.shutdown()


@pytest.mark.asyncio
async def test_trading_service_initialization_smoke_with_entries_and_enrichment(
    monkeypatch,
):
    """Startup smoke for the deploy-like path with entry worker and enrichment enabled."""
    monkeypatch.setenv(
        "DATABASE_URL",
        os.getenv("DATABASE_URL", "postgresql://user:pass@localhost:5432/test"),
    )
    monkeypatch.setenv("TRADING_ENABLED", "true")
    monkeypatch.setenv("TRADING_USE_LEGACY_EXIT_ENRICHMENT", "true")
    monkeypatch.setenv("SECURITY_CHECK_ENABLED", "false")
    monkeypatch.setenv(
        "TRADING_WALLET_PRIVATE_KEY", base58.b58encode(b"1" * 64).decode()
    )

    from helios.trading import main as tm

    class FakeDbCore:
        def __init__(self, url, cfg):
            self.url = url
            self.cfg = cfg

        async def _execute_query_async(self, *args, **kwargs):
            return {"value": {"paused": False}}

        def close_pool(self):
            pass

    class FakeKeypair:
        @classmethod
        def from_bytes(cls, _b):
            return cls()

        def pubkey(self):
            return "FAKEPUBKEY"

    class FakeExecutor:
        def __init__(self, config, wallet, metrics):
            self.config = config
            self.wallet = wallet
            self.metrics = metrics
            self.rpc_client = object()
            self.rpc_pool = object()
            self.rpc_clients = [self.rpc_client]
            self.rpc_endpoints = ["https://rpc.test.invalid"]
            self.closed = False
            self.price_oracle = None

        def set_price_oracle(self, price_oracle):
            self.price_oracle = price_oracle

        def switch_rpc_endpoint(self, index):
            return None

        async def close(self):
            self.closed = True

    class FakePriceOracle:
        def __init__(self, config, metrics=None, committee_snapshot_reader=None):
            self.config = config
            self.metrics = metrics
            self.committee_snapshot_reader = committee_snapshot_reader

        async def close(self):
            pass

    class FakeHttpServer:
        async def shutdown(self):
            pass

    async def fake_setup_http_server(_metrics, _config):
        return FakeHttpServer()

    class FakeMetricsManager:
        def __init__(self, config, bankroll, shutdown_event):
            self.config = config
            self.bankroll = bankroll
            self.shutdown_event = shutdown_event
            self.live_buy_capital_provider = None

        def set_live_buy_capital_provider(self, provider):
            self.live_buy_capital_provider = provider

        async def run_heartbeat_loop(self):
            await self.shutdown_event.wait()

    async def fake_preflight_db(_core, _logger, config=None):
        return None

    async def fake_validate_phase0_pool_role_runtime(_core, _config):
        return SimpleNamespace(
            committee_rows_checked=0,
            active_tradable_rows_checked=0,
            active_tradable_unresolved_rows=0,
            active_tradable_inconsistent_rows=0,
            requires_resolved_read_gate=False,
        )

    async def fake_validate_usd1_settlement_runtime_routes(
        _config, _executor, *, assessment=None, db_core=None, live_trade_probe=None
    ):
        return assessment

    async def fake_verify_stable_atas(_config, _rpc_client, _wallet_pubkey):
        return None

    async def fake_ensure_honest_bankroll_bootstrap(
        *, trading_db, wallet_cache, price_reader, config, logger
    ):
        return None

    monkeypatch.setattr(tm, "DbCore", FakeDbCore)
    monkeypatch.setattr(tm, "Keypair", FakeKeypair)
    monkeypatch.setattr(tm, "JupiterExecutor", FakeExecutor)
    monkeypatch.setattr(tm, "PriceOracle", FakePriceOracle)
    monkeypatch.setattr(tm, "TradingMetricsManager", FakeMetricsManager)
    monkeypatch.setattr(tm, "setup_http_server", fake_setup_http_server)
    monkeypatch.setattr(tm, "_preflight_db", fake_preflight_db)
    monkeypatch.setattr(
        tm,
        "validate_phase0_pool_role_runtime",
        fake_validate_phase0_pool_role_runtime,
    )
    monkeypatch.setattr(
        tm,
        "validate_usd1_settlement_runtime_routes",
        fake_validate_usd1_settlement_runtime_routes,
    )
    monkeypatch.setattr(tm, "verify_stable_atas", fake_verify_stable_atas)
    monkeypatch.setattr(
        tm, "ensure_honest_bankroll_bootstrap", fake_ensure_honest_bankroll_bootstrap
    )

    service = tm.TradingService()
    await service.initialize()

    assert service.config is not None
    assert service.config.TRADING_ENABLED is True
    assert service.config.TRADING_USE_LEGACY_EXIT_ENRICHMENT is True
    assert isinstance(service.core, FakeDbCore)
    assert isinstance(service.executor, FakeExecutor)
    assert isinstance(service.price_oracle, FakePriceOracle)
    assert service.executor.price_oracle is service.price_oracle
    assert service.http_server is not None
    assert len(service.worker_objs) == 3
    assert service.worker_objs[0].wallet_cache is not None
    assert len(service.worker_coroutines) == 4

    for coro in service.worker_coroutines:
        try:
            coro.close()
        except Exception:
            pass

    await service.shutdown()
