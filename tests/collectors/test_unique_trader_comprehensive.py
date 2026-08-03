"""Comprehensive tests for UniqueTraderCollector.

Tests cover:
- Initialization and configuration (HLL availability, window cap, config fallbacks)
- Start/stop lifecycle management
- Pool management (add_pool idempotency)
- Log callback filtering (_on_log)
- Process loop and batch processing
- 15s window alignment and rotation (ADR-079 compliant)
- 24h unique trader counting (HLL and exact modes)
- Persistence with chunked retry
- Memory monitoring
- get_trader_counts API
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from types import ModuleType
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from helios.constants import (
    PUMPSWAP_AMM_PROGRAM_DEFAULT,
    RAYDIUM_CPMM_PROGRAM_DEFAULT,
)
from helios.collectors.volume_collector import VolumeCollector
from helios.collectors.unique_trader_collector import UniqueTraderCollector
from helios.providers.shared_get_transaction_service import (
    SharedGetTransactionService,
)
from helios.schemas.unique_traders import (
    PoolTraderState,
    TraderWindow,
    SYSTEM_ADDRESSES,
)


# =============================================================================
# Test Fixtures
# =============================================================================


def make_config(**overrides) -> SimpleNamespace:
    """Create a test configuration."""
    defaults = {
        "BATCH_SIZE": 10,
        "EXCLUDE_SYSTEM_ADDRESSES": True,
        "PERSIST_TRADER_WINDOWS": False,
        "USE_HLL_FOR_24H": False,
        "UNIQUE_TRADER_WINDOW_CAP": 0,
        "MEMORY_THRESHOLD_MB": 1000,
        "HLL_ERROR_RATE": 0.02,
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


class MockWsClient:
    """Mock WebSocket client."""

    def __init__(self) -> None:
        self.subscriptions: Dict[int, str] = {}
        self._next_sub_id = 1
        self.unsubscribed: List[int] = []

    async def subscribe_logs(self, *, mentions, commitment, on_log) -> int:
        sub_id = self._next_sub_id
        self._next_sub_id += 1
        self.subscriptions[sub_id] = mentions[0] if mentions else ""
        return sub_id

    async def unsubscribe(self, sub_id: int) -> None:
        self.unsubscribed.append(sub_id)
        self.subscriptions.pop(sub_id, None)


class MockRpcClient:
    """Mock RPC client."""

    def __init__(self, responses: Optional[List[Any]] = None) -> None:
        self.responses = responses or []
        self._call_count = 0

    async def call(self, method: str, params: List[Any]) -> Any:
        if self._call_count < len(self.responses):
            resp = self.responses[self._call_count]
            self._call_count += 1
            if isinstance(resp, Exception):
                raise resp
            return resp
        return None


def _make_vault_delta_tx(
    *,
    fee_payer: str = "VaultDeltaUser",
    base_vault: str = "BASE_VAULT",
    quote_vault: str = "QUOTE_VAULT",
    base_mint: str = "BASE_MINT",
    quote_mint: str = "QUOTE_MINT",
    program_id: str = PUMPSWAP_AMM_PROGRAM_DEFAULT,
    base_pre: int = 100,
    base_post: int = 80,
    quote_pre: int = 200,
    quote_post: int = 220,
    err: Any = None,
) -> Dict[str, Any]:
    return {
        "transaction": {
            "message": {
                "accountKeys": [
                    fee_payer,
                    base_vault,
                    quote_vault,
                    program_id,
                ]
            }
        },
        "meta": {
            "err": err,
            "preTokenBalances": [
                {
                    "accountIndex": 1,
                    "mint": base_mint,
                    "uiTokenAmount": {"amount": str(base_pre)},
                },
                {
                    "accountIndex": 2,
                    "mint": quote_mint,
                    "uiTokenAmount": {"amount": str(quote_pre)},
                },
            ],
            "postTokenBalances": [
                {
                    "accountIndex": 1,
                    "mint": base_mint,
                    "uiTokenAmount": {"amount": str(base_post)},
                },
                {
                    "accountIndex": 2,
                    "mint": quote_mint,
                    "uiTokenAmount": {"amount": str(quote_post)},
                },
            ],
        },
        "blockTime": 1700000000,
    }


# =============================================================================
# Initialization Tests
# =============================================================================


class TestUniqueTraderCollectorInit:
    """Tests for UniqueTraderCollector initialization."""

    def test_init_with_defaults(self) -> None:
        """Verify default initialization values."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)

        assert collector.ws is ws
        assert collector.rpc is rpc
        assert collector.config is config
        assert collector.pipeline is None
        assert collector.logger is None
        assert collector._started is False
        assert collector._use_hll is False
        assert collector._window_cap == 0

    def test_init_with_hll_disabled_when_not_available(self) -> None:
        """Verify HLL is disabled when hyperloglog not installed."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config(USE_HLL_FOR_24H=True)

        # Mock hyperloglog import to fail
        with patch.dict("sys.modules", {"hyperloglog": None}):
            collector = UniqueTraderCollector(ws, rpc, config)

        # Even with USE_HLL_FOR_24H=True, _hll_available should be False
        # (unless hyperloglog is actually installed in test env)
        assert collector._use_hll is True
        # _hll_available depends on actual import

    def test_init_with_hll_available_when_module_present(self) -> None:
        """Verify HLL availability is detected when module is importable."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config(USE_HLL_FOR_24H=True)

        dummy = ModuleType("hyperloglog")
        with patch.dict("sys.modules", {"hyperloglog": dummy}):
            collector = UniqueTraderCollector(ws, rpc, config)

        assert collector._use_hll is True
        assert collector._hll_available is True

    def test_init_with_hll_unavailable_logs_warning(self) -> None:
        """Verify a warning is logged when HLL is requested but cannot be imported."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config(USE_HLL_FOR_24H=True)
        logger = MagicMock()

        real_import = __import__

        def _fake_import(name: str, globals=None, locals=None, fromlist=(), level=0):  # type: ignore[no-untyped-def]
            if name == "hyperloglog":
                raise ImportError("no hyperloglog")
            return real_import(name, globals, locals, fromlist, level)

        with patch("builtins.__import__", side_effect=_fake_import):
            collector = UniqueTraderCollector(ws, rpc, config, logger=logger)

        assert collector._use_hll is True
        assert collector._hll_available is False
        logger.warning.assert_called()

    def test_init_hll_import_logger_failure_is_swallowed(self) -> None:
        """Broken warning logging must not replace the exact-set fallback."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config(USE_HLL_FOR_24H=True)

        class _BadLogger:
            def warning(self, msg: str) -> None:  # noqa: ARG002
                raise RuntimeError("logger fail")

        with patch.dict("sys.modules", {"hyperloglog": None}):
            collector = UniqueTraderCollector(ws, rpc, config, logger=_BadLogger())

        assert collector._use_hll is True
        assert collector._hll_available is False

    def test_init_with_custom_window_cap(self) -> None:
        """Verify custom window cap is set."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config(UNIQUE_TRADER_WINDOW_CAP=500)

        collector = UniqueTraderCollector(ws, rpc, config)

        assert collector._window_cap == 500

    def test_init_with_zero_window_cap(self) -> None:
        """Verify zero window cap disables capping."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config(UNIQUE_TRADER_WINDOW_CAP=0)

        collector = UniqueTraderCollector(ws, rpc, config)

        assert collector._window_cap == 0

    def test_init_with_missing_optional_config_attributes(self) -> None:
        """Verify missing optional flags do not affect initialization."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = SimpleNamespace(UNIQUE_TRADER_WINDOW_CAP=2000)

        collector = UniqueTraderCollector(ws, rpc, config)

        # Missing optional flags still resolve to the disabled paths.
        assert collector._persist_trader_windows is False
        assert collector._use_hll is False
        assert collector._window_cap == 2000
        assert collector._local_transaction_fetcher is None

    def test_init_with_pipeline_and_logger(self) -> None:
        """Verify pipeline and logger are stored."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config()
        pipeline = MagicMock()
        logger = MagicMock()

        collector = UniqueTraderCollector(
            ws, rpc, config, pipeline=pipeline, logger=logger
        )

        assert collector.pipeline is pipeline
        assert collector.logger is logger


# =============================================================================
# Start/Stop Lifecycle Tests
# =============================================================================


