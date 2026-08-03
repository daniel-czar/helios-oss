"""
Unit tests for `helios.trading.price_oracle.PriceOracle`.

Modernized to current Helios testing standards:
- Uses `mock_app_config` from `tests/conftest.py`
- Uses `Decimal` for all SOL/USD values
- Uses `int` for lamports
- Makes time-dependent canary TTL behavior deterministic via `freezegun`
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest

from helios.constants import LAMPORTS_PER_SOL, ORACLE_COMMITTEE_POOLS
from helios.constants import USDC_MINT_ADDRESS, WSOL_MINT_ADDRESS
from helios.pricing.sol_usd_committee import SolUsdCommitteeSnapshot
from helios.trading.price_oracle import PriceOracle


@pytest.fixture
def oracle_config(mock_app_config: MagicMock) -> MagicMock:
    """Provide AppConfig mock with the attributes used by PriceOracle."""
    mock_app_config.SOL_USD_CANARY_TTL_SECONDS = 300
    mock_app_config.SOL_USD_FALLBACK_DISPLAY = Decimal("200.0")
    mock_app_config.VALIDATION_HARNESS_MODE = False
    mock_app_config.ORACLE_POOL_FRESHNESS_SECONDS = 60
    mock_app_config.MAX_ORACLE_OUTLIER_DEVIATION = 0.025
    mock_app_config.MAX_ORACLE_POOL_DEVIATION = 0.04
    mock_app_config.SOL_USD_SHARED_ORACLE_CACHE_REFRESH_SECONDS = 30
    return mock_app_config


@pytest.fixture
def oracle(oracle_config: MagicMock) -> PriceOracle:
    """Create a PriceOracle with deterministic config."""
    return PriceOracle(oracle_config)


def _shared_committee_snapshots(timestamp: datetime) -> list[SolUsdCommitteeSnapshot]:
    return [
        SolUsdCommitteeSnapshot(
            pool_address="P1",
            token1_address=WSOL_MINT_ADDRESS,
            token2_address=USDC_MINT_ADDRESS,
            token1_price_vs_token2=Decimal("100.0"),
            timestamp=timestamp,
        ),
        SolUsdCommitteeSnapshot(
            pool_address="P2",
            token1_address=USDC_MINT_ADDRESS,
            token2_address=WSOL_MINT_ADDRESS,
            token1_price_vs_token2=Decimal("0.01"),
            timestamp=timestamp,
        ),
        SolUsdCommitteeSnapshot(
            pool_address="P3",
            token1_address=WSOL_MINT_ADDRESS,
            token2_address=USDC_MINT_ADDRESS,
            token1_price_vs_token2=Decimal("101.0"),
            timestamp=timestamp,
        ),
    ]


class TestInitialization:
    def test_init_sets_defaults_and_ttl(self, oracle_config: MagicMock):
        """Initializes empty canary state and reads TTL from config (defaulting when missing)."""
        metrics = MagicMock()
        logger = MagicMock()
        oracle = PriceOracle(oracle_config, metrics=metrics, logger=logger)

        assert oracle.config is oracle_config
        assert oracle.metrics is metrics
        assert oracle.logger is logger
        assert oracle._canary_ttl == 300
        assert oracle._sol_price_canary is None
        assert oracle._canary_timestamp is None
        assert oracle._canary_confidence is None
        assert oracle._canary_pools_used is None


class TestCanary:
    def test_update_canary_sets_fields_and_copies_pools_used(self, oracle: PriceOracle):
        """Stores price, timestamp, and metadata; copies pools_used list to avoid aliasing."""
        ts = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        pools_used = ["pool1", "pool2"]
        oracle.update_canary(
            Decimal("123.45"), ts, confidence="HIGH", pools_used=pools_used
        )

        assert oracle._sol_price_canary == Decimal("123.45")
        assert oracle._canary_timestamp == ts
        assert oracle._canary_confidence == "HIGH"
        assert oracle._canary_pools_used == pools_used
        assert oracle._canary_pools_used is not pools_used

    def test_update_canary_swallows_logger_exceptions(self, oracle_config: MagicMock):
        """Does not fail canary updates if logger.debug raises."""
        logger = MagicMock()
        logger.debug.side_effect = RuntimeError("logger broken")
        oracle = PriceOracle(oracle_config, logger=logger)

        ts = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        oracle.update_canary(Decimal("1.0"), ts)

        assert oracle._sol_price_canary == Decimal("1.0")
        assert oracle._canary_timestamp == ts

    def test_update_canary_converts_timezone_naive_timestamp_to_utc(
        self, oracle: PriceOracle
    ):
        """Normalizes naive timestamps to tz-aware UTC."""
        naive_ts = datetime(2025, 1, 1, 0, 0, 0)
        oracle.update_canary(Decimal("1.0"), naive_ts)

        assert oracle._canary_timestamp is not None
        assert oracle._canary_timestamp.tzinfo == timezone.utc

    def test_update_canary_ignores_unparseable_price(self, oracle: PriceOracle):
        """Ignores unparseable price updates without clearing prior canary."""
        ts = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        oracle.update_canary(Decimal("10"), ts)
        assert oracle._sol_price_canary == Decimal("10")

        class _Bad:
            def __str__(self) -> str:  # pragma: no cover
                raise RuntimeError("nope")

        oracle.update_canary(_Bad(), ts)  # type: ignore[arg-type]
        assert oracle._sol_price_canary == Decimal("10")
        assert oracle._canary_timestamp == ts

    def test_get_canary_ttl_boundaries_are_deterministic(
        self, oracle: PriceOracle, frozen_time
    ):
        """Treats age == TTL as fresh, and age > TTL as stale."""
        with frozen_time("2025-01-01 00:00:00"):
            ts = datetime.now(timezone.utc)
            oracle.update_canary(Decimal("100"), ts)

        with frozen_time("2025-01-01 00:04:59"):
            canary = oracle.get_canary()
            assert canary == (Decimal("100"), ts)

        with frozen_time("2025-01-01 00:05:00"):
            canary = oracle.get_canary()
            assert canary == (Decimal("100"), ts)

        with frozen_time("2025-01-01 00:05:01"):
            assert oracle.get_canary() is None

    def test_get_canary_negative_ttl_expires_immediately(
        self, oracle_config: MagicMock, frozen_time
    ):
        """With negative TTL, only age==0 is treated as fresh (because max(0, ttl)=0)."""
        oracle_config.SOL_USD_CANARY_TTL_SECONDS = -1
        oracle = PriceOracle(oracle_config)

        with frozen_time("2025-01-01 00:00:00"):
            ts = datetime.now(timezone.utc)
            oracle.update_canary(Decimal("100"), ts)
            assert oracle.get_canary() == (Decimal("100"), ts)

        with frozen_time("2025-01-01 00:00:01"):
            assert oracle.get_canary() is None

    def test_get_canary_with_confidence_includes_metadata(
        self, oracle: PriceOracle, frozen_time
    ):
        """Returns confidence and pools_used along with canary when fresh."""
        with frozen_time("2025-01-01 00:00:00"):
            ts = datetime.now(timezone.utc)
            oracle.update_canary(
                Decimal("100"), ts, confidence="MED", pools_used=["a", "b"]
            )

        with frozen_time("2025-01-01 00:00:01"):
            result = oracle.get_canary_with_confidence()
            assert result == (Decimal("100"), ts, "MED", ["a", "b"])

    def test_get_canary_with_confidence_returns_none_when_missing(
        self, oracle: PriceOracle
    ):
        """Returns None when no canary is set."""
        assert oracle.get_canary_with_confidence() is None

    def test_get_canary_with_confidence_returns_none_when_stale(
        self, oracle: PriceOracle, frozen_time
    ):
        """Returns None when canary is stale."""
        with frozen_time("2025-01-01 00:00:00"):
            oracle.update_canary(Decimal("100"), datetime.now(timezone.utc))
        with frozen_time("2025-01-01 00:05:01"):
            assert oracle.get_canary_with_confidence() is None


class TestBestEffortAndDisplay:
    @pytest.mark.asyncio
    async def test_get_best_effort_sol_usd_returns_price_when_fresh(
        self, oracle: PriceOracle, frozen_time
    ):
        """Returns canary SOL/USD when available and fresh."""
        with frozen_time("2025-01-01 00:00:00"):
            oracle.update_canary(Decimal("150"), datetime.now(timezone.utc))

        with frozen_time("2025-01-01 00:00:01"):
            assert await oracle.get_best_effort_sol_usd() == Decimal("150")

    @pytest.mark.asyncio
    async def test_get_best_effort_sol_usd_missing_increments_metrics_and_returns_none(
        self, oracle_config: MagicMock
    ):
        """Increments `c_sol_usd_unavailable_total` when canary is missing/stale."""
        metrics = MagicMock()
        metrics.c_sol_usd_unavailable_total.inc = MagicMock()
        oracle = PriceOracle(oracle_config, metrics=metrics)

        assert await oracle.get_best_effort_sol_usd() is None
        metrics.c_sol_usd_unavailable_total.inc.assert_called_once_with()

    @pytest.mark.asyncio
    async def test_get_best_effort_sol_usd_swallows_metrics_exceptions_and_returns_none(
        self, oracle_config: MagicMock
    ):
        """Returns None even if metrics increment fails (best-effort path is non-fatal)."""
        metrics = MagicMock()
        metrics.c_sol_usd_unavailable_total.inc.side_effect = RuntimeError(
            "metrics down"
        )
        oracle = PriceOracle(oracle_config, metrics=metrics)

        assert await oracle.get_best_effort_sol_usd() is None

    @pytest.mark.asyncio
    async def test_get_best_effort_sol_usd_uses_fallback_in_validation_harness_mode(
        self, oracle_config: MagicMock
    ) -> None:
        """Validation harness mode may use the configured fallback when canary is absent."""
        oracle_config.VALIDATION_HARNESS_MODE = True
        oracle_config.SOL_USD_FALLBACK_DISPLAY = Decimal("123.45")
        oracle = PriceOracle(oracle_config)

        assert await oracle.get_best_effort_sol_usd() == Decimal("123.45")

    @pytest.mark.asyncio
    async def test_get_best_effort_sol_usd_quote_reads_shared_db_committee_once(
        self, oracle_config: MagicMock, frozen_time
    ) -> None:
        """Trading mode recomputes SOL/USD from shared DB committee snapshots."""
        snapshot_ts = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        reader = MagicMock()
        reader.get_latest_oracle_committee_snapshots = AsyncMock(
            return_value=_shared_committee_snapshots(snapshot_ts)
        )
        oracle = PriceOracle(oracle_config, committee_snapshot_reader=reader)

        with frozen_time("2025-01-01 00:00:00"):
            quote = await oracle.get_best_effort_sol_usd_quote()

        assert quote is not None
        assert quote.price == Decimal("100.0")
        assert quote.confidence == "HIGH"
        assert quote.source == "db_committee_snapshots"
        assert quote.pools_used == ("P1", "P2", "P3")
        reader.get_latest_oracle_committee_snapshots.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_shared_db_quote_reuses_cached_value_within_refresh_interval(
        self, oracle_config: MagicMock, frozen_time, monkeypatch
    ) -> None:
        """A fresh shared quote should not trigger another DB read within the local cache TTL."""
        clock = {"now": 0.0}
        monkeypatch.setattr(
            "helios.trading.price_oracle.time.monotonic", lambda: clock["now"]
        )
        snapshot_ts = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        reader = MagicMock()
        reader.get_latest_oracle_committee_snapshots = AsyncMock(
            return_value=_shared_committee_snapshots(snapshot_ts)
        )
        oracle = PriceOracle(oracle_config, committee_snapshot_reader=reader)

        with frozen_time("2025-01-01 00:00:00"):
            first_quote = await oracle.get_best_effort_sol_usd_quote()

        clock["now"] = 10.0
        with frozen_time("2025-01-01 00:00:10"):
            second_quote = await oracle.get_best_effort_sol_usd_quote()

        assert first_quote is not None
        assert second_quote is not None
        assert second_quote.price == first_quote.price
        assert second_quote.cache_age_seconds == pytest.approx(10.0)
        reader.get_latest_oracle_committee_snapshots.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_shared_db_quote_reuses_cached_value_after_refresh_failure_while_source_is_fresh(
        self, oracle_config: MagicMock, frozen_time, monkeypatch
    ) -> None:
        """A failed refresh may reuse the cached quote briefly, but should not hammer DB per BUY."""
        clock = {"now": 0.0}
        monkeypatch.setattr(
            "helios.trading.price_oracle.time.monotonic", lambda: clock["now"]
        )
        snapshot_ts = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        reader = MagicMock()
        reader.get_latest_oracle_committee_snapshots = AsyncMock(
            side_effect=[
                _shared_committee_snapshots(snapshot_ts),
                RuntimeError("db down"),
            ]
        )
        oracle = PriceOracle(oracle_config, committee_snapshot_reader=reader)

        with frozen_time("2025-01-01 00:00:00"):
            first_quote = await oracle.get_best_effort_sol_usd_quote()

        clock["now"] = 31.0
        with frozen_time("2025-01-01 00:00:31"):
            second_quote = await oracle.get_best_effort_sol_usd_quote()

        clock["now"] = 40.0
        with frozen_time("2025-01-01 00:00:40"):
            third_quote = await oracle.get_best_effort_sol_usd_quote()

        assert first_quote is not None
        assert second_quote is not None
        assert third_quote is not None
        assert second_quote.price == Decimal("100.0")
        assert third_quote.price == Decimal("100.0")
        assert reader.get_latest_oracle_committee_snapshots.await_count == 2

    @pytest.mark.asyncio
    async def test_shared_db_quote_returns_none_once_cached_source_is_stale(
        self, oracle_config: MagicMock, frozen_time, monkeypatch
    ) -> None:
        """When the shared-source committee is stale, trading must fail closed."""
        clock = {"now": 0.0}
        monkeypatch.setattr(
            "helios.trading.price_oracle.time.monotonic", lambda: clock["now"]
        )
        snapshot_ts = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        reader = MagicMock()
        reader.get_latest_oracle_committee_snapshots = AsyncMock(
            side_effect=[
                _shared_committee_snapshots(snapshot_ts),
                RuntimeError("db down"),
            ]
        )
        oracle = PriceOracle(oracle_config, committee_snapshot_reader=reader)

        with frozen_time("2025-01-01 00:00:00"):
            first_quote = await oracle.get_best_effort_sol_usd_quote()

        clock["now"] = 61.0
        with frozen_time("2025-01-01 00:01:01"):
            second_quote = await oracle.get_best_effort_sol_usd_quote()

        assert first_quote is not None
        assert second_quote is None
        assert reader.get_latest_oracle_committee_snapshots.await_count == 2

    @pytest.mark.asyncio
    async def test_shared_db_quote_uses_oldest_used_snapshot_for_refresh_failure_reuse(
        self, oracle_config: MagicMock, frozen_time, monkeypatch
    ) -> None:
        """Cached reuse must fail closed when any used committee leg ages past the hard freshness gate."""
        clock = {"now": 0.0}
        monkeypatch.setattr(
            "helios.trading.price_oracle.time.monotonic", lambda: clock["now"]
        )
        reader = MagicMock()
        reader.get_latest_oracle_committee_snapshots = AsyncMock(
            side_effect=[
                [
                    SolUsdCommitteeSnapshot(
                        pool_address="P1",
                        token1_address=WSOL_MINT_ADDRESS,
                        token2_address=USDC_MINT_ADDRESS,
                        token1_price_vs_token2=Decimal("100.0"),
                        timestamp=datetime(2025, 1, 1, 0, 0, 1, tzinfo=timezone.utc),
                    ),
                    SolUsdCommitteeSnapshot(
                        pool_address="P2",
                        token1_address=USDC_MINT_ADDRESS,
                        token2_address=WSOL_MINT_ADDRESS,
                        token1_price_vs_token2=Decimal("0.01"),
                        timestamp=datetime(2025, 1, 1, 0, 1, 0, tzinfo=timezone.utc),
                    ),
                ],
                RuntimeError("db down"),
            ]
        )
        oracle = PriceOracle(oracle_config, committee_snapshot_reader=reader)

        with frozen_time("2025-01-01 00:01:00"):
            first_quote = await oracle.get_best_effort_sol_usd_quote()

        clock["now"] = 31.0
        with frozen_time("2025-01-01 00:01:31"):
            second_quote = await oracle.get_best_effort_sol_usd_quote()

        assert first_quote is not None
        assert second_quote is None
        assert reader.get_latest_oracle_committee_snapshots.await_count == 2

    @pytest.mark.asyncio
    async def test_shared_db_quote_does_not_reuse_cache_after_successful_unusable_refresh(
        self, oracle_config: MagicMock, frozen_time, monkeypatch
    ) -> None:
        """A successful refresh proving the current source unusable must fail closed immediately."""
        clock = {"now": 0.0}
        monkeypatch.setattr(
            "helios.trading.price_oracle.time.monotonic", lambda: clock["now"]
        )
        snapshot_ts = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        reader = MagicMock()
        reader.get_latest_oracle_committee_snapshots = AsyncMock(
            side_effect=[
                _shared_committee_snapshots(snapshot_ts),
                [
                    SolUsdCommitteeSnapshot(
                        pool_address="P1",
                        token1_address=WSOL_MINT_ADDRESS,
                        token2_address=USDC_MINT_ADDRESS,
                        token1_price_vs_token2=Decimal("100.0"),
                        timestamp=datetime(2025, 1, 1, 0, 0, 31, tzinfo=timezone.utc),
                    ),
                    SolUsdCommitteeSnapshot(
                        pool_address="P2",
                        token1_address=WSOL_MINT_ADDRESS,
                        token2_address=USDC_MINT_ADDRESS,
                        token1_price_vs_token2=Decimal("150.0"),
                        timestamp=datetime(2025, 1, 1, 0, 0, 31, tzinfo=timezone.utc),
                    ),
                ],
            ]
        )
        oracle = PriceOracle(oracle_config, committee_snapshot_reader=reader)

        with frozen_time("2025-01-01 00:00:00"):
            first_quote = await oracle.get_best_effort_sol_usd_quote()

        clock["now"] = 31.0
        with frozen_time("2025-01-01 00:00:31"):
            second_quote = await oracle.get_best_effort_sol_usd_quote()

        clock["now"] = 40.0
        with frozen_time("2025-01-01 00:00:40"):
            third_quote = await oracle.get_best_effort_sol_usd_quote()

        assert first_quote is not None
        assert second_quote is None
        assert third_quote is None
        assert reader.get_latest_oracle_committee_snapshots.await_count == 2

    @pytest.mark.asyncio
    async def test_shared_db_quote_does_not_reuse_cache_after_successful_nan_refresh(
        self, oracle_config: MagicMock, frozen_time, monkeypatch
    ) -> None:
        """Malformed current shared data must fail closed, not fall into cached-quote reuse."""
        clock = {"now": 0.0}
        monkeypatch.setattr(
            "helios.trading.price_oracle.time.monotonic", lambda: clock["now"]
        )
        snapshot_ts = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        reader = MagicMock()
        reader.get_latest_oracle_committee_snapshots = AsyncMock(
            side_effect=[
                _shared_committee_snapshots(snapshot_ts),
                [
                    SolUsdCommitteeSnapshot(
                        pool_address="P1",
                        token1_address=WSOL_MINT_ADDRESS,
                        token2_address=USDC_MINT_ADDRESS,
                        token1_price_vs_token2=Decimal("NaN"),
                        timestamp=datetime(2025, 1, 1, 0, 0, 31, tzinfo=timezone.utc),
                    )
                ],
            ]
        )
        oracle = PriceOracle(oracle_config, committee_snapshot_reader=reader)

        with frozen_time("2025-01-01 00:00:00"):
            first_quote = await oracle.get_best_effort_sol_usd_quote()

        clock["now"] = 31.0
        with frozen_time("2025-01-01 00:00:31"):
            second_quote = await oracle.get_best_effort_sol_usd_quote()

        assert first_quote is not None
        assert second_quote is None
        assert reader.get_latest_oracle_committee_snapshots.await_count == 2

    @pytest.mark.asyncio
    async def test_shared_db_quote_rejects_materially_future_timestamp(
        self, oracle_config: MagicMock, frozen_time
    ) -> None:
        """Materially future-dated committee rows are excluded rather than trusted as fresh."""
        reader = MagicMock()
        reader.get_latest_oracle_committee_snapshots = AsyncMock(
            return_value=[
                SolUsdCommitteeSnapshot(
                    pool_address="P1",
                    token1_address=WSOL_MINT_ADDRESS,
                    token2_address=USDC_MINT_ADDRESS,
                    token1_price_vs_token2=Decimal("100.0"),
                    timestamp=datetime(2025, 1, 1, 0, 0, 10, tzinfo=timezone.utc),
                )
            ]
        )
        oracle = PriceOracle(oracle_config, committee_snapshot_reader=reader)

        with frozen_time("2025-01-01 00:00:00"):
            quote = await oracle.get_best_effort_sol_usd_quote()

        assert quote is None

    @pytest.mark.asyncio
    async def test_shared_db_unavailable_state_is_negatively_cached_between_refreshes(
        self, oracle_config: MagicMock, frozen_time, monkeypatch
    ) -> None:
        """Unavailable shared oracle state should respect the local refresh interval too."""
        clock = {"now": 0.0}
        monkeypatch.setattr(
            "helios.trading.price_oracle.time.monotonic", lambda: clock["now"]
        )
        stale_ts = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        stale_snapshot = SolUsdCommitteeSnapshot(
            pool_address="P1",
            token1_address=WSOL_MINT_ADDRESS,
            token2_address=USDC_MINT_ADDRESS,
            token1_price_vs_token2=Decimal("100.0"),
            timestamp=stale_ts,
        )
        reader = MagicMock()
        reader.get_latest_oracle_committee_snapshots = AsyncMock(
            return_value=[stale_snapshot]
        )
        oracle = PriceOracle(oracle_config, committee_snapshot_reader=reader)

        with frozen_time("2025-01-01 00:02:00"):
            first_quote = await oracle.get_best_effort_sol_usd_quote()

        clock["now"] = 10.0
        with frozen_time("2025-01-01 00:02:10"):
            second_quote = await oracle.get_best_effort_sol_usd_quote()

        clock["now"] = 31.0
        with frozen_time("2025-01-01 00:02:31"):
            third_quote = await oracle.get_best_effort_sol_usd_quote()

        assert first_quote is None
        assert second_quote is None
        assert third_quote is None
        assert reader.get_latest_oracle_committee_snapshots.await_count == 2

    @pytest.mark.asyncio
    async def test_shared_db_quote_rejects_non_positive_direct_candidate(
        self, oracle_config: MagicMock, frozen_time
    ) -> None:
        """A single fresh direct SOL/USD row with a non-positive price must fail closed."""
        reader = MagicMock()
        reader.get_latest_oracle_committee_snapshots = AsyncMock(
            return_value=[
                SolUsdCommitteeSnapshot(
                    pool_address=ORACLE_COMMITTEE_POOLS[0],
                    token1_address=WSOL_MINT_ADDRESS,
                    token2_address=USDC_MINT_ADDRESS,
                    token1_price_vs_token2=Decimal("0"),
                    timestamp=datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc),
                )
            ]
        )
        oracle = PriceOracle(oracle_config, committee_snapshot_reader=reader)

        with frozen_time("2025-01-01 00:00:00"):
            quote = await oracle.get_best_effort_sol_usd_quote()

        assert quote is None

    @pytest.mark.asyncio
    async def test_get_sol_usd_display_returns_canary_when_fresh(
        self, oracle: PriceOracle, frozen_time
    ):
        """Display price uses fresh canary when available."""
        with frozen_time("2025-01-01 00:00:00"):
            oracle.update_canary(Decimal("175"), datetime.now(timezone.utc))

        with frozen_time("2025-01-01 00:00:01"):
            assert await oracle.get_sol_usd_display() == Decimal("175")

    @pytest.mark.asyncio
    async def test_get_sol_usd_display_falls_back_to_config_when_canary_missing(
        self, oracle: PriceOracle, oracle_config: MagicMock
    ):
        """Display price falls back to configured value when canary is missing."""
        oracle_config.SOL_USD_FALLBACK_DISPLAY = Decimal("250.0")
        assert await oracle.get_sol_usd_display() == Decimal("250.0")

    @pytest.mark.asyncio
    async def test_get_sol_usd_display_returns_zero_when_fallback_invalid(
        self, oracle: PriceOracle, oracle_config: MagicMock
    ):
        """Defensively returns 0 when fallback config cannot be converted to Decimal."""
        oracle_config.SOL_USD_FALLBACK_DISPLAY = None
        assert await oracle.get_sol_usd_display() == Decimal("0")


class TestLamportsToUsd:
    @pytest.mark.asyncio
    async def test_lamports_to_usd_negative_returns_zero(self, oracle: PriceOracle):
        """Returns 0 for negative inputs (lamports are non-negative on-chain)."""
        assert await oracle.lamports_to_usd(-1) == Decimal("0")

    @pytest.mark.asyncio
    async def test_lamports_to_usd_negative_logger_failure_still_returns_zero(
        self, oracle_config: MagicMock
    ) -> None:
        """Logger failures must not override the negative-input zero guard."""
        logger = MagicMock()
        logger.warning.side_effect = RuntimeError("logger broken")
        oracle = PriceOracle(oracle_config, logger=logger)

        assert await oracle.lamports_to_usd(-1) == Decimal("0")

    @pytest.mark.asyncio
    async def test_lamports_to_usd_uses_canary_when_fresh(
        self, oracle: PriceOracle, frozen_time
    ):
        """Uses canary SOL/USD when fresh to convert lamports to USD."""
        with frozen_time("2025-01-01 00:00:00"):
            oracle.update_canary(Decimal("100.0"), datetime.now(timezone.utc))

        with frozen_time("2025-01-01 00:00:01"):
            assert await oracle.lamports_to_usd(1_000_000_000) == Decimal("100.0")
            assert await oracle.lamports_to_usd(500_000_000) == Decimal("50.0")

    @pytest.mark.asyncio
    async def test_lamports_to_usd_falls_back_when_price_unavailable(
        self, oracle: PriceOracle, oracle_config: MagicMock
    ):
        """Falls back to SOL_USD_FALLBACK_DISPLAY when best-effort price is unavailable."""
        oracle.get_best_effort_sol_usd = AsyncMock(return_value=None)  # type: ignore[method-assign]
        oracle_config.SOL_USD_FALLBACK_DISPLAY = Decimal("200.0")

        assert await oracle.lamports_to_usd(1_000_000_000) == Decimal("200.0")

    @pytest.mark.asyncio
    async def test_lamports_to_usd_fallback_logger_failure_still_returns_fallback(
        self, oracle_config: MagicMock
    ) -> None:
        """Logger failures must not override the fallback conversion path."""
        logger = MagicMock()
        logger.warning.side_effect = RuntimeError("logger broken")
        oracle = PriceOracle(oracle_config, logger=logger)
        oracle.get_best_effort_sol_usd = AsyncMock(return_value=None)  # type: ignore[method-assign]
        oracle_config.SOL_USD_FALLBACK_DISPLAY = Decimal("200.0")

        assert await oracle.lamports_to_usd(1_000_000_000) == Decimal("200.0")

    @pytest.mark.asyncio
    async def test_lamports_to_usd_uses_canonical_lamports_per_sol_constant(
        self, oracle_config: MagicMock, frozen_time
    ):
        """Uses the canonical lamports-per-SOL constant instead of config shadow state."""
        oracle = PriceOracle(oracle_config)

        with frozen_time("2025-01-01 00:00:00"):
            oracle.update_canary(Decimal("100.0"), datetime.now(timezone.utc))

        with frozen_time("2025-01-01 00:00:01"):
            assert await oracle.lamports_to_usd(LAMPORTS_PER_SOL) == Decimal("100.0")


class TestResourceManagement:
    @pytest.mark.asyncio
    async def test_close_is_noop(self, oracle: PriceOracle):
        """close() is a no-op (no HTTP clients)."""
        await oracle.close()
