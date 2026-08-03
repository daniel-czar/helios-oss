"""
Modern unit tests for `helios.monitoring.rpc_monitor`.

These tests validate best-effort data-quality checks and query helpers without
touching a real DB. DB access is mocked at the DbCore boundary via `_execute_query`.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest

from helios.monitoring.rpc_monitor import CollectionMetrics, RPCMonitor


class _StubCore:
    def __init__(
        self,
        rows_by_predicate: list[
            tuple[str, list[dict[str, Any]] | dict[str, Any] | None]
        ],
    ) -> None:
        self._rows_by_predicate = rows_by_predicate
        self.calls: list[tuple[str, tuple[Any, ...] | None, str | None]] = []

    def _execute_query(
        self,
        sql: str,
        params: tuple[Any, ...] | None = None,
        *,
        fetch: str | None = None,
    ) -> Any:
        self.calls.append((sql, params, fetch))
        for needle, rows in self._rows_by_predicate:
            if needle in sql:
                return rows
        return []


def _mk_snapshot(
    *,
    pool_id: str = "P",
    ts: datetime | None = None,
    slot: int | None = 1,
    price: Decimal | None = Decimal("1.0"),
    tvl: Decimal | None = Decimal("100"),
    vol: Decimal | None = Decimal("10"),
    base: Decimal | None = Decimal("50"),
    quote: Decimal | None = Decimal("50"),
) -> dict[str, Any]:
    return {
        "pool_address": pool_id,
        "pool_id": pool_id,
        "timestamp": ts,
        "slot": slot,
        "token1_price_vs_token2": price,
        "liquidity_usd": tvl,
        "volume_24h": vol,
        "base_reserve": base,
        "quote_reserve": quote,
    }


class TestRPCMonitorValidateSnapshot:
    @pytest.mark.asyncio
    async def test_validate_snapshot_data_missing_fields_defaults_and_no_raise(
        self,
    ) -> None:
        """Missing optional fields default to safe values and do not raise."""
        monitor = RPCMonitor(core=None)
        snapshot: dict[str, Any] = {
            "pool_address": "P",
            "timestamp": datetime(2025, 1, 1, tzinfo=timezone.utc),
        }
        results = await monitor.validate_snapshot_data(snapshot)

        names = {r.check_name for r in results}
        assert "price_bounds" not in names  # no price => no bounds check emitted
        assert {"tvl_bounds", "reserves_non_negative", "volume_vs_tvl"}.issubset(names)

    @pytest.mark.asyncio
    async def test_validate_snapshot_data_price_out_of_bounds_marks_error(self) -> None:
        """Price outside MIN/MAX yields an error-severity failed check."""
        monitor = RPCMonitor(core=None)
        snapshot = _mk_snapshot(
            ts=datetime(2025, 1, 1, tzinfo=timezone.utc), price=Decimal("-1")
        )
        results = await monitor.validate_snapshot_data(snapshot)
        price_check = next(r for r in results if r.check_name == "price_bounds")
        assert price_check.passed is False
        assert price_check.severity == "error"

    @pytest.mark.asyncio
    async def test_validate_snapshot_data_volume_vs_tvl_violation_warning(self) -> None:
        """Volume greater than TVL * ratio yields a warning-severity failed check."""
        monitor = RPCMonitor(core=None)
        snapshot = _mk_snapshot(
            ts=datetime(2025, 1, 1, tzinfo=timezone.utc),
            tvl=Decimal("100"),
            vol=Decimal("1000"),
        )
        results = await monitor.validate_snapshot_data(snapshot)
        vol_check = next(r for r in results if r.check_name == "volume_vs_tvl")
        assert vol_check.passed is False
        assert vol_check.severity == "warning"


class TestRPCMonitorValidateBatchConsistency:
    @pytest.mark.asyncio
    async def test_validate_batch_consistency_flags_duplicate_slot_gap_and_jump(
        self,
    ) -> None:
        """Detects duplicate timestamps, non-advancing slots, time gaps, and price jumps."""
        monitor = RPCMonitor(core=None)
        t0 = datetime(2025, 1, 1, tzinfo=timezone.utc)
        snapshots = [
            _mk_snapshot(pool_id="P", ts=t0, slot=10, price=Decimal("1.0")),
            _mk_snapshot(
                pool_id="P", ts=t0, slot=10, price=Decimal("1.0")
            ),  # duplicate (same pid+ts)
            _mk_snapshot(
                pool_id="P",
                ts=t0 + timedelta(seconds=40),
                slot=10,
                price=Decimal("2.0"),
            ),  # time gap + price jump + non-advancing slot
        ]
        results = await monitor.validate_batch_consistency(snapshots)
        names = {r.check_name for r in results}
        assert {
            "duplicate_snapshot",
            "slot_monotonicity",
            "time_gap",
            "price_jump",
        }.issubset(names)

    @pytest.mark.asyncio
    async def test_validate_batch_consistency_clean_series_yields_no_findings(
        self,
    ) -> None:
        """A clean monotonic series at <= MAX_TIME_GAP_SECONDS yields no findings."""
        monitor = RPCMonitor(core=None)
        t0 = datetime(2025, 1, 1, tzinfo=timezone.utc)
        snapshots = [
            _mk_snapshot(
                pool_id="P",
                ts=t0 + timedelta(seconds=30 * i),
                slot=100 + i,
                price=Decimal("1.00"),
            )
            for i in range(20)
        ]
        results = await monitor.validate_batch_consistency(snapshots)
        assert results == []


class TestRPCMonitorCompareAndQuality:
    @pytest.mark.asyncio
    async def test_compare_with_reference_no_core_returns_warning(self) -> None:
        """When DbCore is absent, comparison returns a warning (best-effort behavior)."""
        monitor = RPCMonitor(core=None)
        snapshot = _mk_snapshot(ts=datetime(2025, 1, 1, tzinfo=timezone.utc))
        res = await monitor.compare_with_reference("P", snapshot)
        assert res.check_name == "compare_reference"
        assert res.passed is False
        assert res.severity == "warning"

    @pytest.mark.asyncio
    async def test_compare_with_reference_missing_timestamp_returns_warning(
        self,
    ) -> None:
        """Missing timestamp yields a warning and does not query DB."""
        core = _StubCore([])
        monitor = RPCMonitor(core=core)
        snapshot = _mk_snapshot(ts=None)
        res = await monitor.compare_with_reference("P", snapshot)
        assert res.passed is False
        assert res.severity == "warning"
        assert core.calls == []

    @pytest.mark.asyncio
    async def test_compare_with_reference_no_row_is_info_passed(self) -> None:
        """No reference row is treated as a successful informational outcome."""
        core = _StubCore([("FROM pool_timeseries", None)])
        monitor = RPCMonitor(core=core)
        snapshot = _mk_snapshot(ts=datetime(2025, 1, 1, tzinfo=timezone.utc))
        res = await monitor.compare_with_reference("P", snapshot)
        assert res.passed is True
        assert res.severity == "info"

    @pytest.mark.asyncio
    async def test_compare_with_reference_large_deviation_warns(self) -> None:
        """Deviation above thresholds yields a warning-severity failed check."""
        core = _StubCore([("FROM pool_timeseries", {"price": 10, "tvl": 10})])
        monitor = RPCMonitor(core=core)
        snapshot = _mk_snapshot(
            ts=datetime(2025, 1, 1, tzinfo=timezone.utc),
            price=Decimal("1"),
            tvl=Decimal("100"),
        )
        res = await monitor.compare_with_reference("P", snapshot)
        assert res.passed is False
        assert res.severity == "warning"

    @pytest.mark.asyncio
    async def test_evaluate_data_quality_no_core_returns_ones(self) -> None:
        """Without DbCore, quality metrics default to optimistic ones."""
        monitor = RPCMonitor(core=None)
        dq = await monitor.evaluate_data_quality(lookback_minutes=5)
        assert dq.completeness_rate == 1.0
        assert dq.consistency_rate == 1.0
        assert dq.timeliness_rate == 1.0

    @pytest.mark.asyncio
    async def test_evaluate_data_quality_caps_completeness_at_one(self) -> None:
        """Completeness is capped at 1.0 even when observed count exceeds expected."""
        core = _StubCore(
            [
                (
                    "GROUP BY pool_address",
                    [
                        {"pool_address": "A", "cnt": 100},
                        {"pool_address": "B", "cnt": 100},
                    ],
                )
            ]
        )
        monitor = RPCMonitor(core=core)
        dq = await monitor.evaluate_data_quality(lookback_minutes=5)
        assert dq.completeness_rate == 1.0

    @pytest.mark.asyncio
    async def test_generate_health_report_includes_latest_metrics_and_quality(
        self,
    ) -> None:
        """Health report includes latest metrics, quality, and accumulated alerts list."""
        monitor = RPCMonitor(core=None)
        t0 = datetime(2025, 1, 1, tzinfo=timezone.utc)
        await monitor.track_collection_metrics(
            t0 - timedelta(seconds=15),
            t0,
            pools_monitored=1,
            snapshots_collected=100,
            snapshots_successful=100,
            avg_latency_ms=10.0,
            error_rate=0.0,
            credit_consumption=1,
        )
        report = await monitor.generate_health_report()
        assert report["latest_metrics"] is not None
        assert report["quality"] is not None
        assert isinstance(report["alerts"], list)


class TestRPCMonitorAlertsAndQueries:
    @pytest.mark.asyncio
    async def test_check_alert_conditions_thresholds(self) -> None:
        """Alert conditions trigger expected alert codes."""
        monitor = RPCMonitor(core=None)
        t0 = datetime(2025, 1, 1, tzinfo=timezone.utc)
        metrics = CollectionMetrics(
            period_start=t0 - timedelta(seconds=15),
            period_end=t0,
            pools_monitored=1,
            snapshots_collected=100,
            snapshots_successful=90,
            avg_latency_ms=20_000.0,
            error_rate=0.1,
            credit_consumption=100_000,
        )
        alerts = await monitor.check_alert_conditions(metrics)
        assert set(alerts) == {"low_success_rate", "high_latency", "high_credit_usage"}

    @pytest.mark.asyncio
    async def test_query_helpers_no_core_return_empty(self) -> None:
        """Query helpers return empty values when core is unavailable."""
        monitor = RPCMonitor(core=None)
        t0 = datetime(2025, 1, 1, tzinfo=timezone.utc)
        assert await monitor.query_missing_snapshots(t0, t0) == []
        assert await monitor.query_data_anomalies(lookback_hours=1) == []
        assert await monitor.query_collection_performance(lookback_hours=1) == {}

    @pytest.mark.asyncio
    async def test_query_missing_snapshots_shapes_results(self) -> None:
        """Missing snapshot query returns list of (pool, ts, gap_seconds)."""
        t0 = datetime(2025, 1, 1, tzinfo=timezone.utc)
        core = _StubCore(
            [
                (
                    "WITH ordered AS",
                    [{"pool_address": "PZ", "timestamp": t0, "gap": 45.0}],
                )
            ]
        )
        monitor = RPCMonitor(core=core)
        out = await monitor.query_missing_snapshots(t0 - timedelta(hours=1), t0)
        assert out == [("PZ", t0, 45.0)]

    @pytest.mark.asyncio
    async def test_query_data_anomalies_combines_price_jumps_and_bad_tvl(self) -> None:
        """Anomalies include both price jump and negative/zero TVL-with-trades results."""
        t0 = datetime(2025, 1, 1, tzinfo=timezone.utc)
        core = _StubCore(
            [
                (
                    "ABS(price - prev_price)",
                    [
                        {
                            "pool_address": "P1",
                            "timestamp": t0,
                            "price": 2,
                            "prev_price": 1,
                        }
                    ],
                ),
                (
                    "liquidity_usd < 0",
                    [
                        {
                            "pool_address": "P2",
                            "timestamp": t0,
                            "liquidity_usd": 0,
                            "transaction_count_24h": 10,
                        }
                    ],
                ),
            ]
        )
        monitor = RPCMonitor(core=core)
        anomalies = await monitor.query_data_anomalies(lookback_hours=1)
        types = {a.get("type") for a in anomalies}
        assert {"price_jump", "neg_or_zero_tvl_with_trades"}.issubset(types)

    @pytest.mark.asyncio
    async def test_query_collection_performance_returns_by_hour(self) -> None:
        """Collection performance returns a dict with a 'by_hour' entry."""
        t0 = datetime(2025, 1, 1, tzinfo=timezone.utc)
        core = _StubCore(
            [("GROUP BY 1 ORDER BY 1 DESC", [{"hour": t0, "snapshots": 42}])]
        )
        monitor = RPCMonitor(core=core)
        perf = await monitor.query_collection_performance(lookback_hours=1)
        assert perf["by_hour"][0]["snapshots"] == 42