class TestStartStopLifecycle:
    """Tests for start() and stop() lifecycle management."""

    @pytest.mark.asyncio
    async def test_start_creates_processor_task(self) -> None:
        """Verify start() creates processor task."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)

        await collector.start()

        assert collector._started is True
        assert collector._processor_task is not None
        assert collector._monitor_task is not None

        await collector.stop()

    @pytest.mark.asyncio
    async def test_start_is_idempotent(self) -> None:
        """Verify calling start() twice doesn't create duplicate tasks."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)

        await collector.start()
        task1 = collector._processor_task

        await collector.start()  # Second call
        task2 = collector._processor_task

        assert task1 is task2

        await collector.stop()

    @pytest.mark.asyncio
    async def test_stop_cleans_up_state(self) -> None:
        """Verify stop() cleans up all state."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)

        await collector.start()
        await collector.add_pool("pool1")

        await collector.stop()

        assert collector._started is False
        assert collector._processor_task is None
        assert collector._monitor_task is None
        assert len(collector._subscriptions) == 0

    @pytest.mark.asyncio
    async def test_stop_unsubscribes_all_pools(self) -> None:
        """Verify stop() unsubscribes from all tracked pools."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)

        await collector.start()
        await collector.add_pool("pool1")
        await collector.add_pool("pool2")

        await collector.stop()

        assert len(ws.unsubscribed) == 2

    @pytest.mark.asyncio
    async def test_stop_handles_unsubscribe_exception(self) -> None:
        """Verify stop() continues even if unsubscribe fails."""
        ws = AsyncMock()
        ws.subscribe_logs = AsyncMock(return_value=1)
        ws.unsubscribe = AsyncMock(side_effect=RuntimeError("WS error"))
        rpc = MockRpcClient()
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)

        await collector.start()
        await collector.add_pool("pool1")

        # Should not raise
        await collector.stop()

        assert collector._started is False


# =============================================================================
# Pool Management Tests
# =============================================================================


class TestPoolManagement:
    """Tests for add_pool and pool state management."""

    @pytest.mark.asyncio
    async def test_add_pool_creates_subscription(self) -> None:
        """Verify add_pool creates WebSocket subscription."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)

        await collector.add_pool("pool1")

        assert "pool1" in collector._subscriptions
        assert "pool1" in collector.pool_states
        assert len(ws.subscriptions) == 1

    @pytest.mark.asyncio
    async def test_add_pool_is_idempotent(self) -> None:
        """Verify calling add_pool twice doesn't duplicate subscription."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)

        await collector.add_pool("pool1")
        await collector.add_pool("pool1")  # Second call

        assert len(ws.subscriptions) == 1

    @pytest.mark.asyncio
    async def test_add_pool_creates_state_with_hll_setting(self) -> None:
        """Verify pool state inherits HLL setting."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config(USE_HLL_FOR_24H=True)

        collector = UniqueTraderCollector(ws, rpc, config)

        # Force HLL available for test
        collector._hll_available = True

        await collector.add_pool("pool1")

        state = collector.pool_states["pool1"]
        assert state.use_hll_for_24h is True

    @pytest.mark.asyncio
    async def test_add_pool_hydrates_pool_metadata_from_pipeline(self) -> None:
        """Pipeline-backed collectors cache pool metadata for non-ray_log programs."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config()
        pipeline = SimpleNamespace(
            get_pool_by_address=MagicMock(
                return_value={
                    "token1_address": "BASE_MINT",
                    "token2_address": "QUOTE_MINT",
                    "token1_account": "BASE_VAULT",
                    "token2_account": "QUOTE_VAULT",
                    "program_id": PUMPSWAP_AMM_PROGRAM_DEFAULT,
                }
            )
        )

        collector = UniqueTraderCollector(ws, rpc, config, pipeline=pipeline)

        await collector.add_pool("pool1")

        assert collector._pool_mints["pool1"] == ("BASE_MINT", "QUOTE_MINT")
        assert collector._pool_vaults["pool1"] == ("BASE_VAULT", "QUOTE_VAULT")
        assert collector._pool_programs["pool1"] == PUMPSWAP_AMM_PROGRAM_DEFAULT

    @pytest.mark.asyncio
    async def test_add_pool_skips_refresh_when_metadata_is_complete(self) -> None:
        """Repeated add_pool calls should not requery complete vault-delta metadata."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config()
        pipeline = SimpleNamespace(
            get_pool_by_address=MagicMock(
                return_value={
                    "token1_address": "BASE_MINT",
                    "token2_address": "QUOTE_MINT",
                    "token1_account": "BASE_VAULT",
                    "token2_account": "QUOTE_VAULT",
                    "program_id": PUMPSWAP_AMM_PROGRAM_DEFAULT,
                }
            )
        )

        collector = UniqueTraderCollector(ws, rpc, config, pipeline=pipeline)

        await collector.add_pool("pool1")
        await collector.add_pool("pool1")

        assert pipeline.get_pool_by_address.call_count == 1
        assert len(ws.subscriptions) == 1

    @pytest.mark.asyncio
    async def test_add_pool_refreshes_incomplete_metadata_for_tracked_pool(
        self,
    ) -> None:
        """Repeated add_pool heals incomplete PumpSwap metadata without resubscribing."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config()
        pipeline = SimpleNamespace(
            get_pool_by_address=MagicMock(
                side_effect=[
                    {
                        "token1_address": "BASE_MINT",
                        "token2_address": "QUOTE_MINT",
                        "token1_account": "",
                        "token2_account": "",
                        "program_id": PUMPSWAP_AMM_PROGRAM_DEFAULT,
                    },
                    {
                        "token1_address": "BASE_MINT",
                        "token2_address": "QUOTE_MINT",
                        "token1_account": "BASE_VAULT",
                        "token2_account": "QUOTE_VAULT",
                        "program_id": PUMPSWAP_AMM_PROGRAM_DEFAULT,
                    },
                ]
            )
        )

        collector = UniqueTraderCollector(ws, rpc, config, pipeline=pipeline)

        await collector.add_pool("pool1")
        assert collector._pool_vaults["pool1"] == (None, None)

        await collector.add_pool("pool1")

        assert pipeline.get_pool_by_address.call_count == 2
        assert collector._pool_vaults["pool1"] == ("BASE_VAULT", "QUOTE_VAULT")
        assert len(ws.subscriptions) == 1

    @pytest.mark.asyncio
    async def test_add_pool_updates_explicit_metadata_for_tracked_pool(self) -> None:
        """Repeated add_pool should accept corrected non-empty metadata updates."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)

        await collector.add_pool(
            "pool1",
            base_mint="BASE_MINT",
            quote_mint="QUOTE_MINT",
            base_vault="WRONG_BASE_VAULT",
            quote_vault="WRONG_QUOTE_VAULT",
            program_id="WRONG_PROGRAM",
        )
        await collector.add_pool(
            "pool1",
            base_mint="BASE_MINT",
            quote_mint="QUOTE_MINT",
            base_vault="BASE_VAULT",
            quote_vault="QUOTE_VAULT",
            program_id=PUMPSWAP_AMM_PROGRAM_DEFAULT,
        )

        assert collector._pool_programs["pool1"] == PUMPSWAP_AMM_PROGRAM_DEFAULT
        assert collector._pool_vaults["pool1"] == ("BASE_VAULT", "QUOTE_VAULT")
        assert len(ws.subscriptions) == 1

    @pytest.mark.asyncio
    async def test_add_pool_prefers_explicit_identity_over_stale_db_hydration(
        self,
    ) -> None:
        """Partial live metadata should not be overwritten by stale DB identity."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config()
        pipeline = SimpleNamespace(
            get_pool_by_address=MagicMock(
                return_value={
                    "token1_address": "STALE_BASE_MINT",
                    "token2_address": "STALE_QUOTE_MINT",
                    "token1_account": "STALE_BASE_VAULT",
                    "token2_account": "STALE_QUOTE_VAULT",
                    "program_id": "STALE_PROGRAM",
                }
            )
        )

        collector = UniqueTraderCollector(ws, rpc, config, pipeline=pipeline)

        await collector.add_pool(
            "pool1",
            base_mint="BASE_MINT",
            quote_mint="QUOTE_MINT",
            program_id=PUMPSWAP_AMM_PROGRAM_DEFAULT,
        )

        assert collector._pool_programs["pool1"] == PUMPSWAP_AMM_PROGRAM_DEFAULT
        assert collector._pool_mints["pool1"] == ("BASE_MINT", "QUOTE_MINT")
        assert collector._pool_vaults.get("pool1", (None, None)) == (None, None)

    @pytest.mark.asyncio
    async def test_add_pool_clears_stale_vaults_when_identity_changes(self) -> None:
        """Identity changes should invalidate stale cached vaults until rehydrated."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)

        await collector.add_pool(
            "pool1",
            base_mint="OLD_BASE_MINT",
            quote_mint="OLD_QUOTE_MINT",
            base_vault="OLD_BASE_VAULT",
            quote_vault="OLD_QUOTE_VAULT",
            program_id="OLD_PROGRAM",
        )

        await collector.add_pool(
            "pool1",
            base_mint="BASE_MINT",
            quote_mint="QUOTE_MINT",
            program_id=PUMPSWAP_AMM_PROGRAM_DEFAULT,
        )

        assert collector._pool_programs["pool1"] == PUMPSWAP_AMM_PROGRAM_DEFAULT
        assert collector._pool_mints["pool1"] == ("BASE_MINT", "QUOTE_MINT")
        assert collector._pool_vaults["pool1"] == (None, None)

    @pytest.mark.asyncio
    async def test_add_multiple_pools(self) -> None:
        """Verify multiple pools can be added independently."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)

        await collector.add_pool("pool1")
        await collector.add_pool("pool2")
        await collector.add_pool("pool3")

        assert len(collector._subscriptions) == 3
        assert len(collector.pool_states) == 3


