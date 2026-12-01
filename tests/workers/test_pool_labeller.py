# tests/workers/test_pool_labeller.py
"""
Comprehensive test suite for PoolLabeller background worker.

Tests the heuristic label evaluation system:
- Lifecycle management (start/stop)
- Heuristic evaluation (supply_outside_pool, high_initial_liquidity)
- Dry-run vs live mode
- Error handling and metrics
"""

import asyncio
import logging
from decimal import Decimal
from unittest.mock import MagicMock, AsyncMock, patch

from prometheus_client import REGISTRY, generate_latest
import pytest

import helios.workers.pool_labeller as pool_labeller_module
from helios.config import AppConfig
from helios.constants import USD1_MINT_ADDRESS, WSOL_MINT_ADDRESS
from helios.scam_gate.predicates import (
    LABEL_BLACKLISTED_CREATOR,
    LABEL_SAME_SLOT_WHALE,
    LABEL_SUPPLY_OUTSIDE_POOL,
)
from helios.trading.price_oracle import PriceOracle
from helios.workers.pool_labeller import PoolLabeller
from helios.database.pipeline import PipelineDataAccess


def _metric_value(prefix: str) -> float:
    text = generate_latest(REGISTRY).decode()
    for line in text.splitlines():
        if line.startswith(prefix + " "):
            return float(line.split()[-1])
    return 0.0


# ====================== FIXTURES ======================


@pytest.fixture
def mock_labeller_config(mock_app_config):
    """Mock configuration with labeller-specific test values."""
    mock_app_config.LABELLER_ENABLED = True
    mock_app_config.LABELLER_INTERVAL_SECONDS = 60
    mock_app_config.LABELLER_BATCH_SIZE = 100
    mock_app_config.LABELLER_MAX_AGE_HOURS = 4
    mock_app_config.LABELLER_RE_EVAL_INTERVAL_SECONDS = 60
    mock_app_config.LABELLER_DRY_RUN = False
    return mock_app_config


@pytest.fixture
def mock_labeller_pipeline_dal():
    """Mock PipelineDataAccess for labeller tests."""
    mock = MagicMock(spec=PipelineDataAccess)
    mock.get_labeller_candidates = MagicMock(return_value=[])
    mock.update_pool_labels = MagicMock()
    mock.get_token_supply = MagicMock(return_value=None)
    mock.is_creator_blacklisted = MagicMock(return_value=False)
    mock.get_same_slot_window_buys = MagicMock(return_value=[])
    mock.upsert_pool_label_detections = MagicMock(return_value=True)
    return mock


@pytest.fixture
def mock_price_oracle():
    """Mock price oracle for USD conversions (live SOL/USD price)."""
    oracle = MagicMock()
    oracle.get_best_effort_sol_usd = AsyncMock(return_value=Decimal("100.0"))
    return oracle


@pytest.fixture
def pool_labeller(mock_labeller_pipeline_dal, mock_labeller_config):
    """Create PoolLabeller instance without price oracle."""
    return PoolLabeller(mock_labeller_pipeline_dal, mock_labeller_config)


@pytest.fixture
def pool_labeller_with_oracle(
    mock_labeller_pipeline_dal, mock_labeller_config, mock_price_oracle
):
    """Create PoolLabeller instance with price oracle."""
    return PoolLabeller(
        mock_labeller_pipeline_dal, mock_labeller_config, mock_price_oracle
    )


# ====================== LIFECYCLE TESTS ======================


class TestLifecycle:
    """Test start/stop lifecycle management."""

    @pytest.mark.asyncio
    async def test_start_creates_background_task(self, pool_labeller):
        """Start should create an asyncio task."""
        await pool_labeller.start()

        assert pool_labeller._running is True
        assert pool_labeller._task is not None

        # Cleanup
        await pool_labeller.stop()

    @pytest.mark.asyncio
    async def test_start_when_disabled(
        self, mock_labeller_pipeline_dal, mock_labeller_config, caplog
    ):
        """Start should log and return when disabled."""
        mock_labeller_config.LABELLER_ENABLED = False
        labeller = PoolLabeller(mock_labeller_pipeline_dal, mock_labeller_config)

        with caplog.at_level(logging.INFO):
            await labeller.start()

        assert labeller._running is False
        assert labeller._task is None
        assert "Pool Labeller is disabled" in caplog.text

    @pytest.mark.asyncio
    async def test_start_when_disabled_logger_failure_is_best_effort(
        self, mock_labeller_pipeline_dal, mock_labeller_config, monkeypatch
    ):
        """Disabled start should still return cleanly if logger.info breaks."""
        mock_labeller_config.LABELLER_ENABLED = False
        labeller = PoolLabeller(mock_labeller_pipeline_dal, mock_labeller_config)
        monkeypatch.setattr(
            pool_labeller_module,
            "logger",
            MagicMock(info=MagicMock(side_effect=Exception("log failed"))),
        )

        await labeller.start()

        assert labeller._running is False
        assert labeller._task is None

    @pytest.mark.asyncio
    async def test_start_idempotent(self, pool_labeller):
        """Multiple starts should be idempotent."""
        await pool_labeller.start()
        task1 = pool_labeller._task

        await pool_labeller.start()
        task2 = pool_labeller._task

        assert task1 is task2  # Same task, not a new one

        # Cleanup
        await pool_labeller.stop()

    @pytest.mark.asyncio
    async def test_stop_cancels_task(self, pool_labeller, caplog):
        """Stop should cancel the background task."""
        await pool_labeller.start()

        with caplog.at_level(logging.INFO):
            await pool_labeller.stop()

        assert pool_labeller._running is False
        assert pool_labeller._task is None
        assert "Pool Labeller stopped" in caplog.text

    @pytest.mark.asyncio
    async def test_stop_when_not_started(self, pool_labeller):
        """Stop should handle not being started."""
        await pool_labeller.stop()  # Should not raise

        assert pool_labeller._running is False


