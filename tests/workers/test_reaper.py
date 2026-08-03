# tests/workers/test_reaper.py
"""
Comprehensive test suite for PoolReaper (Undertaker service).

Tests the three reaping mechanisms:
1. Manual kills (operator-flagged pools)
2. Coordinated pattern kills (label-based detection)
3. Heuristic reaping (liquidity-based)
"""

import logging
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest

import helios.workers.reaper as reaper_module
from helios.workers.reaper import PoolReaper


# ====================== FIXTURES ======================


@pytest.fixture
def reaper_config(mock_app_config):
    """AppConfig-like mock with PoolReaper-specific settings."""
    config = mock_app_config

    config.REAPER_ENABLED = True
    config.REAPER_DRY_RUN = False
    config.REAPER_LIQUIDITY_THRESHOLD_USD = Decimal("50")
    config.REAPER_GRACE_MINUTES = 15
    config.REAPER_CONSEC_WINDOWS = 4
    config.REAPER_LOOKBACK_WINDOWS = 40
    config.REAPER_MIN_VALID_SAMPLES = 10
    config.CREATOR_FUNDING_ACTION_ENABLED = True
    config.CREATOR_FUNDING_ACTIVE_BLACKLIST_VERSION = "blacklist-v1"
    config.CREATOR_FUNDING_ACTIVE_BLACKLIST_SNAPSHOT_HASH = "hash-v1"
    config.CREATOR_FUNDING_TRIGGER_CONTRACT_VERSION = "trigger-v1"
    config.CREATOR_FUNDING_PROBE_CONTRACT_VERSION = "probe-v1"
    config.CREATOR_FUNDING_POLICY_CONTRACT_VERSION = "policy-v1"
    config.CREATOR_FUNDING_SERVICE_WALLET_SET_VERSION = "service-v1"
    config.CREATOR_FUNDING_JOB_BATCH_SIZE = 25

    return config


@pytest.fixture
def pool_reaper(mock_reaper_dal, reaper_config):
    """Create PoolReaper instance with mocked dependencies."""
    return PoolReaper(mock_reaper_dal, reaper_config)


# ====================== KILL PRINCIPLES EVALUATION TESTS ======================