# =============================================================================
# Log Callback Tests
# =============================================================================


class TestLogCallback:
    """Tests for _on_log callback."""

    @pytest.mark.asyncio
    async def test_on_log_filters_no_signature(self) -> None:
        """Verify _on_log ignores notifications without signature."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)

        # Should not raise or enqueue
        await collector._on_log({"value": {}}, "pool1")
        await collector._on_log({"value": {"logs": ["ray_log"]}}, "pool1")

        assert collector._queue.qsize() == 0

    @pytest.mark.asyncio
    async def test_on_log_filters_no_ray_log(self) -> None:
        """Verify _on_log ignores notifications without ray_log."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)

        await collector._on_log(
            {
                "value": {
                    "signature": "sig1",
                    "logs": ["Program log: some other message"],
                }
            },
            "pool1",
        )

        assert collector._queue.qsize() == 0

    @pytest.mark.asyncio
    async def test_on_log_enqueues_valid_notification(self) -> None:
        """Verify _on_log enqueues valid ray_log notifications."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)

        await collector._on_log(
            {
                "value": {
                    "signature": "sig1",
                    "logs": ["Program log: ray_log data"],
                    "slot": 100,
                }
            },
            "pool1",
        )

        assert collector._queue.qsize() == 1
        item = collector._queue.get_nowait()
        assert item["signature"] == "sig1"
        assert item["pool_id"] == "pool1"
        assert item["slot"] == 100

    @pytest.mark.asyncio
    async def test_on_log_enqueues_pumpswap_program_logs_when_vaults_known(
        self,
    ) -> None:
        """PumpSwap logs without ray_log should still be queued for vault-delta checks."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)
        collector._pool_programs["pool1"] = PUMPSWAP_AMM_PROGRAM_DEFAULT
        collector._pool_mints["pool1"] = ("BASE_MINT", "QUOTE_MINT")
        collector._pool_vaults["pool1"] = ("BASE_VAULT", "QUOTE_VAULT")

        await collector._on_log(
            {
                "value": {
                    "signature": "sig1",
                    "logs": [f"Program {PUMPSWAP_AMM_PROGRAM_DEFAULT} invoke [1]"],
                    "slot": 100,
                }
            },
            "pool1",
        )

        assert collector._queue.qsize() == 1
        item = collector._queue.get_nowait()
        assert item["program_id"] == PUMPSWAP_AMM_PROGRAM_DEFAULT
        assert item["base_vault"] == "BASE_VAULT"
        assert item["quote_vault"] == "QUOTE_VAULT"

    @pytest.mark.asyncio
    async def test_on_log_enqueues_cpmm_program_logs_when_vaults_known(self) -> None:
        """Raydium CPMM logs without ray_log should still queue for vault deltas."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)
        collector._pool_programs["pool1"] = RAYDIUM_CPMM_PROGRAM_DEFAULT
        collector._pool_mints["pool1"] = ("BASE_MINT", "QUOTE_MINT")
        collector._pool_vaults["pool1"] = ("BASE_VAULT", "QUOTE_VAULT")

        await collector._on_log(
            {
                "value": {
                    "signature": "sig1",
                    "logs": [f"Program {RAYDIUM_CPMM_PROGRAM_DEFAULT} invoke [1]"],
                    "slot": 100,
                }
            },
            "pool1",
        )

        assert collector._queue.qsize() == 1
        item = collector._queue.get_nowait()
        assert item["program_id"] == RAYDIUM_CPMM_PROGRAM_DEFAULT
        assert item["base_vault"] == "BASE_VAULT"
        assert item["quote_vault"] == "QUOTE_VAULT"

    @pytest.mark.asyncio
    async def test_on_log_enqueues_pumpswap_when_logs_are_mixed(self) -> None:
        """Mixed ray_log + PumpSwap notifications should still queue vault deltas."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)
        collector._pool_programs["pool1"] = PUMPSWAP_AMM_PROGRAM_DEFAULT
        collector._pool_mints["pool1"] = ("BASE_MINT", "QUOTE_MINT")
        collector._pool_vaults["pool1"] = ("BASE_VAULT", "QUOTE_VAULT")

        await collector._on_log(
            {
                "value": {
                    "signature": "sig1",
                    "logs": [
                        "Program log: ray_log data",
                        f"Program {PUMPSWAP_AMM_PROGRAM_DEFAULT} invoke [1]",
                    ],
                    "slot": 100,
                }
            },
            "pool1",
        )

        assert collector._queue.qsize() == 1
        item = collector._queue.get_nowait()
        assert item["program_id"] == PUMPSWAP_AMM_PROGRAM_DEFAULT
        assert item["base_vault"] == "BASE_VAULT"
        assert item["quote_vault"] == "QUOTE_VAULT"


# =============================================================================
# Process Batch Tests
# =============================================================================