# ====================== EVALUATE POOL TESTS ======================


class TestEvaluatePool:
    """Test _evaluate_pool method."""

    @pytest.mark.asyncio
    async def test_evaluate_pool_calls_heuristics(
        self, pool_labeller, mock_labeller_pipeline_dal
    ):
        """Should evaluate all enabled heuristics for a pool."""
        pool = {
            "pool_id": "TEST_POOL_123",
            "program_id": "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8",
            "init_coin_amount": "1000000000",
            "base_mint": "TOKEN_MINT",
            "init_pc_amount": "5000000000",
            "quote_mint": "So11111111111111111111111111111111111111112",
            "quote_decimals": 9,
        }

        # Mock token supply query
        mock_labeller_pipeline_dal.get_token_supply.return_value = "10000000000"

        await pool_labeller._evaluate_pool(pool)

        # Should call update_pool_labels
        mock_labeller_pipeline_dal.update_pool_labels.assert_called_once()

    @pytest.mark.asyncio
    async def test_evaluate_pool_dry_run_mode(
        self, mock_labeller_pipeline_dal, mock_labeller_config, caplog
    ):
        """Dry-run mode should log but not persist labels."""
        mock_labeller_config.LABELLER_DRY_RUN = True
        labeller = PoolLabeller(mock_labeller_pipeline_dal, mock_labeller_config)

        pool = {
            "pool_id": "TEST_POOL_DRY",
            "program_id": "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8",
        }

        with caplog.at_level(logging.INFO):
            await labeller._evaluate_pool(pool)

        # Should NOT call update_pool_labels in dry run
        mock_labeller_pipeline_dal.update_pool_labels.assert_not_called()
        mock_labeller_pipeline_dal.upsert_pool_label_detections.assert_not_called()
        assert "DRY_RUN would label pool" in caplog.text

    @pytest.mark.asyncio
    async def test_evaluate_pool_skips_disabled_heuristics(
        self, pool_labeller, mock_labeller_pipeline_dal
    ):
        """Disabled heuristics should result in NULL labels."""
        pool = {
            "pool_id": "TEST_POOL",
            "program_id": "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8",
        }

        # Patch HEURISTIC_DEFINITIONS to disable all
        with patch(
            "helios.workers.pool_labeller.HEURISTIC_DEFINITIONS",
            {
                "test_heuristic": {
                    "enabled": False,
                    "applicable_programs": "*",
                    "params": {},
                }
            },
        ):
            await pool_labeller._evaluate_pool(pool)

        # Check that labels contain NULL for disabled heuristic
        call_args = mock_labeller_pipeline_dal.update_pool_labels.call_args
        labels = call_args[0][1]  # Second positional arg
        assert labels.get("test_heuristic") is None

    @pytest.mark.asyncio
    async def test_evaluate_pool_handles_heuristic_exception(
        self, pool_labeller, mock_labeller_pipeline_dal, caplog
    ):
        """Should handle heuristic evaluation exceptions gracefully."""
        pool = {
            "pool_id": "TEST_POOL",
            "program_id": "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8",
            "init_coin_amount": "1000000000",
            "base_mint": "TOKEN_MINT",
        }

        # Make get_token_supply raise an exception
        mock_labeller_pipeline_dal.get_token_supply.side_effect = Exception("DB error")

        with caplog.at_level(logging.WARNING):
            await pool_labeller._evaluate_pool(pool)

        # Should still call update_pool_labels (with None for failed heuristic)
        mock_labeller_pipeline_dal.update_pool_labels.assert_called_once()
        call_args = mock_labeller_pipeline_dal.update_pool_labels.call_args
        labels = call_args[0][1]

        # supply_outside_pool should be None due to exception
        assert labels.get("supply_outside_pool") is None

    @pytest.mark.asyncio
    async def test_evaluate_pool_handles_missing_discovery_fields_without_crashing(
        self, pool_labeller, mock_labeller_pipeline_dal
    ):
        """Missing discovery-derived launch fields should degrade to NULL labels, not errors."""
        pool = {
            "pool_id": "TEST_POOL_MISSING_DISCOVERY",
            "program_id": "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8",
            "base_mint": "TOKEN_MINT",
            "quote_mint": WSOL_MINT_ADDRESS,
        }

        await pool_labeller._evaluate_pool(pool)

        mock_labeller_pipeline_dal.update_pool_labels.assert_called_once()
        labels = mock_labeller_pipeline_dal.update_pool_labels.call_args[0][1]
        assert labels["supply_outside_pool"] is None
        assert labels["high_initial_liquidity"] is None
        mock_labeller_pipeline_dal.upsert_pool_label_detections.assert_not_called()

    @pytest.mark.asyncio
    async def test_evaluate_pool_upserts_positive_scam_gate_labels(
        self,
        mock_labeller_pipeline_dal,
        mock_labeller_config,
        reset_prometheus_registry,
    ):
        """Workstream C evidence writes should upsert only positive detections."""
        mock_labeller_config.SCAM_GATE_ACTIVE_BLACKLIST_VERSION = "2026-04-25-v1"
        labeller = PoolLabeller(mock_labeller_pipeline_dal, mock_labeller_config)
        mock_labeller_pipeline_dal.is_creator_blacklisted.return_value = True
        mock_labeller_pipeline_dal.get_token_supply.return_value = "10000"
        mock_labeller_pipeline_dal.get_same_slot_window_buys.return_value = [
            {"trader_wallet": "wallet_a", "volume_usd": "12000"},
            {"trader_wallet": "wallet_b", "volume_usd": "500"},
        ]

        pool = {
            "pool_id": "TEST_POOL_SCAM_GATE",
            "program_id": "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8",
            "creator_wallet": "creator_wallet",
            "main_token_mint": "TOKEN_MINT",
            "main_token_side": "token1",
            "init_coin_amount": "900",
            "init_pc_amount": "0",
            "open_slot": 123,
        }

        await labeller._evaluate_pool(pool)

        mock_labeller_pipeline_dal.upsert_pool_label_detections.assert_called_once()
        mock_labeller_pipeline_dal.get_same_slot_window_buys.assert_called_once_with(
            "TEST_POOL_SCAM_GATE",
            123,
            2,
            "token1",
        )
        detections = (
            mock_labeller_pipeline_dal.upsert_pool_label_detections.call_args.args[1]
        )
        label_types = {detection.label_type for detection in detections}
        assert LABEL_BLACKLISTED_CREATOR in label_types
        assert LABEL_SUPPLY_OUTSIDE_POOL in label_types
        assert LABEL_SAME_SLOT_WHALE in label_types
        assert (
            _metric_value(
                'helios_rpc_scam_gate_rule_hits_total{rule="blacklisted_creator",surface="evidence"}'
            )
            == 1.0
        )
        assert (
            _metric_value(
                'helios_rpc_scam_gate_rule_hits_total{rule="supply_outside_pool",surface="evidence"}'
            )
            == 1.0
        )
        assert (
            _metric_value(
                'helios_rpc_scam_gate_rule_hits_total{rule="same_slot_whale",surface="evidence"}'
            )
            == 1.0
        )

    @pytest.mark.asyncio
    async def test_evaluate_pool_same_slot_uses_canonical_token2_buy_side(
        self, mock_labeller_pipeline_dal, mock_labeller_config
    ):
        """Token2-side pools should still evaluate same-slot buys against canonical output side."""
        labeller = PoolLabeller(mock_labeller_pipeline_dal, mock_labeller_config)

        def _same_slot_rows(
            pool_id: str,
            open_slot: int,
            window_slots: int,
            main_token_side: str | None,
        ) -> list[dict[str, str]]:
            assert pool_id == "TEST_POOL_TOKEN2"
            assert open_slot == 456
            assert window_slots == 2
            assert main_token_side == "token2"
            return [{"trader_wallet": "wallet_a", "volume_usd": "12000"}]

        mock_labeller_pipeline_dal.get_same_slot_window_buys.side_effect = (
            _same_slot_rows
        )

        pool = {
            "pool_id": "TEST_POOL_TOKEN2",
            "program_id": "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8",
            "main_token_side": "token2",
            "open_slot": 456,
        }

        await labeller._evaluate_pool(pool)

        detections = (
            mock_labeller_pipeline_dal.upsert_pool_label_detections.call_args.args[1]
        )
        assert [d.label_type for d in detections] == [LABEL_SAME_SLOT_WHALE]

    @pytest.mark.asyncio
    async def test_evaluate_pool_does_not_emit_not_applicable_scam_labels(
        self, mock_labeller_pipeline_dal, mock_labeller_config
    ):
        """Pump.fun rows should not produce `pool_labels` scam evidence for N/A rules."""
        labeller = PoolLabeller(mock_labeller_pipeline_dal, mock_labeller_config)
        mock_labeller_pipeline_dal.get_token_supply.return_value = "1000"

        pool = {
            "pool_id": "TEST_POOL_PUMP",
            "program_id": "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA",
            "main_token_mint": "TOKEN_MINT",
            "main_token_side": "token1",
            "init_coin_amount": "10",
            "init_pc_amount": "0",
        }

        await labeller._evaluate_pool(pool)

        mock_labeller_pipeline_dal.upsert_pool_label_detections.assert_not_called()

    @pytest.mark.asyncio
    async def test_evaluate_pool_increments_error_metric_when_scam_evidence_write_fails(
        self, mock_labeller_pipeline_dal, mock_labeller_config
    ):
        """Scam evidence write failures should stay best-effort but remain visible in metrics."""
        mock_labeller_config.SCAM_GATE_ACTIVE_BLACKLIST_VERSION = "2026-04-25-v1"
        labeller = PoolLabeller(mock_labeller_pipeline_dal, mock_labeller_config)
        mock_labeller_pipeline_dal.is_creator_blacklisted.return_value = True
        mock_labeller_pipeline_dal.upsert_pool_label_detections.side_effect = Exception(
            "write failed"
        )

        pool = {
            "pool_id": "TEST_POOL_EVIDENCE_FAIL",
            "program_id": "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8",
            "creator_wallet": "creator_wallet",
        }

        await labeller._evaluate_pool(pool)

        assert labeller.get_metrics()["errors"] == 1

    @pytest.mark.asyncio
    async def test_scam_gate_observability_failures_do_not_break_evidence_write(
        self, mock_labeller_pipeline_dal, mock_labeller_config
    ):
        """Metrics/logging failures stay best-effort after durable evidence work."""
        mock_labeller_config.SCAM_GATE_ACTIVE_BLACKLIST_VERSION = "2026-04-25-v1"
        labeller = PoolLabeller(mock_labeller_pipeline_dal, mock_labeller_config)
        mock_labeller_pipeline_dal.is_creator_blacklisted.return_value = True
        mock_labeller_pipeline_dal.get_token_supply.return_value = "10000"

        labeller._scam_gate_observability._rule_hits = MagicMock()
        labeller._scam_gate_observability._rule_hits.labels.side_effect = Exception(
            "metric down"
        )
        labeller._scam_gate_observability._logger = MagicMock(
            warning=MagicMock(side_effect=Exception("logger down")),
            info=MagicMock(side_effect=Exception("logger down")),
        )

        pool = {
            "pool_id": "TEST_POOL_OBSERVABILITY_DOWN",
            "program_id": "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8",
            "creator_wallet": "creator_wallet",
            "main_token_mint": "TOKEN_MINT",
            "main_token_side": "token1",
            "init_coin_amount": "900",
            "init_pc_amount": "0",
        }

        await labeller._evaluate_pool(pool)

        mock_labeller_pipeline_dal.upsert_pool_label_detections.assert_called_once()
        assert labeller.get_metrics()["errors"] == 0

    @pytest.mark.asyncio
    async def test_evaluate_pool_skips_evidence_observability_when_durable_write_returns_false(
        self,
        mock_labeller_pipeline_dal,
        mock_labeller_config,
        reset_prometheus_registry,
        caplog,
    ):
        """Evidence-hit metrics/logs must not fire when the durable upsert reports failure."""
        mock_labeller_config.SCAM_GATE_ACTIVE_BLACKLIST_VERSION = "2026-04-25-v1"
        labeller = PoolLabeller(mock_labeller_pipeline_dal, mock_labeller_config)
        mock_labeller_pipeline_dal.is_creator_blacklisted.return_value = True
        mock_labeller_pipeline_dal.upsert_pool_label_detections.return_value = False

        pool = {
            "pool_id": "TEST_POOL_DURABLE_FAIL",
            "program_id": "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8",
            "creator_wallet": "creator_wallet",
        }

        with caplog.at_level(logging.WARNING):
            await labeller._evaluate_pool(pool)

        mock_labeller_pipeline_dal.upsert_pool_label_detections.assert_called_once()
        assert (
            _metric_value(
                'helios_rpc_scam_gate_rule_hits_total{rule="blacklisted_creator",surface="evidence"}'
            )
            == 0.0
        )
        assert "SCAM_GATE_EVIDENCE_HIT" not in caplog.text
        assert "TEST_POOL_DURABLE_FAIL" in caplog.text

    @pytest.mark.asyncio
    async def test_evaluate_pool_logger_failure_on_heuristic_warning_is_best_effort(
        self, pool_labeller, mock_labeller_pipeline_dal, monkeypatch
    ):
        """Heuristic warning logging should not replace the persisted NULL label."""
        pool = {
            "pool_id": "TEST_POOL",
            "program_id": "PROG",
        }

        with patch(
            "helios.workers.pool_labeller.HEURISTIC_DEFINITIONS",
            {
                "test_heuristic": {
                    "enabled": True,
                    "applicable_programs": "*",
                    "params": {},
                }
            },
        ):
            pool_labeller._evaluate_heuristic = AsyncMock(
                side_effect=Exception("heuristic failed")
            )
            monkeypatch.setattr(
                pool_labeller_module,
                "logger",
                MagicMock(warning=MagicMock(side_effect=Exception("log failed"))),
            )

            await pool_labeller._evaluate_pool(pool)

        labels = mock_labeller_pipeline_dal.update_pool_labels.call_args[0][1]
        assert labels["test_heuristic"] is None