class TestEvaluateKillPrinciples:
    """Test _evaluate_kill_principles method with various label combinations."""

    def test_returns_none_if_labels_not_evaluated(self, pool_reaper):
        """Pool without labels_evaluated_at should return None."""
        pool = {
            "labels_evaluated_at": None,
            "label_same_block_coordination": True,
        }

        result = pool_reaper._evaluate_kill_principles(pool)

        assert result is None

    def test_any_condition_triggers_on_single_true(self, pool_reaper):
        """
        CRITICAL: 'any' condition should trigger if ANY label is True.
        Tests the potemkin pattern (instant kill on coordination/drain).
        """
        pool = {
            "labels_evaluated_at": "2024-01-01T00:00:00Z",
            "label_same_block_coordination": True,
            "label_supply_drain": False,
        }

        result = pool_reaper._evaluate_kill_principles(pool)

        assert result is not None
        assert result["pattern"] == "potemkin"
        assert result["reason"] == "instant_kill_potemkin"

    def test_any_condition_triggers_on_supply_drain(self, pool_reaper):
        """Test supply_drain also triggers potemkin pattern."""
        pool = {
            "labels_evaluated_at": "2024-01-01T00:00:00Z",
            "label_same_block_coordination": False,
            "label_supply_drain": True,
        }

        result = pool_reaper._evaluate_kill_principles(pool)

        assert result is not None
        assert result["pattern"] == "potemkin"

    def test_any_condition_ignores_null_labels(self, pool_reaper):
        """
        CRITICAL: NULL labels should be ignored in 'any' condition.
        Only TRUE triggers, NULL is not True.
        """
        pool = {
            "labels_evaluated_at": "2024-01-01T00:00:00Z",
            "label_same_block_coordination": None,
            "label_supply_drain": None,
            "label_supply_outside_pool": None,
            "label_high_initial_liquidity": None,
            "label_post_inception_lp_add": None,
        }

        result = pool_reaper._evaluate_kill_principles(pool)

        # None of the principles should trigger with all NULL labels
        assert result is None

    def test_any_condition_false_does_not_trigger(self, pool_reaper):
        """All False labels should not trigger any principle."""
        pool = {
            "labels_evaluated_at": "2024-01-01T00:00:00Z",
            "label_same_block_coordination": False,
            "label_supply_drain": False,
            "label_supply_outside_pool": False,
            "label_high_initial_liquidity": False,
            "label_post_inception_lp_add": False,
        }

        result = pool_reaper._evaluate_kill_principles(pool)

        assert result is None

    def test_all_condition_requires_all_labels_true(self, pool_reaper):
        """
        CRITICAL: 'all' condition requires ALL labels to be True.
        Tests the staircase pattern (high_liq + lp_add).
        """
        pool = {
            "labels_evaluated_at": "2024-01-01T00:00:00Z",
            "label_same_block_coordination": False,
            "label_supply_drain": False,
            "label_supply_outside_pool": False,
            "label_high_initial_liquidity": True,
            "label_post_inception_lp_add": True,
        }

        result = pool_reaper._evaluate_kill_principles(pool)

        assert result is not None
        assert result["pattern"] == "staircase"
        assert result["reason"] == "high_liq_plus_lp_add"

    def test_all_condition_fails_with_null_label(self, pool_reaper):
        """
        CRITICAL: 'all' condition fails if ANY label is NULL.
        NULL means "not evaluated" - condition not satisfied.
        """
        pool = {
            "labels_evaluated_at": "2024-01-01T00:00:00Z",
            "label_same_block_coordination": False,
            "label_supply_drain": False,
            "label_supply_outside_pool": False,
            "label_high_initial_liquidity": True,
            "label_post_inception_lp_add": None,  # NULL - staircase should not trigger
        }

        result = pool_reaper._evaluate_kill_principles(pool)

        # Staircase should NOT trigger because post_inception_lp_add is NULL
        # May still trigger other patterns
        if result:
            assert result["pattern"] != "staircase"

    def test_all_condition_fails_with_one_false(self, pool_reaper):
        """'all' condition fails if ANY label is False."""
        pool = {
            "labels_evaluated_at": "2024-01-01T00:00:00Z",
            "label_same_block_coordination": False,
            "label_supply_drain": False,
            "label_supply_outside_pool": False,
            "label_high_initial_liquidity": True,
            "label_post_inception_lp_add": False,  # FALSE - staircase should not trigger
        }

        result = pool_reaper._evaluate_kill_principles(pool)

        # Staircase should NOT trigger
        if result:
            assert result["pattern"] != "staircase"

    def test_supply_outside_pool_triggers_pre_distribution(self, pool_reaper):
        """Test supply_outside_pool label triggers pre_distribution pattern."""
        pool = {
            "labels_evaluated_at": "2024-01-01T00:00:00Z",
            "label_same_block_coordination": False,
            "label_supply_drain": False,
            "label_supply_outside_pool": True,  # This should trigger pre_distribution
            "label_high_initial_liquidity": False,
            "label_post_inception_lp_add": False,
        }

        result = pool_reaper._evaluate_kill_principles(pool)

        assert result is not None
        assert result["pattern"] == "pre_distribution"
        assert result["reason"] == "supply_outside_pool"

    def test_principle_priority_first_match_wins(self, pool_reaper):
        """First matching principle should be returned (potemkin before pre_distribution)."""
        pool = {
            "labels_evaluated_at": "2024-01-01T00:00:00Z",
            "label_same_block_coordination": True,  # Would trigger potemkin
            "label_supply_drain": False,
            "label_supply_outside_pool": True,  # Would trigger pre_distribution
            "label_high_initial_liquidity": False,
            "label_post_inception_lp_add": False,
        }

        result = pool_reaper._evaluate_kill_principles(pool)

        # Potemkin should be checked first
        assert result is not None
        assert result["pattern"] == "potemkin"