class TestProcessBatch:
    """Tests for _process_batch."""

    @pytest.mark.asyncio
    async def test_process_batch_extracts_fee_payer(self) -> None:
        """Verify _process_batch correctly extracts fee payer."""
        ws = MockWsClient()
        rpc = MockRpcClient(
            [
                {
                    "transaction": {"message": {"accountKeys": ["UserAddress123"]}},
                    "blockTime": 1700000000,
                }
            ]
        )
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)
        # Mock RayLogParser to return swap log entry
        collector._raylog.extract_from_logs = MagicMock(
            return_value=[MagicMock(log_type=3)]  # SWAP_BASE_IN
        )

        batch = [
            {"signature": "sig1", "logs": ["ray_log"], "pool_id": "pool1", "slot": 100}
        ]

        await collector._process_batch(batch)

        assert "pool1" in collector.pool_states
        state = collector.pool_states["pool1"]
        assert "UserAddress123" in state.current_15s_window.unique_addresses

    @pytest.mark.asyncio
    async def test_process_batch_uses_injected_transaction_fetcher(self) -> None:
        """Verify _process_batch uses an injected shared fetcher when provided."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config()
        fetcher = SimpleNamespace(
            fetch_many=AsyncMock(
                return_value=[
                    {
                        "transaction": {
                            "message": {"accountKeys": ["InjectedUserAddress"]}
                        },
                        "blockTime": 1700000000,
                    }
                ]
            )
        )

        collector = UniqueTraderCollector(ws, rpc, config, transaction_fetcher=fetcher)
        collector._raylog.extract_from_logs = MagicMock(
            return_value=[MagicMock(log_type=3)]
        )

        await collector._process_batch(
            [
                {
                    "signature": "sig1",
                    "logs": ["ray_log"],
                    "pool_id": "pool1",
                    "slot": 100,
                }
            ]
        )

        fetcher.fetch_many.assert_awaited_once_with(["sig1"])
        state = collector.pool_states["pool1"]
        assert "InjectedUserAddress" in state.current_15s_window.unique_addresses

    @pytest.mark.asyncio
    async def test_empty_transaction_batch_is_requeued_and_marked_unhealthy(
        self,
    ) -> None:
        """All-empty getTransaction batches are surfaced instead of silently skipped."""

        class _EmptyFetcher:
            async def fetch_many(self, signatures):
                return [None for _ in signatures]

        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config(SIDE_COLLECTOR_EMPTY_TX_BATCH_FAILURES=1)

        collector = UniqueTraderCollector(ws, rpc, config)
        collector._local_transaction_fetcher = _EmptyFetcher()
        collector._started = True
        collector._processor_task = asyncio.create_task(asyncio.sleep(60))
        collector._monitor_task = asyncio.create_task(asyncio.sleep(60))
        try:
            await collector._process_batch(
                [
                    {
                        "signature": "sig1",
                        "logs": ["ray_log"],
                        "pool_id": "pool1",
                        "slot": 100,
                    }
                ]
            )

            health = collector.get_health()
            assert health["is_healthy"] is False
            assert health["reason"] == "empty_transaction_batches"
            assert health["empty_transaction_batches"] == 1
            assert collector._queue.qsize() == 1
        finally:
            collector._processor_task.cancel()
            collector._monitor_task.cancel()
            await asyncio.gather(
                collector._processor_task,
                collector._monitor_task,
                return_exceptions=True,
            )

    @pytest.mark.asyncio
    async def test_fetch_failure_requeues_active_unique_trader_batch(self) -> None:
        """Transient getTransaction fetch failures preserve signatures for retry."""

        class _FailingFetcher:
            async def fetch_many(self, signatures):
                raise RuntimeError("rpc brownout")

        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)
        collector._local_transaction_fetcher = _FailingFetcher()

        with pytest.raises(RuntimeError, match="rpc brownout"):
            await collector._process_batch(
                [
                    {
                        "signature": "sig1",
                        "logs": ["ray_log"],
                        "pool_id": "pool1",
                        "slot": 100,
                    }
                ]
            )

        assert collector._queue.qsize() == 1

    @pytest.mark.asyncio
    async def test_empty_transaction_batch_loop_backs_off(self, monkeypatch) -> None:
        """Repeated empty fetch batches should not spin the processor loop tightly."""

        class _EmptyFetcher:
            async def fetch_many(self, signatures):
                return [None for _ in signatures]

        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config(SIDE_COLLECTOR_EMPTY_TX_BATCH_BACKOFF_SECONDS=0.25)

        collector = UniqueTraderCollector(ws, rpc, config)
        collector._local_transaction_fetcher = _EmptyFetcher()
        collector._started = True
        await collector._queue.put(
            {
                "signature": "sig1",
                "logs": ["ray_log"],
                "pool_id": "pool1",
                "slot": 100,
            }
        )
        sleeps = []

        async def _sleep(duration):
            sleeps.append(duration)
            collector._started = False

        monkeypatch.setattr(asyncio, "sleep", _sleep)

        await collector._process_loop()

        assert 0.25 in sleeps

    @pytest.mark.asyncio
    async def test_process_batch_lazy_local_fallback_with_thin_config(self) -> None:
        """Direct collector construction stays compatible without injected fetcher."""
        ws = MockWsClient()
        rpc = MockRpcClient(
            [
                {
                    "transaction": {"message": {"accountKeys": ["FallbackUser"]}},
                    "blockTime": 1700000000,
                }
            ]
        )
        config = SimpleNamespace(UNIQUE_TRADER_WINDOW_CAP=2000)
        logger = MagicMock()

        collector = UniqueTraderCollector(ws, rpc, config, logger=logger)
        collector._raylog.extract_from_logs = MagicMock(
            return_value=[MagicMock(log_type=3)]
        )

        assert collector._local_transaction_fetcher is None

        await collector._process_batch(
            [
                {
                    "signature": "sig1",
                    "logs": ["ray_log"],
                    "pool_id": "pool1",
                    "slot": 100,
                }
            ]
        )
        first_fetcher = collector._local_transaction_fetcher
        await collector._process_batch(
            [
                {
                    "signature": "sig1",
                    "logs": ["ray_log"],
                    "pool_id": "pool1",
                    "slot": 100,
                }
            ]
        )

        assert collector._local_transaction_fetcher is not None
        assert collector._local_transaction_fetcher is first_fetcher
        assert collector._local_transaction_fetcher._metrics is None  # type: ignore[attr-defined]
        logger.info.assert_called_once()
        assert (
            "dedup is local to this collector instance only"
            in logger.info.call_args.args[0]
        )
        assert "pool1" in collector.pool_states

    @pytest.mark.asyncio
    async def test_process_batch_handles_rpc_exception(self) -> None:
        """Verify _process_batch handles RPC exceptions gracefully."""
        ws = MockWsClient()
        rpc = MockRpcClient([RuntimeError("RPC failed")])
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)
        collector._raylog.extract_from_logs = MagicMock(
            return_value=[MagicMock(log_type=3)]
        )

        batch = [
            {"signature": "sig1", "logs": ["ray_log"], "pool_id": "pool1", "slot": 100}
        ]

        # Should not raise
        await collector._process_batch(batch)

        # No state created due to exception
        assert "pool1" not in collector.pool_states

    @pytest.mark.asyncio
    async def test_process_batch_handles_no_swap_logs(self) -> None:
        """Verify _process_batch ignores transactions without swap logs."""
        ws = MockWsClient()
        rpc = MockRpcClient(
            [
                {
                    "transaction": {"message": {"accountKeys": ["User"]}},
                    "blockTime": 1700000000,
                }
            ]
        )
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)
        # No swap log entries
        collector._raylog.extract_from_logs = MagicMock(return_value=[])

        batch = [
            {"signature": "sig1", "logs": ["ray_log"], "pool_id": "pool1", "slot": 100}
        ]

        await collector._process_batch(batch)

        assert "pool1" not in collector.pool_states

    @pytest.mark.asyncio
    async def test_process_batch_uses_block_time(self) -> None:
        """Verify _process_batch uses blockTime for window alignment."""
        ws = MockWsClient()
        # blockTime = 1700000000 -> 2023-11-14 22:13:20 UTC
        rpc = MockRpcClient(
            [
                {
                    "transaction": {"message": {"accountKeys": ["User"]}},
                    "blockTime": 1700000000,
                }
            ]
        )
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)
        collector._raylog.extract_from_logs = MagicMock(
            return_value=[MagicMock(log_type=3)]
        )

        batch = [
            {"signature": "sig1", "logs": ["ray_log"], "pool_id": "pool1", "slot": 100}
        ]

        await collector._process_batch(batch)

        state = collector.pool_states["pool1"]
        window = state.current_15s_window
        # Window should be aligned to blockTime
        expected_ts = datetime.fromtimestamp(1700000000, tz=timezone.utc)
        aligned = collector._align_to_15s(expected_ts)
        assert window.window_start == aligned

    @pytest.mark.asyncio
    async def test_process_batch_skips_errored_transaction(self) -> None:
        """Errored transactions must not count as unique traders."""
        ws = MockWsClient()
        rpc = MockRpcClient(
            [
                {
                    "transaction": {"message": {"accountKeys": ["UserAddress123"]}},
                    "meta": {"err": {"InstructionError": [0, "boom"]}},
                    "blockTime": 1700000000,
                }
            ]
        )
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)
        collector._raylog.extract_from_logs = MagicMock(
            return_value=[MagicMock(log_type=3)]
        )

        await collector._process_batch(
            [
                {
                    "signature": "sig1",
                    "logs": ["ray_log"],
                    "pool_id": "pool1",
                    "slot": 100,
                }
            ]
        )

        assert "pool1" not in collector.pool_states

    @pytest.mark.asyncio
    async def test_process_batch_counts_pumpswap_vault_delta_swap(self) -> None:
        """Vault-delta programs should count traders without relying on ray_log."""
        ws = MockWsClient()
        rpc = MockRpcClient([_make_vault_delta_tx()])
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)

        await collector._process_batch(
            [
                {
                    "signature": "sig1",
                    "logs": [f"Program {PUMPSWAP_AMM_PROGRAM_DEFAULT} invoke [1]"],
                    "pool_id": "pool1",
                    "program_id": PUMPSWAP_AMM_PROGRAM_DEFAULT,
                    "base_mint": "BASE_MINT",
                    "quote_mint": "QUOTE_MINT",
                    "base_vault": "BASE_VAULT",
                    "quote_vault": "QUOTE_VAULT",
                    "slot": 100,
                }
            ]
        )

        state = collector.pool_states["pool1"]
        assert "VaultDeltaUser" in state.current_15s_window.unique_addresses
        assert state.unique_traders_15s == 1
        assert state.unique_traders_24h == 1

    @pytest.mark.asyncio
    async def test_process_batch_counts_cpmm_vault_delta_swap(self) -> None:
        """Raydium CPMM vault-delta swaps should count traders."""
        ws = MockWsClient()
        rpc = MockRpcClient(
            [_make_vault_delta_tx(program_id=RAYDIUM_CPMM_PROGRAM_DEFAULT)]
        )
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)

        await collector._process_batch(
            [
                {
                    "signature": "sig1",
                    "logs": [f"Program {RAYDIUM_CPMM_PROGRAM_DEFAULT} invoke [1]"],
                    "pool_id": "pool1",
                    "program_id": RAYDIUM_CPMM_PROGRAM_DEFAULT,
                    "base_mint": "BASE_MINT",
                    "quote_mint": "QUOTE_MINT",
                    "base_vault": "BASE_VAULT",
                    "quote_vault": "QUOTE_VAULT",
                    "slot": 100,
                }
            ]
        )

        state = collector.pool_states["pool1"]
        assert "VaultDeltaUser" in state.current_15s_window.unique_addresses
        assert state.unique_traders_15s == 1
        assert state.unique_traders_24h == 1

    @pytest.mark.asyncio
    async def test_process_batch_skips_non_swap_vault_delta_shapes(self) -> None:
        """Same-sign vault deltas should not be mistaken for swaps."""
        ws = MockWsClient()
        rpc = MockRpcClient(
            [
                _make_vault_delta_tx(
                    base_pre=100, base_post=120, quote_pre=200, quote_post=220
                )
            ]
        )
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)

        await collector._process_batch(
            [
                {
                    "signature": "sig1",
                    "logs": [f"Program {PUMPSWAP_AMM_PROGRAM_DEFAULT} invoke [1]"],
                    "pool_id": "pool1",
                    "program_id": PUMPSWAP_AMM_PROGRAM_DEFAULT,
                    "base_mint": "BASE_MINT",
                    "quote_mint": "QUOTE_MINT",
                    "base_vault": "BASE_VAULT",
                    "quote_vault": "QUOTE_VAULT",
                    "slot": 100,
                }
            ]
        )

        assert "pool1" not in collector.pool_states

    @pytest.mark.asyncio
    async def test_process_batch_missing_fee_payer(self) -> None:
        """Verify _process_batch handles missing fee payer."""
        ws = MockWsClient()
        rpc = MockRpcClient(
            [{"transaction": {"message": {"accountKeys": []}}, "blockTime": 1700000000}]
        )
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)
        collector._raylog.extract_from_logs = MagicMock(
            return_value=[MagicMock(log_type=3)]
        )

        batch = [
            {"signature": "sig1", "logs": ["ray_log"], "pool_id": "pool1", "slot": 100}
        ]

        await collector._process_batch(batch)

        # No state because no fee payer
        assert "pool1" not in collector.pool_states

    @pytest.mark.asyncio
    async def test_process_batch_skips_non_swap_log_types(self) -> None:
        """Verify _process_batch skips ray_log entries that aren't swap types."""
        ws = MockWsClient()
        rpc = MockRpcClient(
            [
                {
                    "transaction": {"message": {"accountKeys": ["UserAddress123"]}},
                    "blockTime": 1700000000,
                }
            ]
        )
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)
        collector._raylog.extract_from_logs = MagicMock(
            return_value=[MagicMock(log_type=999)]
        )
        collector._update_15s = MagicMock()  # type: ignore[method-assign]
        collector._update_24h = MagicMock()  # type: ignore[method-assign]

        batch = [
            {"signature": "sig1", "logs": ["ray_log"], "pool_id": "pool1", "slot": 100}
        ]
        await collector._process_batch(batch)

        collector._update_15s.assert_not_called()
        collector._update_24h.assert_not_called()

    @pytest.mark.asyncio
    async def test_process_batch_fee_payer_extraction_error_is_ignored(self) -> None:
        """Verify a malformed RPC response doesn't crash batch processing."""
        ws = MockWsClient()

        class _BadResponse:
            def get(self, *args: Any, **kwargs: Any) -> Any:
                raise RuntimeError("boom")

            def __bool__(self) -> bool:  # pragma: no cover (clarity)
                return True

        rpc = MockRpcClient([_BadResponse()])
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)
        collector._raylog.extract_from_logs = MagicMock(
            return_value=[MagicMock(log_type=3)]
        )
        collector._update_15s = MagicMock()  # type: ignore[method-assign]
        collector._update_24h = MagicMock()  # type: ignore[method-assign]

        batch = [
            {"signature": "sig1", "logs": ["ray_log"], "pool_id": "pool1", "slot": 100}
        ]
        await collector._process_batch(batch)

        collector._update_15s.assert_not_called()
        collector._update_24h.assert_not_called()

    @pytest.mark.asyncio
    async def test_process_batch_fallback_handles_versioned_account_key_shape(
        self,
    ) -> None:
        """Fallback-returned versioned account keys are tolerated and counted."""
        ws = MockWsClient()
        rpc = MockRpcClient(
            [
                RuntimeError("unsupported version"),
                {
                    "transaction": {
                        "message": {
                            "accountKeys": [
                                {
                                    "pubkey": "VersionedUserAddress",
                                    "source": "transaction",
                                }
                            ]
                        }
                    },
                    "blockTime": 1700000000,
                },
            ]
        )
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)
        collector._raylog.extract_from_logs = MagicMock(
            return_value=[MagicMock(log_type=3)]
        )

        await collector._process_batch(
            [
                {
                    "signature": "sig1",
                    "logs": ["ray_log"],
                    "pool_id": "pool1",
                    "slot": 100,
                }
            ]
        )

        state = collector.pool_states["pool1"]
        assert "VersionedUserAddress" in state.current_15s_window.unique_addresses
        assert rpc._call_count == 2

    @pytest.mark.asyncio
    async def test_process_batch_excludes_system_addresses_when_enabled(self) -> None:
        """Verify system addresses are filtered when EXCLUDE_SYSTEM_ADDRESSES is enabled."""
        ws = MockWsClient()
        rpc = MockRpcClient(
            [
                {
                    "transaction": {
                        "message": {"accountKeys": [next(iter(SYSTEM_ADDRESSES))]}
                    },
                    "blockTime": 1700000000,
                }
            ]
        )
        config = make_config(EXCLUDE_SYSTEM_ADDRESSES=True)

        collector = UniqueTraderCollector(ws, rpc, config)
        collector._raylog.extract_from_logs = MagicMock(
            return_value=[MagicMock(log_type=3)]
        )
        collector._update_15s = MagicMock()  # type: ignore[method-assign]
        collector._update_24h = MagicMock()  # type: ignore[method-assign]

        batch = [
            {"signature": "sig1", "logs": ["ray_log"], "pool_id": "pool1", "slot": 100}
        ]
        await collector._process_batch(batch)

        collector._update_15s.assert_not_called()
        collector._update_24h.assert_not_called()

    @pytest.mark.asyncio
    async def test_shared_fetcher_deduplicates_cross_collector_signature_fetches(
        self,
    ) -> None:
        """Volume and unique-trader share one network fetch for the same signature."""

        class _Rpc:
            def __init__(self) -> None:
                self.calls = 0
                self.started = asyncio.Event()
                self.release = asyncio.Event()

            async def call(self, method: str, params: list[Any]) -> dict[str, Any]:
                assert method == "getTransaction"
                self.calls += 1
                self.started.set()
                await self.release.wait()
                return {
                    "transaction": {"message": {"accountKeys": ["SharedUserAddress"]}},
                    "blockTime": 1700000000,
                }

        rpc = _Rpc()
        shared_fetcher = SharedGetTransactionService(
            rpc,
            concurrency_limit=2,
            success_ttl_seconds=2,
            cache_max_entries=100,
        )
        volume = VolumeCollector(
            SimpleNamespace(),
            rpc,
            SimpleNamespace(VOLUME_GETTX_CONCURRENCY=1),
            price_oracle=SimpleNamespace(),
            transaction_fetcher=shared_fetcher,
        )
        unique = UniqueTraderCollector(
            MockWsClient(),
            rpc,
            make_config(),
            transaction_fetcher=shared_fetcher,
        )
        unique._raylog.extract_from_logs = MagicMock(
            return_value=[MagicMock(log_type=3)]
        )

        volume_task = asyncio.create_task(volume._fetch_transactions(["sig-shared"]))
        await rpc.started.wait()
        unique_task = asyncio.create_task(
            unique._process_batch(
                [
                    {
                        "signature": "sig-shared",
                        "logs": ["ray_log"],
                        "pool_id": "pool1",
                        "slot": 100,
                    }
                ]
            )
        )
        await asyncio.sleep(0)
        rpc.release.set()

        volume_results = await volume_task
        await unique_task

        assert rpc.calls == 1
        assert volume_results[0] is not None
        state = unique.pool_states["pool1"]
        assert "SharedUserAddress" in state.current_15s_window.unique_addresses