# ====================== SUPPLY OUTSIDE POOL HEURISTIC TESTS ======================


class TestSupplyOutsidePoolHeuristic:
    """Test _eval_supply_outside_pool heuristic."""

    def test_get_token_supply_returns_value(
        self, pool_labeller, mock_labeller_pipeline_dal
    ):
        """_get_token_supply should return value from DAL."""
        mock_labeller_pipeline_dal.get_token_supply.return_value = "1000000000000"

        result = pool_labeller._get_token_supply("TOKEN_MINT")

        assert result == "1000000000000"
        mock_labeller_pipeline_dal.get_token_supply.assert_called_once_with(
            "TOKEN_MINT"
        )

    def test_get_token_supply_handles_exception(
        self, pool_labeller, mock_labeller_pipeline_dal
    ):
        """_get_token_supply should return None on exception."""
        mock_labeller_pipeline_dal.get_token_supply.side_effect = Exception("DB error")

        result = pool_labeller._get_token_supply("TOKEN_MINT")

        assert result is None

    @pytest.mark.asyncio
    async def test_supply_outside_pool_triggers_when_below_threshold(
        self, pool_labeller, mock_labeller_pipeline_dal
    ):
        """Should trigger when init_coin_amount / total_supply < threshold."""
        pool = {
            "init_coin_amount": "1000000000",  # 1B tokens
            "base_mint": "TOKEN_MINT",
        }
        params = {"threshold": 0.20}  # 20%

        # Mock: total supply = 10B, so ratio = 1B/10B = 10% < 20%
        mock_labeller_pipeline_dal.get_token_supply.return_value = "10000000000"

        result, evidence = await pool_labeller._eval_supply_outside_pool(pool, params)

        assert result is True
        assert evidence["ratio"] < 0.20
        assert "init_coin_amount" in evidence
        assert "total_supply" in evidence

    @pytest.mark.asyncio
    async def test_supply_outside_pool_not_triggered_when_above_threshold(
        self, pool_labeller, mock_labeller_pipeline_dal
    ):
        """Should NOT trigger when init_coin_amount / total_supply >= threshold."""
        pool = {
            "init_coin_amount": "5000000000",  # 5B tokens
            "base_mint": "TOKEN_MINT",
        }
        params = {"threshold": 0.20}  # 20%

        # Mock: total supply = 10B, so ratio = 5B/10B = 50% >= 20%
        mock_labeller_pipeline_dal.get_token_supply.return_value = "10000000000"

        result, evidence = await pool_labeller._eval_supply_outside_pool(pool, params)

        assert result is False
        assert evidence["ratio"] >= 0.20

    @pytest.mark.asyncio
    async def test_supply_outside_pool_returns_none_on_missing_data(
        self, pool_labeller
    ):
        """Should return None when required data is missing."""
        pool = {
            "init_coin_amount": None,  # Missing
            "base_mint": "TOKEN_MINT",
        }
        params = {"threshold": 0.20}

        result, evidence = await pool_labeller._eval_supply_outside_pool(pool, params)

        assert result is None
        assert "error" in evidence

    @pytest.mark.asyncio
    async def test_supply_outside_pool_returns_none_on_missing_supply(
        self, pool_labeller, mock_labeller_pipeline_dal
    ):
        """Should return None when token supply cannot be fetched."""
        pool = {
            "init_coin_amount": "1000000000",
            "base_mint": "TOKEN_MINT",
        }
        params = {"threshold": 0.20}

        # Mock: no supply found
        mock_labeller_pipeline_dal.get_token_supply.return_value = None

        result, evidence = await pool_labeller._eval_supply_outside_pool(pool, params)

        assert result is None
        assert "error" in evidence

    @pytest.mark.asyncio
    async def test_supply_outside_pool_uses_main_token_mint_when_resolved_flag_enabled(
        self, mock_labeller_pipeline_dal, mock_labeller_config
    ):
        """Resolved mode should use the canonical mint and matching raw token amount."""
        mock_labeller_config.TOKEN_AGE_USE_RESOLVED_RISK_MINT = True
        labeller = PoolLabeller(mock_labeller_pipeline_dal, mock_labeller_config)
        mock_labeller_pipeline_dal.get_token_supply.return_value = "10000000000"

        pool = {
            "init_coin_amount": "1000000000",
            "init_pc_amount": "3000000000",
            "base_mint": WSOL_MINT_ADDRESS,
            "main_token_mint": "MEME_MINT",
            "main_token_side": "token2",
        }
        params = {"threshold": 0.20}

        result, evidence = await labeller._eval_supply_outside_pool(pool, params)

        assert result is False
        assert evidence["init_coin_amount"] == "3000000000"
        assert evidence["init_coin_amount_source"] == "init_pc_amount"
        assert evidence["token_mint"] == "MEME_MINT"
        assert evidence["token_mint_source"] == "main_token_mint"
        mock_labeller_pipeline_dal.get_token_supply.assert_called_once_with("MEME_MINT")

    @pytest.mark.asyncio
    async def test_supply_outside_pool_preserves_base_mint_when_resolved_flag_disabled(
        self, mock_labeller_pipeline_dal, mock_labeller_config
    ):
        """Legacy mode should keep using base_mint even when canonical fields exist."""
        mock_labeller_config.TOKEN_AGE_USE_RESOLVED_RISK_MINT = False
        labeller = PoolLabeller(mock_labeller_pipeline_dal, mock_labeller_config)
        mock_labeller_pipeline_dal.get_token_supply.return_value = "10000000000"

        pool = {
            "init_coin_amount": "1000000000",
            "base_mint": "LEGACY_BASE_MINT",
            "main_token_mint": "MEME_MINT",
        }
        params = {"threshold": 0.20}

        result, evidence = await labeller._eval_supply_outside_pool(pool, params)

        assert result is True
        assert evidence["token_mint"] == "LEGACY_BASE_MINT"
        assert evidence["token_mint_source"] == "base_mint"
        mock_labeller_pipeline_dal.get_token_supply.assert_called_once_with(
            "LEGACY_BASE_MINT"
        )

    @pytest.mark.asyncio
    async def test_supply_outside_pool_handles_zero_supply(
        self, pool_labeller, mock_labeller_pipeline_dal
    ):
        """Should return None when total supply is zero."""
        pool = {
            "init_coin_amount": "1000000000",
            "base_mint": "TOKEN_MINT",
        }
        params = {"threshold": 0.20}

        # Mock: zero supply
        mock_labeller_pipeline_dal.get_token_supply.return_value = "0"

        result, evidence = await pool_labeller._eval_supply_outside_pool(pool, params)

        assert result is None


