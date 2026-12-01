# tests/database/test_reaper.py

"""
Unit tests for `helios.database.reaper.ReaperDataAccess`.

These tests treat `ReaperDataAccess` as the DAL boundary and verify:
- SQL execution wiring into `DbCore._execute_query_async`
- Return-shape normalization (typed dicts/lists)
- Error handling (QueryError propagation vs wrapping)
- Best-effort metrics branches (do not interfere with core behavior)
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from helios.database.core import DbCore
from helios.database.exceptions import QueryError
from helios.database.reaper import ReaperDataAccess


NOW = datetime(2026, 5, 10, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def mock_db_core() -> Any:
    core = MagicMock(spec=DbCore)
    core._execute_query_async = AsyncMock()
    return core


@pytest.fixture
def reaper_dal(mock_db_core: Any) -> ReaperDataAccess:
    return ReaperDataAccess(mock_db_core)


def _creator_funding_candidate_row() -> dict[str, Any]:
    return {
        "result_id": 11,
        "job_id": 7,
        "pool_address": "pool_1",
        "creator_wallet": "creator_1",
        "blacklist_version": "blacklist-v1",
        "blacklist_snapshot_hash": "hash-v1",
        "trigger_contract_version": "trigger-v1",
        "probe_contract_version": "probe-v1",
        "policy_contract_version": "policy-v1",
        "service_wallet_set_version": "service-v1",
        "risk_tier": "critical",
        "action_reason": "direct_prelaunch_inbound_blacklist",
        "matched_wallet": "bad_wallet",
        "source_seed_wallet": "seed_wallet",
        "min_hop_distance": 1,
        "max_observed_amount_lamports": 1_500_000_000,
        "material_edge_signature": "sig_material",
        "material_edge_slot": 123,
        "material_edge_block_time": NOW,
        "finished_at": NOW,
        "candidate_count": 42,
    }


class TestReaperDataAccess:
    @pytest.mark.asyncio
    async def test_reap_manual_returns_updated_addresses(
        self, reaper_dal: ReaperDataAccess, mock_db_core: Any
    ) -> None:
        """`reap_manual` returns the pool addresses updated by the UPDATE statement."""
        mock_db_core._execute_query_async.return_value = [
            {"pool_address": "pool_1"},
            {"pool_address": "pool_2"},
        ]

        out = await reaper_dal.reap_manual()

        assert out == ["pool_1", "pool_2"]
        mock_db_core._execute_query_async.assert_awaited_once()
        query = mock_db_core._execute_query_async.call_args.args[0]
        assert "UPDATE pools" in query
        assert mock_db_core._execute_query_async.call_args.kwargs["fetch"] == "all"

    @pytest.mark.asyncio
    async def test_reap_manual_metrics_mk_counter_best_effort(
        self, mock_db_core: Any
    ) -> None:
        """If `DbCore` exposes a metrics adapter, reap_manual attempts to increment it."""
        metric_calls: list[tuple[str, int]] = []

        class _Counter:
            def labels(self, *, reason: str):  # noqa: D401
                return SimpleNamespace(
                    inc=lambda n: metric_calls.append((reason, int(n)))
                )

        metrics = SimpleNamespace(
            mk_counter=lambda *_a, **_k: _Counter(),
        )
        mock_db_core._metrics = metrics
        mock_db_core._execute_query_async = AsyncMock(
            return_value=[{"pool_address": "pool_1"}]
        )

        dal = ReaperDataAccess(mock_db_core)
        out = await dal.reap_manual()

        assert out == ["pool_1"]
        assert metric_calls == [("manual", 1)]

    @pytest.mark.asyncio
    async def test_reap_manual_metrics_counter_branch(self, mock_db_core: Any) -> None:
        """When metrics expose `counter` instead of `mk_counter`, the DAL uses it."""
        metric_calls: list[tuple[str, int, dict[str, str]]] = []
        mock_db_core._metrics = SimpleNamespace(
            counter=lambda name, value, *, labels: metric_calls.append(
                (str(name), int(value), dict(labels))
            )
        )
        mock_db_core._execute_query_async = AsyncMock(
            return_value=[{"pool_address": "pool_1"}]
        )

        dal = ReaperDataAccess(mock_db_core)
        out = await dal.reap_manual()

        assert out == ["pool_1"]
        assert metric_calls == [("pools_reaped_total", 1, {"reason": "manual"})]

    @pytest.mark.asyncio
    async def test_reap_manual_metrics_exceptions_are_swallowed(
        self, mock_db_core: Any
    ) -> None:
        """Metric failures are swallowed and do not affect DB result returns."""
        mock_db_core._execute_query_async = AsyncMock(
            return_value=[{"pool_address": "pool_1"}]
        )

        class _Counter:
            def labels(self, *, reason: str):  # noqa: D401, ARG002
                return SimpleNamespace(
                    inc=lambda _n: (_ for _ in ()).throw(RuntimeError("metric fail"))
                )

        mock_db_core._metrics = SimpleNamespace(mk_counter=lambda *_a, **_k: _Counter())
        dal = ReaperDataAccess(mock_db_core)

        assert await dal.reap_manual() == ["pool_1"]

    @pytest.mark.asyncio
    async def test_metrics_attached_after_construction_are_emitted(
        self, mock_db_core: Any
    ) -> None:
        """The DAL reads DbCore's metrics adapter when it emits.

        `rpc_main` builds the DAL before the RPC orchestrator attaches its
        factory to `DbCore`, so the adapter arrives after construction.
        """
        mock_db_core._metrics = None
        dal = ReaperDataAccess(mock_db_core)

        reaped: list[tuple[str, int]] = []
        candidates: list[int] = []

        class _Counter:
            def labels(self, *, reason: str) -> SimpleNamespace:
                return SimpleNamespace(inc=lambda n: reaped.append((reason, int(n))))

        metrics = SimpleNamespace(
            mk_counter=lambda *_a, **_k: _Counter(),
            mk_gauge=lambda *_a, **_k: SimpleNamespace(
                set=lambda n: candidates.append(int(n))
            ),
        )
        DbCore.set_metrics(mock_db_core, metrics)

        mock_db_core._execute_query_async.return_value = [{"pool_address": "pool_1"}]
        assert await dal.reap_manual() == ["pool_1"]

        mock_db_core._execute_query_async.return_value = [
            {"pool_address": "pool_a", "median_liq": 12.3, "valid_samples": 4}
        ]
        await dal.find_reapable_by_liquidity(
            grace_minutes=15,
            threshold_usd=Decimal("100.0"),
            lookback_windows=20,
            consec_windows=3,
            min_valid_samples=2,
            lookback_minutes=60,
        )

        assert reaped == [("manual", 1)]
        assert candidates == [1]

    @pytest.mark.asyncio
    async def test_reap_manual_propagates_query_error(
        self, reaper_dal: ReaperDataAccess, mock_db_core: Any
    ) -> None:
        """QueryError is part of the contract and is re-raised unchanged."""
        mock_db_core._execute_query_async.side_effect = QueryError("db down")
        with pytest.raises(QueryError, match="db down"):
            await reaper_dal.reap_manual()

    @pytest.mark.asyncio
    async def test_reap_manual_wraps_unexpected_error(
        self, reaper_dal: ReaperDataAccess, mock_db_core: Any
    ) -> None:
        """Non-QueryError exceptions are wrapped into QueryError with context."""
        mock_db_core._execute_query_async.side_effect = RuntimeError("boom")
        with pytest.raises(QueryError, match="Manual reap failed: boom"):
            await reaper_dal.reap_manual()

    @pytest.mark.asyncio
    async def test_find_reapable_by_liquidity_normalizes_rows_and_emits_gauge(
        self, reaper_dal: ReaperDataAccess, mock_db_core: Any
    ) -> None:
        """Dry-run candidate finder returns typed dicts and optionally emits a gauge metric."""
        rows = [
            {"pool_address": "pool_a", "median_liq": 12.3, "valid_samples": 4},
            {"pool_address": "pool_b", "median_liq": None, "valid_samples": 7},
        ]
        mock_db_core._execute_query_async.return_value = rows

        gauge_set: list[int] = []
        mock_db_core._metrics = SimpleNamespace(
            mk_gauge=lambda *_a, **_k: SimpleNamespace(
                set=lambda n: gauge_set.append(int(n))
            )
        )
        # Re-init DAL to pick up metrics from core.
        dal = ReaperDataAccess(mock_db_core)

        out = await dal.find_reapable_by_liquidity(
            grace_minutes=15,
            threshold_usd=Decimal("100.0"),
            lookback_windows=20,
            consec_windows=3,
            min_valid_samples=2,
            lookback_minutes=60,
            include_labels=False,
        )

        assert out == [
            {
                "pool_address": "pool_a",
                "median_liq": 12.3,
                "valid_samples": 4,
                "consecutive_required": 3,
            },
            {
                "pool_address": "pool_b",
                "median_liq": None,
                "valid_samples": 7,
                "consecutive_required": 3,
            },
        ]
        assert gauge_set == [2]
        _query, params = mock_db_core._execute_query_async.call_args.args[:2]
        assert params["threshold"] == Decimal("100.0")
        assert params["consec_windows"] == 3

    @pytest.mark.asyncio
    async def test_find_reapable_by_liquidity_metrics_exceptions_are_swallowed(
        self, mock_db_core: Any
    ) -> None:
        """Gauge emission is best-effort and must not break return values if it fails."""
        mock_db_core._execute_query_async = AsyncMock(
            return_value=[
                {"pool_address": "pool_a", "median_liq": 1.0, "valid_samples": 2}
            ]
        )

        class _BadGauge:
            def set(self, _n: int) -> None:  # noqa: D401
                raise RuntimeError("metric fail")

        mock_db_core._metrics = SimpleNamespace(mk_gauge=lambda *_a, **_k: _BadGauge())
        dal = ReaperDataAccess(mock_db_core)

        out = await dal.find_reapable_by_liquidity(
            grace_minutes=1,
            threshold_usd=Decimal("10"),
            lookback_windows=1,
            consec_windows=1,
            min_valid_samples=1,
            lookback_minutes=1,
        )

        assert out and out[0]["pool_address"] == "pool_a"

    @pytest.mark.asyncio
    async def test_find_reapable_by_liquidity_propagates_query_error(
        self, reaper_dal: ReaperDataAccess, mock_db_core: Any
    ) -> None:
        """QueryError is re-raised unchanged."""
        mock_db_core._execute_query_async.side_effect = QueryError("db down")
        with pytest.raises(QueryError, match="db down"):
            await reaper_dal.find_reapable_by_liquidity(
                grace_minutes=1,
                threshold_usd=Decimal("10"),
                lookback_windows=1,
                consec_windows=1,
                min_valid_samples=1,
                lookback_minutes=1,
            )

    @pytest.mark.asyncio
    async def test_find_reapable_by_liquidity_wraps_unexpected_error(
        self, reaper_dal: ReaperDataAccess, mock_db_core: Any
    ) -> None:
        """Unexpected exceptions are wrapped into QueryError with context."""
        mock_db_core._execute_query_async.side_effect = RuntimeError("boom")
        with pytest.raises(QueryError, match="find_reapable_by_liquidity failed: boom"):
            await reaper_dal.find_reapable_by_liquidity(
                grace_minutes=1,
                threshold_usd=Decimal("10"),
                lookback_windows=1,
                consec_windows=1,
                min_valid_samples=1,
                lookback_minutes=1,
            )

    @pytest.mark.asyncio
    async def test_reap_by_liquidity_returns_updated_addresses_and_emits_counter(
        self, reaper_dal: ReaperDataAccess, mock_db_core: Any
    ) -> None:
        """Live liquidity reaping returns updated pool addresses and increments metrics when present."""
        mock_db_core._execute_query_async.return_value = [{"pool_address": "pool_1"}]

        metric_calls: list[tuple[str, int]] = []

        class _Counter:
            def labels(self, *, reason: str):  # noqa: D401
                return SimpleNamespace(
                    inc=lambda n: metric_calls.append((reason, int(n)))
                )

        mock_db_core._metrics = SimpleNamespace(mk_counter=lambda *_a, **_k: _Counter())
        dal = ReaperDataAccess(mock_db_core)

        out = await dal.reap_by_liquidity(
            grace_minutes=15,
            threshold_usd=Decimal("100.0"),
            lookback_windows=20,
            consec_windows=3,
            min_valid_samples=2,
            lookback_minutes=60,
        )

        assert out == ["pool_1"]
        assert metric_calls == [("liquidity_threshold", 1)]

    @pytest.mark.asyncio
    async def test_reap_by_liquidity_metrics_counter_branch(
        self, mock_db_core: Any
    ) -> None:
        """When metrics expose `counter` instead of `mk_counter`, the DAL uses it."""
        metric_calls: list[tuple[str, int, dict[str, str]]] = []
        mock_db_core._execute_query_async = AsyncMock(
            return_value=[{"pool_address": "pool_1"}]
        )
        mock_db_core._metrics = SimpleNamespace(
            counter=lambda name, value, *, labels: metric_calls.append(
                (str(name), int(value), dict(labels))
            )
        )
        dal = ReaperDataAccess(mock_db_core)

        out = await dal.reap_by_liquidity(
            grace_minutes=1,
            threshold_usd=Decimal("10"),
            lookback_windows=1,
            consec_windows=1,
            min_valid_samples=1,
            lookback_minutes=1,
        )

        assert out == ["pool_1"]
        assert metric_calls == [
            ("pools_reaped_total", 1, {"reason": "liquidity_threshold"})
        ]

    @pytest.mark.asyncio
    async def test_reap_by_liquidity_metrics_exceptions_are_swallowed(
        self, mock_db_core: Any
    ) -> None:
        """Counter emission is best-effort and must not break return values if it fails."""
        mock_db_core._execute_query_async = AsyncMock(
            return_value=[{"pool_address": "pool_1"}]
        )

        class _Counter:
            def labels(self, *, reason: str):  # noqa: D401, ARG002
                return SimpleNamespace(
                    inc=lambda _n: (_ for _ in ()).throw(RuntimeError("metric fail"))
                )

        mock_db_core._metrics = SimpleNamespace(mk_counter=lambda *_a, **_k: _Counter())
        dal = ReaperDataAccess(mock_db_core)

        out = await dal.reap_by_liquidity(
            grace_minutes=1,
            threshold_usd=Decimal("10"),
            lookback_windows=1,
            consec_windows=1,
            min_valid_samples=1,
            lookback_minutes=1,
        )

        assert out == ["pool_1"]

    @pytest.mark.asyncio
    async def test_reap_by_liquidity_propagates_query_error(
        self, reaper_dal: ReaperDataAccess, mock_db_core: Any
    ) -> None:
        """QueryError is re-raised unchanged."""
        mock_db_core._execute_query_async.side_effect = QueryError("db down")
        with pytest.raises(QueryError, match="db down"):
            await reaper_dal.reap_by_liquidity(
                grace_minutes=1,
                threshold_usd=Decimal("10"),
                lookback_windows=1,
                consec_windows=1,
                min_valid_samples=1,
                lookback_minutes=1,
            )

    @pytest.mark.asyncio
    async def test_reap_by_liquidity_wraps_unexpected_error(
        self, reaper_dal: ReaperDataAccess, mock_db_core: Any
    ) -> None:
        """Unexpected exceptions are wrapped into QueryError with context."""
        mock_db_core._execute_query_async.side_effect = RuntimeError("boom")
        with pytest.raises(QueryError, match="reap_by_liquidity failed: boom"):
            await reaper_dal.reap_by_liquidity(
                grace_minutes=1,
                threshold_usd=Decimal("10"),
                lookback_windows=1,
                consec_windows=1,
                min_valid_samples=1,
                lookback_minutes=1,
            )

    @pytest.mark.asyncio
    async def test_creator_funding_candidates_require_active_versions_and_live_guards(
        self, reaper_dal: ReaperDataAccess, mock_db_core: Any
    ) -> None:
        """Dry-run candidate query pins active contracts and live pool safety."""
        mock_db_core._execute_query_async.return_value = [
            _creator_funding_candidate_row()
        ]

        out = await reaper_dal.get_creator_funding_risk_candidates(
            blacklist_version="blacklist-v1",
            blacklist_snapshot_hash="hash-v1",
            trigger_contract_version="trigger-v1",
            probe_contract_version="probe-v1",
            policy_contract_version="policy-v1",
            service_wallet_set_version="service-v1",
            limit=25,
        )

        assert out[0]["result_id"] == 11
        assert out[0]["pool_address"] == "pool_1"
        assert out[0]["material_edge_block_time"] == str(NOW)
        assert out[0]["candidate_count"] == 42
        query, params = mock_db_core._execute_query_async.call_args.args[:2]
        assert "COUNT(*) OVER () AS candidate_count" in query
        assert "JOIN creator_funding_risk_results r" in query
        assert "p.status IN ('ACTIVE', 'EARLY_COOLDOWN', 'LATE_COOLDOWN')" in query
        assert "p.is_reference_pool = FALSE" in query
        assert "FROM open_positions op" in query
        assert "r.is_current = TRUE" in query
        assert "r.policy_action_ready = TRUE" in query
        assert "r.provider_partial = FALSE" in query
        assert "r.budget_exhausted = FALSE" in query
        assert "r.service_wallet_path = FALSE" in query
        assert "r.service_wallet_classification_complete = TRUE" in query
        assert "r.direct_inbound_blacklist_hit = TRUE" in query
        assert "r.action_reason IS NOT NULL" in query
        assert "r.min_hop_distance = 1" in query
        assert "FROM scam_blacklist_snapshots s" in query
        assert "s.status = 'active'" in query
        assert "FROM creator_funding_risk_edges e" in query
        assert "COALESCE(e.is_service_wallet, FALSE) = FALSE" in query
        assert params["blacklist_version"] == "blacklist-v1"
        assert params["blacklist_snapshot_hash"] == "hash-v1"
        assert params["trigger_contract_version"] == "trigger-v1"
        assert params["probe_contract_version"] == "probe-v1"
        assert params["policy_contract_version"] == "policy-v1"
        assert params["service_wallet_set_version"] == "service-v1"
        assert params["limit"] == 25

    @pytest.mark.asyncio
    async def test_creator_funding_candidates_fail_closed_on_missing_identity(
        self, reaper_dal: ReaperDataAccess, mock_db_core: Any
    ) -> None:
        """Blank active blacklist hash short-circuits the read path."""
        out = await reaper_dal.get_creator_funding_risk_candidates(
            blacklist_version="blacklist-v1",
            blacklist_snapshot_hash="",
            trigger_contract_version="trigger-v1",
            probe_contract_version="probe-v1",
            policy_contract_version="policy-v1",
            service_wallet_set_version="service-v1",
            limit=25,
        )

        assert out == []
        mock_db_core._execute_query_async.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_creator_funding_reap_writes_reason_meta_timestamps_and_metric_label(
        self, mock_db_core: Any
    ) -> None:
        """Live action is one guarded update with provenance and reason metric."""
        metric_calls: list[tuple[str, int]] = []

        class _Counter:
            def labels(self, *, reason: str):  # noqa: D401
                return SimpleNamespace(
                    inc=lambda n: metric_calls.append((reason, int(n)))
                )

        mock_db_core._metrics = SimpleNamespace(mk_counter=lambda *_a, **_k: _Counter())
        mock_db_core._execute_query_async = AsyncMock(
            return_value=[{"pool_address": "pool_1"}]
        )
        dal = ReaperDataAccess(mock_db_core)

        out = await dal.reap_creator_funding_risk(
            blacklist_version="blacklist-v1",
            blacklist_snapshot_hash="hash-v1",
            trigger_contract_version="trigger-v1",
            probe_contract_version="probe-v1",
            policy_contract_version="policy-v1",
            service_wallet_set_version="service-v1",
        )

        assert out == ["pool_1"]
        assert metric_calls == [("creator_funding_blacklist", 1)]
        query, params = mock_db_core._execute_query_async.call_args.args[:2]
        assert "UPDATE pools p" in query
        assert "FROM creator_funding_risk_results r" in query
        assert "reaped_reason = 'creator_funding_blacklist'" in query
        assert "reaped_at = NOW()" in query
        assert "status_changed_at = NOW()" in query
        assert "'result_id', r.result_id" in query
        assert "'job_id', r.job_id" in query
        assert "'policy_action_ready', r.policy_action_ready" in query
        assert "'evidence', jsonb_build_object" in query
        assert "p.status IN ('ACTIVE', 'EARLY_COOLDOWN', 'LATE_COOLDOWN')" in query
        assert "p.is_reference_pool = FALSE" in query
        assert "FROM open_positions op" in query
        assert "r.is_current = TRUE" in query
        assert "r.policy_action_ready = TRUE" in query
        assert "r.run_status = 'completed'" in query
        assert "r.probe_coverage_complete = TRUE" in query
        assert "r.pre_launch_only = TRUE" in query
        assert "r.provider_partial = FALSE" in query
        assert "r.budget_exhausted = FALSE" in query
        assert "r.service_wallet_path = FALSE" in query
        assert "r.service_wallet_classification_complete = TRUE" in query
        assert "r.direct_inbound_blacklist_hit = TRUE" in query
        assert "r.action_reason IS NOT NULL" in query
        assert "r.matched_wallet IS NOT NULL" in query
        assert "r.min_hop_distance = 1" in query
        assert "r.material_edge_signature IS NOT NULL" in query
        assert "r.material_edge_slot IS NOT NULL" in query
        assert "r.material_edge_block_time IS NOT NULL" in query
        assert "FROM scam_blacklist_snapshots s" in query
        assert "s.status = 'active'" in query
        assert "FROM creator_funding_risk_edges e" in query
        assert "e.counterparty_wallet = r.matched_wallet" in query
        assert "e.amount_lamports = r.max_observed_amount_lamports" in query
        assert params["blacklist_version"] == "blacklist-v1"
        assert params["blacklist_snapshot_hash"] == "hash-v1"

    @pytest.mark.asyncio
    async def test_creator_funding_reap_counter_branch(self, mock_db_core: Any) -> None:
        """The creator-funding reason label is emitted through counter adapters too."""
        metric_calls: list[tuple[str, int, dict[str, str]]] = []
        mock_db_core._metrics = SimpleNamespace(
            counter=lambda name, value, *, labels: metric_calls.append(
                (str(name), int(value), dict(labels))
            )
        )
        mock_db_core._execute_query_async = AsyncMock(
            return_value=[{"pool_address": "pool_1"}]
        )
        dal = ReaperDataAccess(mock_db_core)

        assert await dal.reap_creator_funding_risk(
            blacklist_version="blacklist-v1",
            blacklist_snapshot_hash="hash-v1",
            trigger_contract_version="trigger-v1",
            probe_contract_version="probe-v1",
            policy_contract_version="policy-v1",
            service_wallet_set_version="service-v1",
        ) == ["pool_1"]
        assert metric_calls == [
            (
                "pools_reaped_total",
                1,
                {"reason": "creator_funding_blacklist"},
            )
        ]

    @pytest.mark.asyncio
    async def test_creator_funding_reap_fail_closed_on_missing_identity(
        self, reaper_dal: ReaperDataAccess, mock_db_core: Any
    ) -> None:
        """Blank active contract fields must not issue a pool mutation."""
        out = await reaper_dal.reap_creator_funding_risk(
            blacklist_version="blacklist-v1",
            blacklist_snapshot_hash="",
            trigger_contract_version="trigger-v1",
            probe_contract_version="probe-v1",
            policy_contract_version="policy-v1",
            service_wallet_set_version="service-v1",
        )

        assert out == []
        mock_db_core._execute_query_async.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_creator_funding_reap_propagates_query_error(
        self, reaper_dal: ReaperDataAccess, mock_db_core: Any
    ) -> None:
        """QueryError remains the DAL error contract for creator-funding action."""
        mock_db_core._execute_query_async.side_effect = QueryError("db down")
        with pytest.raises(QueryError, match="db down"):
            await reaper_dal.reap_creator_funding_risk(
                blacklist_version="blacklist-v1",
                blacklist_snapshot_hash="hash-v1",
                trigger_contract_version="trigger-v1",
                probe_contract_version="probe-v1",
                policy_contract_version="policy-v1",
                service_wallet_set_version="service-v1",
            )

    @pytest.mark.asyncio
    async def test_creator_funding_reap_wraps_unexpected_error(
        self, reaper_dal: ReaperDataAccess, mock_db_core: Any
    ) -> None:
        """Unexpected exceptions are wrapped with creator-funding action context."""
        mock_db_core._execute_query_async.side_effect = RuntimeError("boom")
        with pytest.raises(QueryError, match="reap_creator_funding_risk failed: boom"):
            await reaper_dal.reap_creator_funding_risk(
                blacklist_version="blacklist-v1",
                blacklist_snapshot_hash="hash-v1",
                trigger_contract_version="trigger-v1",
                probe_contract_version="probe-v1",
                policy_contract_version="policy-v1",
                service_wallet_set_version="service-v1",
            )

    @pytest.mark.asyncio
    async def test_get_labelled_candidates_maps_rows_to_typed_dicts(
        self, reaper_dal: ReaperDataAccess, mock_db_core: Any
    ) -> None:
        """Labelled candidates are returned with stable keys and stringified `labels_evaluated_at`."""
        dt = datetime(2025, 1, 1, 0, 0, tzinfo=timezone.utc)
        mock_db_core._execute_query_async.return_value = [
            {
                "pool_address": "pool_1",
                "label_same_block_coordination": True,
                "label_supply_drain": False,
                "label_supply_outside_pool": None,
                "label_high_initial_liquidity": True,
                "label_post_inception_lp_add": False,
                "labels_evaluated_at": dt,
                "labels_meta": {"evidence": 1},
            }
        ]

        out = await reaper_dal.get_labelled_candidates(limit=10)

        assert out == [
            {
                "pool_address": "pool_1",
                "label_same_block_coordination": True,
                "label_supply_drain": False,
                "label_supply_outside_pool": None,
                "label_high_initial_liquidity": True,
                "label_post_inception_lp_add": False,
                "labels_evaluated_at": str(dt),
                "labels_meta": {"evidence": 1},
            }
        ]
        _query, params = mock_db_core._execute_query_async.call_args.args[:2]
        assert params["limit"] == 10

    @pytest.mark.asyncio
    async def test_get_labelled_candidates_propagates_query_error(
        self, reaper_dal: ReaperDataAccess, mock_db_core: Any
    ) -> None:
        """QueryError is re-raised unchanged."""
        mock_db_core._execute_query_async.side_effect = QueryError("db down")
        with pytest.raises(QueryError, match="db down"):
            await reaper_dal.get_labelled_candidates(limit=1)

    @pytest.mark.asyncio
    async def test_get_labelled_candidates_wraps_unexpected_error(
        self, reaper_dal: ReaperDataAccess, mock_db_core: Any
    ) -> None:
        """Unexpected exceptions are wrapped into QueryError with context."""
        mock_db_core._execute_query_async.side_effect = RuntimeError("boom")
        with pytest.raises(QueryError, match="get_labelled_candidates failed: boom"):
            await reaper_dal.get_labelled_candidates(limit=1)

    @pytest.mark.asyncio
    async def test_reap_coordinated_pattern_returns_true_when_updated_and_serializes_meta(
        self, reaper_dal: ReaperDataAccess, mock_db_core: Any
    ) -> None:
        """Coordinated pattern reap returns True when UPDATE affects rows and stores meta JSON."""
        mock_db_core._execute_query_async.return_value = [{"pool_address": "pool_1"}]

        meta = {"foo": "bar"}
        out = await reaper_dal.reap_coordinated_pattern(
            pool_address="pool_1", pattern="potemkin", reason="instant_kill", meta=meta
        )

        assert out is True
        _query, params = mock_db_core._execute_query_async.call_args.args[:2]
        assert params["pool_address"] == "pool_1"
        assert params["pattern"] == "potemkin"
        assert params["reason"] == "instant_kill"
        assert json.loads(params["meta"]) == meta

    @pytest.mark.asyncio
    async def test_reap_coordinated_pattern_metrics_mk_counter_branch_and_meta_none(
        self, mock_db_core: Any
    ) -> None:
        """Successful coordinated reap increments metrics via mk_counter and stores meta=None when not provided."""
        metric_calls: list[tuple[str, int]] = []

        class _Counter:
            def labels(self, *, reason: str):  # noqa: D401
                return SimpleNamespace(
                    inc=lambda n: metric_calls.append((reason, int(n)))
                )

        mock_db_core._metrics = SimpleNamespace(mk_counter=lambda *_a, **_k: _Counter())
        mock_db_core._execute_query_async = AsyncMock(
            return_value=[{"pool_address": "pool_1"}]
        )
        dal = ReaperDataAccess(mock_db_core)

        out = await dal.reap_coordinated_pattern(
            pool_address="pool_1", pattern="p", reason="r", meta=None
        )

        assert out is True
        assert metric_calls == [("coordinated", 1)]
        _query, params = mock_db_core._execute_query_async.call_args.args[:2]
        assert params["meta"] is None

    @pytest.mark.asyncio
    async def test_reap_coordinated_pattern_metrics_counter_branch(
        self, mock_db_core: Any
    ) -> None:
        """When metrics expose `counter` instead of `mk_counter`, the DAL uses it."""
        metric_calls: list[tuple[str, int, dict[str, str]]] = []
        mock_db_core._metrics = SimpleNamespace(
            counter=lambda name, value, *, labels: metric_calls.append(
                (str(name), int(value), dict(labels))
            )
        )
        mock_db_core._execute_query_async = AsyncMock(
            return_value=[{"pool_address": "pool_1"}]
        )
        dal = ReaperDataAccess(mock_db_core)

        assert await dal.reap_coordinated_pattern(
            pool_address="pool_1", pattern="p", reason="r", meta={"x": 1}
        )
        assert metric_calls == [("pools_reaped_total", 1, {"reason": "coordinated"})]

    @pytest.mark.asyncio
    async def test_reap_coordinated_pattern_metrics_exceptions_are_swallowed(
        self, mock_db_core: Any
    ) -> None:
        """Metric failures are swallowed even on success."""
        mock_db_core._execute_query_async = AsyncMock(
            return_value=[{"pool_address": "pool_1"}]
        )

        class _BadMetrics:
            def mk_counter(self, *_a, **_k):  # noqa: D401
                raise RuntimeError("metric fail")

        mock_db_core._metrics = _BadMetrics()
        dal = ReaperDataAccess(mock_db_core)
        assert await dal.reap_coordinated_pattern(
            pool_address="pool_1", pattern="p", reason="r", meta={"x": 1}
        )

    @pytest.mark.asyncio
    async def test_reap_coordinated_pattern_wraps_unexpected_error(
        self, reaper_dal: ReaperDataAccess, mock_db_core: Any
    ) -> None:
        """Unexpected exceptions are wrapped into QueryError with context."""
        mock_db_core._execute_query_async.side_effect = RuntimeError("boom")
        with pytest.raises(QueryError, match="reap_coordinated_pattern failed: boom"):
            await reaper_dal.reap_coordinated_pattern(
                pool_address="pool_1", pattern="p", reason="r", meta={"x": 1}
            )

    @pytest.mark.asyncio
    async def test_reap_coordinated_pattern_propagates_query_error(
        self, reaper_dal: ReaperDataAccess, mock_db_core: Any
    ) -> None:
        """QueryError is re-raised unchanged."""
        mock_db_core._execute_query_async.side_effect = QueryError("db down")
        with pytest.raises(QueryError, match="db down"):
            await reaper_dal.reap_coordinated_pattern(
                pool_address="pool_1", pattern="p", reason="r", meta=None
            )

    @pytest.mark.asyncio
    async def test_reap_coordinated_pattern_returns_false_when_no_rows(
        self, reaper_dal: ReaperDataAccess, mock_db_core: Any
    ) -> None:
        """Returns False when UPDATE returns no rows (pool not ACTIVE or missing)."""
        mock_db_core._execute_query_async.return_value = []
        assert (
            await reaper_dal.reap_coordinated_pattern(
                pool_address="pool_1", pattern="p", reason="r", meta=None
            )
            is False
        )

    @pytest.mark.asyncio
    async def test_reap_by_addresses_empty_list_short_circuits(
        self, reaper_dal: ReaperDataAccess, mock_db_core: Any
    ) -> None:
        """Empty address list is a no-op and does not call the DB."""
        out = await reaper_dal.reap_by_addresses([], reason="manual", meta={"x": 1})
        assert out == []
        mock_db_core._execute_query_async.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_reap_by_addresses_executes_update_and_serializes_meta(
        self, reaper_dal: ReaperDataAccess, mock_db_core: Any
    ) -> None:
        """Explicit reap updates by ANY(addrs) and preserves meta when provided."""
        mock_db_core._execute_query_async.return_value = [{"pool_address": "pool_1"}]

        meta = {"why": "ops"}
        out = await reaper_dal.reap_by_addresses(
            ["pool_1", "pool_2"], reason="manual", meta=meta
        )

        assert out == ["pool_1"]
        _query, params = mock_db_core._execute_query_async.call_args.args[:2]
        assert params["addrs"] == ["pool_1", "pool_2"]
        assert params["reason"] == "manual"
        assert json.loads(params["meta"]) == meta

    @pytest.mark.asyncio
    async def test_reap_by_addresses_meta_none_sets_param_none(
        self, reaper_dal: ReaperDataAccess, mock_db_core: Any
    ) -> None:
        """When meta is omitted, the SQL param is None (COALESCE preserves existing DB value)."""
        mock_db_core._execute_query_async.return_value = [{"pool_address": "pool_1"}]
        out = await reaper_dal.reap_by_addresses(
            ["pool_1"], reason="liquidity_threshold", meta=None
        )
        assert out == ["pool_1"]
        _query, params = mock_db_core._execute_query_async.call_args.args[:2]
        assert params["meta"] is None

    @pytest.mark.asyncio
    async def test_reap_by_addresses_propagates_query_error(
        self, reaper_dal: ReaperDataAccess, mock_db_core: Any
    ) -> None:
        """QueryError is re-raised unchanged."""
        mock_db_core._execute_query_async.side_effect = QueryError("db down")
        with pytest.raises(QueryError, match="db down"):
            await reaper_dal.reap_by_addresses(["pool_1"], reason="manual", meta=None)

    @pytest.mark.asyncio
    async def test_reap_by_addresses_wraps_unexpected_error(
        self, reaper_dal: ReaperDataAccess, mock_db_core: Any
    ) -> None:
        """Unexpected exceptions are wrapped into QueryError with context."""
        mock_db_core._execute_query_async.side_effect = RuntimeError("boom")
        with pytest.raises(QueryError, match="reap_by_addresses failed: boom"):
            await reaper_dal.reap_by_addresses(["pool_1"], reason="manual", meta=None)