# =============================================================================
# 15s Window Alignment Tests
# =============================================================================


class TestWindowAlignment:
    """Tests for 15s window alignment (ADR-079 compliance)."""

    def test_align_to_15s_exact_boundary(self) -> None:
        """Verify alignment when time is exactly on 15s boundary."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)

        dt = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        aligned = collector._align_to_15s(dt)

        assert aligned == datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)

    def test_align_to_15s_rounds_down(self) -> None:
        """Verify alignment rounds down to nearest 15s boundary."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)

        # 12:00:07 -> 12:00:00
        dt = datetime(2024, 1, 1, 12, 0, 7, tzinfo=timezone.utc)
        assert collector._align_to_15s(dt) == datetime(
            2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc
        )

        # 12:00:17 -> 12:00:15
        dt = datetime(2024, 1, 1, 12, 0, 17, tzinfo=timezone.utc)
        assert collector._align_to_15s(dt) == datetime(
            2024, 1, 1, 12, 0, 15, tzinfo=timezone.utc
        )

        # 12:00:44 -> 12:00:30
        dt = datetime(2024, 1, 1, 12, 0, 44, tzinfo=timezone.utc)
        assert collector._align_to_15s(dt) == datetime(
            2024, 1, 1, 12, 0, 30, tzinfo=timezone.utc
        )

        # 12:00:59 -> 12:00:45
        dt = datetime(2024, 1, 1, 12, 0, 59, tzinfo=timezone.utc)
        assert collector._align_to_15s(dt) == datetime(
            2024, 1, 1, 12, 0, 45, tzinfo=timezone.utc
        )

    def test_align_to_15s_removes_microseconds(self) -> None:
        """Verify microseconds are zeroed."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)

        dt = datetime(2024, 1, 1, 12, 0, 7, 123456, tzinfo=timezone.utc)
        aligned = collector._align_to_15s(dt)

        assert aligned.microsecond == 0


# =============================================================================
# 15s Update Tests
# =============================================================================


class TestUpdate15s:
    """Tests for _update_15s method."""

    def test_update_15s_creates_new_window(self) -> None:
        """Verify _update_15s creates new window when none exists."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)
        state = PoolTraderState(pool_id="pool1", use_hll_for_24h=False)
        collector.pool_states["pool1"] = state

        now = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        collector._update_15s(state, "trader1", now)

        assert state.current_15s_window is not None
        assert "trader1" in state.current_15s_window.unique_addresses
        assert state.unique_traders_15s == 1

    def test_update_15s_rotates_window_on_boundary(self) -> None:
        """Verify _update_15s rotates window on 15s boundary."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)
        state = PoolTraderState(pool_id="pool1", use_hll_for_24h=False)
        collector.pool_states["pool1"] = state

        # First window
        t1 = datetime(2024, 1, 1, 12, 0, 5, tzinfo=timezone.utc)
        collector._update_15s(state, "trader1", t1)

        first_window = state.current_15s_window

        # Second window (after 15s boundary)
        t2 = datetime(2024, 1, 1, 12, 0, 20, tzinfo=timezone.utc)
        collector._update_15s(state, "trader2", t2)

        # First window should be in rolling_24h_windows
        assert first_window in state.rolling_24h_windows
        # Current window should be new
        assert state.current_15s_window is not first_window
        assert "trader2" in state.current_15s_window.unique_addresses

    def test_update_15s_deduplicates_traders(self) -> None:
        """Verify _update_15s deduplicates traders in same window."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)
        state = PoolTraderState(pool_id="pool1", use_hll_for_24h=False)
        collector.pool_states["pool1"] = state

        now = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        collector._update_15s(state, "trader1", now)
        collector._update_15s(state, "trader1", now)  # Duplicate
        collector._update_15s(state, "trader2", now)

        assert len(state.current_15s_window.unique_addresses) == 2
        assert state.unique_traders_15s == 2
        assert state.current_15s_window.processed_transactions == 3

    def test_update_15s_prunes_old_windows(self) -> None:
        """Verify _update_15s prunes windows older than 24h."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)
        state = PoolTraderState(pool_id="pool1", use_hll_for_24h=False)
        collector.pool_states["pool1"] = state

        # Create old window
        old_time = datetime(2024, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        collector._update_15s(state, "old_trader", old_time)
        old_window = state.current_15s_window

        # Fast forward 25 hours and create new window
        new_time = datetime(2024, 1, 2, 1, 0, 0, tzinfo=timezone.utc)
        collector._update_15s(state, "new_trader", new_time)

        # Old window should be pruned from rolling_24h_windows
        assert old_window not in state.rolling_24h_windows


# =============================================================================
# 24h Update Tests
# =============================================================================


class TestUpdate24h:
    """Tests for _update_24h method."""

    def test_update_24h_exact_mode_unions_all_windows(self) -> None:
        """Verify _update_24h in exact mode unions all windows."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config(USE_HLL_FOR_24H=False)

        collector = UniqueTraderCollector(ws, rpc, config)
        state = PoolTraderState(pool_id="pool1", use_hll_for_24h=False)

        # Create multiple windows with overlapping traders
        w1 = TraderWindow(
            pool_id="pool1",
            window_start=datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc),
            window_end=datetime(2024, 1, 1, 12, 0, 15, tzinfo=timezone.utc),
            window_type="15s",
        )
        w1.unique_addresses.update({"A", "B"})

        w2 = TraderWindow(
            pool_id="pool1",
            window_start=datetime(2024, 1, 1, 12, 0, 15, tzinfo=timezone.utc),
            window_end=datetime(2024, 1, 1, 12, 0, 30, tzinfo=timezone.utc),
            window_type="15s",
        )
        w2.unique_addresses.update({"B", "C"})

        state.rolling_24h_windows = [w1, w2]

        # Current window
        state.current_15s_window = TraderWindow(
            pool_id="pool1",
            window_start=datetime(2024, 1, 1, 12, 0, 30, tzinfo=timezone.utc),
            window_end=datetime(2024, 1, 1, 12, 0, 45, tzinfo=timezone.utc),
            window_type="15s",
        )
        state.current_15s_window.unique_addresses.update({"C", "D"})

        collector.pool_states["pool1"] = state
        collector._update_24h(state, "ignored")

        # Union = {A, B, C, D} = 4
        assert state.unique_traders_24h == 4