# ====================== HIGH INITIAL LIQUIDITY HEURISTIC TESTS ======================


class TestHighInitialLiquidityHeuristic:
    """Test _eval_high_initial_liquidity heuristic."""

    @pytest.mark.asyncio
    async def test_high_liq_triggers_for_stablecoin_above_threshold(
        self, pool_labeller
    ):
        """Should trigger when stablecoin liquidity exceeds threshold."""
        from helios.constants import USDC_MINT_ADDRESS

        pool = {
            "init_pc_amount": "100000000000",  # 100,000 (6 decimals)
            "quote_mint": USDC_MINT_ADDRESS,
            "quote_decimals": 6,
        }
        params = {"threshold_usd": 50000}

        result, evidence = await pool_labeller._eval_high_initial_liquidity(
            pool, params
        )

        assert result is True
        assert evidence["usd_value"] > 50000

    @pytest.mark.asyncio
    async def test_high_liq_not_triggered_below_threshold(self, pool_labeller):
        """Should NOT trigger when liquidity is below threshold."""
        from helios.constants import USDC_MINT_ADDRESS

        pool = {
            "init_pc_amount": "10000000000",  # 10,000 (6 decimals)
            "quote_mint": USDC_MINT_ADDRESS,
            "quote_decimals": 6,
        }
        params = {"threshold_usd": 50000}

        result, evidence = await pool_labeller._eval_high_initial_liquidity(
            pool, params
        )

        assert result is False
        assert evidence["usd_value"] < 50000

    @pytest.mark.asyncio
    async def test_high_liq_treats_usd1_as_direct_usd_without_oracle(
        self, pool_labeller
    ):
        """USD1 should use direct-USD valuation instead of falling back to oracle logic."""
        pool = {
            "init_pc_amount": "75000000000",  # 75,000 (6 decimals)
            "quote_mint": USD1_MINT_ADDRESS,
            "quote_decimals": 6,
        }
        params = {"threshold_usd": 50000}

        result, evidence = await pool_labeller._eval_high_initial_liquidity(
            pool, params
        )

        assert result is True
        assert evidence["usd_value"] == 75000.0

    @pytest.mark.asyncio
    async def test_high_liq_uses_price_oracle_for_sol(
        self, pool_labeller_with_oracle, mock_price_oracle
    ):
        """WSOL quotes are valued with the oracle's live SOL/USD price."""
        pool = {
            "init_pc_amount": "10000000000",  # 10 SOL in lamports
            "quote_mint": "So11111111111111111111111111111111111111112",
            "quote_decimals": 9,
        }
        params = {"threshold_usd": 50000}

        # 10 SOL at $10,000 = $100,000
        mock_price_oracle.get_best_effort_sol_usd.return_value = Decimal("10000")

        result, evidence = await pool_labeller_with_oracle._eval_high_initial_liquidity(
            pool, params
        )

        assert result is True
        assert evidence["usd_value"] == 100000.0
        mock_price_oracle.get_best_effort_sol_usd.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_high_liq_values_wsol_in_sol_decimals_whatever_is_stored(
        self, pool_labeller_with_oracle, mock_price_oracle
    ):
        """A stored quote_decimals of 0 must not inflate a WSOL amount by 10^9."""
        assert pool_labeller_with_oracle._use_resolved_risk_mint is False
        pool = {
            "init_pc_amount": "10000000000",  # 10 SOL in lamports
            "quote_mint": WSOL_MINT_ADDRESS,
            "quote_decimals": 0,  # wrong stored value; legacy mode passes it through
        }
        params = {"threshold_usd": 50000}
        mock_price_oracle.get_best_effort_sol_usd.return_value = Decimal("100")

        result, evidence = await pool_labeller_with_oracle._eval_high_initial_liquidity(
            pool, params
        )

        # 10 SOL at $100 = $1,000
        assert result is False
        assert evidence["usd_value"] == 1000.0
        assert evidence["init_pc_amount_ui"] == 10.0

    @pytest.mark.asyncio
    async def test_high_liq_uses_resolved_settlement_side_when_flag_enabled(
        self, mock_labeller_pipeline_dal, mock_labeller_config, mock_price_oracle
    ):
        """Resolved mode should value the canonical settlement leg, not raw parser quote."""
        mock_labeller_config.TOKEN_AGE_USE_RESOLVED_RISK_MINT = True
        labeller = PoolLabeller(
            mock_labeller_pipeline_dal,
            mock_labeller_config,
            mock_price_oracle,
        )
        # 3 SOL at $25,000 = $75,000
        mock_price_oracle.get_best_effort_sol_usd.return_value = Decimal("25000")

        pool = {
            "init_coin_amount": "3000000000",  # 3 SOL on token1/base side
            "init_pc_amount": "1000000000000",  # raw memecoin amount on token2
            "base_mint": WSOL_MINT_ADDRESS,
            "quote_mint": "MEME_MINT",
            "main_token_mint": "MEME_MINT",
            "settlement_mint": WSOL_MINT_ADDRESS,
            "main_token_side": "token2",
            "settlement_side": "token1",
            "quote_decimals": 9,
        }
        params = {"threshold_usd": 50000}

        result, evidence = await labeller._eval_high_initial_liquidity(pool, params)

        assert result is True
        assert evidence["quote_mint"] == WSOL_MINT_ADDRESS
        assert evidence["init_pc_amount_raw"] == "3000000000"
        assert evidence["init_pc_amount_source"] == "init_coin_amount"
        assert evidence["usd_value"] == 75000.0
        mock_price_oracle.get_best_effort_sol_usd.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_high_liq_returns_none_without_oracle(
        self,
        pool_labeller,  # No oracle
    ):
        """Should return None for non-stablecoin without oracle."""
        pool = {
            "init_pc_amount": "10000000000",
            "quote_mint": "So11111111111111111111111111111111111111112",  # SOL
            "quote_decimals": 9,
        }
        params = {"threshold_usd": 50000}

        result, evidence = await pool_labeller._eval_high_initial_liquidity(
            pool, params
        )

        assert result is None
        assert "error" in evidence
        assert "no_price_oracle" in evidence["error"]

    @pytest.mark.asyncio
    async def test_high_liq_returns_none_for_wsol_without_live_sol_price(
        self, mock_labeller_pipeline_dal, mock_labeller_config
    ):
        """A WSOL settlement without a live SOL/USD price is left undetermined."""
        oracle_config = AppConfig()
        oracle_config.SOL_USD_CANARY_TTL_SECONDS = 300
        oracle_config.SOL_USD_FALLBACK_DISPLAY = 200.0
        # Set explicitly: another test can leave VALIDATION_HARNESS_MODE=true in the env.
        oracle_config.VALIDATION_HARNESS_MODE = False
        labeller = PoolLabeller(
            mock_labeller_pipeline_dal,
            mock_labeller_config,
            PriceOracle(oracle_config),
        )
        pool = {
            "init_pc_amount": "300000000000",  # 300 SOL
            "quote_mint": WSOL_MINT_ADDRESS,
            "quote_decimals": 9,
        }
        params = {"threshold_usd": 50000}

        result, evidence = await labeller._eval_high_initial_liquidity(pool, params)

        assert result is None
        assert evidence == {
            "error": "cannot_determine_usd_value",
            "quote_mint": WSOL_MINT_ADDRESS,
        }

    @pytest.mark.asyncio
    async def test_high_liq_rejects_non_sol_non_stable_quote(
        self, pool_labeller_with_oracle, mock_price_oracle
    ):
        """Only WSOL is converted through the SOL price; other quotes are unsupported."""
        pool = {
            "init_pc_amount": "10000000000",
            "quote_mint": "SomeOtherQuoteMint",
            "quote_decimals": 9,
        }
        params = {"threshold_usd": 50000}

        result, evidence = await pool_labeller_with_oracle._eval_high_initial_liquidity(
            pool, params
        )

        assert result is None
        assert evidence == {
            "error": "unsupported_quote_mint",
            "quote_mint": "SomeOtherQuoteMint",
        }

    @pytest.mark.asyncio
    async def test_high_liq_returns_none_on_missing_data(self, pool_labeller):
        """Should return None when init_pc_amount is missing."""
        pool = {
            "init_pc_amount": None,  # Missing
            "quote_mint": "USDC_MINT",
            "quote_decimals": 6,
        }
        params = {"threshold_usd": 50000}

        result, evidence = await pool_labeller._eval_high_initial_liquidity(
            pool, params
        )

        assert result is None
        assert "error" in evidence


