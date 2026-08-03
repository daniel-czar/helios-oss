# helios/monitoring/rpc_monitor.py
"""Monitoring and validation utilities for RPC pipeline data quality and consistency."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Deque, Dict, List, Optional, Tuple, Set, TYPE_CHECKING
from collections import deque

if TYPE_CHECKING:
    from helios.database.core import DbCore


@dataclass
class ValidationResult:
    check_name: str
    passed: bool
    message: str
    severity: str  # 'info'|'warning'|'error'|'critical'
    timestamp: datetime
    details: Optional[Dict[str, Any]] = None


@dataclass
class CollectionMetrics:
    period_start: datetime
    period_end: datetime
    pools_monitored: int
    snapshots_collected: int
    snapshots_successful: int
    avg_latency_ms: float
    error_rate: float
    credit_consumption: int


@dataclass
class DataQualityMetrics:
    completeness_rate: float
    consistency_rate: float
    timeliness_rate: float
    accuracy_checks_passed: int
    accuracy_checks_total: int


class ValidationRules:
    MIN_PRICE = Decimal("0.00000001")
    MAX_PRICE = Decimal("1000000000")
    MAX_PRICE_CHANGE_15S = Decimal("0.5")  # 50%

    MIN_TVL = Decimal("0")
    MAX_TVL = Decimal("1000000000")

    MAX_VOLUME_TO_TVL_RATIO = Decimal("2.0")

    MAX_SLOT_GAP = 50
    MIN_SLOT_ADVANCE = 1

    MAX_COLLECTION_DELAY_SECONDS = 2
    MAX_TIME_GAP_SECONDS = 30


class RPCMonitor:
    """Monitoring and validation utilities for the RPC pipeline.

    This module is designed to be best-effort: all methods should handle missing
    schema elements gracefully and avoid raising in production paths.
    """

    def __init__(
        self,
        core: Optional["DbCore"] = None,
        alerting_client: Optional[Any] = None,
        rules: Optional[ValidationRules] = None,
    ) -> None:
        self.core = core
        self.alert = alerting_client
        self.rules = rules or ValidationRules()

        self._metrics_buffer: Deque[CollectionMetrics] = deque(maxlen=100)
        self._alerts: List[str] = []

    # ------------------ Validation helpers ------------------
    async def validate_snapshot_data(
        self, snapshot: Dict[str, Any]
    ) -> List[ValidationResult]:
        now = datetime.now(timezone.utc)
        results: List[ValidationResult] = []

        price = self._get_decimal(snapshot, ["price", "token1_price_vs_token2"])
        tvl = self._get_decimal(snapshot, ["tvl_quote", "liquidity_usd"]) or Decimal(0)
        vol = self._get_decimal(
            snapshot, ["volume_quote_15s", "volume_24h"]
        ) or Decimal(0)
        base = self._get_decimal(
            snapshot, ["base_reserve", "base_reserves"]
        ) or Decimal(0)
        quote = self._get_decimal(
            snapshot, ["quote_reserve", "quote_reserves"]
        ) or Decimal(0)

        # Price bounds
        if price is not None:
            ok = self.rules.MIN_PRICE <= price <= self.rules.MAX_PRICE
            results.append(
                ValidationResult(
                    "price_bounds",
                    ok,
                    f"price={price}",
                    "error" if not ok else "info",
                    now,
                )
            )

        # TVL non-negative and within max
        ok = (tvl >= self.rules.MIN_TVL) and (tvl <= self.rules.MAX_TVL)
        results.append(
            ValidationResult(
                "tvl_bounds", ok, f"tvl={tvl}", "error" if not ok else "info", now
            )
        )

        # Reserves should be non-negative
        ok = base >= 0 and quote >= 0
        results.append(
            ValidationResult(
                "reserves_non_negative",
                ok,
                f"base={base}, quote={quote}",
                "error" if not ok else "info",
                now,
            )
        )

        # Volume sanity: <= TVL * ratio (best-effort)
        ok = (
            (vol <= (tvl * self.rules.MAX_VOLUME_TO_TVL_RATIO))
            if tvl > 0
            else (vol == 0)
        )
        results.append(
            ValidationResult(
                "volume_vs_tvl",
                ok,
                f"vol={vol}, tvl={tvl}",
                "warning" if not ok else "info",
                now,
            )
        )

        return results

    async def validate_batch_consistency(
        self, snapshots: List[Dict[str, Any]]
    ) -> List[ValidationResult]:
        now = datetime.now(timezone.utc)
        out: List[ValidationResult] = []
        seen: Set[Tuple[str, datetime]] = set()
        per_pool: Dict[str, List[Dict[str, Any]]] = {}

        # Dedup
        for s in snapshots:
            pid = self._get_pool_id(s)
            ts = self._get_timestamp(s)
            if pid and ts:
                key = (pid, ts)
                if key in seen:
                    out.append(
                        ValidationResult(
                            "duplicate_snapshot",
                            False,
                            f"duplicate {pid}@{ts}",
                            "warning",
                            now,
                        )
                    )
                else:
                    seen.add(key)
                    per_pool.setdefault(pid, []).append(s)

        # Per-pool checks: slot monotonicity and time gaps / price jumps
        for pid, arr in per_pool.items():
            arr.sort(
                key=lambda x: self._get_timestamp(x)
                or datetime.min.replace(tzinfo=timezone.utc)
            )
            prev_slot: Optional[int] = None
            prev_price: Optional[Decimal] = None
            prev_ts: Optional[datetime] = None
            for s in arr:
                slot = self._get_int(s, ["slot"])
                price = self._get_decimal(
                    s, ["price", "token1_price_vs_token2"]
                ) or Decimal(0)
                ts = self._get_timestamp(s) or now
                if (
                    prev_slot is not None
                    and slot is not None
                    and slot - prev_slot < self.rules.MIN_SLOT_ADVANCE
                ):
                    out.append(
                        ValidationResult(
                            "slot_monotonicity",
                            False,
                            f"non-advancing slot for {pid}",
                            "warning",
                            now,
                        )
                    )
                if prev_ts is not None:
                    gap = (ts - prev_ts).total_seconds()
                    if gap > self.rules.MAX_TIME_GAP_SECONDS:
                        out.append(
                            ValidationResult(
                                "time_gap",
                                False,
                                f"gap={gap}s for {pid}",
                                "warning",
                                now,
                            )
                        )
                if prev_price is not None and prev_price > 0:
                    change = abs(price - prev_price) / prev_price
                    if change > self.rules.MAX_PRICE_CHANGE_15S:
                        out.append(
                            ValidationResult(
                                "price_jump",
                                False,
                                f"{pid} price Δ={change:.2%}",
                                "warning",
                                now,
                            )
                        )
                prev_slot, prev_price, prev_ts = slot, price, ts

        return out

    async def compare_with_reference(
        self, pool_id: str, snapshot: Dict[str, Any], window_seconds: int = 60
    ) -> ValidationResult:
        now = datetime.now(timezone.utc)
        if not self.core:
            return ValidationResult(
                "compare_reference", False, "DbCore not available", "warning", now
            )
        ts = self._get_timestamp(snapshot)
        if not ts:
            return ValidationResult(
                "compare_reference", False, "snapshot has no timestamp", "warning", now
            )
        price = self._get_decimal(
            snapshot, ["price", "token1_price_vs_token2"]
        ) or Decimal(0)
        tvl = self._get_decimal(snapshot, ["tvl_quote", "liquidity_usd"]) or Decimal(0)

        try:
            row = self.core._execute_query(
                """
                SELECT token1_price_vs_token2 AS price, liquidity_usd AS tvl
                FROM pool_timeseries
                WHERE pool_address=%s AND collection_method='solscan' AND timestamp BETWEEN %s AND %s
                ORDER BY ABS(EXTRACT(EPOCH FROM (timestamp - %s))) ASC
                LIMIT 1
                """,
                (
                    pool_id,
                    ts - timedelta(seconds=window_seconds),
                    ts + timedelta(seconds=window_seconds),
                    ts,
                ),
                fetch="one",
            )
        except Exception:
            row = None

        if not row:
            return ValidationResult(
                "compare_reference", True, "no reference found", "info", now
            )

        ref_price = Decimal(str(row.get("price") or 0))
        ref_tvl = Decimal(str(row.get("tvl") or 0))
        dev_p = abs(price - ref_price) / ref_price if ref_price > 0 else Decimal(0)
        dev_t = abs(tvl - ref_tvl) / ref_tvl if ref_tvl > 0 else Decimal(0)
        ok = (dev_p <= Decimal("0.01")) and (dev_t <= Decimal("0.02"))
        return ValidationResult(
            "compare_reference",
            ok,
            f"priceΔ={dev_p:.2%}, tvlΔ={dev_t:.2%}",
            "warning" if not ok else "info",
            now,
        )

    async def track_collection_metrics(
        self,
        period_start: datetime,
        period_end: datetime,
        pools_monitored: int,
        snapshots_collected: int,
        snapshots_successful: int,
        avg_latency_ms: float,
        error_rate: float,
        credit_consumption: int,
    ) -> CollectionMetrics:
        cm = CollectionMetrics(
            period_start,
            period_end,
            pools_monitored,
            snapshots_collected,
            snapshots_successful,
            avg_latency_ms,
            error_rate,
            credit_consumption,
        )
        self._metrics_buffer.append(cm)
        return cm

    async def evaluate_data_quality(
        self, lookback_minutes: int = 60
    ) -> DataQualityMetrics:
        if not self.core:
            return DataQualityMetrics(1.0, 1.0, 1.0, 0, 0)
        end = datetime.now(timezone.utc)
        start = end - timedelta(minutes=lookback_minutes)
        try:
            rows = self.core._execute_query(
                """
                SELECT pool_address, COUNT(*) AS cnt
                FROM pool_timeseries
                WHERE timestamp BETWEEN %s AND %s AND (collection_method IS NULL OR collection_method='rpc')
                GROUP BY pool_address
                """,
                (start, end),
                fetch="all",
            )
        except Exception:
            rows = []
        pools = len(rows)
        total = sum(int(r.get("cnt") or 0) for r in rows)
        expected = pools * max(1, int((lookback_minutes * 60) / 15))
        completeness = float(total / expected) if expected > 0 else 1.0
        # For now treat consistency/timeliness optimistically; detailed checks available via batch validation
        return DataQualityMetrics(
            completeness_rate=min(1.0, completeness),
            consistency_rate=1.0,
            timeliness_rate=1.0,
            accuracy_checks_passed=0,
            accuracy_checks_total=0,
        )

    async def check_alert_conditions(self, metrics: CollectionMetrics) -> List[str]:
        alerts: List[str] = []
        if metrics.snapshots_successful / max(1, metrics.snapshots_collected) < 0.95:
            alerts.append("low_success_rate")
        if metrics.avg_latency_ms > 10000:
            alerts.append("high_latency")
        if metrics.credit_consumption > 80_000:  # depends on plan; placeholder
            alerts.append("high_credit_usage")
        self._alerts.extend(alerts)
        return alerts

    async def generate_health_report(self) -> Dict[str, Any]:
        latest = self._metrics_buffer[-1] if self._metrics_buffer else None
        quality = await self.evaluate_data_quality(lookback_minutes=60)
        return {
            "latest_metrics": latest,
            "quality": quality,
            "alerts": list(self._alerts),
        }

    # ------------------ Query helpers ------------------
    async def query_missing_snapshots(
        self, start_time: datetime, end_time: datetime
    ) -> List[Tuple[str, datetime, float]]:
        """Find gaps > MAX_TIME_GAP_SECONDS between sequential snapshots per pool in range."""
        if not self.core:
            return []
        try:
            rows = self.core._execute_query(
                """
                WITH ordered AS (
                  SELECT pool_address, timestamp,
                         LAG(timestamp) OVER (PARTITION BY pool_address ORDER BY timestamp) AS prev_ts
                  FROM pool_timeseries
                  WHERE timestamp BETWEEN %s AND %s AND (collection_method IS NULL OR collection_method='rpc')
                )
                SELECT pool_address, timestamp, EXTRACT(EPOCH FROM (timestamp - prev_ts)) AS gap
                FROM ordered
                WHERE prev_ts IS NOT NULL AND EXTRACT(EPOCH FROM (timestamp - prev_ts)) > %s
                ORDER BY gap DESC
                """,
                (start_time, end_time, float(self.rules.MAX_TIME_GAP_SECONDS)),
                fetch="all",
            )
        except Exception:
            rows = []
        return [
            (r.get("pool_address"), r.get("timestamp"), float(r.get("gap") or 0.0))
            for r in rows
        ]

    async def query_data_anomalies(
        self, lookback_hours: int = 1
    ) -> List[Dict[str, Any]]:
        if not self.core:
            return []
        end = datetime.now(timezone.utc)
        start = end - timedelta(hours=lookback_hours)
        anomalies: List[Dict[str, Any]] = []
        # Extreme price movements (>50%) between consecutive rows
        try:
            rows = self.core._execute_query(
                """
                WITH ordered AS (
                  SELECT pool_address, timestamp, token1_price_vs_token2 AS price,
                         LAG(token1_price_vs_token2) OVER (PARTITION BY pool_address ORDER BY timestamp) AS prev_price
                  FROM pool_timeseries
                  WHERE timestamp BETWEEN %s AND %s AND token1_price_vs_token2 IS NOT NULL
                )
                SELECT pool_address, timestamp, price, prev_price
                FROM ordered
                WHERE prev_price IS NOT NULL AND ABS(price - prev_price)/NULLIF(prev_price,0) > 0.5
                ORDER BY timestamp DESC
                """,
                (start, end),
                fetch="all",
            )
            for r in rows or []:
                anomalies.append({"type": "price_jump", **r})
        except Exception:
            pass
        # Negative values or zero TVL with transactions
        try:
            rows = self.core._execute_query(
                """
                SELECT pool_address, timestamp, liquidity_usd, transaction_count_24h
                FROM pool_timeseries
                WHERE timestamp BETWEEN %s AND %s AND (liquidity_usd < 0 OR token1_price_vs_token2 < 0 OR token2_price_vs_token1 < 0
                     OR (liquidity_usd = 0 AND COALESCE(transaction_count_24h,0) > 0))
                ORDER BY timestamp DESC
                """,
                (start, end),
                fetch="all",
            )
            for r in rows or []:
                anomalies.append({"type": "neg_or_zero_tvl_with_trades", **r})
        except Exception:
            pass
        return anomalies

    async def query_collection_performance(
        self, lookback_hours: int = 24
    ) -> Dict[str, Any]:
        if not self.core:
            return {}
        end = datetime.now(timezone.utc)
        start = end - timedelta(hours=lookback_hours)
        try:
            rows = self.core._execute_query(
                """
                SELECT date_trunc('hour', timestamp) AS hour, COUNT(*) AS snapshots
                FROM pool_timeseries
                WHERE timestamp BETWEEN %s AND %s AND (collection_method IS NULL OR collection_method='rpc')
                GROUP BY 1 ORDER BY 1 DESC
                """,
                (start, end),
                fetch="all",
            )
        except Exception:
            rows = []
        return {"by_hour": rows}

    # ------------------ utilities ------------------
    def _get_decimal(self, d: Dict[str, Any], keys: List[str]) -> Optional[Decimal]:
        for k in keys:
            if k in d and d[k] is not None:
                try:
                    return Decimal(str(d[k]))
                except Exception:
                    continue
        return None

    def _get_int(self, d: Dict[str, Any], keys: List[str]) -> Optional[int]:
        for k in keys:
            if k in d and d[k] is not None:
                try:
                    return int(d[k])
                except Exception:
                    continue
        return None

    def _get_timestamp(self, d: Dict[str, Any]) -> Optional[datetime]:
        v = d.get("timestamp")
        if isinstance(v, datetime):
            return v
        return None

    def _get_pool_id(self, d: Dict[str, Any]) -> Optional[str]:
        return d.get("pool_id") or d.get("pool_address")
