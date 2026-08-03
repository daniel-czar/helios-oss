from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from helios.constants import (
    ORACLE_COMMITTEE_POOLS,
    USD1_MINT_ADDRESS,
    USDC_MINT_ADDRESS,
    WSOL_MINT_ADDRESS,
)
from helios.orchestrator.pipeline.interfaces import CycleContext, PoolRecord
from helios.orchestrator.pipeline.stages.multi_pool_oracle_stage import (
    MultiPoolOracleStage,
    OracleResult,
)
from helios.pricing.sol_usd_committee import (
    SolUsdCommitteeSnapshot,
    compute_sol_usd_oracle,
)


def _config(**overrides):
    base = dict(
        ORACLE_POOL_FRESHNESS_SECONDS=60,
        MAX_ORACLE_OUTLIER_DEVIATION=0.025,
        MAX_ORACLE_POOL_DEVIATION=0.04,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def _committee(now: datetime):
    # Five pools matching the live multi-protocol committee, including one
    # chosen WSOL/USD1 lane.
    p1 = PoolRecord(
        pool_address="P1",
        program_id="675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8",  # Raydium V4
        token1_address=WSOL_MINT_ADDRESS,
        token1_account="a1",
        token2_address=USDC_MINT_ADDRESS,
        token2_account="b1",
        status="ACTIVE",
        is_reference_pool=True,
    )
    p2 = PoolRecord(
        pool_address="P2",
        program_id="CAMMCzo5YL8w4VFF8KVHrK22GGUsp5VTaW7grrKgrWqK",  # Raydium CLMM
        token1_address=WSOL_MINT_ADDRESS,
        token1_account="a2",
        token2_address=USDC_MINT_ADDRESS,
        token2_account="b2",
        status="ACTIVE",
        is_reference_pool=True,
    )
    p3 = PoolRecord(
        pool_address="P3",
        program_id="LBUZKhRxPF3XUpBCjp4YzTKgLccjZhTSDM9YuVaPwxo",  # Meteora DAMM v2
        token1_address=WSOL_MINT_ADDRESS,
        token1_account="a3",
        token2_address=USDC_MINT_ADDRESS,
        token2_account="b3",
        status="ACTIVE",
        is_reference_pool=True,
    )
    p4 = PoolRecord(
        pool_address="P4",
        program_id="whirLbMiicVdio4qvUfM5KAg6Ct8VwpYzGff3uctyCc",  # Orca Whirlpool
        token1_address=WSOL_MINT_ADDRESS,
        token1_account="a4",
        token2_address=USDC_MINT_ADDRESS,
        token2_account="b4",
        status="ACTIVE",
        is_reference_pool=True,
    )
    p5 = PoolRecord(
        pool_address="P5",
        program_id="CAMMCzo5YL8w4VFF8KVHrK22GGUsp5VTaW7grrKgrWqK",  # Raydium CLMM
        token1_address=WSOL_MINT_ADDRESS,
        token1_account="a5",
        token2_address=USD1_MINT_ADDRESS,
        token2_account="b5",
        status="ACTIVE",
        is_reference_pool=True,
    )
    return [p1, p2, p3, p4, p5]


def _ctx_with_snapshots(now: datetime, snapshots):
    return CycleContext(
        cycle_index=0,
        slot_time=now,
        snapshots=snapshots,
    )


def test_five_pools_consistent_high_confidence():
    """AC-1: 5 fresh pools within deviation → HIGH confidence, median price."""
    now = datetime.now(timezone.utc)
    committee = _committee(now)
    config = _config()
    stage = MultiPoolOracleStage(oracle=None, committee_pools=committee, config=config)

    snaps = [
        {
            "pool_address": "P1",
            "timestamp": now,
            "token1_price_vs_token2": Decimal("100.0"),
        },
        {
            "pool_address": "P2",
            "timestamp": now,
            "token1_price_vs_token2": Decimal("101.0"),
        },
        {
            "pool_address": "P3",
            "timestamp": now,
            "token1_price_vs_token2": Decimal("99.0"),
        },
        {
            "pool_address": "P4",
            "timestamp": now,
            "token1_price_vs_token2": Decimal("100.5"),
        },
        {
            "pool_address": "P5",
            "timestamp": now,
            "token1_price_vs_token2": Decimal("100.2"),
        },
    ]
    ctx = _ctx_with_snapshots(now, snaps)

    result: OracleResult = stage._compute_oracle(ctx)
    # Median of [99.0, 100.0, 100.2, 100.5, 101.0] = 100.2
    assert result.price == Decimal("100.2")
    assert result.confidence == "HIGH"
    assert set(result.pools_used) == {"P1", "P2", "P3", "P4", "P5"}


def test_shared_helper_matches_stage_oracle_math():
    """Trading and pipeline use identical committee aggregation semantics."""
    now = datetime.now(timezone.utc)
    committee = _committee(now)
    config = _config()
    stage = MultiPoolOracleStage(oracle=None, committee_pools=committee, config=config)

    snaps = [
        {
            "pool_address": "P1",
            "timestamp": now,
            "token1_price_vs_token2": Decimal("100.0"),
        },
        {
            "pool_address": "P2",
            "timestamp": now,
            "token1_price_vs_token2": Decimal("101.0"),
        },
        {
            "pool_address": "P3",
            "timestamp": now,
            "token1_price_vs_token2": Decimal("99.0"),
        },
        {
            "pool_address": "P4",
            "timestamp": now,
            "token1_price_vs_token2": Decimal("100.5"),
        },
        {
            "pool_address": "P5",
            "timestamp": now,
            "token1_price_vs_token2": Decimal("100.2"),
        },
    ]
    ctx = _ctx_with_snapshots(now, snaps)

    helper_result = compute_sol_usd_oracle(
        [
            SolUsdCommitteeSnapshot(
                pool_address=pool.pool_address,
                token1_address=pool.token1_address,
                token2_address=pool.token2_address,
                token1_price_vs_token2=next(
                    snap["token1_price_vs_token2"]
                    for snap in snaps
                    if snap["pool_address"] == pool.pool_address
                ),
                timestamp=next(
                    snap["timestamp"]
                    for snap in snaps
                    if snap["pool_address"] == pool.pool_address
                ),
            )
            for pool in committee
        ],
        now,
        freshness_seconds=config.ORACLE_POOL_FRESHNESS_SECONDS,
        max_outlier_dev=Decimal(str(config.MAX_ORACLE_OUTLIER_DEVIATION)),
        max_pair_dev=Decimal(str(config.MAX_ORACLE_POOL_DEVIATION)),
    )
    stage_result = stage._compute_oracle(ctx)

    assert helper_result == stage_result


def test_stage_uses_expected_committee_metadata_even_if_pool_record_drifts():
    """Pipeline aggregation should not trust mutable runtime token orientation metadata."""
    now = datetime.now(timezone.utc)
    config = _config()
    stage = MultiPoolOracleStage(
        oracle=None,
        committee_pools=[
            PoolRecord(
                pool_address=ORACLE_COMMITTEE_POOLS[0],
                program_id="RAY",
                token1_address=USDC_MINT_ADDRESS,
                token1_account="a1",
                token2_address=WSOL_MINT_ADDRESS,
                token2_account="b1",
                status="ACTIVE",
                is_reference_pool=True,
            )
        ],
        config=config,
    )
    ctx = _ctx_with_snapshots(
        now,
        [
            {
                "pool_address": ORACLE_COMMITTEE_POOLS[0],
                "timestamp": now,
                "token1_price_vs_token2": Decimal("100.0"),
            }
        ],
    )

    result = stage._compute_oracle(ctx)

    assert result.price == Decimal("100.0")
    assert result.confidence == "LOW"


def test_five_pools_one_outlier_high_confidence():
    """One outlier dropped → still HIGH confidence with the remaining committee."""
    now = datetime.now(timezone.utc)
    committee = _committee(now)
    config = _config()
    stage = MultiPoolOracleStage(oracle=None, committee_pools=committee, config=config)

    # Four pools around 100, one outlier at 150
    snaps = [
        {
            "pool_address": "P1",
            "timestamp": now,
            "token1_price_vs_token2": Decimal("100.0"),
        },
        {
            "pool_address": "P2",
            "timestamp": now,
            "token1_price_vs_token2": Decimal("101.0"),
        },
        {
            "pool_address": "P3",
            "timestamp": now,
            "token1_price_vs_token2": Decimal("99.0"),
        },
        {
            "pool_address": "P4",
            "timestamp": now,
            "token1_price_vs_token2": Decimal("100.2"),
        },
        {
            "pool_address": "P5",
            "timestamp": now,
            "token1_price_vs_token2": Decimal("150.0"),  # Outlier
        },
    ]
    ctx = _ctx_with_snapshots(now, snaps)
    result = stage._compute_oracle(ctx)

    # P5 should be excluded as outlier; recursive aggregation over the
    # remaining 4 pools keeps the upper-middle median behavior.
    assert result.price == Decimal("100.2")
    assert result.confidence == "HIGH"
    assert set(result.pools_used) == {"P1", "P2", "P3", "P4"}
    # P5 is excluded as outlier but may not appear in pools_excluded dict
    # (excluded during recursive aggregation, not explicitly tracked)
    assert "P5" not in result.pools_used


def test_two_pools_inconsistent_returns_none():
    """Two pools with large deviation → confidence NONE and no price."""
    now = datetime.now(timezone.utc)
    # Only USDC pools in committee for this test
    p1 = PoolRecord(
        pool_address="P1",
        program_id="RAY",
        token1_address=WSOL_MINT_ADDRESS,
        token1_account="a1",
        token2_address=USDC_MINT_ADDRESS,
        token2_account="b1",
        status="ACTIVE",
        is_reference_pool=True,
    )
    p2 = PoolRecord(
        pool_address="P2",
        program_id="RAY",
        token1_address=WSOL_MINT_ADDRESS,
        token1_account="a2",
        token2_address=USDC_MINT_ADDRESS,
        token2_account="b2",
        status="ACTIVE",
        is_reference_pool=True,
    )
    config = _config()
    stage = MultiPoolOracleStage(oracle=None, committee_pools=[p1, p2], config=config)

    snaps = [
        {
            "pool_address": "P1",
            "timestamp": now,
            "token1_price_vs_token2": Decimal("100.0"),
        },
        {
            "pool_address": "P2",
            "timestamp": now,
            "token1_price_vs_token2": Decimal("130.0"),
        },
    ]
    ctx = _ctx_with_snapshots(now, snaps)
    result = stage._compute_oracle(ctx)

    assert result.price is None
    assert result.confidence == "NONE"
    assert not result.pools_used


def test_stale_snapshot_excluded_and_single_pool_low_confidence():
    """AC-3: stale snapshot excluded → single fresh pool, LOW confidence."""
    now = datetime.now(timezone.utc)
    committee = _committee(now)
    config = _config(ORACLE_POOL_FRESHNESS_SECONDS=30)
    stage = MultiPoolOracleStage(oracle=None, committee_pools=committee, config=config)

    fresh_ts = now
    stale_ts = now - timedelta(seconds=120)

    snaps = [
        {
            "pool_address": "P1",
            "timestamp": fresh_ts,
            "token1_price_vs_token2": Decimal("110.0"),
        },
        {
            "pool_address": "P2",
            "timestamp": stale_ts,
            "token1_price_vs_token2": Decimal("100.0"),
        },
    ]
    ctx = _ctx_with_snapshots(now, snaps)
    result = stage._compute_oracle(ctx)

    assert result.price == Decimal("110.0")
    assert result.confidence == "LOW"
    assert result.pools_used == ["P1"]
    assert result.pools_excluded.get("P2") == "stale"


def test_future_timestamp_excluded_and_fails_closed():
    """Materially future-dated committee rows are rejected rather than trusted as fresh."""
    now = datetime.now(timezone.utc)
    committee = _committee(now)
    config = _config()
    stage = MultiPoolOracleStage(oracle=None, committee_pools=committee, config=config)

    future_ts = now + timedelta(seconds=10)
    ctx = _ctx_with_snapshots(
        now,
        [
            {
                "pool_address": "P1",
                "timestamp": future_ts,
                "token1_price_vs_token2": Decimal("110.0"),
            }
        ],
    )

    result = stage._compute_oracle(ctx)

    assert result.price is None
    assert result.confidence == "NONE"
    assert result.pools_excluded.get("P1") == "future_timestamp"


def test_orientation_supports_direct_usd_pairs_in_both_directions():
    """SOL/direct-USD committee pairs support both orientations."""
    now = datetime.now(timezone.utc)
    config = _config()

    # WSOL/USDC (token1=WSOL, token2=USDC) → price used directly
    pool_direct = PoolRecord(
        pool_address="PD",
        program_id="RAY",
        token1_address=WSOL_MINT_ADDRESS,
        token1_account="a",
        token2_address=USDC_MINT_ADDRESS,
        token2_account="b",
        status="ACTIVE",
        is_reference_pool=True,
    )
    stage_direct = MultiPoolOracleStage(
        oracle=None, committee_pools=[pool_direct], config=config
    )
    snaps_direct = [
        {
            "pool_address": "PD",
            "timestamp": now,
            "token1_price_vs_token2": Decimal("200.0"),
        }
    ]
    ctx_direct = _ctx_with_snapshots(now, snaps_direct)
    res_direct = stage_direct._compute_oracle(ctx_direct)
    assert res_direct.price == Decimal("200.0")

    # USDC/WSOL (token1=USDC, token2=WSOL) → invert
    pool_inverted = PoolRecord(
        pool_address="PI",
        program_id="RAY",
        token1_address=USDC_MINT_ADDRESS,
        token1_account="a",
        token2_address=WSOL_MINT_ADDRESS,
        token2_account="b",
        status="ACTIVE",
        is_reference_pool=True,
    )
    stage_inverted = MultiPoolOracleStage(
        oracle=None, committee_pools=[pool_inverted], config=config
    )
    snaps_inverted = [
        {
            "pool_address": "PI",
            "timestamp": now,
            "token1_price_vs_token2": Decimal("0.005"),
        }
    ]
    ctx_inverted = _ctx_with_snapshots(now, snaps_inverted)
    res_inverted = stage_inverted._compute_oracle(ctx_inverted)
    assert res_inverted.price == Decimal(1) / Decimal("0.005")

    # WSOL/USD1 (token1=WSOL, token2=USD1) → price used directly
    pool_usd1_direct = PoolRecord(
        pool_address="PUD1D",
        program_id="RAY",
        token1_address=WSOL_MINT_ADDRESS,
        token1_account="a",
        token2_address=USD1_MINT_ADDRESS,
        token2_account="b",
        status="ACTIVE",
        is_reference_pool=True,
    )
    stage_usd1_direct = MultiPoolOracleStage(
        oracle=None, committee_pools=[pool_usd1_direct], config=config
    )
    ctx_usd1_direct = _ctx_with_snapshots(
        now,
        [
            {
                "pool_address": "PUD1D",
                "timestamp": now,
                "token1_price_vs_token2": Decimal("201.0"),
            }
        ],
    )
    res_usd1_direct = stage_usd1_direct._compute_oracle(ctx_usd1_direct)
    assert res_usd1_direct.price == Decimal("201.0")

    # USD1/WSOL (token1=USD1, token2=WSOL) → invert
    pool_usd1_inverted = PoolRecord(
        pool_address="PUD1I",
        program_id="RAY",
        token1_address=USD1_MINT_ADDRESS,
        token1_account="a",
        token2_address=WSOL_MINT_ADDRESS,
        token2_account="b",
        status="ACTIVE",
        is_reference_pool=True,
    )
    stage_usd1_inverted = MultiPoolOracleStage(
        oracle=None, committee_pools=[pool_usd1_inverted], config=config
    )
    ctx_usd1_inverted = _ctx_with_snapshots(
        now,
        [
            {
                "pool_address": "PUD1I",
                "timestamp": now,
                "token1_price_vs_token2": Decimal("0.004"),
            }
        ],
    )
    res_usd1_inverted = stage_usd1_inverted._compute_oracle(ctx_usd1_inverted)
    assert res_usd1_inverted.price == Decimal("250.0")


def test_multi_protocol_pool_aggregation():
    """Test aggregation with pools from different protocols."""
    now = datetime.now(timezone.utc)
    committee = _committee(now)  # Has Raydium V4, CLMM, Meteora, Orca
    config = _config()
    stage = MultiPoolOracleStage(oracle=None, committee_pools=committee, config=config)

    # Simulate prices from different protocols, all close
    snaps = [
        {
            "pool_address": "P1",  # Raydium V4
            "timestamp": now,
            "token1_price_vs_token2": Decimal("133.44"),
        },
        {
            "pool_address": "P2",  # Raydium CLMM
            "timestamp": now,
            "token1_price_vs_token2": Decimal("133.50"),
        },
        {
            "pool_address": "P3",  # Meteora
            "timestamp": now,
            "token1_price_vs_token2": Decimal("133.40"),
        },
        {
            "pool_address": "P4",  # Orca
            "timestamp": now,
            "token1_price_vs_token2": Decimal("133.47"),
        },
        {
            "pool_address": "P5",  # Raydium CLMM WSOL/USD1
            "timestamp": now,
            "token1_price_vs_token2": Decimal("133.45"),
        },
    ]
    ctx = _ctx_with_snapshots(now, snaps)
    result = stage._compute_oracle(ctx)

    # Median of [133.40, 133.44, 133.45, 133.47, 133.50] = 133.45
    assert result.price == Decimal("133.45")
    assert result.confidence == "HIGH"
    assert len(result.pools_used) == 5


def test_graceful_degradation_missing_pools():
    """Test graceful degradation when some pools have no snapshots."""
    now = datetime.now(timezone.utc)
    committee = _committee(now)
    config = _config()
    stage = MultiPoolOracleStage(oracle=None, committee_pools=committee, config=config)

    # Only 2 of 4 pools have snapshots
    snaps = [
        {
            "pool_address": "P1",
            "timestamp": now,
            "token1_price_vs_token2": Decimal("100.0"),
        },
        {
            "pool_address": "P3",
            "timestamp": now,
            "token1_price_vs_token2": Decimal("100.5"),
        },
    ]
    ctx = _ctx_with_snapshots(now, snaps)
    result = stage._compute_oracle(ctx)

    # Should still work with 2 pools, MEDIUM confidence
    # With 2 pools, they must be within MAX_ORACLE_POOL_DEVIATION (4%) to succeed
    # Since 100.0 and 100.5 are within 0.5% of each other, they pass
    assert result.price == Decimal("100.25")  # Average of 2 pools
    assert result.confidence == "MEDIUM"
    assert set(result.pools_used) == {"P1", "P3"}
    # P2 and P4 have no snapshots, so they don't appear in pools_excluded
    # (only pools with issues during processing are tracked there)
    assert len(result.pools_used) == 2


def test_three_pools_available_still_high_confidence():
    """Test that 3 pools (after one fails) still gives HIGH confidence."""
    now = datetime.now(timezone.utc)
    committee = _committee(now)
    config = _config(ORACLE_POOL_FRESHNESS_SECONDS=30)
    stage = MultiPoolOracleStage(oracle=None, committee_pools=committee, config=config)

    stale_ts = now - timedelta(seconds=60)
    snaps = [
        {
            "pool_address": "P1",
            "timestamp": now,
            "token1_price_vs_token2": Decimal("100.0"),
        },
        {
            "pool_address": "P2",
            "timestamp": now,
            "token1_price_vs_token2": Decimal("101.0"),
        },
        {
            "pool_address": "P3",
            "timestamp": now,
            "token1_price_vs_token2": Decimal("99.0"),
        },
        {
            "pool_address": "P4",
            "timestamp": stale_ts,  # Stale
            "token1_price_vs_token2": Decimal("100.5"),
        },
    ]
    ctx = _ctx_with_snapshots(now, snaps)
    result = stage._compute_oracle(ctx)

    # P4 excluded for staleness, median of [99.0, 100.0, 101.0] = 100.0
    assert result.price == Decimal("100.0")
    assert result.confidence == "HIGH"  # 3 pools = HIGH
    assert set(result.pools_used) == {"P1", "P2", "P3"}
    assert result.pools_excluded.get("P4") == "stale"


@pytest.mark.asyncio
async def test_stage_process_updates_price_oracle():
    """Happy-path process() calls PriceOracle.update_canary with oracle result."""
    now = datetime.now(timezone.utc)
    committee = _committee(now)
    config = _config()

    calls = {}

    class _Oracle:
        def update_canary(self, price, ts, *, confidence=None, pools_used=None):
            calls["price"] = price
            calls["ts"] = ts
            calls["confidence"] = confidence
            calls["pools_used"] = pools_used

    stage = MultiPoolOracleStage(
        oracle=_Oracle(), committee_pools=committee, config=config
    )
    snaps = [
        {
            "pool_address": "P1",
            "timestamp": now,
            "token1_price_vs_token2": Decimal("100.0"),
        },
        {
            "pool_address": "P2",
            "timestamp": now,
            "token1_price_vs_token2": Decimal("100.0"),
        },
    ]
    ctx = _ctx_with_snapshots(now, snaps)
    out_ctx = await stage.process(ctx)
    assert out_ctx is ctx  # stage does not mutate context
    assert calls["price"] == Decimal("100.0")
    assert calls["confidence"] == "MEDIUM"


def test_exclusion_reasons_missing_timestamp_missing_price_and_unsupported_pair():
    """Tracks exclusion reasons for malformed snapshots and unsupported pairs."""
    now = datetime.now(timezone.utc)
    config = _config()

    # Committee includes a pool with a non-standard pair to trigger unsupported_pair.
    pool_bad_pair = PoolRecord(
        pool_address="PBAD",
        program_id="RAY",
        token1_address="NOT_WSOL",
        token1_account="a",
        token2_address="NOT_USDC",
        token2_account="b",
        status="ACTIVE",
        is_reference_pool=True,
    )
    pool_ok = PoolRecord(
        pool_address="POK",
        program_id="RAY",
        token1_address=WSOL_MINT_ADDRESS,
        token1_account="a",
        token2_address=USDC_MINT_ADDRESS,
        token2_account="b",
        status="ACTIVE",
        is_reference_pool=True,
    )
    pool_missing_ts = PoolRecord(
        pool_address="PTS",
        program_id="RAY",
        token1_address=WSOL_MINT_ADDRESS,
        token1_account="a",
        token2_address=USDC_MINT_ADDRESS,
        token2_account="b",
        status="ACTIVE",
        is_reference_pool=True,
    )
    stage = MultiPoolOracleStage(
        oracle=None,
        committee_pools=[pool_ok, pool_missing_ts, pool_bad_pair],
        config=config,
    )

    ctx = _ctx_with_snapshots(
        now.replace(tzinfo=None),  # naive cycle_ts path
        [
            {
                "pool_address": "POK",
                "timestamp": now.replace(tzinfo=None),
                "token1_price_vs_token2": Decimal("100"),
            },
            {
                "pool_address": "PTS",
                "token1_price_vs_token2": Decimal("100"),
            },  # missing timestamp
            {"pool_address": "PBAD", "timestamp": now},  # missing price
            {
                "pool_address": "PBAD",
                "timestamp": now,
                "token1_price_vs_token2": Decimal("1.0"),
            },  # unsupported pair
            {
                "pool_address": 123,
                "timestamp": now,
                "token1_price_vs_token2": Decimal("100"),
            },  # non-str address ignored
        ],
    )

    result = stage._compute_oracle(ctx)
    assert result.price == Decimal("100")
    assert result.pools_excluded.get("PTS") == "missing_timestamp"
    assert result.pools_excluded.get("PBAD") in {"missing_price", "unsupported_pair"}


def test_inverted_direct_usd_pair_with_non_positive_price_keeps_missing_price_reason():
    """Supported inverted pairs keep the historical missing_price exclusion."""
    now = datetime.now(timezone.utc)
    config = _config()
    pool = PoolRecord(
        pool_address="PZERO",
        program_id="RAY",
        token1_address=USD1_MINT_ADDRESS,
        token1_account="a",
        token2_address=WSOL_MINT_ADDRESS,
        token2_account="b",
        status="ACTIVE",
        is_reference_pool=True,
    )
    stage = MultiPoolOracleStage(oracle=None, committee_pools=[pool], config=config)

    ctx = _ctx_with_snapshots(
        now,
        [
            {
                "pool_address": "PZERO",
                "timestamp": now,
                "token1_price_vs_token2": Decimal("0"),
            }
        ],
    )

    result = stage._compute_oracle(ctx)

    assert result.price is None
    assert result.confidence == "NONE"
    assert result.pools_excluded.get("PZERO") == "missing_price"


def test_non_finite_price_is_excluded_as_missing_price():
    """Malformed numeric prices should fail closed as unusable source data."""
    now = datetime.now(timezone.utc)
    config = _config()
    pool = PoolRecord(
        pool_address="PNAN",
        program_id="RAY",
        token1_address=WSOL_MINT_ADDRESS,
        token1_account="a",
        token2_address=USDC_MINT_ADDRESS,
        token2_account="b",
        status="ACTIVE",
        is_reference_pool=True,
    )
    stage = MultiPoolOracleStage(oracle=None, committee_pools=[pool], config=config)

    ctx = _ctx_with_snapshots(
        now,
        [
            {
                "pool_address": "PNAN",
                "timestamp": now,
                "token1_price_vs_token2": Decimal("NaN"),
            }
        ],
    )

    result = stage._compute_oracle(ctx)

    assert result.price is None
    assert result.confidence == "NONE"
    assert result.pools_excluded.get("PNAN") == "missing_price"


@pytest.mark.asyncio
async def test_stage_process_swallows_update_canary_errors(monkeypatch):
    """update_canary exceptions are swallowed and do not fail the stage."""
    now = datetime.now(timezone.utc)
    committee = _committee(now)
    config = _config()

    class _Oracle:
        def update_canary(self, *_a, **_k):
            raise RuntimeError("boom")

    stage = MultiPoolOracleStage(
        oracle=_Oracle(), committee_pools=committee, config=config
    )
    ctx = _ctx_with_snapshots(
        now,
        [
            {
                "pool_address": "P1",
                "timestamp": now,
                "token1_price_vs_token2": Decimal("100.0"),
            },
            {
                "pool_address": "P2",
                "timestamp": now,
                "token1_price_vs_token2": Decimal("100.0"),
            },
        ],
    )

    out = await stage.process(ctx)
    assert out is ctx


@pytest.mark.asyncio
async def test_stage_process_logger_failure_on_update_canary_error_is_best_effort(
    monkeypatch,
):
    """A debug-log failure while handling update_canary errors must not mutate control flow."""
    now = datetime.now(timezone.utc)
    committee = _committee(now)
    config = _config()

    class _Oracle:
        def update_canary(self, *_a, **_k):
            raise RuntimeError("boom")

    stage = MultiPoolOracleStage(
        oracle=_Oracle(), committee_pools=committee, config=config
    )
    monkeypatch.setattr(stage, "_emit_metrics", lambda _result: None)
    monkeypatch.setattr(
        "helios.orchestrator.pipeline.stages.multi_pool_oracle_stage.logger.debug",
        MagicMock(side_effect=RuntimeError("logger down")),
    )
    ctx = _ctx_with_snapshots(
        now,
        [
            {
                "pool_address": "P1",
                "timestamp": now,
                "token1_price_vs_token2": Decimal("100.0"),
            },
            {
                "pool_address": "P2",
                "timestamp": now,
                "token1_price_vs_token2": Decimal("100.0"),
            },
        ],
    )

    out = await stage.process(ctx)

    assert out is ctx
    assert out.warnings == []


@pytest.mark.asyncio
async def test_stage_process_outer_logger_failure_is_best_effort(monkeypatch):
    """An outer failure path still records a warning when error logging itself fails."""
    now = datetime.now(timezone.utc)
    committee = _committee(now)
    config = _config()
    oracle = MagicMock()
    stage = MultiPoolOracleStage(
        oracle=oracle, committee_pools=committee, config=config
    )
    monkeypatch.setattr(
        stage, "_compute_oracle", MagicMock(side_effect=RuntimeError("boom"))
    )
    monkeypatch.setattr(
        "helios.orchestrator.pipeline.stages.multi_pool_oracle_stage.logger.error",
        MagicMock(side_effect=RuntimeError("logger down")),
    )
    ctx = _ctx_with_snapshots(now, [])
    ctx = ctx.with_updates(snapshots=[{"pool_address": "P1", "timestamp": now}])

    out = await stage.process(ctx)

    assert out is not ctx
    assert out.warnings == [f"[{stage.name}] boom"]


@pytest.mark.asyncio
async def test_stage_process_early_return_emits_none_current_state_metrics(monkeypatch):
    """Early-return paths clear current-state gauges instead of retaining participation."""
    now = datetime.now(timezone.utc)
    committee = _committee(now)
    stage = MultiPoolOracleStage(
        oracle=None, committee_pools=committee, config=_config()
    )

    emit_metrics = MagicMock()
    monkeypatch.setattr(stage, "_emit_metrics", emit_metrics)

    out = await stage.process(_ctx_with_snapshots(now, []))

    assert out.snapshots == []
    emit_metrics.assert_called_once()
    result = emit_metrics.call_args.args[0]
    assert isinstance(result, OracleResult)
    assert result.price is None
    assert result.confidence == "NONE"
    assert result.pools_used == []
    assert result.pools_excluded == {}


def test_emit_confidence_metric_swallows_metric_errors(monkeypatch):
    """Metrics emission must never raise in hot path."""
    bad = SimpleNamespace(labels=MagicMock(side_effect=RuntimeError("metrics down")))
    monkeypatch.setattr(
        "helios.orchestrator.pipeline.stages.multi_pool_oracle_stage.sol_usd_oracle_confidence",
        bad,
    )
    MultiPoolOracleStage._emit_confidence_metric("HIGH")


def test_emit_metrics_updates_current_state_oracle_gauges(monkeypatch):
    """Accepted results publish current-state gauges alongside legacy metrics."""
    now = datetime.now(timezone.utc)
    committee = _committee(now)
    stage = MultiPoolOracleStage(
        oracle=None, committee_pools=committee, config=_config()
    )

    price_metric = MagicMock()
    timestamp_metric = MagicMock()
    pools_used_count_metric = MagicMock()

    active_metric = MagicMock()
    active_labels = {pool.pool_address: MagicMock() for pool in committee}
    active_metric.labels.side_effect = lambda *, pool: active_labels[pool]

    confidence_metric = MagicMock()
    confidence_labels = {
        level: MagicMock() for level in ("HIGH", "MEDIUM", "LOW", "NONE")
    }
    confidence_metric.labels.side_effect = lambda *, level: confidence_labels[level]

    used_metric = MagicMock()
    used_labels = {pool.pool_address: MagicMock() for pool in committee}
    used_metric.labels.side_effect = lambda *, pool: used_labels[pool]

    excluded_metric = MagicMock()
    excluded_labels = {}

    def _excluded_labels(*, pool, reason):
        key = (pool, reason)
        label = excluded_labels.get(key)
        if label is None:
            label = MagicMock()
            excluded_labels[key] = label
        return label

    excluded_metric.labels.side_effect = _excluded_labels

    monkeypatch.setattr(
        "helios.orchestrator.pipeline.stages.multi_pool_oracle_stage.sol_usd_oracle_price",
        price_metric,
    )
    monkeypatch.setattr(
        "helios.orchestrator.pipeline.stages.multi_pool_oracle_stage.sol_usd_oracle_timestamp_seconds",
        timestamp_metric,
    )
    monkeypatch.setattr(
        "helios.orchestrator.pipeline.stages.multi_pool_oracle_stage.sol_usd_oracle_pools_used_count",
        pools_used_count_metric,
    )
    monkeypatch.setattr(
        "helios.orchestrator.pipeline.stages.multi_pool_oracle_stage.sol_usd_oracle_pool_active",
        active_metric,
    )
    monkeypatch.setattr(
        "helios.orchestrator.pipeline.stages.multi_pool_oracle_stage.sol_usd_oracle_confidence",
        confidence_metric,
    )
    monkeypatch.setattr(
        "helios.orchestrator.pipeline.stages.multi_pool_oracle_stage.sol_usd_oracle_pool_used_total",
        used_metric,
    )
    monkeypatch.setattr(
        "helios.orchestrator.pipeline.stages.multi_pool_oracle_stage.sol_usd_oracle_pool_excluded_total",
        excluded_metric,
    )

    result = OracleResult(
        price=Decimal("100.0"),
        confidence="MEDIUM",
        timestamp=now,
        pools_used=["P1", "P3"],
        pools_excluded={"P4": "stale"},
    )

    stage._emit_metrics(result)

    price_metric.set.assert_called_once_with(100.0)
    timestamp_metric.set.assert_called_once_with(now.timestamp())
    pools_used_count_metric.set.assert_called_once_with(2.0)

    confidence_labels["HIGH"].set.assert_called_once_with(0.0)
    confidence_labels["MEDIUM"].set.assert_called_once_with(1.0)
    confidence_labels["LOW"].set.assert_called_once_with(0.0)
    confidence_labels["NONE"].set.assert_called_once_with(0.0)

    active_labels["P1"].set.assert_called_once_with(1.0)
    active_labels["P2"].set.assert_called_once_with(0.0)
    active_labels["P3"].set.assert_called_once_with(1.0)
    active_labels["P4"].set.assert_called_once_with(0.0)
    active_labels["P5"].set.assert_called_once_with(0.0)

    used_labels["P1"].inc.assert_called_once_with()
    used_labels["P3"].inc.assert_called_once_with()
    used_labels["P2"].inc.assert_not_called()
    used_labels["P4"].inc.assert_not_called()
    used_labels["P5"].inc.assert_not_called()
    excluded_labels[("P4", "stale")].inc.assert_called_once_with()


def test_emit_metrics_keeps_last_timestamp_when_no_result_is_accepted(monkeypatch):
    """Rejected results clear current participation but do not advance timestamp."""
    now = datetime.now(timezone.utc)
    committee = _committee(now)
    stage = MultiPoolOracleStage(
        oracle=None, committee_pools=committee, config=_config()
    )

    price_metric = MagicMock()
    timestamp_metric = MagicMock()
    pools_used_count_metric = MagicMock()

    active_metric = MagicMock()
    active_labels = {pool.pool_address: MagicMock() for pool in committee}
    active_metric.labels.side_effect = lambda *, pool: active_labels[pool]

    confidence_metric = MagicMock()
    confidence_labels = {
        level: MagicMock() for level in ("HIGH", "MEDIUM", "LOW", "NONE")
    }
    confidence_metric.labels.side_effect = lambda *, level: confidence_labels[level]

    used_metric = MagicMock()
    used_labels = {pool.pool_address: MagicMock() for pool in committee}
    used_metric.labels.side_effect = lambda *, pool: used_labels[pool]

    excluded_metric = MagicMock()
    excluded_labels = {}

    def _excluded_labels(*, pool, reason):
        key = (pool, reason)
        label = excluded_labels.get(key)
        if label is None:
            label = MagicMock()
            excluded_labels[key] = label
        return label

    excluded_metric.labels.side_effect = _excluded_labels

    monkeypatch.setattr(
        "helios.orchestrator.pipeline.stages.multi_pool_oracle_stage.sol_usd_oracle_price",
        price_metric,
    )
    monkeypatch.setattr(
        "helios.orchestrator.pipeline.stages.multi_pool_oracle_stage.sol_usd_oracle_timestamp_seconds",
        timestamp_metric,
    )
    monkeypatch.setattr(
        "helios.orchestrator.pipeline.stages.multi_pool_oracle_stage.sol_usd_oracle_pools_used_count",
        pools_used_count_metric,
    )
    monkeypatch.setattr(
        "helios.orchestrator.pipeline.stages.multi_pool_oracle_stage.sol_usd_oracle_pool_active",
        active_metric,
    )
    monkeypatch.setattr(
        "helios.orchestrator.pipeline.stages.multi_pool_oracle_stage.sol_usd_oracle_confidence",
        confidence_metric,
    )
    monkeypatch.setattr(
        "helios.orchestrator.pipeline.stages.multi_pool_oracle_stage.sol_usd_oracle_pool_used_total",
        used_metric,
    )
    monkeypatch.setattr(
        "helios.orchestrator.pipeline.stages.multi_pool_oracle_stage.sol_usd_oracle_pool_excluded_total",
        excluded_metric,
    )

    result = OracleResult(
        price=None,
        confidence="NONE",
        timestamp=now,
        pools_used=[],
        pools_excluded={"P2": "stale", "P5": "missing_price"},
    )

    stage._emit_metrics(result)

    price_metric.set.assert_not_called()
    timestamp_metric.set.assert_not_called()
    pools_used_count_metric.set.assert_called_once_with(0.0)

    confidence_labels["HIGH"].set.assert_called_once_with(0.0)
    confidence_labels["MEDIUM"].set.assert_called_once_with(0.0)
    confidence_labels["LOW"].set.assert_called_once_with(0.0)
    confidence_labels["NONE"].set.assert_called_once_with(1.0)

    for label in active_labels.values():
        label.set.assert_called_once_with(0.0)

    for label in used_labels.values():
        label.inc.assert_not_called()

    excluded_labels[("P2", "stale")].inc.assert_called_once_with()
    excluded_labels[("P5", "missing_price")].inc.assert_called_once_with()