# ====================== DEFERRED HEURISTICS TESTS ======================


class TestDeferredHeuristics:
    """Test that deferred heuristics return appropriate markers."""

    @pytest.mark.asyncio
    async def test_same_block_coordination_deferred(self, pool_labeller):
        """same_block_coordination should be marked as deferred."""
        pool = {"pool_id": "TEST"}
        params = {}

        result, evidence = await pool_labeller._evaluate_heuristic(
            "same_block_coordination", pool, params
        )

        assert result is None
        assert evidence.get("deferred") == "needs_swap_data"

    @pytest.mark.asyncio
    async def test_supply_drain_deferred(self, pool_labeller):
        """supply_drain should be marked as deferred."""
        pool = {"pool_id": "TEST"}
        params = {}

        result, evidence = await pool_labeller._evaluate_heuristic(
            "supply_drain", pool, params
        )

        assert result is None
        assert evidence.get("deferred") == "needs_swap_data"

    @pytest.mark.asyncio
    async def test_post_inception_lp_add_deferred(self, pool_labeller):
        """post_inception_lp_add should be marked as deferred."""
        pool = {"pool_id": "TEST"}
        params = {}

        result, evidence = await pool_labeller._evaluate_heuristic(
            "post_inception_lp_add", pool, params
        )

        assert result is None
        assert evidence.get("deferred") == "needs_deposit_capture"

    @pytest.mark.asyncio
    async def test_unknown_heuristic_returns_error(self, pool_labeller):
        """Unknown heuristics should return error in evidence."""
        pool = {"pool_id": "TEST"}
        params = {}

        result, evidence = await pool_labeller._evaluate_heuristic(
            "nonexistent_heuristic", pool, params
        )

        assert result is None
        assert "error" in evidence
        assert "unknown_heuristic" in evidence["error"]