# ====================== EXECUTE CYCLE TESTS ======================


class TestExecuteCycle:
    """Test execute_cycle method."""

    @pytest.mark.asyncio
    async def test_cycle_skipped_when_disabled(self, mock_reaper_dal, reaper_config):
        """Cycle should be skipped when reaper is disabled."""
        reaper_config.REAPER_ENABLED = False
        reaper = PoolReaper(mock_reaper_dal, reaper_config)

        await reaper.execute_cycle()

        # No DB calls should be made
        mock_reaper_dal.reap_manual.assert_not_awaited()
        mock_reaper_dal.reap_creator_funding_risk.assert_not_awaited()
        mock_reaper_dal.get_labelled_candidates.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_cycle_processes_all_four_mechanisms(
        self, pool_reaper, mock_reaper_dal
    ):
        """Cycle should process manual, creator-funding, coordinated, and heuristic kills."""
        await pool_reaper.execute_cycle()

        # All four mechanisms should be called
        mock_reaper_dal.reap_manual.assert_awaited_once()
        mock_reaper_dal.reap_creator_funding_risk.assert_awaited_once()
        mock_reaper_dal.get_labelled_candidates.assert_awaited_once_with(limit=500)
        mock_reaper_dal.reap_by_liquidity.assert_awaited_once()
        mock_reaper_dal.find_reapable_by_liquidity.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_cycle_runs_creator_funding_after_manual_before_heuristics(
        self, pool_reaper, mock_reaper_dal
    ):
        """Creator-funding action runs after manual kills and before old heuristics."""
        calls: list[str] = []

        async def _manual() -> list[str]:
            calls.append("manual")
            return []

        async def _creator(**_kwargs: str) -> list[str]:
            calls.append("creator_funding")
            return []

        async def _labelled(*, limit: int) -> list[dict[str, object]]:
            calls.append(f"coordinated:{limit}")
            return []

        async def _liquidity(**_kwargs: object) -> list[str]:
            calls.append("liquidity")
            return []

        mock_reaper_dal.reap_manual.side_effect = _manual
        mock_reaper_dal.reap_creator_funding_risk.side_effect = _creator
        mock_reaper_dal.get_labelled_candidates.side_effect = _labelled
        mock_reaper_dal.reap_by_liquidity.side_effect = _liquidity

        await pool_reaper.execute_cycle()

        assert calls == ["manual", "creator_funding", "coordinated:500", "liquidity"]

    @pytest.mark.asyncio
    async def test_cycle_handles_exception_gracefully(
        self, pool_reaper, mock_reaper_dal, caplog
    ):
        """Cycle should catch and log exceptions without crashing."""
        # Exception in _process_manual_kills is caught at method level
        # Let's test an exception at the cycle level instead
        mock_reaper_dal.reap_manual.side_effect = Exception("DB error")

        with caplog.at_level(logging.ERROR):
            await pool_reaper.execute_cycle()

        # The exception is caught in _process_manual_kills, not at cycle level
        assert "Failed to process manual kills" in caplog.text
        mock_reaper_dal.get_labelled_candidates.assert_awaited_once()
        mock_reaper_dal.reap_creator_funding_risk.assert_awaited_once()
        mock_reaper_dal.reap_by_liquidity.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_cycle_level_logger_failure_is_best_effort(
        self, pool_reaper, monkeypatch
    ):
        """Cycle-level exception logging should not replace recovery behavior."""
        pool_reaper._process_manual_kills = AsyncMock(side_effect=Exception("boom"))
        monkeypatch.setattr(
            reaper_module,
            "logger",
            MagicMock(exception=MagicMock(side_effect=Exception("log failed"))),
        )

        await pool_reaper.execute_cycle()


