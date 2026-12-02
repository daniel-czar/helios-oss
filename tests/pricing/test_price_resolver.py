from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from typing import Optional
from unittest.mock import create_autospec

import pytest

from helios.constants import (
    USDC_MINT_ADDRESS,
    USD1_MINT_ADDRESS,
    WSOL_MINT_ADDRESS,
)
from helios.database.trading import TradingDataAccess
from helios.pricing.price_resolver import PriceResolver


class _Oracle:
    async def get_best_effort_sol_usd(self) -> Optional[Decimal]:
        raise NotImplementedError


def _make_snapshot(
    *,
    token1_address: str = "TOKEN1",
    token2_address: str = USDC_MINT_ADDRESS,
    token1_price_vs_token2: Decimal = Decimal("1"),
    token2_price_vs_token1: Decimal = Decimal("1"),
    timestamp: datetime,
) -> dict[str, object]:
    return {
        "token1_address": token1_address,
        "token2_address": token2_address,
        "token1_price_vs_token2": token1_price_vs_token2,
        "token2_price_vs_token1": token2_price_vs_token1,
        "timestamp": timestamp,
    }


class TestCalculateUsdMetrics:
    def test_usdc_quote_returns_tvl_quote(self) -> None:
        """USDC-quoted TVL maps directly to USD liquidity."""
        snapshot = {"tvl_quote": Decimal("100.0"), "quote_mint": USDC_MINT_ADDRESS}
        out = PriceResolver.calculate_usd_metrics(snapshot, sol_price=None)
        assert out["liquidity_usd"] == Decimal("100.0")

    def test_usd1_quote_returns_tvl_quote(self) -> None:
        """USD1-quoted TVL maps directly to USD liquidity."""
        snapshot = {"tvl_quote": Decimal("75.0"), "quote_mint": USD1_MINT_ADDRESS}
        out = PriceResolver.calculate_usd_metrics(snapshot, sol_price=None)
        assert out["liquidity_usd"] == Decimal("75.0")

    def test_wsol_quote_multiplies_by_sol_price(self) -> None:
        """WSOL-quoted TVL is converted to USD using SOL/USD."""
        snapshot = {"tvl_quote": Decimal("10.0"), "quote_mint": WSOL_MINT_ADDRESS}
        out = PriceResolver.calculate_usd_metrics(snapshot, sol_price=Decimal("150"))
        assert out["liquidity_usd"] == Decimal("1500.0")

    def test_resolved_settlement_mint_input_is_orientation_agnostic(self) -> None:
        """Resolved settlement-side inputs behave the same as legacy token2 inputs."""
        snapshot = {
            "tvl_quote": Decimal("4.0"),
            "quote_mint": WSOL_MINT_ADDRESS,
            "settlement_side": "token1",
        }
        out = PriceResolver.calculate_usd_metrics(snapshot, sol_price=Decimal("150"))
        assert out["liquidity_usd"] == Decimal("600.0")

    def test_wsol_quote_without_sol_price_returns_none(self) -> None:
        """WSOL-quoted TVL returns None when SOL/USD is unavailable."""
        snapshot = {"tvl_quote": Decimal("10.0"), "quote_mint": WSOL_MINT_ADDRESS}
        out = PriceResolver.calculate_usd_metrics(snapshot, sol_price=None)
        assert out["liquidity_usd"] is None

    def test_unsupported_quote_returns_none(self) -> None:
        """Unsupported quotes intentionally return None."""
        snapshot = {"tvl_quote": Decimal("10.0"), "quote_mint": "UNKNOWN"}
        out = PriceResolver.calculate_usd_metrics(snapshot, sol_price=Decimal("150"))
        assert out["liquidity_usd"] is None

    def test_non_decimal_tvl_quote_returns_none(self) -> None:
        """Non-Decimal TVL values are treated as invalid."""
        snapshot = {"tvl_quote": "10.0", "quote_mint": USDC_MINT_ADDRESS}
        out = PriceResolver.calculate_usd_metrics(snapshot, sol_price=None)
        assert out["liquidity_usd"] is None