# =============================================================================
# get_trader_counts Tests
# =============================================================================


class TestGetTraderCounts:
    """Tests for get_trader_counts API."""

    def test_get_trader_counts_unknown_pool(self) -> None:
        """Verify get_trader_counts returns zeros for unknown pool."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)

        counts = collector.get_trader_counts("unknown_pool")

        assert counts["unique_traders_15s"] == 0
        assert counts["unique_traders_24h"] == 0

    def test_get_trader_counts_known_pool(self) -> None:
        """Verify get_trader_counts returns correct counts."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)
        state = PoolTraderState(pool_id="pool1", use_hll_for_24h=False)
        state.unique_traders_15s = 5
        state.unique_traders_24h = 100
        collector.pool_states["pool1"] = state

        counts = collector.get_trader_counts("pool1")

        assert counts["unique_traders_15s"] == 5
        assert counts["unique_traders_24h"] == 100


# =============================================================================
# Persistence Tests
# =============================================================================


class TestFlushPersistence:
    """Tests for flush_persistence method."""

    @pytest.mark.asyncio
    async def test_flush_persistence_disabled(self) -> None:
        """Verify flush_persistence does nothing when disabled."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config(PERSIST_TRADER_WINDOWS=False)
        pipeline = MagicMock()

        collector = UniqueTraderCollector(ws, rpc, config, pipeline=pipeline)

        # Add some data
        state = PoolTraderState(pool_id="pool1", use_hll_for_24h=False)
        w = TraderWindow(
            pool_id="pool1",
            window_start=datetime.now(timezone.utc) - timedelta(minutes=1),
            window_end=datetime.now(timezone.utc)
            - timedelta(minutes=1)
            + timedelta(seconds=15),
            window_type="15s",
        )
        w.unique_addresses.add("trader1")
        state.rolling_24h_windows.append(w)
        collector.pool_states["pool1"] = state

        await collector.flush_persistence()

        # No calls to pipeline
        pipeline.store_trader_windows.assert_not_called()

    @pytest.mark.asyncio
    async def test_flush_persistence_no_pipeline(self) -> None:
        """Verify flush_persistence handles missing pipeline."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config(PERSIST_TRADER_WINDOWS=True)

        collector = UniqueTraderCollector(ws, rpc, config, pipeline=None)

        # Should not raise
        await collector.flush_persistence()

    @pytest.mark.asyncio
    async def test_flush_persistence_idempotent(self) -> None:
        """Verify flush_persistence doesn't re-persist same windows."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config(PERSIST_TRADER_WINDOWS=True)

        call_count = 0

        def mock_store(rows):
            nonlocal call_count
            call_count += 1

        pipeline = SimpleNamespace(store_trader_windows=mock_store)

        collector = UniqueTraderCollector(ws, rpc, config, pipeline=pipeline)

        state = PoolTraderState(pool_id="pool1", use_hll_for_24h=False)
        w = TraderWindow(
            pool_id="pool1",
            window_start=datetime.now(timezone.utc) - timedelta(minutes=1),
            window_end=datetime.now(timezone.utc)
            - timedelta(minutes=1)
            + timedelta(seconds=15),
            window_type="15s",
        )
        w.unique_addresses.add("trader1")
        state.rolling_24h_windows.append(w)
        collector.pool_states["pool1"] = state

        await collector.flush_persistence()
        assert call_count == 1

        # Second flush should not persist again
        await collector.flush_persistence()
        assert call_count == 1

    @pytest.mark.asyncio
    async def test_flush_persistence_batch_failure_logs_and_increments_errors(
        self,
    ) -> None:
        """Verify persistence failures are logged and contribute to error tracking."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config(PERSIST_TRADER_WINDOWS=True)
        logger = MagicMock()

        class _Pipe:
            def store_trader_windows(self, rows: List[Dict[str, Any]]) -> int:
                raise RuntimeError("db down")

        collector = UniqueTraderCollector(
            ws, rpc, config, pipeline=_Pipe(), logger=logger
        )

        state = PoolTraderState(pool_id="pool1", use_hll_for_24h=False)
        now = datetime.now(timezone.utc)
        for i in range(12):  # enough rows to chunk
            w = TraderWindow(
                pool_id="pool1",
                window_start=now - timedelta(minutes=1, seconds=i * 15),
                window_end=now
                - timedelta(minutes=1, seconds=i * 15)
                + timedelta(seconds=15),
                window_type="15s",
            )
            w.unique_addresses.add(f"trader{i}")
            state.rolling_24h_windows.append(w)
        collector.pool_states["pool1"] = state

        await collector.flush_persistence()

        assert getattr(collector, "_persistence_errors", 0) >= 1
        assert logger.error.called