# ====================== MANUAL KILLS TESTS ======================


class TestProcessManualKills:
    """Test _process_manual_kills method."""

    @pytest.mark.asyncio
    async def test_manual_kills_returns_count(
        self, pool_reaper, mock_reaper_dal, caplog
    ):
        """Should return count of manually reaped pools."""
        mock_reaper_dal.reap_manual.return_value = ["pool1", "pool2", "pool3"]

        with caplog.at_level(logging.INFO):
            count = await pool_reaper._process_manual_kills()

        assert count == 3
        assert "Manually reaped 3 pools" in caplog.text

    @pytest.mark.asyncio
    async def test_manual_kills_returns_zero_when_none(
        self, pool_reaper, mock_reaper_dal
    ):
        """Should return 0 when no pools are manually flagged."""
        mock_reaper_dal.reap_manual.return_value = []

        count = await pool_reaper._process_manual_kills()

        assert count == 0

    @pytest.mark.asyncio
    async def test_manual_kills_handles_exception(
        self, pool_reaper, mock_reaper_dal, caplog
    ):
        """Should return 0 and log error on exception."""
        mock_reaper_dal.reap_manual.side_effect = Exception("DB error")

        with caplog.at_level(logging.ERROR):
            count = await pool_reaper._process_manual_kills()

        assert count == 0
        assert "Failed to process manual kills" in caplog.text

    @pytest.mark.asyncio
    async def test_manual_kills_logger_failure_is_best_effort(
        self, pool_reaper, mock_reaper_dal, monkeypatch
    ):
        """Manual-kill fallback should still return 0 if logger.error breaks."""
        mock_reaper_dal.reap_manual.side_effect = Exception("DB error")
        monkeypatch.setattr(
            reaper_module,
            "logger",
            MagicMock(error=MagicMock(side_effect=Exception("log failed"))),
        )

        count = await pool_reaper._process_manual_kills()

        assert count == 0


# ====================== CREATOR-FUNDING ACTION TESTS ======================