# ====================== METRICS TESTS ======================


class TestMetrics:
    """Test get_metrics method."""

    def test_get_metrics_initial_values(self, pool_labeller):
        """Should return correct initial metric values."""
        metrics = pool_labeller.get_metrics()

        assert metrics["pools_evaluated"] == 0
        assert metrics["labels_applied"] == {}
        assert metrics["errors"] == 0
        assert metrics["enabled"] is True
        assert metrics["dry_run"] is False

    @pytest.mark.asyncio
    async def test_metrics_track_pools_evaluated(
        self, pool_labeller, mock_labeller_pipeline_dal
    ):
        """Should increment pools_evaluated counter via _run_cycle."""
        # Use _run_cycle which properly increments the counter
        mock_labeller_pipeline_dal.get_labeller_candidates.return_value = [
            {
                "pool_id": "TEST_POOL",
                "program_id": "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8",
            },
        ]

        await pool_labeller._run_cycle()

        assert pool_labeller._pools_evaluated == 1

    @pytest.mark.asyncio
    async def test_metrics_track_labels_applied(
        self, pool_labeller, mock_labeller_pipeline_dal
    ):
        """Should track which labels are applied (True results)."""
        pool = {
            "pool_id": "TEST_POOL",
            "program_id": "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8",
            "init_coin_amount": "100000000",  # Low ratio
            "base_mint": "TOKEN_MINT",
        }

        # Mock supply so supply_outside_pool triggers
        mock_labeller_pipeline_dal.get_token_supply.return_value = "10000000000"

        await pool_labeller._evaluate_pool(pool)

        metrics = pool_labeller.get_metrics()
        # supply_outside_pool should have been triggered
        assert "supply_outside_pool" in metrics["labels_applied"]


