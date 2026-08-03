# tests/backfill/test_sol_usd_cache.py
"""
Comprehensive test suite for SOLUSDCache.

Tests the CoinGecko-backed SOL/USD price cache used by the backfill orchestrator
for converting SOL-denominated values to USD.
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import MagicMock, patch, AsyncMock
from types import SimpleNamespace
import pytest

from helios.backfill.sol_usd_cache import SOLUSDCache, get_cache, SOLANA_COIN_ID


def _make_config(
    api_key: str | None = "test_api_key",
    base_url: str = "https://api.coingecko.com/api/v3",
) -> SimpleNamespace:
    """Build a minimal config object with the AppConfig-backed CoinGecko fields."""

    return SimpleNamespace(
        COINGECKO_API_KEY=api_key,
        COINGECKO_API_BASE_URL=base_url,
    )


# ====================== FIXTURES ======================


@pytest.fixture
def cache():
    """Create a fresh SOLUSDCache instance."""
    return SOLUSDCache()


@pytest.fixture
def mock_config():
    """Mock config with CoinGecko settings."""
    return _make_config()


@pytest.fixture
def sample_prices():
    """Sample hourly prices for testing."""
    base_time = datetime(2024, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    return {
        base_time: Decimal("100.00"),
        base_time + timedelta(hours=1): Decimal("101.50"),
        base_time + timedelta(hours=2): Decimal("99.75"),
        base_time + timedelta(hours=3): Decimal("102.00"),
        base_time + timedelta(hours=4): Decimal("98.50"),
    }


@pytest.fixture
def cache_with_prices(cache, sample_prices):
    """Cache pre-populated with sample prices."""
    cache._prices = sample_prices.copy()
    cache._min_ts = min(sample_prices.keys())
    cache._max_ts = max(sample_prices.keys())
    return cache


# ====================== INITIALIZATION TESTS ======================


class TestSOLUSDCacheInit:
    """Test SOLUSDCache initialization."""

    def test_init_creates_empty_prices_dict(self, cache):
        """Should initialize with empty prices dictionary."""
        assert cache._prices == {}

    def test_init_sets_none_timestamps(self, cache):
        """Should initialize min/max timestamps as None."""
        assert cache._min_ts is None
        assert cache._max_ts is None

    def test_is_loaded_false_when_empty(self, cache):
        """is_loaded should be False for empty cache."""
        assert cache.is_loaded is False

    def test_is_loaded_true_when_populated(self, cache_with_prices):
        """is_loaded should be True when prices are loaded."""
        assert cache_with_prices.is_loaded is True

    def test_len_returns_price_count(self, cache_with_prices, sample_prices):
        """__len__ should return number of prices."""
        assert len(cache_with_prices) == len(sample_prices)

    def test_len_zero_when_empty(self, cache):
        """__len__ should return 0 for empty cache."""
        assert len(cache) == 0


# ====================== COVERAGE PROPERTY TESTS ======================


class TestCoverageProperty:
    """Test coverage property."""

    def test_coverage_none_when_empty(self, cache):
        """coverage should be None when cache is empty."""
        assert cache.coverage is None

    def test_coverage_returns_min_max(self, cache_with_prices):
        """coverage should return (min, max) timestamps tuple."""
        coverage = cache_with_prices.coverage
        assert coverage is not None
        assert len(coverage) == 2
        assert coverage[0] <= coverage[1]

    def test_coverage_reflects_actual_range(self, cache_with_prices, sample_prices):
        """coverage should reflect actual loaded price range."""
        min_ts = min(sample_prices.keys())
        max_ts = max(sample_prices.keys())
        coverage = cache_with_prices.coverage

        assert coverage[0] == min_ts
        assert coverage[1] == max_ts


# ====================== GET TESTS ======================


class TestGet:
    """Test get method for price lookup."""

    def test_get_returns_none_when_empty(self, cache):
        """Should return None when cache is empty."""
        ts = datetime(2024, 1, 1, 12, 30, 0, tzinfo=timezone.utc)
        assert cache.get(ts) is None

    def test_get_exact_hour_match(self, cache_with_prices):
        """Should return exact price when hour matches."""
        ts = datetime(2024, 1, 1, 1, 0, 0, tzinfo=timezone.utc)
        result = cache_with_prices.get(ts)
        assert result == Decimal("101.50")

    def test_get_normalizes_to_hour_boundary(self, cache_with_prices):
        """Should normalize timestamp to hour boundary for lookup."""
        # Timestamp at 1:30:45 should look up 1:00:00
        ts = datetime(2024, 1, 1, 1, 30, 45, tzinfo=timezone.utc)
        result = cache_with_prices.get(ts)
        assert result == Decimal("101.50")

    def test_get_returns_none_for_missing_hour(self, cache_with_prices):
        """Should return None if hour is not in cache."""
        ts = datetime(2024, 1, 1, 10, 0, 0, tzinfo=timezone.utc)  # Not in sample
        result = cache_with_prices.get(ts)
        assert result is None

    def test_get_handles_naive_timestamp(self, cache_with_prices):
        """Should handle naive (no tzinfo) timestamps by assuming UTC."""
        ts = datetime(2024, 1, 1, 2, 0, 0)  # No timezone
        result = cache_with_prices.get(ts)
        assert result == Decimal("99.75")

    def test_get_clears_minutes_and_seconds(self, cache_with_prices):
        """Should clear minutes, seconds, and microseconds."""
        ts = datetime(2024, 1, 1, 0, 59, 59, 999999, tzinfo=timezone.utc)
        result = cache_with_prices.get(ts)
        assert result == Decimal("100.00")


# ====================== GET_NEAREST TESTS ======================


class TestGetNearest:
    """Test get_nearest method for finding closest price."""

    def test_get_nearest_returns_none_when_empty(self, cache):
        """Should return None when cache is empty."""
        ts = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        assert cache.get_nearest(ts) is None

    def test_get_nearest_returns_exact_match_first(self, cache_with_prices):
        """Should return exact match when available."""
        ts = datetime(2024, 1, 1, 2, 0, 0, tzinfo=timezone.utc)
        result = cache_with_prices.get_nearest(ts)

        assert result is not None
        assert result[0] == ts
        assert result[1] == Decimal("99.75")

    def test_get_nearest_finds_closest_when_no_exact(self, cache_with_prices):
        """Should find closest price when exact hour is missing."""
        # Request hour 1:30 which doesn't exist; closest is hour 1 or 2
        ts = datetime(2024, 1, 1, 1, 30, 0, tzinfo=timezone.utc)
        result = cache_with_prices.get_nearest(ts)

        assert result is not None
        # Should be hour 1 (101.50) or hour 2 (99.75)
        assert result[0] in [
            datetime(2024, 1, 1, 1, 0, 0, tzinfo=timezone.utc),
            datetime(2024, 1, 1, 2, 0, 0, tzinfo=timezone.utc),
        ]

    def test_get_nearest_returns_timestamp_and_price(self, cache_with_prices):
        """Should return tuple of (timestamp, price)."""
        ts = datetime(2024, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        result = cache_with_prices.get_nearest(ts)

        assert isinstance(result, tuple)
        assert len(result) == 2
        assert isinstance(result[0], datetime)
        assert isinstance(result[1], Decimal)

    def test_get_nearest_handles_naive_timestamp(self, cache_with_prices):
        """Should handle naive timestamps by assuming UTC."""
        ts = datetime(2024, 1, 1, 0, 0, 0)  # No timezone
        result = cache_with_prices.get_nearest(ts)

        assert result is not None
        assert result[1] == Decimal("100.00")


# ====================== TO_LIST TESTS ======================


class TestToList:
    """Test to_list export method."""

    def test_to_list_empty_cache(self, cache):
        """Should return empty list for empty cache."""
        assert cache.to_list() == []

    def test_to_list_returns_sorted_tuples(self, cache_with_prices):
        """Should return sorted list of (timestamp, price) tuples."""
        result = cache_with_prices.to_list()

        assert len(result) == 5
        # Check sorted order
        for i in range(len(result) - 1):
            assert result[i][0] < result[i + 1][0]

    def test_to_list_contains_all_prices(self, cache_with_prices, sample_prices):
        """Should contain all loaded prices."""
        result = cache_with_prices.to_list()
        prices_dict = dict(result)

        for ts, price in sample_prices.items():
            assert ts in prices_dict
            assert prices_dict[ts] == price


# ====================== LOAD TESTS ======================


class TestLoad:
    """Test async load method."""

    @pytest.mark.asyncio
    async def test_load_raises_on_naive_timestamps(self, cache, mock_config):
        """Should raise ValueError for naive timestamps."""
        start = datetime(2024, 1, 1)  # No timezone
        end = datetime(2024, 1, 2, tzinfo=timezone.utc)

        with patch("helios.backfill.sol_usd_cache.config", mock_config):
            with pytest.raises(ValueError, match="timezone-aware"):
                await cache.load(start, end)

    @pytest.mark.asyncio
    async def test_load_raises_on_no_api_key(self, cache):
        """Should raise ValueError if API key not configured."""
        start = datetime(2024, 1, 1, tzinfo=timezone.utc)
        end = datetime(2024, 1, 2, tzinfo=timezone.utc)

        mock_cfg = _make_config(api_key=None)

        with patch("helios.backfill.sol_usd_cache.config", mock_cfg):
            with pytest.raises(ValueError, match="COINGECKO_API_KEY"):
                await cache.load(start, end)

    @pytest.mark.asyncio
    async def test_load_makes_correct_api_request(self, cache, mock_config):
        """Should make request with correct URL and params."""
        start = datetime(2024, 1, 1, tzinfo=timezone.utc)
        end = datetime(2024, 1, 2, tzinfo=timezone.utc)

        mock_response = MagicMock()
        mock_response.json.return_value = {
            "prices": [
                [int(start.timestamp()) * 1000, 100.0],
            ]
        }
        mock_response.raise_for_status = MagicMock()

        with patch("helios.backfill.sol_usd_cache.config", mock_config):
            with patch("httpx.AsyncClient") as mock_client:
                mock_instance = AsyncMock()
                mock_instance.get.return_value = mock_response
                mock_client.return_value.__aenter__.return_value = mock_instance

                await cache.load(start, end)

                # Verify the call was made
                mock_instance.get.assert_called_once()
                call_args = mock_instance.get.call_args

                # Check URL contains solana coin id
                assert SOLANA_COIN_ID in call_args[0][0]

                # Check params
                params = call_args[1]["params"]
                assert params["vs_currency"] == "usd"
                assert params["from"] == int(start.timestamp())
                assert params["to"] == int(end.timestamp())

    @pytest.mark.asyncio
    async def test_load_parses_prices_correctly(self, cache, mock_config):
        """Should correctly parse and store prices from response."""
        start = datetime(2024, 1, 1, tzinfo=timezone.utc)
        end = datetime(2024, 1, 2, tzinfo=timezone.utc)

        prices_data = [
            [int(start.timestamp()) * 1000, 100.5],
            [int((start + timedelta(hours=1)).timestamp()) * 1000, 101.75],
        ]

        mock_response = MagicMock()
        mock_response.json.return_value = {"prices": prices_data}
        mock_response.raise_for_status = MagicMock()

        with patch("helios.backfill.sol_usd_cache.config", mock_config):
            with patch("httpx.AsyncClient") as mock_client:
                mock_instance = AsyncMock()
                mock_instance.get.return_value = mock_response
                mock_client.return_value.__aenter__.return_value = mock_instance

                count = await cache.load(start, end)

                assert count == 2
                assert len(cache) == 2
                assert cache.is_loaded

    @pytest.mark.asyncio
    async def test_load_normalizes_to_hour_boundary(self, cache, mock_config):
        """Should normalize prices to hour boundaries."""
        start = datetime(2024, 1, 1, tzinfo=timezone.utc)
        end = datetime(2024, 1, 2, tzinfo=timezone.utc)

        # Price at minute 30 should be normalized to hour
        prices_data = [
            [int((start.replace(minute=30)).timestamp()) * 1000, 100.0],
        ]

        mock_response = MagicMock()
        mock_response.json.return_value = {"prices": prices_data}
        mock_response.raise_for_status = MagicMock()

        with patch("helios.backfill.sol_usd_cache.config", mock_config):
            with patch("httpx.AsyncClient") as mock_client:
                mock_instance = AsyncMock()
                mock_instance.get.return_value = mock_response
                mock_client.return_value.__aenter__.return_value = mock_instance

                await cache.load(start, end)

                # Should be stored at hour boundary
                hourly_ts = start.replace(minute=0, second=0, microsecond=0)
                assert cache.get(hourly_ts) == Decimal("100.0")

    @pytest.mark.asyncio
    async def test_load_raises_on_empty_response(self, cache, mock_config):
        """Should raise ValueError on empty prices array."""
        start = datetime(2024, 1, 1, tzinfo=timezone.utc)
        end = datetime(2024, 1, 2, tzinfo=timezone.utc)

        mock_response = MagicMock()
        mock_response.json.return_value = {"prices": []}
        mock_response.raise_for_status = MagicMock()

        with patch("helios.backfill.sol_usd_cache.config", mock_config):
            with patch("httpx.AsyncClient") as mock_client:
                mock_instance = AsyncMock()
                mock_instance.get.return_value = mock_response
                mock_client.return_value.__aenter__.return_value = mock_instance

                with pytest.raises(ValueError, match="empty prices"):
                    await cache.load(start, end)

    @pytest.mark.asyncio
    async def test_load_clears_previous_data(self, cache, mock_config, sample_prices):
        """Should clear previous prices before loading new ones."""
        # Pre-populate cache
        cache._prices = sample_prices.copy()
        assert len(cache) == 5

        start = datetime(2024, 6, 1, tzinfo=timezone.utc)
        end = datetime(2024, 6, 2, tzinfo=timezone.utc)

        prices_data = [
            [int(start.timestamp()) * 1000, 200.0],
        ]

        mock_response = MagicMock()
        mock_response.json.return_value = {"prices": prices_data}
        mock_response.raise_for_status = MagicMock()

        with patch("helios.backfill.sol_usd_cache.config", mock_config):
            with patch("httpx.AsyncClient") as mock_client:
                mock_instance = AsyncMock()
                mock_instance.get.return_value = mock_response
                mock_client.return_value.__aenter__.return_value = mock_instance

                await cache.load(start, end)

                # Old data should be gone, only new data present
                assert len(cache) == 1
                assert cache.get(start) == Decimal("200.0")

    @pytest.mark.asyncio
    async def test_load_sets_min_max_timestamps(self, cache, mock_config):
        """Should set _min_ts and _max_ts after loading."""
        start = datetime(2024, 1, 1, tzinfo=timezone.utc)
        end = datetime(2024, 1, 2, tzinfo=timezone.utc)

        prices_data = [
            [int(start.timestamp()) * 1000, 100.0],
            [int((start + timedelta(hours=3)).timestamp()) * 1000, 103.0],
            [int((start + timedelta(hours=1)).timestamp()) * 1000, 101.0],
        ]

        mock_response = MagicMock()
        mock_response.json.return_value = {"prices": prices_data}
        mock_response.raise_for_status = MagicMock()

        with patch("helios.backfill.sol_usd_cache.config", mock_config):
            with patch("httpx.AsyncClient") as mock_client:
                mock_instance = AsyncMock()
                mock_instance.get.return_value = mock_response
                mock_client.return_value.__aenter__.return_value = mock_instance

                await cache.load(start, end)

                assert cache._min_ts == start
                assert cache._max_ts == start + timedelta(hours=3)

    @pytest.mark.asyncio
    async def test_load_uses_pro_header_for_pro_api(self, cache):
        """Should use x-cg-pro-api-key header for pro API."""
        start = datetime(2024, 1, 1, tzinfo=timezone.utc)
        end = datetime(2024, 1, 2, tzinfo=timezone.utc)

        mock_cfg = _make_config(
            api_key="pro_key",
            base_url="https://pro-api.coingecko.com/api/v3",
        )

        mock_response = MagicMock()
        mock_response.json.return_value = {
            "prices": [[int(start.timestamp()) * 1000, 100.0]]
        }
        mock_response.raise_for_status = MagicMock()

        with patch("helios.backfill.sol_usd_cache.config", mock_cfg):
            with patch("httpx.AsyncClient") as mock_client:
                mock_instance = AsyncMock()
                mock_instance.get.return_value = mock_response
                mock_client.return_value.__aenter__.return_value = mock_instance

                await cache.load(start, end)

                call_kwargs = mock_instance.get.call_args[1]
                headers = call_kwargs.get("headers", {})
                assert "x-cg-pro-api-key" in headers

    @pytest.mark.asyncio
    async def test_load_uses_demo_header_for_public_api(self, cache, mock_config):
        """Should use x-cg-demo-api-key header for public API."""
        start = datetime(2024, 1, 1, tzinfo=timezone.utc)
        end = datetime(2024, 1, 2, tzinfo=timezone.utc)

        mock_response = MagicMock()
        mock_response.json.return_value = {
            "prices": [[int(start.timestamp()) * 1000, 100.0]]
        }
        mock_response.raise_for_status = MagicMock()

        with patch("helios.backfill.sol_usd_cache.config", mock_config):
            with patch("httpx.AsyncClient") as mock_client:
                mock_instance = AsyncMock()
                mock_instance.get.return_value = mock_response
                mock_client.return_value.__aenter__.return_value = mock_instance

                await cache.load(start, end)

                call_kwargs = mock_instance.get.call_args[1]
                headers = call_kwargs.get("headers", {})
                assert "x-cg-demo-api-key" in headers

    @pytest.mark.asyncio
    async def test_load_succeeds_even_if_logger_info_breaks(self, cache, mock_config):
        """Broken info logging must not replace a successful cache load."""
        start = datetime(2024, 1, 1, tzinfo=timezone.utc)
        end = datetime(2024, 1, 2, tzinfo=timezone.utc)

        mock_response = MagicMock()
        mock_response.json.return_value = {
            "prices": [
                [int(start.timestamp()) * 1000, 100.0],
                [int((start + timedelta(hours=1)).timestamp()) * 1000, 101.0],
            ]
        }
        mock_response.raise_for_status = MagicMock()
        broken_logger = MagicMock()
        broken_logger.info.side_effect = RuntimeError("log fail")

        with patch("helios.backfill.sol_usd_cache.config", mock_config):
            with patch("helios.backfill.sol_usd_cache.logger", broken_logger):
                with patch("httpx.AsyncClient") as mock_client:
                    mock_instance = AsyncMock()
                    mock_instance.get.return_value = mock_response
                    mock_client.return_value.__aenter__.return_value = mock_instance

                    count = await cache.load(start, end)

        assert count == 2
        assert cache.is_loaded is True
        assert cache.get(start) == Decimal("100.0")


# ====================== GET_CACHE SINGLETON TESTS ======================


class TestGetCacheSingleton:
    """Test get_cache singleton function."""

    def test_get_cache_returns_same_instance(self):
        """Should return the same instance on repeated calls."""
        # Reset singleton first
        import helios.backfill.sol_usd_cache as module

        module._default_cache = None

        cache1 = get_cache()
        cache2 = get_cache()

        assert cache1 is cache2

    def test_get_cache_creates_instance_if_none(self):
        """Should create instance if none exists."""
        import helios.backfill.sol_usd_cache as module

        module._default_cache = None

        cache = get_cache()

        assert cache is not None
        assert isinstance(cache, SOLUSDCache)


# ====================== EDGE CASES ======================


class TestEdgeCases:
    """Test edge cases and boundary conditions."""

    def test_decimal_precision_preserved(self, cache):
        """Should preserve Decimal precision."""
        ts = datetime(2024, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        precise_value = Decimal("123.456789012345")
        cache._prices[ts] = precise_value
        cache._min_ts = ts
        cache._max_ts = ts

        result = cache.get(ts)
        assert result == precise_value
        assert str(result) == "123.456789012345"

    def test_handles_single_price(self, cache):
        """Should handle cache with single price."""
        ts = datetime(2024, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        cache._prices[ts] = Decimal("100.0")
        cache._min_ts = ts
        cache._max_ts = ts

        assert len(cache) == 1
        assert cache.get(ts) == Decimal("100.0")
        assert cache.coverage == (ts, ts)

    def test_handles_dst_transitions(self, cache_with_prices):
        """Should handle timestamps around DST transitions correctly (UTC-based)."""
        # Since cache uses UTC, DST transitions shouldn't affect it
        # but we verify timezone handling
        ts = datetime(2024, 3, 10, 2, 30, 0, tzinfo=timezone.utc)  # Near US DST change
        result = cache_with_prices.get(ts)
        # May or may not be in cache, but shouldn't crash
        assert result is None or isinstance(result, Decimal)

    def test_handles_year_boundary(self, cache):
        """Should handle prices at year boundary."""
        ts1 = datetime(2023, 12, 31, 23, 0, 0, tzinfo=timezone.utc)
        ts2 = datetime(2024, 1, 1, 0, 0, 0, tzinfo=timezone.utc)

        cache._prices[ts1] = Decimal("99.0")
        cache._prices[ts2] = Decimal("100.0")
        cache._min_ts = ts1
        cache._max_ts = ts2

        assert cache.get(ts1) == Decimal("99.0")
        assert cache.get(ts2) == Decimal("100.0")

    def test_get_nearest_with_large_gap(self, cache):
        """Should find nearest even with large gaps between prices."""
        ts1 = datetime(2024, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        ts2 = datetime(2024, 1, 10, 0, 0, 0, tzinfo=timezone.utc)  # 9 days later

        cache._prices[ts1] = Decimal("100.0")
        cache._prices[ts2] = Decimal("110.0")
        cache._min_ts = ts1
        cache._max_ts = ts2

        # Query midpoint
        query_ts = datetime(2024, 1, 5, 12, 0, 0, tzinfo=timezone.utc)
        result = cache.get_nearest(query_ts)

        assert result is not None
        assert result[0] in [ts1, ts2]