class TestProcessCreatorFundingRisk:
    """Test _process_creator_funding_risk method."""

    @pytest.mark.asyncio
    async def test_creator_funding_action_disabled_does_not_query(
        self, mock_reaper_dal, reaper_config
    ):
        """Disabled creator-funding action makes the WS3 path a no-op."""
        reaper_config.CREATOR_FUNDING_ACTION_ENABLED = False
        reaper = PoolReaper(mock_reaper_dal, reaper_config)

        count = await reaper._process_creator_funding_risk()

        assert count == 0
        mock_reaper_dal.get_creator_funding_risk_candidates.assert_not_awaited()
        mock_reaper_dal.reap_creator_funding_risk.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_creator_funding_respects_reaper_disabled(
        self, mock_reaper_dal, reaper_config
    ):
        """Direct method calls still respect the global reaper enabled flag."""
        reaper_config.REAPER_ENABLED = False
        reaper = PoolReaper(mock_reaper_dal, reaper_config)

        count = await reaper._process_creator_funding_risk()

        assert count == 0
        mock_reaper_dal.get_creator_funding_risk_candidates.assert_not_awaited()
        mock_reaper_dal.reap_creator_funding_risk.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_creator_funding_live_mode_calls_atomic_reap(
        self, pool_reaper, mock_reaper_dal, reaper_config, caplog
    ):
        """Live mode delegates to the DAL's single guarded update."""
        mock_reaper_dal.reap_creator_funding_risk.return_value = ["pool1", "pool2"]

        with caplog.at_level(logging.INFO):
            count = await pool_reaper._process_creator_funding_risk()

        assert count == 2
        assert pool_reaper.creator_funding_kills == 2
        mock_reaper_dal.get_creator_funding_risk_candidates.assert_not_awaited()
        mock_reaper_dal.reap_creator_funding_risk.assert_awaited_once_with(
            blacklist_version=reaper_config.CREATOR_FUNDING_ACTIVE_BLACKLIST_VERSION,
            blacklist_snapshot_hash=(
                reaper_config.CREATOR_FUNDING_ACTIVE_BLACKLIST_SNAPSHOT_HASH
            ),
            trigger_contract_version=(
                reaper_config.CREATOR_FUNDING_TRIGGER_CONTRACT_VERSION
            ),
            probe_contract_version=reaper_config.CREATOR_FUNDING_PROBE_CONTRACT_VERSION,
            policy_contract_version=(
                reaper_config.CREATOR_FUNDING_POLICY_CONTRACT_VERSION
            ),
            service_wallet_set_version=(
                reaper_config.CREATOR_FUNDING_SERVICE_WALLET_SET_VERSION
            ),
        )
        assert "REAPER_CREATOR_FUNDING_KILL" in caplog.text

    @pytest.mark.asyncio
    async def test_creator_funding_dry_run_counts_candidates_without_mutation(
        self, mock_reaper_dal, reaper_config, caplog
    ):
        """Dry-run reads/logs candidates and never calls the update path."""
        reaper_config.REAPER_DRY_RUN = True
        reaper_config.CREATOR_FUNDING_JOB_BATCH_SIZE = 9
        reaper = PoolReaper(mock_reaper_dal, reaper_config)
        mock_reaper_dal.get_creator_funding_risk_candidates.return_value = [
            {"pool_address": "pool1", "candidate_count": 12},
            {"pool_address": "pool2", "candidate_count": 12},
        ]

        with caplog.at_level(logging.INFO):
            count = await reaper._process_creator_funding_risk()

        assert count == 12
        mock_reaper_dal.get_creator_funding_risk_candidates.assert_awaited_once_with(
            blacklist_version=reaper_config.CREATOR_FUNDING_ACTIVE_BLACKLIST_VERSION,
            blacklist_snapshot_hash=(
                reaper_config.CREATOR_FUNDING_ACTIVE_BLACKLIST_SNAPSHOT_HASH
            ),
            trigger_contract_version=(
                reaper_config.CREATOR_FUNDING_TRIGGER_CONTRACT_VERSION
            ),
            probe_contract_version=reaper_config.CREATOR_FUNDING_PROBE_CONTRACT_VERSION,
            policy_contract_version=(
                reaper_config.CREATOR_FUNDING_POLICY_CONTRACT_VERSION
            ),
            service_wallet_set_version=(
                reaper_config.CREATOR_FUNDING_SERVICE_WALLET_SET_VERSION
            ),
            limit=9,
        )
        mock_reaper_dal.reap_creator_funding_risk.assert_not_awaited()
        assert "REAPER_DRY_RUN creator_funding_blacklist" in caplog.text
        assert "sampled=2" in caplog.text

    @pytest.mark.asyncio
    async def test_creator_funding_live_mode_handles_race_noop(
        self, pool_reaper, mock_reaper_dal
    ):
        """If update-time guards reject a stale candidate race, zero is returned."""
        mock_reaper_dal.reap_creator_funding_risk.return_value = []

        count = await pool_reaper._process_creator_funding_risk()

        assert count == 0
        assert pool_reaper.creator_funding_kills == 0

    @pytest.mark.asyncio
    async def test_creator_funding_update_exception_returns_zero(
        self, pool_reaper, mock_reaper_dal, caplog
    ):
        """DAL errors in the action path are logged and isolated to this mechanism."""
        mock_reaper_dal.reap_creator_funding_risk.side_effect = Exception("DB error")

        with caplog.at_level(logging.ERROR):
            count = await pool_reaper._process_creator_funding_risk()

        assert count == 0
        assert "Creator-funding reaper update failed" in caplog.text

    @pytest.mark.asyncio
    async def test_creator_funding_dry_run_exception_returns_zero(
        self, mock_reaper_dal, reaper_config, caplog
    ):
        """Dry-run query errors do not fall through into mutation."""
        reaper_config.REAPER_DRY_RUN = True
        reaper = PoolReaper(mock_reaper_dal, reaper_config)
        mock_reaper_dal.get_creator_funding_risk_candidates.side_effect = Exception(
            "DB error"
        )

        with caplog.at_level(logging.ERROR):
            count = await reaper._process_creator_funding_risk()

        assert count == 0
        mock_reaper_dal.reap_creator_funding_risk.assert_not_awaited()
        assert "Creator-funding reaper dry-run query failed" in caplog.text


