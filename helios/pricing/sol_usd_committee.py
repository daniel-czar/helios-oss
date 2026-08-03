"""Shared SOL/USD committee-oracle aggregation helpers."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

from helios.constants import (
    METEORA_DAMM_V2_PROGRAM_DEFAULT,
    ORACLE_COMMITTEE_POOLS,
    ORCA_WHIRLPOOL_PROGRAM_DEFAULT,
    RAYDIUM_CLMM_PROGRAM_DEFAULT,
    RAYDIUM_V4_PROGRAM_DEFAULT,
    USDC_MINT_ADDRESS,
    USD1_MINT_ADDRESS,
    WS1_DIRECT_USD_MINT_ADDRESSES,
    WSOL_MINT_ADDRESS,
)


CONF_HIGH = "HIGH"
CONF_MEDIUM = "MEDIUM"
CONF_LOW = "LOW"
CONF_NONE = "NONE"
MAX_ORACLE_FUTURE_TIMESTAMP_SKEW_SECONDS = 5


@dataclass(frozen=True)
class CommitteePoolExpectation:
    """Expected stable committee metadata for one runtime oracle pool."""

    pool_address: str
    program_id: str
    token1_address: str
    token2_address: str


ORACLE_COMMITTEE_POOL_EXPECTATIONS: tuple[CommitteePoolExpectation, ...] = (
    CommitteePoolExpectation(
        pool_address=ORACLE_COMMITTEE_POOLS[0],
        program_id=RAYDIUM_V4_PROGRAM_DEFAULT,
        token1_address=WSOL_MINT_ADDRESS,
        token2_address=USDC_MINT_ADDRESS,
    ),
    CommitteePoolExpectation(
        pool_address=ORACLE_COMMITTEE_POOLS[1],
        program_id=RAYDIUM_CLMM_PROGRAM_DEFAULT,
        token1_address=WSOL_MINT_ADDRESS,
        token2_address=USDC_MINT_ADDRESS,
    ),
    CommitteePoolExpectation(
        pool_address=ORACLE_COMMITTEE_POOLS[2],
        program_id=METEORA_DAMM_V2_PROGRAM_DEFAULT,
        token1_address=WSOL_MINT_ADDRESS,
        token2_address=USDC_MINT_ADDRESS,
    ),
    CommitteePoolExpectation(
        pool_address=ORACLE_COMMITTEE_POOLS[3],
        program_id=ORCA_WHIRLPOOL_PROGRAM_DEFAULT,
        token1_address=WSOL_MINT_ADDRESS,
        token2_address=USDC_MINT_ADDRESS,
    ),
    CommitteePoolExpectation(
        pool_address=ORACLE_COMMITTEE_POOLS[4],
        program_id=RAYDIUM_CLMM_PROGRAM_DEFAULT,
        token1_address=WSOL_MINT_ADDRESS,
        token2_address=USD1_MINT_ADDRESS,
    ),
)
ORACLE_COMMITTEE_EXPECTATION_BY_POOL: dict[str, CommitteePoolExpectation] = {
    expectation.pool_address: expectation
    for expectation in ORACLE_COMMITTEE_POOL_EXPECTATIONS
}


@dataclass(frozen=True)
class SolUsdCommitteeSnapshot:
    """One persisted or in-memory committee snapshot candidate."""

    pool_address: str
    token1_address: str
    token2_address: str
    token1_price_vs_token2: Decimal | None
    timestamp: datetime | None


@dataclass(frozen=True)
class OracleResult:
    """Structured SOL/USD committee result."""

    price: Decimal | None
    confidence: str
    timestamp: datetime
    pools_used: list[str]
    pools_excluded: dict[str, str]
    freshness_anchor_timestamp: datetime | None = None


@dataclass(frozen=True)
class _PoolCandidate:
    """One normalized SOL/USD candidate ready for aggregation."""

    address: str
    price: Decimal
    timestamp: datetime


def _normalize_timestamp(timestamp: datetime) -> datetime:
    """Return a timezone-aware UTC timestamp."""
    if timestamp.tzinfo is None:
        return timestamp.replace(tzinfo=timezone.utc)
    return timestamp


def extract_sol_direct_usd_price(
    *,
    token1_address: str,
    token2_address: str,
    token1_price_vs_token2: Decimal,
) -> tuple[Decimal | None, str]:
    """Return SOL/USD and the matching exclusion reason when unsupported."""
    if (
        token1_address == WSOL_MINT_ADDRESS
        and token2_address in WS1_DIRECT_USD_MINT_ADDRESSES
    ):
        if token1_price_vs_token2 <= 0:
            return None, "missing_price"
        return token1_price_vs_token2, "missing_price"
    if (
        token2_address == WSOL_MINT_ADDRESS
        and token1_address in WS1_DIRECT_USD_MINT_ADDRESSES
    ):
        if token1_price_vs_token2 > 0:
            return Decimal(1) / token1_price_vs_token2, "missing_price"
        return None, "missing_price"
    return None, "unsupported_pair"


def _aggregate_candidates(
    candidates: list[_PoolCandidate],
    pools_excluded: dict[str, str],
    cycle_ts: datetime,
    *,
    max_outlier_dev: Decimal,
    max_pair_dev: Decimal,
) -> OracleResult:
    if not candidates:
        return OracleResult(
            price=None,
            confidence=CONF_NONE,
            timestamp=cycle_ts,
            pools_used=[],
            pools_excluded=pools_excluded,
            freshness_anchor_timestamp=None,
        )

    if len(candidates) == 1:
        candidate = candidates[0]
        return OracleResult(
            price=candidate.price,
            confidence=CONF_LOW,
            timestamp=candidate.timestamp,
            pools_used=[candidate.address],
            pools_excluded=pools_excluded,
            freshness_anchor_timestamp=candidate.timestamp,
        )

    if len(candidates) == 2:
        first, second = candidates
        min_price = first.price if first.price <= second.price else second.price
        if min_price <= 0:
            return OracleResult(
                price=None,
                confidence=CONF_NONE,
                timestamp=cycle_ts,
                pools_used=[],
                pools_excluded=pools_excluded,
                freshness_anchor_timestamp=None,
            )
        deviation = (first.price - second.price).copy_abs() / min_price
        if deviation <= max_pair_dev:
            timestamp = (
                first.timestamp
                if first.timestamp >= second.timestamp
                else second.timestamp
            )
            return OracleResult(
                price=(first.price + second.price) / Decimal(2),
                confidence=CONF_MEDIUM,
                timestamp=timestamp,
                pools_used=[first.address, second.address],
                pools_excluded=pools_excluded,
                freshness_anchor_timestamp=min(first.timestamp, second.timestamp),
            )
        return OracleResult(
            price=None,
            confidence=CONF_NONE,
            timestamp=cycle_ts,
            pools_used=[],
            pools_excluded=pools_excluded,
            freshness_anchor_timestamp=None,
        )

    sorted_candidates = sorted(candidates, key=lambda candidate: candidate.price)
    median_price = sorted_candidates[len(sorted_candidates) // 2].price
    if median_price <= 0:
        return OracleResult(
            price=None,
            confidence=CONF_NONE,
            timestamp=cycle_ts,
            pools_used=[],
            pools_excluded=pools_excluded,
            freshness_anchor_timestamp=None,
        )

    low = sorted_candidates[0]
    high = sorted_candidates[-1]
    dev_low = (low.price - median_price).copy_abs() / median_price
    dev_high = (high.price - median_price).copy_abs() / median_price
    max_dev = dev_low if dev_low >= dev_high else dev_high

    if max_dev <= max_outlier_dev:
        return OracleResult(
            price=median_price,
            confidence=CONF_HIGH,
            timestamp=max(candidate.timestamp for candidate in sorted_candidates),
            pools_used=[candidate.address for candidate in sorted_candidates],
            pools_excluded=pools_excluded,
            freshness_anchor_timestamp=min(
                candidate.timestamp for candidate in sorted_candidates
            ),
        )

    worst = low if dev_low >= dev_high else high
    remaining = [
        candidate
        for candidate in sorted_candidates
        if candidate.address != worst.address
    ]
    return _aggregate_candidates(
        remaining,
        pools_excluded,
        cycle_ts,
        max_outlier_dev=max_outlier_dev,
        max_pair_dev=max_pair_dev,
    )


def compute_sol_usd_oracle(
    snapshots: list[SolUsdCommitteeSnapshot],
    cycle_ts: datetime,
    *,
    freshness_seconds: int,
    max_outlier_dev: Decimal,
    max_pair_dev: Decimal,
) -> OracleResult:
    """Compute SOL/USD from normalized committee snapshots."""
    normalized_cycle_ts = _normalize_timestamp(cycle_ts)
    pools_excluded: dict[str, str] = {}
    candidates: list[_PoolCandidate] = []

    for snapshot in snapshots:
        timestamp = snapshot.timestamp
        if not isinstance(timestamp, datetime):
            pools_excluded.setdefault(snapshot.pool_address, "missing_timestamp")
            continue
        normalized_timestamp = _normalize_timestamp(timestamp)
        age_seconds = (normalized_cycle_ts - normalized_timestamp).total_seconds()
        if age_seconds < -MAX_ORACLE_FUTURE_TIMESTAMP_SKEW_SECONDS:
            pools_excluded.setdefault(snapshot.pool_address, "future_timestamp")
            continue
        if age_seconds > max(0, freshness_seconds):
            pools_excluded.setdefault(snapshot.pool_address, "stale")
            continue

        price = snapshot.token1_price_vs_token2
        if not isinstance(price, Decimal):
            pools_excluded.setdefault(snapshot.pool_address, "missing_price")
            continue
        if not price.is_finite():
            pools_excluded.setdefault(snapshot.pool_address, "missing_price")
            continue

        sol_usd_price, exclusion_reason = extract_sol_direct_usd_price(
            token1_address=snapshot.token1_address,
            token2_address=snapshot.token2_address,
            token1_price_vs_token2=price,
        )
        if sol_usd_price is None:
            pools_excluded.setdefault(snapshot.pool_address, exclusion_reason)
            continue

        candidates.append(
            _PoolCandidate(
                address=snapshot.pool_address,
                price=sol_usd_price,
                timestamp=normalized_timestamp,
            )
        )

    return _aggregate_candidates(
        candidates,
        pools_excluded,
        normalized_cycle_ts,
        max_outlier_dev=max_outlier_dev,
        max_pair_dev=max_pair_dev,
    )
