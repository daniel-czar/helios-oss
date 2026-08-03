"""Unit tests for `helios.database.prediction.PredictionDataAccess`.

These tests treat `PredictionDataAccess` as a thin DAL wrapper around `DbCore`,
verifying SQL shape (via high-level substrings), parameterization, and return
conventions without touching a real database.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, MagicMock, create_autospec, patch

import pytest
from prometheus_client import REGISTRY, generate_latest

from helios.constants import (
    DEFAULT_PREDICTION_QUERY_LIMIT,
    FRONTIER_CUTOFF_FRESHNESS_SECONDS,
    PREDICTION_EXIT_MAX_AGE_MINUTES,
    PREDICTION_EXIT_MIN_AGE_MINUTES,
    PREDICTION_FRONTIER_MAX_AGE_MINUTES,
    PREDICTION_FRONTIER_MIN_AGE_MINUTES,
    PUMPSWAP_AMM_PROGRAM_DEFAULT,
    RAYDIUM_CPMM_PROGRAM_DEFAULT,
    RAYDIUM_V4_PROGRAM_DEFAULT,
    USD1_MINT_ADDRESS,
)
from helios.database.core import DbCore
from helios.database.exceptions import DBConnectionError, QueryError
from helios.database.prediction import PredictionDataAccess


def _metric_value(prefix: str) -> float:
    text = generate_latest(REGISTRY).decode()
    for line in text.splitlines():
        if line.startswith(prefix + " "):
            return float(line.split()[-1])
    return 0.0


@pytest.fixture
def db_core() -> DbCore:
    """Autospecced `DbCore` with async/sync query helpers mocked."""
    core = create_autospec(DbCore, instance=True, spec_set=True)
    core._execute_query_async = AsyncMock()
    core._execute_query = MagicMock()
    return core


@pytest.fixture
def prediction_dao(db_core: DbCore) -> PredictionDataAccess:
    """Prediction DAL instance under test."""
    return PredictionDataAccess(db_core)


@pytest.fixture
def frontier_prediction(sample_pool_address: str) -> dict[str, Any]:
    """Prediction payload for `insert_frontier_prediction`."""
    return {
        "pool_address": sample_pool_address,
        "main_token_address": "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
        "buy_probability": Decimal("0.85"),
        "buy_prediction_set": [0, 1],
        "entry_liquidity_usd": Decimal("12500.0"),
        "frontier_model_version": "v1.0.0",
        "feature_hash_t15": "hash_abc123def456",
    }


@pytest.fixture
def complete_prediction(frontier_prediction: dict[str, Any]) -> dict[str, Any]:
    """Prediction payload for `insert_complete_prediction`."""
    return {
        **frontier_prediction,
        "exit_bucket": 3,
        "exit_model_version": "v1.0.1",
        "feature_hash_t30": "hash_789ghi012jkl",
    }


class TestPredictionDataAccessInit:
    @pytest.mark.asyncio
    async def test_init_sets_core_and_logger(self, db_core: DbCore) -> None:
        dao = PredictionDataAccess(db_core)

        assert dao.core is db_core
        assert isinstance(dao.logger, logging.Logger)
        assert dao.logger.name == "PredictionDataAccess"


class TestGetFrontierCandidates:
    @pytest.mark.asyncio
    async def test_prod_mode_uses_time_window_and_default_limit(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
        mock_app_config: MagicMock,
    ) -> None:
        """Uses the created_time window and default query limit."""
        mock_app_config.SKIP_PREDICTION_TIME_WINDOW = False
        mock_app_config.PREDICTION_EXCLUDED_PROGRAM_IDS = []
        db_core._execute_query_async.return_value = []

        with patch(
            "helios.database.prediction._get_config", return_value=mock_app_config
        ):
            result = await prediction_dao.get_frontier_candidates()

        assert result == []
        (query, params) = db_core._execute_query_async.call_args.args[:2]
        assert "p.created_time <= NOW() - (%s * INTERVAL '1 minute')" in query
        assert "p.created_time >= NOW() - (%s * INTERVAL '1 minute')" in query
        assert "p.status IN ('ACTIVE','EARLY_COOLDOWN')" in query
        assert "WITH eligible_pools AS" in query
        assert "JOIN LATERAL" in query
        assert "pt.timestamp <= ep.cutoff_ts" in query
        assert "cutoff_state.liquidity_usd IS NOT NULL" in query
        assert (
            "cutoff_state.timestamp >= ep.cutoff_ts - (%s * INTERVAL '1 second')"
            in query
        )
        assert "NOT EXISTS" in query
        assert "LIMIT %s" in query
        assert "token_timeseries" not in query
        assert params == (
            PREDICTION_FRONTIER_MIN_AGE_MINUTES,
            PREDICTION_FRONTIER_MIN_AGE_MINUTES,
            PREDICTION_FRONTIER_MAX_AGE_MINUTES,
            FRONTIER_CUTOFF_FRESHNESS_SECONDS,
            DEFAULT_PREDICTION_QUERY_LIMIT,
        )

    @pytest.mark.asyncio
    async def test_skip_window_mode_inlines_true_and_omits_time_params(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
        mock_app_config: MagicMock,
    ) -> None:
        """Validation harness mode skips the created_time window clause."""
        mock_app_config.SKIP_PREDICTION_TIME_WINDOW = True
        mock_app_config.PREDICTION_EXCLUDED_PROGRAM_IDS = []
        db_core._execute_query_async.return_value = []

        with patch(
            "helios.database.prediction._get_config", return_value=mock_app_config
        ):
            await prediction_dao.get_frontier_candidates(limit=7)

        (query, params) = db_core._execute_query_async.call_args.args[:2]
        assert "WHERE TRUE" in query
        assert params == (
            PREDICTION_FRONTIER_MIN_AGE_MINUTES,
            FRONTIER_CUTOFF_FRESHNESS_SECONDS,
            7,
        )

    @pytest.mark.asyncio
    async def test_excluded_program_ids_branch_preserves_placeholder_order(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
        mock_app_config: MagicMock,
    ) -> None:
        """Excluded-program filters remain aligned with the cutoff-readiness params."""
        mock_app_config.SKIP_PREDICTION_TIME_WINDOW = False
        mock_app_config.PREDICTION_EXCLUDED_PROGRAM_IDS = ["prog_a", "prog_b"]
        db_core._execute_query_async.return_value = []

        with patch(
            "helios.database.prediction._get_config", return_value=mock_app_config
        ):
            await prediction_dao.get_frontier_candidates(limit=9)

        (query, params) = db_core._execute_query_async.call_args.args[:2]
        assert "COALESCE(p.program_id, '') NOT IN (%s, %s)" in query
        assert params == (
            PREDICTION_FRONTIER_MIN_AGE_MINUTES,
            PREDICTION_FRONTIER_MIN_AGE_MINUTES,
            PREDICTION_FRONTIER_MAX_AGE_MINUTES,
            "prog_a",
            "prog_b",
            FRONTIER_CUTOFF_FRESHNESS_SECONDS,
            9,
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("scenario_name", "expected_fragment"),
        [
            ("no cutoff snapshot", "JOIN LATERAL"),
            ("null cutoff liquidity", "cutoff_state.liquidity_usd IS NOT NULL"),
            (
                "stale cutoff snapshot",
                "cutoff_state.timestamp >= ep.cutoff_ts - (%s * INTERVAL '1 second')",
            ),
        ],
    )
    async def test_cutoff_gate_query_shape_covers_rejection_paths(
        self,
        scenario_name: str,
        expected_fragment: str,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
        mock_app_config: MagicMock,
    ) -> None:
        """The SQL shape enforces the three fail-closed cutoff readiness cases."""
        mock_app_config.SKIP_PREDICTION_TIME_WINDOW = False
        mock_app_config.PREDICTION_EXCLUDED_PROGRAM_IDS = []
        db_core._execute_query_async.return_value = []

        with patch(
            "helios.database.prediction._get_config", return_value=mock_app_config
        ):
            await prediction_dao.get_frontier_candidates(limit=3)

        query = db_core._execute_query_async.call_args.args[0]
        assert expected_fragment in query, scenario_name

    @pytest.mark.asyncio
    async def test_usd1_frontier_candidate_depends_on_liquidity_gate_not_quote_filter(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
        mock_app_config: MagicMock,
    ) -> None:
        """USD1 candidates should flow through unchanged once liquidity_usd is present."""
        mock_app_config.SKIP_PREDICTION_TIME_WINDOW = False
        mock_app_config.PREDICTION_EXCLUDED_PROGRAM_IDS = []
        usd1_candidate = {
            "pool_address": "pool_usd1_frontier",
            "token1_address": "TokenUsd1Main",
            "token2_address": USD1_MINT_ADDRESS,
            "created_time": datetime.now() - timedelta(minutes=20),
        }
        db_core._execute_query_async.return_value = [usd1_candidate]

        with patch(
            "helios.database.prediction._get_config", return_value=mock_app_config
        ):
            result = await prediction_dao.get_frontier_candidates(limit=1)

        assert result == [usd1_candidate]
        query = db_core._execute_query_async.call_args.args[0]
        assert "cutoff_state.liquidity_usd IS NOT NULL" in query
        assert USD1_MINT_ADDRESS not in query
        assert "QUOTE_TOKEN_ADDRESSES" not in query

    @pytest.mark.asyncio
    async def test_frozen_t2_mode_uses_tight_window_pumpswap_and_pre_score_gate(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
        mock_app_config: MagicMock,
    ) -> None:
        """Frozen T+2 candidates must be PumpSwap-only with the entry gate in SQL."""
        mock_app_config.SKIP_PREDICTION_TIME_WINDOW = False
        mock_app_config.FRONTIER_RUNTIME_FAMILY = "frozen_t2_binary"
        mock_app_config.FRONTIER_WINDOW_MINUTES = 2
        mock_app_config.PREDICTION_EXCLUDED_PROGRAM_IDS = ["legacy_prog"]
        mock_app_config.ENTRY_ELIGIBILITY_MIN_LIQUIDITY_USD = Decimal("5000.0")
        db_core._execute_query_async.return_value = []

        with patch(
            "helios.database.prediction._get_config", return_value=mock_app_config
        ):
            result = await prediction_dao.get_frontier_candidates(limit=4)

        assert result == []
        (query, params) = db_core._execute_query_async.call_args.args[:2]
        assert "AND p.program_id = %s" in query
        assert "cutoff_state.liquidity_usd >= %s" in query
        assert "COALESCE(p.program_id, '') NOT IN" not in query
        assert params == (
            2,
            2,
            5,
            PUMPSWAP_AMM_PROGRAM_DEFAULT,
            FRONTIER_CUTOFF_FRESHNESS_SECONDS,
            5000.0,
            4,
        )

    @pytest.mark.asyncio
    async def test_decision_funnel_mode_uses_policy_and_due_retry_state(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
        mock_app_config: MagicMock,
    ) -> None:
        """Decision funnel candidates use explicit policy gates plus retry state."""
        mock_app_config.SKIP_PREDICTION_TIME_WINDOW = False
        mock_app_config.FRONTIER_RUNTIME_FAMILY = "decision_funnel_v1"
        mock_app_config.PREDICTION_FUNNEL_ARTIFACT_VERSION = "artifact-placeholder-v0"
        mock_app_config.PREDICTION_FUNNEL_RUNTIME_VERSION = (
            "pumpswap_decision_funnel_v1.0.0"
        )
        mock_app_config.PREDICTION_EXCLUDED_PROGRAM_IDS = ["legacy_prog"]
        mock_app_config.ENTRY_ELIGIBILITY_MIN_LIQUIDITY_USD = Decimal("5000.0")
        db_core._execute_query_async.return_value = []

        with patch(
            "helios.database.prediction._get_config", return_value=mock_app_config
        ):
            result = await prediction_dao.get_frontier_candidates(limit=4)

        assert result == []
        (query, params) = db_core._execute_query_async.call_args.args[:2]
        assert "LEFT JOIN prediction_funnel_attempts pfa" in query
        assert "pfa.runtime_family = %s" in query
        assert "pfa.funnel_version = %s" in query
        assert "pfa.next_eligible_at <= NOW()" in query
        assert "pfa.pool_address IS NULL" in query
        assert "AND p.program_id = %s" in query
        assert "cutoff_state.liquidity_usd >= %s" in query
        assert "COALESCE(p.program_id, '') NOT IN" not in query
        assert params == (
            2,
            "decision_funnel_v1",
            "pumpswap_decision_funnel_v1.0.0",
            2,
            5,
            5,
            180,
            PUMPSWAP_AMM_PROGRAM_DEFAULT,
            FRONTIER_CUTOFF_FRESHNESS_SECONDS,
            5000.0,
            4,
        )

    @pytest.mark.asyncio
    async def test_frozen_t2_scam_gate_rows_skip_entry_gate_failures_before_return(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
        mock_app_config: MagicMock,
    ) -> None:
        """Gate-failed scam-gate rows must not become frontier candidates."""
        mock_app_config.SKIP_PREDICTION_TIME_WINDOW = False
        mock_app_config.FRONTIER_RUNTIME_FAMILY = "frozen_t2_binary"
        mock_app_config.FRONTIER_WINDOW_MINUTES = 2
        mock_app_config.PREDICTION_EXCLUDED_PROGRAM_IDS = []
        mock_app_config.SCAM_GATE_ENABLED = True
        mock_app_config.SCAM_GATE_ENABLE_BLACKLIST_CREATOR = False
        observed_rows = [
            {
                "pool_address": "pool_gate_failed",
                "creator_wallet": None,
                "missing_discovery_data": False,
                "is_gate_blocked": False,
                "has_fresh_cutoff_state": True,
                "passes_entry_liquidity_gate": False,
                "token1_address": "mint_low_a",
                "token2_address": "mint_low_b",
                "created_time": datetime.now() - timedelta(minutes=3),
                "creator_blacklist_hit": False,
                "supply_outside_pool_hit": False,
                "same_slot_whale_hit": False,
                "same_slot_coordinated_hit": False,
            },
            {
                "pool_address": "pool_gate_pass",
                "creator_wallet": None,
                "missing_discovery_data": False,
                "is_gate_blocked": False,
                "has_fresh_cutoff_state": True,
                "passes_entry_liquidity_gate": True,
                "token1_address": "mint_pass_a",
                "token2_address": "mint_pass_b",
                "created_time": datetime.now() - timedelta(minutes=3),
                "creator_blacklist_hit": False,
                "supply_outside_pool_hit": False,
                "same_slot_whale_hit": False,
                "same_slot_coordinated_hit": False,
            },
        ]
        db_core._execute_query_async.return_value = observed_rows

        with patch(
            "helios.database.prediction._get_config", return_value=mock_app_config
        ):
            result = await prediction_dao.get_frontier_candidates(limit=5)

        assert result == [
            {
                "pool_address": "pool_gate_pass",
                "token1_address": "mint_pass_a",
                "token2_address": "mint_pass_b",
                "created_time": observed_rows[1]["created_time"],
            }
        ]

    @pytest.mark.asyncio
    async def test_scam_gate_enabled_inlines_shared_predicate_ctes_and_filters(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
        mock_app_config: MagicMock,
    ) -> None:
        mock_app_config.SKIP_PREDICTION_TIME_WINDOW = False
        mock_app_config.PREDICTION_EXCLUDED_PROGRAM_IDS = []
        mock_app_config.SCAM_GATE_ENABLED = True
        mock_app_config.SCAM_GATE_ACTIVE_BLACKLIST_VERSION = "2026-04-25-v1"
        mock_app_config.SCAM_GATE_SUPPLY_HARD_BLOCK_RATIO = Decimal("0.10")
        mock_app_config.SCAM_GATE_SAME_SLOT_WINDOW_SLOTS = 2
        mock_app_config.SCAM_GATE_SAME_SLOT_WHALE_USD = Decimal("10000")
        mock_app_config.SCAM_GATE_SAME_SLOT_COORDINATED_MIN_WALLETS = 3
        mock_app_config.SCAM_GATE_SAME_SLOT_COORDINATED_TOTAL_USD = Decimal("3000")
        mock_app_config.SCAM_GATE_SAME_SLOT_COORDINATED_EPSILON = Decimal("0.05")
        db_core._execute_query_async.return_value = []

        with patch(
            "helios.database.prediction._get_config", return_value=mock_app_config
        ):
            await prediction_dao.get_frontier_candidates(limit=5)

        query, params = db_core._execute_query_async.await_args_list[0].args[:2]
        assert "WITH base_eligible_pools AS" in query
        assert "earliest_discovery AS (" in query
        assert "same_slot_window_stats AS (" in query
        assert "scam_gate_evaluations AS (" in query
        assert "scam_gate_decisions AS (" in query
        assert "LEFT JOIN earliest_discovery AS discovery" in query
        assert "LEFT JOIN same_slot_window_stats AS same_slot" in query
        assert "LEFT JOIN tokens AS main_token" in query
        assert "LEFT JOIN LATERAL (" in query
        assert ") cutoff_state ON NOT decision.is_gate_blocked" in query
        assert "st.output_token = 'base'" in query
        assert "st.output_token = 'quote'" in query
        assert "FROM scam_blacklist AS sb" in query
        assert "creator_blacklist_hit" in query
        assert "same_slot_coordinated_hit" in query
        assert "COALESCE(" in query
        assert "p.main_token_mint" in query
        assert "LIMIT %s" not in query
        assert params == (
            PREDICTION_FRONTIER_MIN_AGE_MINUTES,
            PREDICTION_FRONTIER_MIN_AGE_MINUTES,
            PREDICTION_FRONTIER_MAX_AGE_MINUTES,
            2,
            3,
            3,
            3,
            3,
            RAYDIUM_V4_PROGRAM_DEFAULT,
            RAYDIUM_CPMM_PROGRAM_DEFAULT,
            Decimal("0.10"),
            "2026-04-25-v1",
            Decimal("10000"),
            3,
            3,
            Decimal("3000"),
            Decimal("0.95"),
            FRONTIER_CUTOFF_FRESHNESS_SECONDS,
        )

    @pytest.mark.asyncio
    async def test_scam_gate_query_shape_keeps_missing_discovery_fail_open(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
        mock_app_config: MagicMock,
    ) -> None:
        mock_app_config.SKIP_PREDICTION_TIME_WINDOW = False
        mock_app_config.PREDICTION_EXCLUDED_PROGRAM_IDS = []
        mock_app_config.SCAM_GATE_ENABLED = True
        mock_app_config.SCAM_GATE_ACTIVE_BLACKLIST_VERSION = "2026-04-25-v1"
        db_core._execute_query_async.return_value = []

        with patch(
            "helios.database.prediction._get_config", return_value=mock_app_config
        ):
            await prediction_dao.get_frontier_candidates(limit=2)

        query = db_core._execute_query_async.await_args_list[0].args[0]
        assert "LEFT JOIN earliest_discovery AS discovery" in query
        assert "WHERE discovery.discovery_rank = 1" in query
        assert "INNER JOIN earliest_discovery" not in query
        assert "discovery.discovery_slot IS NOT NULL" not in query
        assert "COALESCE(" in query

    @pytest.mark.asyncio
    async def test_scam_gate_observability_updates_metrics_and_logs_best_effort(
        self,
        db_core: DbCore,
        mock_app_config: MagicMock,
        caplog: pytest.LogCaptureFixture,
        reset_prometheus_registry,
    ) -> None:
        prediction_dao = PredictionDataAccess(db_core)
        mock_app_config.SKIP_PREDICTION_TIME_WINDOW = False
        mock_app_config.PREDICTION_EXCLUDED_PROGRAM_IDS = []
        mock_app_config.SCAM_GATE_ENABLED = True
        mock_app_config.SCAM_GATE_ACTIVE_BLACKLIST_VERSION = "2026-04-25-v1"
        observed_rows = [
            {
                "pool_address": "pool_blocked",
                "creator_wallet": "creator_wallet",
                "missing_discovery_data": False,
                "is_gate_blocked": True,
                "has_fresh_cutoff_state": False,
                "token1_address": "mint_blocked_a",
                "token2_address": "mint_blocked_b",
                "created_time": datetime.now() - timedelta(minutes=20),
                "creator_blacklist_hit": True,
                "supply_outside_pool_hit": False,
                "same_slot_whale_hit": False,
                "same_slot_coordinated_hit": False,
            },
            {
                "pool_address": "pool_missing_discovery",
                "creator_wallet": None,
                "missing_discovery_data": True,
                "is_gate_blocked": False,
                "has_fresh_cutoff_state": True,
                "token1_address": "mint_missing_a",
                "token2_address": "mint_missing_b",
                "created_time": datetime.now() - timedelta(minutes=21),
                "creator_blacklist_hit": False,
                "supply_outside_pool_hit": False,
                "same_slot_whale_hit": False,
                "same_slot_coordinated_hit": False,
            },
            {
                "pool_address": "pool_clean_candidate",
                "creator_wallet": "creator_b",
                "missing_discovery_data": False,
                "is_gate_blocked": False,
                "has_fresh_cutoff_state": True,
                "token1_address": "mint_clean_a",
                "token2_address": "mint_clean_b",
                "created_time": datetime.now() - timedelta(minutes=22),
                "creator_blacklist_hit": False,
                "supply_outside_pool_hit": False,
                "same_slot_whale_hit": False,
                "same_slot_coordinated_hit": False,
            },
            {
                "pool_address": "pool_stale_clean",
                "creator_wallet": "creator_c",
                "missing_discovery_data": False,
                "is_gate_blocked": False,
                "has_fresh_cutoff_state": False,
                "token1_address": "mint_stale_a",
                "token2_address": "mint_stale_b",
                "created_time": datetime.now() - timedelta(minutes=23),
                "creator_blacklist_hit": False,
                "supply_outside_pool_hit": False,
                "same_slot_whale_hit": False,
                "same_slot_coordinated_hit": False,
            },
        ]
        db_core._execute_query_async.side_effect = [
            observed_rows,
            {"wallet_count": 42},
        ]

        with (
            patch(
                "helios.database.prediction._get_config", return_value=mock_app_config
            ),
            caplog.at_level(logging.INFO),
        ):
            result = await prediction_dao.get_frontier_candidates(limit=1)

        assert result == [
            {
                "pool_address": "pool_missing_discovery",
                "token1_address": "mint_missing_a",
                "token2_address": "mint_missing_b",
                "created_time": observed_rows[1]["created_time"],
            }
        ]
        assert db_core._execute_query_async.await_count == 2
        assert (
            _metric_value(
                'helios_prediction_scam_gate_rule_hits_total{rule="blacklisted_creator",surface="serving"}'
            )
            == 1.0
        )
        assert (
            _metric_value(
                'helios_prediction_scam_gate_missing_discovery_skip_total{surface="serving"}'
            )
            == 1.0
        )
        assert (
            _metric_value('helios_prediction_scam_gate_pass_total{surface="serving"}')
            == 0.0
        )
        assert (
            _metric_value("helios_prediction_scam_gate_active_blacklist_size") == 42.0
        )
        assert "SCAM_GATE_BLOCK surface=serving pool_id=pool_blocked" in caplog.text
        assert (
            "SCAM_GATE_FAIL_OPEN surface=serving pool_id=pool_missing_discovery"
            in caplog.text
        )
        assert (
            "SCAM_GATE_SUMMARY surface=serving evaluated=4 returned_candidates=1 "
            "passed=0 blocked=1 fail_open_missing_discovery=1"
        ) in caplog.text

    @pytest.mark.asyncio
    async def test_scam_gate_blacklist_refresh_failure_does_not_change_primary_result(
        self,
        db_core: DbCore,
        mock_app_config: MagicMock,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        prediction_dao = PredictionDataAccess(db_core)
        mock_app_config.SKIP_PREDICTION_TIME_WINDOW = False
        mock_app_config.PREDICTION_EXCLUDED_PROGRAM_IDS = []
        mock_app_config.SCAM_GATE_ENABLED = True
        mock_app_config.SCAM_GATE_ACTIVE_BLACKLIST_VERSION = "2026-04-25-v1"
        observed_rows = [
            {
                "pool_address": "pool_survives_gate",
                "creator_wallet": "creator_a",
                "missing_discovery_data": False,
                "is_gate_blocked": False,
                "has_fresh_cutoff_state": True,
                "token1_address": "mint_a",
                "token2_address": "mint_b",
                "created_time": datetime.now() - timedelta(minutes=20),
                "creator_blacklist_hit": False,
                "supply_outside_pool_hit": False,
                "same_slot_whale_hit": False,
                "same_slot_coordinated_hit": False,
            }
        ]
        db_core._execute_query_async.side_effect = [
            observed_rows,
            RuntimeError("blacklist count unavailable"),
        ]

        with (
            patch(
                "helios.database.prediction._get_config", return_value=mock_app_config
            ),
            caplog.at_level(logging.WARNING),
        ):
            result = await prediction_dao.get_frontier_candidates(limit=1)

        assert result == [
            {
                "pool_address": "pool_survives_gate",
                "token1_address": "mint_a",
                "token2_address": "mint_b",
                "created_time": observed_rows[0]["created_time"],
            }
        ]
        assert "SCAM_GATE_BLACKLIST_SIZE_UNAVAILABLE surface=serving" in caplog.text

    @pytest.mark.asyncio
    async def test_scam_gate_inactive_creator_blacklist_resets_blacklist_gauge(
        self,
        db_core: DbCore,
        mock_app_config: MagicMock,
        reset_prometheus_registry,
    ) -> None:
        prediction_dao = PredictionDataAccess(db_core)
        prediction_dao._scam_gate_observability.set_active_blacklist_size(99)
        mock_app_config.SKIP_PREDICTION_TIME_WINDOW = False
        mock_app_config.PREDICTION_EXCLUDED_PROGRAM_IDS = []
        mock_app_config.SCAM_GATE_ENABLED = True
        mock_app_config.SCAM_GATE_ENABLE_BLACKLIST_CREATOR = False
        mock_app_config.SCAM_GATE_ACTIVE_BLACKLIST_VERSION = "2026-04-25-v1"
        db_core._execute_query_async.return_value = []

        with patch(
            "helios.database.prediction._get_config", return_value=mock_app_config
        ):
            await prediction_dao.get_frontier_candidates(limit=1)

        assert _metric_value("helios_prediction_scam_gate_active_blacklist_size") == 0.0

    @pytest.mark.asyncio
    async def test_returns_empty_list_when_db_returns_none(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
        mock_app_config: MagicMock,
    ) -> None:
        mock_app_config.SKIP_PREDICTION_TIME_WINDOW = False
        mock_app_config.PREDICTION_EXCLUDED_PROGRAM_IDS = []
        db_core._execute_query_async.return_value = None

        with patch(
            "helios.database.prediction._get_config", return_value=mock_app_config
        ):
            result = await prediction_dao.get_frontier_candidates(limit=1)

        assert result == []

    @pytest.mark.asyncio
    async def test_propagates_query_errors(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
        mock_app_config: MagicMock,
    ) -> None:
        mock_app_config.SKIP_PREDICTION_TIME_WINDOW = False
        mock_app_config.PREDICTION_EXCLUDED_PROGRAM_IDS = []
        db_core._execute_query_async.side_effect = QueryError("boom")

        with patch(
            "helios.database.prediction._get_config", return_value=mock_app_config
        ):
            with pytest.raises(QueryError, match="boom"):
                await prediction_dao.get_frontier_candidates()

    @pytest.mark.asyncio
    async def test_propagates_connection_errors(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
        mock_app_config: MagicMock,
    ) -> None:
        mock_app_config.SKIP_PREDICTION_TIME_WINDOW = False
        mock_app_config.PREDICTION_EXCLUDED_PROGRAM_IDS = []
        db_core._execute_query_async.side_effect = DBConnectionError("pool exhausted")

        with patch(
            "helios.database.prediction._get_config", return_value=mock_app_config
        ):
            with pytest.raises(DBConnectionError, match="pool exhausted"):
                await prediction_dao.get_frontier_candidates()


class TestInsertFrontierPrediction:
    @pytest.mark.asyncio
    async def test_success_returns_true_and_passes_fetch_one(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
        frontier_prediction: dict[str, Any],
    ) -> None:
        db_core._execute_query_async.return_value = {
            "pool_address": frontier_prediction["pool_address"]
        }

        ok = await prediction_dao.insert_frontier_prediction(frontier_prediction)

        assert ok is True
        (query, params) = db_core._execute_query_async.call_args.args[:2]
        assert "INSERT INTO predictions_outbox" in query
        assert "ON CONFLICT (pool_address) DO NOTHING" in query
        assert db_core._execute_query_async.call_args.kwargs["fetch"] == "one"
        assert db_core._execute_query_async.call_args.kwargs["session"] is None
        assert params[:8] == (
            frontier_prediction["pool_address"],
            frontier_prediction["main_token_address"],
            frontier_prediction["buy_probability"],
            frontier_prediction["buy_prediction_set"],
            frontier_prediction["entry_liquidity_usd"],
            frontier_prediction["frontier_model_version"],
            frontier_prediction["feature_hash_t15"],
            "trading_claimable",
        )
        assert params[8:] == (
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
        )

    @pytest.mark.asyncio
    async def test_funnel_insert_persists_nullable_trace_and_queue_fields(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
        frontier_prediction: dict[str, Any],
    ) -> None:
        """Funnel audit rows can persist nullable scalar and final-shape trace fields."""
        payload = {
            **frontier_prediction,
            "buy_probability": None,
            "buy_prediction_set": [0],
            "feature_hash_t15": None,
            "frontier_model_version": "pumpswap_decision_funnel_v1.0.0",
            "queue_disposition": "audit_only",
            "decision_funnel_version": "pumpswap_decision_funnel_v1.0.0",
            "decision_route": "stage1_reject",
            "decision_reason": "low_entry_liquidity",
            "decision_trace": {"schema_version": "decision_trace_v1"},
            "sidecar_versions": {"neighborhood_similarity_v1": "inactive"},
            "sidecar_provenance": [
                {
                    "sidecar_id": "neighborhood_similarity_v1",
                    "materialization_mode": "inactive",
                }
            ],
        }
        db_core._execute_query_async.return_value = {
            "pool_address": frontier_prediction["pool_address"]
        }

        ok = await prediction_dao.insert_frontier_prediction(payload)

        assert ok is True
        query, params = db_core._execute_query_async.call_args.args[:2]
        assert "queue_disposition" in query
        assert "decision_funnel_version" in query
        assert "sidecar_provenance" in query
        assert params[2] is None
        assert params[6] is None
        assert params[7] == "audit_only"
        assert params[8] == "pumpswap_decision_funnel_v1.0.0"
        assert params[9] == "stage1_reject"
        assert params[10] == "low_entry_liquidity"
        assert getattr(params[11], "adapted") == {"schema_version": "decision_trace_v1"}
        assert getattr(params[12], "adapted") == {
            "neighborhood_similarity_v1": "inactive"
        }
        assert getattr(params[13], "adapted") == [
            {
                "sidecar_id": "neighborhood_similarity_v1",
                "materialization_mode": "inactive",
            }
        ]

    @pytest.mark.asyncio
    async def test_invalid_queue_disposition_is_rejected_before_insert(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
        frontier_prediction: dict[str, Any],
    ) -> None:
        payload = {**frontier_prediction, "queue_disposition": "trade_maybe"}

        with pytest.raises(ValueError, match="Invalid queue_disposition"):
            await prediction_dao.insert_frontier_prediction(payload)

        db_core._execute_query_async.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_funnel_insert_persists_resolved_exit_metadata(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
        frontier_prediction: dict[str, Any],
    ) -> None:
        """Prediction outbox insert carries already-resolved exit metadata."""

        payload = {
            **frontier_prediction,
            "queue_disposition": "trading_claimable",
            "decision_funnel_version": "pumpswap_decision_funnel_v1.0.0",
            "decision_route": "model_a_buy",
            "decision_reason": "model_a_threshold_met",
            "exit_policy_id": "model_a_exit_v1",
            "exit_policy_version": "1.0.0",
            "exit_target_multiple": 3.5,
            "exit_max_hold_seconds": 7200,
        }
        db_core._execute_query_async.return_value = {
            "pool_address": frontier_prediction["pool_address"]
        }

        ok = await prediction_dao.insert_frontier_prediction(payload)

        assert ok is True
        _, params = db_core._execute_query_async.call_args.args[:2]
        assert params[14:18] == (
            "model_a_exit_v1",
            "1.0.0",
            3.5,
            7200,
        )

    @pytest.mark.asyncio
    async def test_record_prediction_funnel_attempt_writes_retry_state_only(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
    ) -> None:
        """Retryable no-decision records attempts without terminal outbox rows."""
        db_core._execute_query_async.return_value = {
            "pool_address": "pool_retry",
            "attempt_count": 1,
        }

        result = await prediction_dao.record_prediction_funnel_attempt(
            pool_address="pool_retry",
            runtime_family="decision_funnel_v1",
            funnel_version="pumpswap_decision_funnel_v1.0.0",
            failure_code="sidecar_unavailable",
            failure_class="infrastructure",
            retry_delay_seconds=30,
            max_attempts_before_alert=3,
        )

        assert result == {"pool_address": "pool_retry", "attempt_count": 1}
        query, params = db_core._execute_query_async.call_args.args[:2]
        assert "INSERT INTO prediction_funnel_attempts" in query
        assert "predictions_outbox" not in query
        assert "ON CONFLICT (pool_address, runtime_family, funnel_version)" in query
        assert params == (
            "pool_retry",
            "decision_funnel_v1",
            "pumpswap_decision_funnel_v1.0.0",
            30,
            "sidecar_unavailable",
            "infrastructure",
            3,
            30,
            3,
        )

    @pytest.mark.asyncio
    async def test_conflict_returns_false(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
        frontier_prediction: dict[str, Any],
    ) -> None:
        db_core._execute_query_async.return_value = None

        ok = await prediction_dao.insert_frontier_prediction(frontier_prediction)

        assert ok is False

    @pytest.mark.asyncio
    async def test_with_session_is_forwarded(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
        frontier_prediction: dict[str, Any],
    ) -> None:
        session = MagicMock()
        db_core._execute_query_async.return_value = {
            "pool_address": frontier_prediction["pool_address"]
        }

        ok = await prediction_dao.insert_frontier_prediction(
            frontier_prediction, session=session
        )

        assert ok is True
        assert db_core._execute_query_async.call_args.kwargs["session"] is session

    @pytest.mark.asyncio
    async def test_pool_address_is_parameterized_not_interpolated(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
        frontier_prediction: dict[str, Any],
    ) -> None:
        malicious = "'; DROP TABLE predictions_outbox; --"
        payload = {**frontier_prediction, "pool_address": malicious}
        db_core._execute_query_async.return_value = None

        await prediction_dao.insert_frontier_prediction(payload)

        params = db_core._execute_query_async.call_args.args[1]
        assert params[0] == malicious


class TestGetExitCandidates:
    @pytest.mark.asyncio
    async def test_prod_mode_uses_time_window_and_default_limit(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
        mock_app_config: MagicMock,
    ) -> None:
        mock_app_config.SKIP_PREDICTION_TIME_WINDOW = False
        expected = [
            {
                "pool_address": "pool_exit_001",
                "main_token_address": "token_main_a",
                "created_time": datetime.now() - timedelta(minutes=35),
            }
        ]
        db_core._execute_query_async.return_value = expected

        with patch(
            "helios.database.prediction._get_config", return_value=mock_app_config
        ):
            result = await prediction_dao.get_exit_candidates()

        assert result == expected
        (query, params) = db_core._execute_query_async.call_args.args[:2]
        assert "FROM predictions_outbox po" in query
        assert "JOIN pools p ON p.pool_address = po.pool_address" in query
        assert "WHERE po.exit_bucket IS NULL" in query
        assert params == (
            PREDICTION_EXIT_MIN_AGE_MINUTES,
            PREDICTION_EXIT_MAX_AGE_MINUTES,
            DEFAULT_PREDICTION_QUERY_LIMIT,
        )

    @pytest.mark.asyncio
    async def test_skip_window_mode_inlines_true_and_omits_time_params(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
        mock_app_config: MagicMock,
    ) -> None:
        mock_app_config.SKIP_PREDICTION_TIME_WINDOW = True
        db_core._execute_query_async.return_value = []

        with patch(
            "helios.database.prediction._get_config", return_value=mock_app_config
        ):
            await prediction_dao.get_exit_candidates(limit=9)

        (query, params) = db_core._execute_query_async.call_args.args[:2]
        assert "AND TRUE" in query
        assert params == (9,)

    @pytest.mark.asyncio
    async def test_returns_empty_list_when_db_returns_none(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
        mock_app_config: MagicMock,
    ) -> None:
        mock_app_config.SKIP_PREDICTION_TIME_WINDOW = False
        db_core._execute_query_async.return_value = None

        with patch(
            "helios.database.prediction._get_config", return_value=mock_app_config
        ):
            result = await prediction_dao.get_exit_candidates()

        assert result == []


class TestUpdateExitPrediction:
    @pytest.mark.asyncio
    async def test_success_returns_true_and_updates_only_when_exit_bucket_null(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
    ) -> None:
        db_core._execute_query_async.return_value = {"pool_address": "pool_to_update"}

        ok = await prediction_dao.update_exit_prediction(
            pool_address="pool_to_update",
            exit_bucket=3,
            model_version="exit_v1.0",
            feature_hash="exit_hash_123",
        )

        assert ok is True
        (query, params) = db_core._execute_query_async.call_args.args[:2]
        assert "UPDATE predictions_outbox" in query
        assert "AND exit_bucket IS NULL" in query
        assert db_core._execute_query_async.call_args.kwargs["fetch"] == "one"
        assert params == (3, "exit_v1.0", "exit_hash_123", "pool_to_update")

    @pytest.mark.asyncio
    async def test_noop_when_already_set_returns_false(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
    ) -> None:
        db_core._execute_query_async.return_value = None

        ok = await prediction_dao.update_exit_prediction(
            "pool_with_exit", 2, "v1.0", "hash"
        )

        assert ok is False

    @pytest.mark.asyncio
    async def test_with_session_is_forwarded(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
    ) -> None:
        session = MagicMock()
        db_core._execute_query_async.return_value = {"pool_address": "pool_123"}

        ok = await prediction_dao.update_exit_prediction(
            "pool_123", 1, "v2.0", "hash_456", session=session
        )

        assert ok is True
        assert db_core._execute_query_async.call_args.kwargs["session"] is session


class TestGetExitBucketStatus:
    @pytest.mark.asyncio
    async def test_returns_row_or_none(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
    ) -> None:
        db_core._execute_query_async.return_value = {"exit_bucket": 3}

        row = await prediction_dao.get_exit_bucket_status("pool_X")

        assert row == {"exit_bucket": 3}
        (query, params) = db_core._execute_query_async.call_args.args[:2]
        assert query.strip().startswith("SELECT exit_bucket")
        assert params == ("pool_X",)
        assert db_core._execute_query_async.call_args.kwargs["fetch"] == "one"

        db_core._execute_query_async.return_value = None
        row2 = await prediction_dao.get_exit_bucket_status("pool_Y")
        assert row2 is None


class TestInsertCompletePrediction:
    @pytest.mark.asyncio
    async def test_upsert_returns_true_when_row_returned(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
        complete_prediction: dict[str, Any],
    ) -> None:
        db_core._execute_query_async.return_value = {
            "pool_address": complete_prediction["pool_address"]
        }

        ok = await prediction_dao.insert_complete_prediction(complete_prediction)

        assert ok is True
        (query, params) = db_core._execute_query_async.call_args.args[:2]
        assert "INSERT INTO predictions_outbox" in query
        assert "ON CONFLICT (pool_address) DO UPDATE SET" in query
        assert params[0] == complete_prediction["pool_address"]
        assert params[4] == complete_prediction["entry_liquidity_usd"]
        assert params[7] == complete_prediction["exit_bucket"]

    @pytest.mark.asyncio
    async def test_returns_false_when_row_returned_is_none(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
        complete_prediction: dict[str, Any],
    ) -> None:
        db_core._execute_query_async.return_value = None

        ok = await prediction_dao.insert_complete_prediction(complete_prediction)

        assert ok is False

    @pytest.mark.asyncio
    async def test_propagates_query_errors(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
        complete_prediction: dict[str, Any],
    ) -> None:
        db_core._execute_query_async.side_effect = QueryError("Database unavailable")

        with pytest.raises(QueryError, match="Database unavailable"):
            await prediction_dao.insert_complete_prediction(complete_prediction)


class TestGetExitCandidatesExcludedProgramIds:
    @pytest.mark.asyncio
    async def test_excluded_program_ids_branch_produces_not_in_clause(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
        mock_app_config: MagicMock,
    ) -> None:
        """Exit-candidate query includes NOT IN filter when program IDs are excluded."""
        mock_app_config.SKIP_PREDICTION_TIME_WINDOW = False
        mock_app_config.PREDICTION_EXCLUDED_PROGRAM_IDS = ["prog_x", "prog_y"]
        db_core._execute_query_async.return_value = []

        with patch(
            "helios.database.prediction._get_config", return_value=mock_app_config
        ):
            result = await prediction_dao.get_exit_candidates(limit=5)

        assert result == []
        (query, params) = db_core._execute_query_async.call_args.args[:2]
        assert "COALESCE(p.program_id, '') NOT IN (%s, %s)" in query
        assert params == (
            PREDICTION_EXIT_MIN_AGE_MINUTES,
            PREDICTION_EXIT_MAX_AGE_MINUTES,
            "prog_x",
            "prog_y",
            5,
        )


class TestGetDense15sBaseFrame:
    @pytest.mark.asyncio
    async def test_returns_rows_with_defaults(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
        mock_app_config: MagicMock,
    ) -> None:
        mock_app_config.PREDICTION_DENSE_15S_ROWS = 60
        mock_app_config.PREDICTION_DENSE_15S_POOL_TIMESERIES_LOOKBACK_HOURS = 6
        db_core._execute_query_async.return_value = [{"grid_ts": "t1", "price": 1.0}]

        with patch(
            "helios.database.prediction._get_config", return_value=mock_app_config
        ):
            result = await prediction_dao.get_dense_15s_base_frame(
                pool_id="pool_abc",
                grid_ts_end=datetime(2025, 6, 1, 12, 0, 15),
            )

        assert result == [{"grid_ts": "t1", "price": 1.0}]
        (query, params) = db_core._execute_query_async.call_args.args[:2]
        assert params[0] == "pool_abc"
        # grid_ts_end should be aligned down to 15s boundary (12:00:15 → 12:00:15)
        assert params[2] == 60  # default rows
        assert params[3] == 6  # default lookback hours

    @pytest.mark.asyncio
    async def test_explicit_rows_and_lookback_override_defaults(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
        mock_app_config: MagicMock,
    ) -> None:
        mock_app_config.PREDICTION_DENSE_15S_ROWS = 60
        mock_app_config.PREDICTION_DENSE_15S_POOL_TIMESERIES_LOOKBACK_HOURS = 6
        db_core._execute_query_async.return_value = []

        with patch(
            "helios.database.prediction._get_config", return_value=mock_app_config
        ):
            result = await prediction_dao.get_dense_15s_base_frame(
                pool_id="pool_xyz",
                grid_ts_end=datetime(2025, 6, 1, 12, 0, 0),
                rows=120,
                pt_lookback_hours=12,
            )

        assert result == []
        params = db_core._execute_query_async.call_args.args[1]
        assert params[2] == 120
        assert params[3] == 12

    @pytest.mark.asyncio
    async def test_returns_empty_list_when_db_returns_none(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
        mock_app_config: MagicMock,
    ) -> None:
        mock_app_config.PREDICTION_DENSE_15S_ROWS = 60
        mock_app_config.PREDICTION_DENSE_15S_POOL_TIMESERIES_LOOKBACK_HOURS = 6
        db_core._execute_query_async.return_value = None

        with patch(
            "helios.database.prediction._get_config", return_value=mock_app_config
        ):
            result = await prediction_dao.get_dense_15s_base_frame(
                pool_id="pool_null",
                grid_ts_end=datetime(2025, 6, 1, 12, 0, 0),
            )

        assert result == []


class TestGetDense15sBaseFrameDf:
    def test_returns_dataframe_with_rows(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
        mock_app_config: MagicMock,
    ) -> None:
        import pandas as pd

        mock_app_config.PREDICTION_DENSE_15S_ROWS = 60
        mock_app_config.PREDICTION_DENSE_15S_POOL_TIMESERIES_LOOKBACK_HOURS = 6
        db_core._execute_query.return_value = [
            {"grid_ts": "t1", "price": 1.0},
            {"grid_ts": "t2", "price": 2.0},
        ]

        with patch(
            "helios.database.prediction._get_config", return_value=mock_app_config
        ):
            df = prediction_dao.get_dense_15s_base_frame_df(
                pool_id="pool_df",
                grid_ts_end=datetime(2025, 6, 1, 12, 0, 0),
            )

        assert isinstance(df, pd.DataFrame)
        assert len(df) == 2
        assert list(df.columns) == ["grid_ts", "price"]

    def test_returns_empty_dataframe_when_no_rows(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
        mock_app_config: MagicMock,
    ) -> None:
        import pandas as pd

        mock_app_config.PREDICTION_DENSE_15S_ROWS = 60
        mock_app_config.PREDICTION_DENSE_15S_POOL_TIMESERIES_LOOKBACK_HOURS = 6
        db_core._execute_query.return_value = None

        with patch(
            "helios.database.prediction._get_config", return_value=mock_app_config
        ):
            df = prediction_dao.get_dense_15s_base_frame_df(
                pool_id="pool_empty",
                grid_ts_end=datetime(2025, 6, 1, 12, 0, 0),
            )

        assert isinstance(df, pd.DataFrame)
        assert df.empty

    def test_explicit_overrides_are_forwarded(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
        mock_app_config: MagicMock,
    ) -> None:
        mock_app_config.PREDICTION_DENSE_15S_ROWS = 60
        mock_app_config.PREDICTION_DENSE_15S_POOL_TIMESERIES_LOOKBACK_HOURS = 6
        db_core._execute_query.return_value = []

        with patch(
            "helios.database.prediction._get_config", return_value=mock_app_config
        ):
            prediction_dao.get_dense_15s_base_frame_df(
                pool_id="pool_ov",
                grid_ts_end=datetime(2025, 6, 1, 12, 0, 0),
                rows=30,
                pt_lookback_hours=2,
            )

        params = (
            db_core._execute_query.call_args.kwargs.get("params")
            or db_core._execute_query.call_args.args[1]
        )
        assert params[2] == 30
        assert params[3] == 2


class TestGetPoolFrontierMetadata:
    def test_returns_pool_metadata_row(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
    ) -> None:
        db_core._execute_query.return_value = {
            "pool_address": "pool_123",
            "token1_address": "token_a",
            "token2_address": "token_b",
            "main_token_side": "token1",
            "program_id": PUMPSWAP_AMM_PROGRAM_DEFAULT,
        }

        result = prediction_dao.get_pool_frontier_metadata("pool_123")

        assert result["pool_address"] == "pool_123"
        assert result["main_token_side"] == "token1"
        db_core._execute_query.assert_called_once()

    def test_missing_pool_metadata_raises_query_error(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
    ) -> None:
        db_core._execute_query.return_value = None

        with pytest.raises(QueryError, match="Pool metadata not found"):
            prediction_dao.get_pool_frontier_metadata("missing_pool")


class TestSyncCompatibilityHelpers:
    def test_query_to_df_nonempty_returns_dataframe(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
    ) -> None:
        import pandas as pd

        db_core._execute_query.return_value = [{"a": 1, "b": 2}, {"a": 3, "b": 4}]

        df = prediction_dao.query_to_df("SELECT a,b FROM t")

        assert isinstance(df, pd.DataFrame)
        assert not df.empty
        assert list(df.columns) == ["a", "b"]
        db_core._execute_query.assert_called_once_with(
            "SELECT a,b FROM t", params=None, fetch="all"
        )

    def test_query_to_df_empty_returns_empty_dataframe(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
    ) -> None:
        import pandas as pd

        db_core._execute_query.return_value = []

        df = prediction_dao.query_to_df("SELECT a FROM t WHERE 1=0")

        assert isinstance(df, pd.DataFrame)
        assert df.empty

    def test_execute_query_wrapper_delegates(
        self,
        prediction_dao: PredictionDataAccess,
        db_core: DbCore,
    ) -> None:
        db_core._execute_query.return_value = [{"x": 1}]

        res = prediction_dao._execute_query("SELECT 1", params=(1,), fetch="all")

        db_core._execute_query.assert_called_once_with(
            "SELECT 1", params=(1,), fetch="all"
        )
        assert res == [{"x": 1}]