# ====================== COORDINATED PATTERN KILLS TESTS ======================


class TestProcessCoordinatedPatterns:
    """Test _process_coordinated_patterns method."""

    @pytest.mark.asyncio
    async def test_coordinated_kills_live_mode(
        self, pool_reaper, mock_reaper_dal, caplog
    ):
        """Should call reap_coordinated_pattern in live mode."""
        mock_reaper_dal.get_labelled_candidates.return_value = [
            {
                "pool_address": "POOL_123",
                "labels_evaluated_at": "2024-01-01T00:00:00Z",
                "label_same_block_coordination": True,
                "label_supply_drain": False,
                "labels_meta": {"evidence": "test"},
            }
        ]
        mock_reaper_dal.reap_coordinated_pattern.return_value = True

        with caplog.at_level(logging.INFO):
            count = await pool_reaper._process_coordinated_patterns()

        assert count == 1
        mock_reaper_dal.reap_coordinated_pattern.assert_awaited_once_with(
            "POOL_123",
            "potemkin",
            "instant_kill_potemkin",
            {"evidence": "test"},
        )
        assert "REAPER_COORDINATED_KILL" in caplog.text
        assert pool_reaper.coordinated_kills == 1

    @pytest.mark.asyncio
    async def test_coordinated_kills_dry_run_mode(
        self, mock_reaper_dal, reaper_config, caplog
    ):
        """Should only log (not kill) in dry-run mode."""
        reaper_config.REAPER_DRY_RUN = True
        reaper = PoolReaper(mock_reaper_dal, reaper_config)

        mock_reaper_dal.get_labelled_candidates.return_value = [
            {
                "pool_address": "POOL_123",
                "labels_evaluated_at": "2024-01-01T00:00:00Z",
                "label_same_block_coordination": True,
                "label_supply_drain": False,
            }
        ]

        with caplog.at_level(logging.INFO):
            count = await reaper._process_coordinated_patterns()

        assert count == 1
        # Should NOT call the actual reap method in dry run
        mock_reaper_dal.reap_coordinated_pattern.assert_not_awaited()
        assert reaper.coordinated_kills == 0
        assert "REAPER_DRY_RUN coordinated_kill" in caplog.text

    @pytest.mark.asyncio
    async def test_coordinated_skips_pools_without_matching_labels(
        self, pool_reaper, mock_reaper_dal
    ):
        """Should not kill pools that don't match any kill principle."""
        mock_reaper_dal.get_labelled_candidates.return_value = [
            {
                "pool_address": "POOL_SAFE",
                "labels_evaluated_at": "2024-01-01T00:00:00Z",
                "label_same_block_coordination": False,
                "label_supply_drain": False,
                "label_supply_outside_pool": False,
                "label_high_initial_liquidity": False,
                "label_post_inception_lp_add": False,
            }
        ]

        count = await pool_reaper._process_coordinated_patterns()

        assert count == 0
        mock_reaper_dal.reap_coordinated_pattern.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_coordinated_handles_exception(
        self, pool_reaper, mock_reaper_dal, caplog
    ):
        """Should return 0 and log error on exception."""
        mock_reaper_dal.get_labelled_candidates.side_effect = Exception("DB error")

        with caplog.at_level(logging.ERROR):
            count = await pool_reaper._process_coordinated_patterns()

        assert count == 0
        assert "Failed to process coordinated patterns" in caplog.text

    @pytest.mark.asyncio
    async def test_coordinated_dry_run_logger_failure_is_best_effort(
        self, mock_reaper_dal, reaper_config, monkeypatch
    ):
        """Dry-run coordinated kills should still count when logger.info breaks."""
        reaper_config.REAPER_DRY_RUN = True
        reaper = PoolReaper(mock_reaper_dal, reaper_config)
        mock_reaper_dal.get_labelled_candidates.return_value = [
            {
                "pool_address": "POOL_123",
                "labels_evaluated_at": "2024-01-01T00:00:00Z",
                "label_same_block_coordination": True,
                "label_supply_drain": False,
            }
        ]
        monkeypatch.setattr(
            reaper_module,
            "logger",
            MagicMock(info=MagicMock(side_effect=Exception("log failed"))),
        )

        count = await reaper._process_coordinated_patterns()

        assert count == 1