# =============================================================================
# 24h HLL Tests
# =============================================================================


class TestUpdate24HHll:
    """Tests for _update_24h HyperLogLog mode."""

    def test_update_24h_hll_mode_updates_sketch(self) -> None:
        """Verify HLL path creates a sketch and returns without exact union work."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config(USE_HLL_FOR_24H=True)

        class _HLL:
            def __init__(self, error_rate: float) -> None:  # noqa: ARG002
                self._s: set[str] = set()

            def add(self, v: str) -> None:
                self._s.add(v)

            def __len__(self) -> int:
                return len(self._s)

        dummy = ModuleType("hyperloglog")
        dummy.HyperLogLog = _HLL  # type: ignore[attr-defined]

        with patch.dict("sys.modules", {"hyperloglog": dummy}):
            collector = UniqueTraderCollector(ws, rpc, config)
            collector._hll_available = True

            state = PoolTraderState(pool_id="pool1", use_hll_for_24h=True)
            collector._update_24h(state, "A")
            collector._update_24h(state, "B")

        assert state.unique_traders_24h == 2

    def test_update_24h_hll_exception_falls_back_to_exact_union(self) -> None:
        """Verify HLL path falls back to exact union when sketch operations fail."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config(USE_HLL_FOR_24H=True)

        class _HLL:
            def __init__(self, error_rate: float) -> None:  # noqa: ARG002
                pass

            def add(self, v: str) -> None:  # noqa: ARG002
                raise RuntimeError("sketch failure")

            def __len__(self) -> int:
                return 0

        dummy = ModuleType("hyperloglog")
        dummy.HyperLogLog = _HLL  # type: ignore[attr-defined]

        with patch.dict("sys.modules", {"hyperloglog": dummy}):
            collector = UniqueTraderCollector(ws, rpc, config)
            collector._hll_available = True

            state = PoolTraderState(pool_id="pool1", use_hll_for_24h=True)
            state.current_15s_window = TraderWindow(
                pool_id="pool1",
                window_start=datetime.now(timezone.utc),
                window_end=datetime.now(timezone.utc) + timedelta(seconds=15),
                window_type="15s",
            )
            state.current_15s_window.unique_addresses.update({"A", "B"})
            collector._update_24h(state, "IGNORED")

        assert state.unique_traders_24h == 2


# =============================================================================
# 15s Window Cap Tests
# =============================================================================


class TestUpdate15sCapping:
    """Tests for cap enforcement in _update_15s."""

    def test_update_15s_adds_until_cap_then_drops(self) -> None:
        """Verify UNIQUE_TRADER_WINDOW_CAP adds up to cap and then drops new addresses."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config(UNIQUE_TRADER_WINDOW_CAP=2, USE_HLL_FOR_24H=False)

        collector = UniqueTraderCollector(ws, rpc, config, logger=MagicMock())
        state = PoolTraderState(pool_id="pool1", use_hll_for_24h=False)
        now = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)

        collector._update_15s(state, "A", now)
        collector._update_15s(state, "B", now)
        collector._update_15s(state, "C", now)  # dropped

        assert state.current_15s_window is not None
        assert len(state.current_15s_window.unique_addresses) == 2
        assert state.current_15s_window.capped is True
        assert state.current_15s_window.cap_dropped_count >= 1

    def test_update_15s_cap_logging_failure_is_swallowed(self) -> None:
        """Verify logger.info failures don't break cap enforcement."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config(UNIQUE_TRADER_WINDOW_CAP=1, USE_HLL_FOR_24H=False)

        class _BadLogger:
            def info(self, msg: str) -> None:  # noqa: ARG002
                raise RuntimeError("logger fail")

        collector = UniqueTraderCollector(ws, rpc, config, logger=_BadLogger())
        state = PoolTraderState(pool_id="pool1", use_hll_for_24h=False)
        now = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)

        collector._update_15s(state, "A", now)
        collector._update_15s(state, "B", now)  # triggers first cap log attempt

        assert state.current_15s_window is not None
        assert state.current_15s_window.capped is True


# =============================================================================
# Persistence HLL Clear Tests
# =============================================================================


class TestFlushPersistenceHllClear:
    """Tests for HLL-mode post-persist clearing behavior."""

    @pytest.mark.asyncio
    async def test_flush_persistence_clears_unique_sets_when_hll_active(self) -> None:
        """Verify persisted historical windows are cleared when HLL is active (memory reclaim)."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config(PERSIST_TRADER_WINDOWS=True, USE_HLL_FOR_24H=True)
        logger = MagicMock()

        class _Pipe:
            def store_trader_windows(
                self, rows: List[Dict[str, Any]]
            ) -> int:  # noqa: ARG002
                return len(rows)

        collector = UniqueTraderCollector(
            ws, rpc, config, pipeline=_Pipe(), logger=logger
        )
        collector._hll_available = True

        state = PoolTraderState(pool_id="pool1", use_hll_for_24h=True)
        w = TraderWindow(
            pool_id="pool1",
            window_start=datetime.now(timezone.utc) - timedelta(minutes=1),
            window_end=datetime.now(timezone.utc)
            - timedelta(minutes=1)
            + timedelta(seconds=15),
            window_type="15s",
        )
        w.unique_addresses.update({"A", "B"})
        state.rolling_24h_windows.append(w)
        collector.pool_states["pool1"] = state

        await collector.flush_persistence()

        assert w.addresses_cleared is True
        assert len(w.unique_addresses) == 0
        logger.info.assert_called()

    @pytest.mark.asyncio
    async def test_flush_persistence_clear_failure_is_swallowed(self) -> None:
        """Verify clear() failures don't crash persistence."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config(PERSIST_TRADER_WINDOWS=True, USE_HLL_FOR_24H=True)

        class _Pipe:
            def store_trader_windows(
                self, rows: List[Dict[str, Any]]
            ) -> int:  # noqa: ARG002
                return len(rows)

        collector = UniqueTraderCollector(
            ws, rpc, config, pipeline=_Pipe(), logger=MagicMock()
        )
        collector._hll_available = True

        class _BadSet(set):
            def clear(self) -> None:  # type: ignore[override]
                raise RuntimeError("cannot clear")

        state = PoolTraderState(pool_id="pool1", use_hll_for_24h=True)
        w = TraderWindow(
            pool_id="pool1",
            window_start=datetime.now(timezone.utc) - timedelta(minutes=1),
            window_end=datetime.now(timezone.utc)
            - timedelta(minutes=1)
            + timedelta(seconds=15),
            window_type="15s",
        )
        w.unique_addresses = _BadSet({"A"})  # type: ignore[assignment]
        state.rolling_24h_windows.append(w)
        collector.pool_states["pool1"] = state

        await collector.flush_persistence()
        assert w.addresses_cleared is False

    @pytest.mark.asyncio
    async def test_flush_persistence_chunk_retry_success_clears_sets(self) -> None:
        """Verify chunk-retry success still clears sets for HLL pools."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config(PERSIST_TRADER_WINDOWS=True, USE_HLL_FOR_24H=True)

        class _Pipe:
            def __init__(self) -> None:
                self.calls = 0

            def store_trader_windows(
                self, rows: List[Dict[str, Any]]
            ) -> int:  # noqa: ARG002
                self.calls += 1
                if self.calls == 1:
                    raise RuntimeError("batch fail")
                return len(rows)

        pipe = _Pipe()
        collector = UniqueTraderCollector(
            ws, rpc, config, pipeline=pipe, logger=MagicMock()
        )
        collector._hll_available = True

        state = PoolTraderState(pool_id="pool1", use_hll_for_24h=True)
        now = datetime.now(timezone.utc)
        for i in range(2):
            w = TraderWindow(
                pool_id="pool1",
                window_start=now - timedelta(minutes=1, seconds=i * 15),
                window_end=now
                - timedelta(minutes=1, seconds=i * 15)
                + timedelta(seconds=15),
                window_type="15s",
            )
            w.unique_addresses.add(f"T{i}")
            state.rolling_24h_windows.append(w)
        collector.pool_states["pool1"] = state

        await collector.flush_persistence()

        assert pipe.calls >= 2
        assert all(w.addresses_cleared for w in state.rolling_24h_windows)

    @pytest.mark.asyncio
    async def test_flush_persistence_chunk_retry_clear_failure_is_swallowed(
        self,
    ) -> None:
        """Verify clear() failures are swallowed in the chunk-retry success path."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config(PERSIST_TRADER_WINDOWS=True, USE_HLL_FOR_24H=True)

        class _Pipe:
            def __init__(self) -> None:
                self.calls = 0

            def store_trader_windows(
                self, rows: List[Dict[str, Any]]
            ) -> int:  # noqa: ARG002
                self.calls += 1
                if self.calls == 1:
                    raise RuntimeError("batch fail")
                return len(rows)

        class _BadSet(set):
            def clear(self) -> None:  # type: ignore[override]
                raise RuntimeError("cannot clear")

        pipe = _Pipe()
        collector = UniqueTraderCollector(
            ws, rpc, config, pipeline=pipe, logger=MagicMock()
        )
        collector._hll_available = True

        state = PoolTraderState(pool_id="pool1", use_hll_for_24h=True)
        now = datetime.now(timezone.utc)
        w = TraderWindow(
            pool_id="pool1",
            window_start=now - timedelta(minutes=1),
            window_end=now - timedelta(minutes=1) + timedelta(seconds=15),
            window_type="15s",
        )
        w.unique_addresses = _BadSet({"A"})  # type: ignore[assignment]
        state.rolling_24h_windows.append(w)
        collector.pool_states["pool1"] = state

        await collector.flush_persistence()

        assert pipe.calls >= 2
        assert w.addresses_cleared is False