class TestGetTokenPriceUsd:
    @pytest.mark.asyncio
    async def test_token1_usdc_quote_returns_price_and_metadata(
        self, frozen_time
    ) -> None:
        """Token1 priced in USDC returns Decimal USD price with metadata."""
        with frozen_time("2024-01-15 12:00:00"):
            ts = datetime.now(timezone.utc) - timedelta(seconds=10)

            trading = create_autospec(TradingDataAccess, instance=True, spec_set=True)
            trading.get_latest_pool_snapshot_with_tokens.return_value = _make_snapshot(
                token1_address="TKN1",
                token2_address=USDC_MINT_ADDRESS,
                token1_price_vs_token2=Decimal("1.25"),
                token2_price_vs_token1=Decimal("0.8"),
                timestamp=ts,
            )
            oracle = create_autospec(_Oracle, instance=True, spec_set=True)
            config = SimpleNamespace()

            resolver = PriceResolver(trading, oracle, config)
            out = await resolver.get_token_price_usd("POOL", "TKN1")

        assert out is not None
        assert out["price_usd"] == Decimal("1.25")
        assert out["quote_mint"] == USDC_MINT_ADDRESS
        assert out["orientation"] == "t1_vs_t2"
        assert out["source"] == "pool_timeseries"
        assert out["age_seconds"] == 10

    @pytest.mark.asyncio
    async def test_token2_usdc_quote_returns_price(self, frozen_time) -> None:
        """Token2 priced against USDC-as-token1 uses token2_price_vs_token1."""
        with frozen_time("2024-01-15 12:00:00"):
            ts = datetime.now(timezone.utc) - timedelta(seconds=5)

            trading = create_autospec(TradingDataAccess, instance=True, spec_set=True)
            trading.get_latest_pool_snapshot_with_tokens.return_value = _make_snapshot(
                token1_address=USDC_MINT_ADDRESS,
                token2_address="TKN2",
                token1_price_vs_token2=Decimal("0.5"),
                token2_price_vs_token1=Decimal("2.0"),
                timestamp=ts,
            )
            oracle = create_autospec(_Oracle, instance=True, spec_set=True)
            config = SimpleNamespace()
            resolver = PriceResolver(trading, oracle, config)

            out = await resolver.get_token_price_usd("POOL", "TKN2")

        assert out is not None
        assert out["price_usd"] == Decimal("2.0")
        assert out["quote_mint"] == USDC_MINT_ADDRESS
        assert out["orientation"] == "t2_vs_t1"
        assert out["age_seconds"] == 5

    @pytest.mark.asyncio
    async def test_token1_usd1_quote_returns_price_and_metadata(
        self, frozen_time
    ) -> None:
        """Token1 priced in USD1 returns direct USD parity without oracle lookup."""
        with frozen_time("2024-01-15 12:00:00"):
            ts = datetime.now(timezone.utc) - timedelta(seconds=10)

            trading = create_autospec(TradingDataAccess, instance=True, spec_set=True)
            trading.get_latest_pool_snapshot_with_tokens.return_value = _make_snapshot(
                token1_address="TKN1",
                token2_address=USD1_MINT_ADDRESS,
                token1_price_vs_token2=Decimal("1.25"),
                token2_price_vs_token1=Decimal("0.8"),
                timestamp=ts,
            )
            oracle = create_autospec(_Oracle, instance=True, spec_set=True)
            config = SimpleNamespace()

            resolver = PriceResolver(trading, oracle, config)
            out = await resolver.get_token_price_usd("POOL", "TKN1")

        assert out is not None
        assert out["price_usd"] == Decimal("1.25")
        assert out["quote_mint"] == USD1_MINT_ADDRESS
        assert out["orientation"] == "t1_vs_t2"
        assert out["source"] == "pool_timeseries"
        assert out["age_seconds"] == 10
        oracle.get_best_effort_sol_usd.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_token2_usd1_quote_returns_price(self, frozen_time) -> None:
        """When USD1 is token1, token2 pricing still resolves directly to USD."""
        with frozen_time("2024-01-15 12:00:00"):
            ts = datetime.now(timezone.utc) - timedelta(seconds=5)

            trading = create_autospec(TradingDataAccess, instance=True, spec_set=True)
            trading.get_latest_pool_snapshot_with_tokens.return_value = _make_snapshot(
                token1_address=USD1_MINT_ADDRESS,
                token2_address="TKN2",
                token1_price_vs_token2=Decimal("0.5"),
                token2_price_vs_token1=Decimal("2.0"),
                timestamp=ts,
            )
            oracle = create_autospec(_Oracle, instance=True, spec_set=True)
            config = SimpleNamespace()
            resolver = PriceResolver(trading, oracle, config)

            out = await resolver.get_token_price_usd("POOL", "TKN2")

        assert out is not None
        assert out["price_usd"] == Decimal("2.0")
        assert out["quote_mint"] == USD1_MINT_ADDRESS
        assert out["orientation"] == "t2_vs_t1"
        assert out["age_seconds"] == 5
        oracle.get_best_effort_sol_usd.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_token1_wsol_quote_uses_oracle_sol_price(self, frozen_time) -> None:
        """WSOL quote converts via oracle SOL/USD."""
        with frozen_time("2024-01-15 12:00:00"):
            ts = datetime.now(timezone.utc) - timedelta(seconds=10)

            trading = create_autospec(TradingDataAccess, instance=True, spec_set=True)
            trading.get_latest_pool_snapshot_with_tokens.return_value = _make_snapshot(
                token1_address="TOKENX",
                token2_address=WSOL_MINT_ADDRESS,
                token1_price_vs_token2=Decimal("0.5"),  # 0.5 SOL per TOKENX
                token2_price_vs_token1=Decimal("2.0"),
                timestamp=ts,
            )
            oracle = create_autospec(_Oracle, instance=True, spec_set=True)
            oracle.get_best_effort_sol_usd.return_value = Decimal("100")
            config = SimpleNamespace()
            resolver = PriceResolver(trading, oracle, config)

            out = await resolver.get_token_price_usd("POOL", "TOKENX")

        assert out is not None
        assert out["price_usd"] == Decimal("50.0")
        assert out["quote_mint"] == WSOL_MINT_ADDRESS
        assert out["orientation"] == "t1_vs_t2"
        oracle.get_best_effort_sol_usd.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_token2_wsol_quote_uses_oracle_sol_price(self, frozen_time) -> None:
        """When WSOL is token1, token2 pricing uses token2_price_vs_token1."""
        with frozen_time("2024-01-15 12:00:00"):
            ts = datetime.now(timezone.utc) - timedelta(seconds=10)

            trading = create_autospec(TradingDataAccess, instance=True, spec_set=True)
            trading.get_latest_pool_snapshot_with_tokens.return_value = _make_snapshot(
                token1_address=WSOL_MINT_ADDRESS,
                token2_address="TOKENY",
                token1_price_vs_token2=Decimal("0.5"),
                token2_price_vs_token1=Decimal("2.0"),  # 2 SOL per TOKENY
                timestamp=ts,
            )
            oracle = create_autospec(_Oracle, instance=True, spec_set=True)
            oracle.get_best_effort_sol_usd.return_value = Decimal("150")
            config = SimpleNamespace()
            resolver = PriceResolver(trading, oracle, config)

            out = await resolver.get_token_price_usd("POOL", "TOKENY")

        assert out is not None
        assert out["price_usd"] == Decimal("300.0")
        assert out["quote_mint"] == WSOL_MINT_ADDRESS
        assert out["orientation"] == "t2_vs_t1"
        oracle.get_best_effort_sol_usd.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_custom_ttl_parameter_overrides_default(self, frozen_time) -> None:
        """freshness_ttl_seconds overrides the default TTL."""
        with frozen_time("2024-01-15 12:00:00"):
            ts = datetime.now(timezone.utc) - timedelta(seconds=45)

            trading = create_autospec(TradingDataAccess, instance=True, spec_set=True)
            trading.get_latest_pool_snapshot_with_tokens.return_value = _make_snapshot(
                token1_address="TOKEN",
                token2_address=USDC_MINT_ADDRESS,
                timestamp=ts,
            )
            oracle = create_autospec(_Oracle, instance=True, spec_set=True)
            config = SimpleNamespace()
            resolver = PriceResolver(trading, oracle, config)

            stale_out = await resolver.get_token_price_usd(
                "POOL", "TOKEN", freshness_ttl_seconds=30
            )
            fresh_out = await resolver.get_token_price_usd(
                "POOL", "TOKEN", freshness_ttl_seconds=60
            )

        assert stale_out is None
        assert fresh_out is not None

    @pytest.mark.asyncio
    async def test_config_freshness_attributes_do_not_change_default_ttl(
        self, frozen_time
    ) -> None:
        """Config attributes named like freshness thresholds do not loosen the TTL."""
        with frozen_time("2024-01-15 12:00:00"):
            ts = datetime.now(timezone.utc) - timedelta(seconds=120)

            trading = create_autospec(TradingDataAccess, instance=True, spec_set=True)
            trading.get_latest_pool_snapshot_with_tokens.return_value = _make_snapshot(
                token1_address="TOKEN",
                token2_address=USDC_MINT_ADDRESS,
                timestamp=ts,
            )
            oracle = create_autospec(_Oracle, instance=True, spec_set=True)
            config = SimpleNamespace(
                SOL_QUOTE_FRESHNESS_THRESHOLD=300,
                LIQUIDITY_FRESHNESS_THRESHOLD_SECONDS=300,
            )
            resolver = PriceResolver(trading, oracle, config)

            out = await resolver.get_token_price_usd("POOL", "TOKEN")

        assert out is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("age_seconds", "accepted"), [(59, True), (61, False)])
    async def test_default_ttl_is_price_resolver_freshness_constant(
        self, frozen_time, age_seconds: int, accepted: bool
    ) -> None:
        """Without an explicit TTL the resolver accepts snapshots up to 60 s old."""
        from helios.constants import PRICE_RESOLVER_FRESHNESS_TTL_SECONDS

        assert PRICE_RESOLVER_FRESHNESS_TTL_SECONDS == 60
        with frozen_time("2024-01-15 12:00:00"):
            ts = datetime.now(timezone.utc) - timedelta(seconds=age_seconds)

            trading = create_autospec(TradingDataAccess, instance=True, spec_set=True)
            trading.get_latest_pool_snapshot_with_tokens.return_value = _make_snapshot(
                token1_address="TOKEN",
                token2_address=USDC_MINT_ADDRESS,
                timestamp=ts,
            )
            oracle = create_autospec(_Oracle, instance=True, spec_set=True)
            resolver = PriceResolver(trading, oracle, SimpleNamespace())

            out = await resolver.get_token_price_usd("POOL", "TOKEN")

        assert (out is not None) is accepted

    @pytest.mark.asyncio
    async def test_naive_timestamp_is_assumed_utc(self, frozen_time) -> None:
        """Naive timestamps are treated as UTC for age and returned tzinfo."""
        with frozen_time("2024-01-15 12:00:00"):
            naive_ts = datetime(2024, 1, 15, 11, 59, 50)  # noqa: DTZ001

            trading = create_autospec(TradingDataAccess, instance=True, spec_set=True)
            trading.get_latest_pool_snapshot_with_tokens.return_value = _make_snapshot(
                token1_address="TOKEN",
                token2_address=USDC_MINT_ADDRESS,
                timestamp=naive_ts,
            )
            oracle = create_autospec(_Oracle, instance=True, spec_set=True)
            config = SimpleNamespace()
            resolver = PriceResolver(trading, oracle, config)

            out = await resolver.get_token_price_usd("POOL", "TOKEN")

        assert out is not None
        assert out["timestamp"].tzinfo == timezone.utc
        assert out["age_seconds"] == 10

    @pytest.mark.asyncio
    async def test_stale_snapshot_returns_none(self, frozen_time) -> None:
        """Snapshots older than TTL are rejected."""
        with frozen_time("2024-01-15 12:00:00"):
            ts = datetime.now(timezone.utc) - timedelta(seconds=61)

            trading = create_autospec(TradingDataAccess, instance=True, spec_set=True)
            trading.get_latest_pool_snapshot_with_tokens.return_value = _make_snapshot(
                token1_address="TOKEN",
                token2_address=USDC_MINT_ADDRESS,
                timestamp=ts,
            )
            oracle = create_autospec(_Oracle, instance=True, spec_set=True)
            config = SimpleNamespace()
            resolver = PriceResolver(trading, oracle, config)

            out = await resolver.get_token_price_usd(
                "POOL", "TOKEN", freshness_ttl_seconds=60
            )

        assert out is None

    @pytest.mark.asyncio
    async def test_negative_ttl_bypasses_freshness_check(self, frozen_time) -> None:
        """Negative TTL values disable freshness rejection for narrow override flows."""
        with frozen_time("2024-01-15 12:00:00"):
            ts = datetime.now(timezone.utc) - timedelta(seconds=600)

            trading = create_autospec(TradingDataAccess, instance=True, spec_set=True)
            trading.get_latest_pool_snapshot_with_tokens.return_value = _make_snapshot(
                token1_address="TOKEN",
                token2_address=USDC_MINT_ADDRESS,
                timestamp=ts,
            )
            oracle = create_autospec(_Oracle, instance=True, spec_set=True)
            config = SimpleNamespace()
            resolver = PriceResolver(trading, oracle, config)

            out = await resolver.get_token_price_usd(
                "POOL", "TOKEN", freshness_ttl_seconds=-1
            )

        assert out is not None
        assert out["price_usd"] == Decimal("1")
        assert out["age_seconds"] == 600

    @pytest.mark.asyncio
    async def test_unsupported_quote_mint_returns_none(self, frozen_time) -> None:
        """Only direct-USD mints and WSOL are supported quote mints."""
        with frozen_time("2024-01-15 12:00:00"):
            ts = datetime.now(timezone.utc)

            trading = create_autospec(TradingDataAccess, instance=True, spec_set=True)
            trading.get_latest_pool_snapshot_with_tokens.return_value = _make_snapshot(
                token1_address="TOKEN",
                token2_address="UNKNOWN_QUOTE",
                timestamp=ts,
            )
            oracle = create_autospec(_Oracle, instance=True, spec_set=True)
            config = SimpleNamespace()
            resolver = PriceResolver(trading, oracle, config)

            out = await resolver.get_token_price_usd("POOL", "TOKEN")

        assert out is None

    @pytest.mark.asyncio
    async def test_unknown_token_mint_returns_none(self, frozen_time) -> None:
        """token_mint must match token1_address or token2_address."""
        with frozen_time("2024-01-15 12:00:00"):
            ts = datetime.now(timezone.utc)

            trading = create_autospec(TradingDataAccess, instance=True, spec_set=True)
            trading.get_latest_pool_snapshot_with_tokens.return_value = _make_snapshot(
                token1_address="TOKEN1",
                token2_address=USDC_MINT_ADDRESS,
                timestamp=ts,
            )
            oracle = create_autospec(_Oracle, instance=True, spec_set=True)
            config = SimpleNamespace()
            resolver = PriceResolver(trading, oracle, config)

            out = await resolver.get_token_price_usd("POOL", "OTHER_TOKEN")

        assert out is None

    @pytest.mark.asyncio
    async def test_non_decimal_price_returns_none(self, frozen_time) -> None:
        """Non-Decimal pool price values are treated as missing."""
        with frozen_time("2024-01-15 12:00:00"):
            ts = datetime.now(timezone.utc)

            trading = create_autospec(TradingDataAccess, instance=True, spec_set=True)
            snapshot = _make_snapshot(
                token1_address="TOKEN",
                token2_address=USDC_MINT_ADDRESS,
                timestamp=ts,
            )
            snapshot["token1_price_vs_token2"] = "1.0"
            trading.get_latest_pool_snapshot_with_tokens.return_value = snapshot

            oracle = create_autospec(_Oracle, instance=True, spec_set=True)
            config = SimpleNamespace()
            resolver = PriceResolver(trading, oracle, config)

            out = await resolver.get_token_price_usd("POOL", "TOKEN")

        assert out is None

    @pytest.mark.asyncio
    async def test_wsol_quote_oracle_none_returns_none(self, frozen_time) -> None:
        """WSOL quote requires a SOL/USD oracle value."""
        with frozen_time("2024-01-15 12:00:00"):
            ts = datetime.now(timezone.utc)

            trading = create_autospec(TradingDataAccess, instance=True, spec_set=True)
            trading.get_latest_pool_snapshot_with_tokens.return_value = _make_snapshot(
                token1_address="TOKEN",
                token2_address=WSOL_MINT_ADDRESS,
                token1_price_vs_token2=Decimal("0.01"),
                timestamp=ts,
            )
            oracle = create_autospec(_Oracle, instance=True, spec_set=True)
            oracle.get_best_effort_sol_usd.return_value = None
            config = SimpleNamespace()
            resolver = PriceResolver(trading, oracle, config)

            out = await resolver.get_token_price_usd("POOL", "TOKEN")

        assert out is None

    @pytest.mark.asyncio
    async def test_db_exception_returns_none(self) -> None:
        """DB errors are swallowed and return None (best-effort behavior)."""
        trading = create_autospec(TradingDataAccess, instance=True, spec_set=True)
        trading.get_latest_pool_snapshot_with_tokens.side_effect = RuntimeError(
            "db down"
        )

        oracle = create_autospec(_Oracle, instance=True, spec_set=True)
        config = SimpleNamespace()
        resolver = PriceResolver(trading, oracle, config)

        out = await resolver.get_token_price_usd("POOL", "TOKEN")
        assert out is None

    @pytest.mark.asyncio
    async def test_missing_snapshot_returns_none(self) -> None:
        """Missing snapshot data returns None."""
        trading = create_autospec(TradingDataAccess, instance=True, spec_set=True)
        trading.get_latest_pool_snapshot_with_tokens.return_value = None

        oracle = create_autospec(_Oracle, instance=True, spec_set=True)
        config = SimpleNamespace()
        resolver = PriceResolver(trading, oracle, config)

        out = await resolver.get_token_price_usd("POOL", "TOKEN")
        assert out is None

    @pytest.mark.asyncio
    async def test_invalid_timestamp_type_returns_none(self) -> None:
        """Snapshots without a datetime timestamp are rejected."""
        trading = create_autospec(TradingDataAccess, instance=True, spec_set=True)
        trading.get_latest_pool_snapshot_with_tokens.return_value = {
            "timestamp": "not-a-datetime",
            "token1_address": "TOKEN",
            "token2_address": USDC_MINT_ADDRESS,
            "token1_price_vs_token2": Decimal("1"),
            "token2_price_vs_token1": Decimal("1"),
        }

        oracle = create_autospec(_Oracle, instance=True, spec_set=True)
        config = SimpleNamespace()
        resolver = PriceResolver(trading, oracle, config)

        out = await resolver.get_token_price_usd("POOL", "TOKEN")
        assert out is None