# ====================== HEURISTIC REAPING TESTS ======================


class TestProcessHeuristicReaping:
    """Test _process_heuristic_reaping method."""

    @pytest.mark.asyncio
    async def test_heuristic_live_mode_calls_reap(
        self, pool_reaper, mock_reaper_dal, caplog
    ):
        """Should call reap_by_liquidity in live mode."""
        mock_reaper_dal.reap_by_liquidity.return_value = ["pool1", "pool2"]

        with caplog.at_level(logging.INFO):
            count = await pool_reaper._process_heuristic_reaping()

        assert count == 2
        mock_reaper_dal.reap_by_liquidity.assert_awaited_once()
        assert "Reaped 2 pools due to low liquidity" in caplog.text

    @pytest.mark.asyncio
    async def test_heuristic_dry_run_mode_calls_find(
        self, mock_reaper_dal, reaper_config, caplog
    ):
        """Should call find_reapable_by_liquidity in dry-run mode."""
        reaper_config.REAPER_DRY_RUN = True
        reaper = PoolReaper(mock_reaper_dal, reaper_config)

        mock_reaper_dal.find_reapable_by_liquidity.return_value = [
            {"pool_address": "pool1", "median_liq": 10.5},
            {"pool_address": "pool2", "median_liq": 5.0},
        ]

        with caplog.at_level(logging.INFO):
            count = await reaper._process_heuristic_reaping()

        assert count == 2
        mock_reaper_dal.find_reapable_by_liquidity.assert_awaited_once()
        mock_reaper_dal.reap_by_liquidity.assert_not_awaited()
        assert "[DRY RUN]" in caplog.text

    @pytest.mark.asyncio
    async def test_heuristic_passes_correct_params(
        self, pool_reaper, mock_reaper_dal, reaper_config
    ):
        """Should pass correct config params to DAL method."""
        await pool_reaper._process_heuristic_reaping()

        call_kwargs = mock_reaper_dal.reap_by_liquidity.call_args.kwargs
        assert call_kwargs["grace_minutes"] == reaper_config.REAPER_GRACE_MINUTES
        assert (
            call_kwargs["threshold_usd"] == reaper_config.REAPER_LIQUIDITY_THRESHOLD_USD
        )
        assert call_kwargs["consec_windows"] == reaper_config.REAPER_CONSEC_WINDOWS
        assert call_kwargs["lookback_windows"] == reaper_config.REAPER_LOOKBACK_WINDOWS
        assert (
            call_kwargs["min_valid_samples"] == reaper_config.REAPER_MIN_VALID_SAMPLES
        )

    @pytest.mark.asyncio
    async def test_heuristic_handles_exception(
        self, pool_reaper, mock_reaper_dal, caplog
    ):
        """Should return 0 and log error on exception."""
        mock_reaper_dal.reap_by_liquidity.side_effect = Exception("Query failed")

        with caplog.at_level(logging.ERROR):
            count = await pool_reaper._process_heuristic_reaping()

        assert count == 0
        assert "Reaper update failed" in caplog.text

    @pytest.mark.asyncio
    async def test_heuristic_returns_zero_when_no_candidates(
        self, pool_reaper, mock_reaper_dal
    ):
        """Should return 0 when no pools match criteria."""
        mock_reaper_dal.reap_by_liquidity.return_value = []

        count = await pool_reaper._process_heuristic_reaping()

        assert count == 0

    @pytest.mark.asyncio
    async def test_heuristic_dry_run_logger_failure_is_best_effort(
        self, mock_reaper_dal, reaper_config, monkeypatch
    ):
        """Dry-run heuristic logging should not replace the candidate count."""
        reaper_config.REAPER_DRY_RUN = True
        reaper = PoolReaper(mock_reaper_dal, reaper_config)
        mock_reaper_dal.find_reapable_by_liquidity.return_value = [
            {"pool_address": "pool1"},
            {"pool_address": "pool2"},
        ]
        monkeypatch.setattr(
            reaper_module,
            "logger",
            MagicMock(info=MagicMock(side_effect=Exception("log failed"))),
        )

        count = await reaper._process_heuristic_reaping()

        assert count == 2