# ====================== RUN LOOP TESTS ======================


class TestRunLoop:
    """Test _run_loop method."""

    @pytest.mark.asyncio
    async def test_run_loop_handles_cycle_errors(
        self, pool_labeller, mock_labeller_pipeline_dal, caplog
    ):
        """_run_loop should handle errors and continue."""
        # Make _run_cycle raise an error
        mock_labeller_pipeline_dal.get_labeller_candidates.side_effect = Exception(
            "DB connection lost"
        )

        # Start the loop
        pool_labeller._running = True
        pool_labeller._interval = 0.01  # Very short interval for testing

        # Run for a short time

        task = asyncio.create_task(pool_labeller._run_loop())
        await asyncio.sleep(0.02)
        pool_labeller._running = False

        try:
            await task
        except Exception:
            pass

        # Should have logged errors
        assert pool_labeller._errors > 0
        assert "Labeller cycle error" in caplog.text

    @pytest.mark.asyncio
    async def test_run_loop_logger_failure_is_best_effort(
        self, pool_labeller, monkeypatch
    ):
        """Loop recovery should still continue to sleep if logger.error breaks."""
        pool_labeller._running = True
        pool_labeller._run_cycle = AsyncMock(side_effect=Exception("cycle failed"))

        async def stop_after_sleep(_interval: float) -> None:
            pool_labeller._running = False

        monkeypatch.setattr(
            pool_labeller_module,
            "logger",
            MagicMock(error=MagicMock(side_effect=Exception("log failed"))),
        )
        monkeypatch.setattr(pool_labeller_module.asyncio, "sleep", stop_after_sleep)

        await pool_labeller._run_loop()

        assert pool_labeller._errors == 1


# ====================== RUN CYCLE TESTS ======================