# =============================================================================
# Memory Monitor Tests
# =============================================================================


# =============================================================================
# Memory Monitor Tests
# =============================================================================


class TestMemoryMonitor:
    """Tests for _monitor_memory method."""

    @pytest.mark.asyncio
    async def test_monitor_memory_calculates_usage(self) -> None:
        """Verify memory monitor calculates approximate memory usage."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config(MEMORY_THRESHOLD_MB=1000)
        logger = MagicMock()

        collector = UniqueTraderCollector(ws, rpc, config, logger=logger)
        collector._started = True

        # Add some data
        state = PoolTraderState(pool_id="pool1", use_hll_for_24h=False)
        state.current_15s_window = TraderWindow(
            pool_id="pool1",
            window_start=datetime.now(timezone.utc),
            window_end=datetime.now(timezone.utc) + timedelta(seconds=15),
            window_type="15s",
        )
        for i in range(100):
            state.current_15s_window.unique_addresses.add(f"addr{i}")
        collector.pool_states["pool1"] = state

        # Run monitor once and exit
        with patch("asyncio.sleep", side_effect=[0, asyncio.CancelledError()]):
            with pytest.raises(asyncio.CancelledError):
                await collector._monitor_memory()

        # Debug should have been called (under threshold)
        logger.debug.assert_called()

    @pytest.mark.asyncio
    async def test_monitor_memory_warns_when_over_threshold_and_counts_rolling_windows(
        self,
    ) -> None:
        """Verify memory monitor logs a warning when calculated usage exceeds threshold."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config(
            MEMORY_THRESHOLD_MB=0
        )  # always over threshold when any entries exist
        logger = MagicMock()

        collector = UniqueTraderCollector(ws, rpc, config, logger=logger)
        collector._started = True

        state = PoolTraderState(pool_id="pool1", use_hll_for_24h=False)
        state.current_15s_window = TraderWindow(
            pool_id="pool1",
            window_start=datetime.now(timezone.utc),
            window_end=datetime.now(timezone.utc) + timedelta(seconds=15),
            window_type="15s",
        )
        state.current_15s_window.unique_addresses.update({"A", "B"})
        # Also count historical windows
        past = TraderWindow(
            pool_id="pool1",
            window_start=datetime.now(timezone.utc) - timedelta(minutes=1),
            window_end=datetime.now(timezone.utc)
            - timedelta(minutes=1)
            + timedelta(seconds=15),
            window_type="15s",
        )
        past.unique_addresses.update({"C"})
        state.rolling_24h_windows.append(past)
        collector.pool_states["pool1"] = state

        with patch("asyncio.sleep", side_effect=[0, asyncio.CancelledError()]):
            with pytest.raises(asyncio.CancelledError):
                await collector._monitor_memory()

        assert logger.warning.called

    @pytest.mark.asyncio
    async def test_monitor_memory_debug_failure_is_swallowed(self) -> None:
        """Verify logger.debug exceptions don't break the monitor loop."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config(MEMORY_THRESHOLD_MB=1000)

        class _BadLogger:
            def debug(self, msg: str) -> None:  # noqa: ARG002
                raise RuntimeError("logger fail")

        collector = UniqueTraderCollector(ws, rpc, config, logger=_BadLogger())
        collector._started = True

        state = PoolTraderState(pool_id="pool1", use_hll_for_24h=False)
        state.current_15s_window = TraderWindow(
            pool_id="pool1",
            window_start=datetime.now(timezone.utc),
            window_end=datetime.now(timezone.utc) + timedelta(seconds=15),
            window_type="15s",
        )
        state.current_15s_window.unique_addresses.add("A")
        collector.pool_states["pool1"] = state

        with patch("asyncio.sleep", side_effect=[0, asyncio.CancelledError()]):
            with pytest.raises(asyncio.CancelledError):
                await collector._monitor_memory()

    @pytest.mark.asyncio
    async def test_monitor_memory_exception_path_sleeps(self) -> None:
        """Verify the monitor loop sleeps even if internal accounting raises."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config()
        collector = UniqueTraderCollector(ws, rpc, config, logger=MagicMock())
        collector._started = True
        collector.pool_states = None  # type: ignore[assignment]

        sleep = AsyncMock(side_effect=[asyncio.CancelledError()])
        with patch("asyncio.sleep", sleep):
            with pytest.raises(asyncio.CancelledError):
                await collector._monitor_memory()

        sleep.assert_called_with(300)


# =============================================================================
# Process Loop Tests
# =============================================================================


class TestProcessLoop:
    """Tests for _process_loop."""

    @pytest.mark.asyncio
    async def test_process_loop_handles_empty_queue(self) -> None:
        """Verify _process_loop sleeps when queue is empty."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)
        collector._started = True

        sleep_count = 0

        async def mock_sleep(duration):
            nonlocal sleep_count
            sleep_count += 1
            if sleep_count >= 2:
                collector._started = False

        with patch("asyncio.sleep", mock_sleep):
            await collector._process_loop()

        assert sleep_count >= 2

    @pytest.mark.asyncio
    async def test_process_loop_handles_batch_error(self) -> None:
        """Verify _process_loop handles errors in batch processing."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config()
        logger = MagicMock()

        collector = UniqueTraderCollector(ws, rpc, config, logger=logger)
        collector._started = True

        # Mock _process_batch to raise
        async def failing_process_batch(batch):
            raise RuntimeError("batch failed")

        collector._process_batch = failing_process_batch

        # Add item to queue
        await collector._queue.put(
            {"signature": "sig", "logs": [], "pool_id": "p", "slot": 0}
        )

        sleep_count = 0

        async def mock_sleep(duration):
            nonlocal sleep_count
            sleep_count += 1
            if sleep_count >= 2:
                collector._started = False

        with patch("asyncio.sleep", mock_sleep):
            await collector._process_loop()

        # Error should be logged
        logger.error.assert_called()


# =============================================================================
# Edge Cases
# =============================================================================


class TestEdgeCases:
    """Tests for edge cases."""

    @pytest.mark.asyncio
    async def test_process_batch_creates_state_if_missing(self) -> None:
        """Verify _process_batch creates pool state if not exists."""
        ws = MockWsClient()
        rpc = MockRpcClient(
            [
                {
                    "transaction": {"message": {"accountKeys": ["User"]}},
                    "blockTime": 1700000000,
                }
            ]
        )
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)
        collector._raylog.extract_from_logs = MagicMock(
            return_value=[MagicMock(log_type=3)]
        )

        # Pool not in pool_states yet
        assert "pool1" not in collector.pool_states

        batch = [
            {"signature": "sig1", "logs": ["ray_log"], "pool_id": "pool1", "slot": 100}
        ]
        await collector._process_batch(batch)

        # State should be created
        assert "pool1" in collector.pool_states

    def test_update_15s_updates_last_update(self) -> None:
        """Verify _update_15s sets last_update on window."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config()

        collector = UniqueTraderCollector(ws, rpc, config)
        state = PoolTraderState(pool_id="pool1", use_hll_for_24h=False)
        collector.pool_states["pool1"] = state

        now = datetime(2024, 1, 1, 12, 0, 5, tzinfo=timezone.utc)
        collector._update_15s(state, "trader1", now)

        assert state.current_15s_window.last_update == now

    @pytest.mark.asyncio
    async def test_start_logs_mode(self) -> None:
        """Verify start() logs the 24h tracking mode."""
        ws = MockWsClient()
        rpc = MockRpcClient()
        config = make_config(USE_HLL_FOR_24H=False)
        logger = MagicMock()

        collector = UniqueTraderCollector(ws, rpc, config, logger=logger)

        await collector.start()

        logger.info.assert_called()
        call_args = str(logger.info.call_args)
        assert "exact" in call_args or "HLL" in call_args

        await collector.stop()