# ====================== METRICS TESTS ======================


class TestGetMetrics:
    """Test get_metrics method."""

    def test_get_metrics_returns_initial_values(self, pool_reaper):
        """Should return correct initial metric values."""
        metrics = pool_reaper.get_metrics()

        assert metrics["coordinated_kills"] == 0
        assert metrics["creator_funding_kills"] == 0
        assert metrics["enabled"] is True
        assert metrics["dry_run"] is False

    @pytest.mark.asyncio
    async def test_get_metrics_tracks_coordinated_kills(
        self, pool_reaper, mock_reaper_dal
    ):
        """Should track coordinated kills count."""
        mock_reaper_dal.get_labelled_candidates.return_value = [
            {
                "pool_address": "POOL_1",
                "labels_evaluated_at": "2024-01-01T00:00:00Z",
                "label_same_block_coordination": True,
                "label_supply_drain": False,
            },
            {
                "pool_address": "POOL_2",
                "labels_evaluated_at": "2024-01-01T00:00:00Z",
                "label_supply_drain": True,
                "label_same_block_coordination": False,
            },
        ]

        await pool_reaper._process_coordinated_patterns()

        metrics = pool_reaper.get_metrics()
        assert metrics["coordinated_kills"] == 2


# ====================== CONFIGURATION TESTS ======================


class TestConfiguration:
    """Test configuration handling."""

    def test_lookback_minutes_calculated_correctly(
        self, mock_reaper_dal, reaper_config
    ):
        """Lookback minutes should be calculated from window count."""
        reaper_config.REAPER_LOOKBACK_WINDOWS = 40
        reaper = PoolReaper(mock_reaper_dal, reaper_config)

        # 40 windows * 15s = 600s = 10m. With 1.5x factor + 5m buffer:
        # int((40 * 15 / 60) * 1.5) + 5 = int(10 * 1.5) + 5 = 15 + 5 = 20
        expected = int((40 * 15 / 60) * 1.5) + 5
        assert reaper.lookback_minutes == expected

    def test_disabled_reaper_stores_flag(self, mock_reaper_dal, reaper_config):
        """Disabled flag should be stored correctly."""
        reaper_config.REAPER_ENABLED = False
        reaper = PoolReaper(mock_reaper_dal, reaper_config)

        assert reaper.enabled is False
        assert reaper.get_metrics()["enabled"] is False

    def test_dry_run_mode_stores_flag(self, mock_reaper_dal, reaper_config):
        """Dry-run flag should be stored correctly."""
        reaper_config.REAPER_DRY_RUN = True
        reaper = PoolReaper(mock_reaper_dal, reaper_config)

        assert reaper.dry_run is True
        assert reaper.get_metrics()["dry_run"] is True