class TestRunCycle:
    """Test _run_cycle method."""

    @pytest.mark.asyncio
    async def test_run_cycle_processes_candidates(
        self, pool_labeller, mock_labeller_pipeline_dal
    ):
        """Should process all candidate pools."""
        mock_labeller_pipeline_dal.get_labeller_candidates.return_value = [
            {"pool_id": "POOL_1", "program_id": "PROG_1"},
            {"pool_id": "POOL_2", "program_id": "PROG_2"},
        ]

        await pool_labeller._run_cycle()

        # Should call update_pool_labels for each pool
        assert mock_labeller_pipeline_dal.update_pool_labels.call_count == 2

    @pytest.mark.asyncio
    async def test_run_cycle_handles_empty_candidates(
        self, pool_labeller, mock_labeller_pipeline_dal
    ):
        """Should handle no candidates gracefully."""
        mock_labeller_pipeline_dal.get_labeller_candidates.return_value = []

        await pool_labeller._run_cycle()

        mock_labeller_pipeline_dal.update_pool_labels.assert_not_called()

    @pytest.mark.asyncio
    async def test_run_cycle_continues_on_pool_error(
        self, pool_labeller, mock_labeller_pipeline_dal, caplog
    ):
        """Should continue processing other pools on error."""
        mock_labeller_pipeline_dal.get_labeller_candidates.return_value = [
            {"pool_id": "POOL_1"},  # Will fail (missing program_id)
            {"pool_id": "POOL_2", "program_id": "PROG"},  # Should succeed
        ]

        # First pool will fail, second should still be processed
        with caplog.at_level(logging.ERROR):
            await pool_labeller._run_cycle()

        # At least one update should have been attempted
        assert pool_labeller._pools_evaluated >= 1 or pool_labeller._errors >= 1

    @pytest.mark.asyncio
    async def test_run_cycle_logger_failure_still_processes_following_pool(
        self, pool_labeller, mock_labeller_pipeline_dal, monkeypatch
    ):
        """Per-pool error logging should not block later candidates."""
        mock_labeller_pipeline_dal.get_labeller_candidates.return_value = [
            {"pool_id": "POOL_1", "program_id": "PROG"},
            {"pool_id": "POOL_2", "program_id": "PROG"},
        ]
        pool_labeller._evaluate_pool = AsyncMock(
            side_effect=[Exception("first failed"), None]
        )
        monkeypatch.setattr(
            pool_labeller_module,
            "logger",
            MagicMock(error=MagicMock(side_effect=Exception("log failed"))),
        )

        await pool_labeller._run_cycle()

        assert pool_labeller._errors == 1
        assert pool_labeller._pools_evaluated == 1


# ====================== CONFIGURATION TESTS ======================


class TestConfiguration:
    """Test configuration handling."""

    def test_disabled_via_config(
        self, mock_labeller_pipeline_dal, mock_labeller_config
    ):
        """Should respect LABELLER_ENABLED config."""
        mock_labeller_config.LABELLER_ENABLED = False
        labeller = PoolLabeller(mock_labeller_pipeline_dal, mock_labeller_config)

        assert labeller._enabled is False

    def test_dry_run_via_config(self, mock_labeller_pipeline_dal, mock_labeller_config):
        """Should respect LABELLER_DRY_RUN config."""
        mock_labeller_config.LABELLER_DRY_RUN = True
        labeller = PoolLabeller(mock_labeller_pipeline_dal, mock_labeller_config)

        assert labeller._dry_run is True
        assert labeller.get_metrics()["dry_run"] is True

    def test_interval_via_config(
        self, mock_labeller_pipeline_dal, mock_labeller_config
    ):
        """Should respect LABELLER_INTERVAL_SECONDS config."""
        mock_labeller_config.LABELLER_INTERVAL_SECONDS = 120
        labeller = PoolLabeller(mock_labeller_pipeline_dal, mock_labeller_config)

        assert labeller._interval == 120

    def test_batch_size_via_config(
        self, mock_labeller_pipeline_dal, mock_labeller_config
    ):
        """Should respect LABELLER_BATCH_SIZE config."""
        mock_labeller_config.LABELLER_BATCH_SIZE = 200
        labeller = PoolLabeller(mock_labeller_pipeline_dal, mock_labeller_config)

        assert labeller._batch_size == 200

    def test_re_eval_interval_via_config(
        self, mock_labeller_pipeline_dal, mock_labeller_config
    ):
        """Should respect LABELLER_RE_EVAL_INTERVAL_SECONDS config."""
        mock_labeller_config.LABELLER_RE_EVAL_INTERVAL_SECONDS = 180
        labeller = PoolLabeller(mock_labeller_pipeline_dal, mock_labeller_config)

        assert labeller._re_eval_interval == 180


# ====================== PROGRAM APPLICABILITY TESTS ======================


class TestProgramApplicability:
    """Test that heuristics respect program applicability."""

    @pytest.mark.asyncio
    async def test_supply_outside_pool_not_applicable_to_pumpfun(
        self, pool_labeller, mock_labeller_pipeline_dal
    ):
        """supply_outside_pool should not apply to Pump.fun pools."""
        from helios.constants import PUMPSWAP_AMM_PROGRAM_DEFAULT

        pool = {
            "pool_id": "PUMP_POOL",
            "program_id": PUMPSWAP_AMM_PROGRAM_DEFAULT,
            "init_coin_amount": "100000000",
            "base_mint": "TOKEN_MINT",
        }

        # Mock supply
        mock_labeller_pipeline_dal.get_token_supply.return_value = "10000000000"

        await pool_labeller._evaluate_pool(pool)

        # Check labels - supply_outside_pool should be NULL (not applicable)
        call_args = mock_labeller_pipeline_dal.update_pool_labels.call_args
        labels = call_args[0][1]
        assert labels.get("supply_outside_pool") is None
        mock_labeller_pipeline_dal.upsert_pool_label_detections.assert_not_called()
