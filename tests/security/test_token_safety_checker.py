# tests/security/test_token_safety_checker.py
"""Unit tests for TokenSafetyChecker - in-house security checks.

Tests cover:
1. Contract-level safety checks (freeze authority, mint authority, Token-2022)
2. Empirical honeypot detection
3. Integration of all checks
4. Edge cases and error handling
"""

import pytest
from datetime import datetime, timezone
from typing import Dict, Any, Optional
from unittest.mock import MagicMock

from helios.security.token_safety_checker import (
    TokenSafetyChecker,
    TokenSafetyResult,
    TokenSafetyFlags,
    SPL_TOKEN_PROGRAM,
    TOKEN_2022_PROGRAM,
)


# =============================================================================
# Fixtures
# =============================================================================


class MockMintInfoSource:
    """Mock mint info source for testing."""

    def __init__(self, mint_data: Optional[Dict[str, Dict[str, Any]]] = None):
        self._data = mint_data or {}

    def get_mint_info(self, mint: str) -> Optional[Dict[str, Any]]:
        return self._data.get(mint)

    async def ensure_mint_info(self, mint: str) -> Optional[Dict[str, Any]]:
        return self._data.get(mint)


class MockDbCore:
    """Mock database core for testing."""

    def __init__(self, query_results: Optional[Dict[str, Any]] = None):
        self._results = query_results or {}
        self._queries = []

    async def _execute_query_async(
        self, query: str, params: tuple, fetch: str = "one"
    ) -> Optional[Dict[str, Any]]:
        self._queries.append((query, params))
        # Return based on query type
        if "direction = 1" in query:  # Sell count query
            return self._results.get("sells", {"count": 0})
        elif "direction = 2" in query:  # Buy count query
            return self._results.get("buys", {"count": 0})
        return None


@pytest.fixture
def mock_mint_source():
    """Create a mock mint info source."""
    return MockMintInfoSource()


@pytest.fixture
def mock_db_core():
    """Create a mock database core."""
    return MockDbCore()


@pytest.fixture
def checker(mock_mint_source, mock_db_core):
    """Create a TokenSafetyChecker with mock dependencies."""
    return TokenSafetyChecker(
        mint_info_source=mock_mint_source,
        db_core=mock_db_core,
        block_on_freeze_authority=True,
        block_on_transfer_hook=True,
        warn_on_mint_authority=True,
        empirical_honeypot_enabled=True,
        empirical_min_buys=10,
        empirical_window_minutes=30,
    )


# =============================================================================
# Helper Functions
# =============================================================================


def make_mint_info(
    freeze_authority: Optional[str] = None,
    mint_authority: Optional[str] = None,
    program: str = SPL_TOKEN_PROGRAM,
    extensions: Optional[list] = None,
) -> Dict[str, Any]:
    """Helper to create mock mint info."""
    info = {
        "decimals": 9,
        "supply": "1000000000000",
    }
    if freeze_authority:
        info["freezeAuthority"] = freeze_authority
    if mint_authority:
        info["mintAuthority"] = mint_authority
    if extensions:
        info["extensions"] = extensions

    return {
        "owner": program,
        "parsed": {
            "info": info,
            "type": "mint",
        },
    }


# =============================================================================
# Test: Contract Safety Checks
# =============================================================================


class TestCheckContractSafety:
    """Tests for check_contract_safety method."""

    @pytest.mark.asyncio
    async def test_safe_token_no_authorities(self, checker, mock_mint_source):
        """Token with no freeze/mint authority should pass."""
        mock_mint_source._data["TokenMint123"] = make_mint_info()

        flags = await checker.check_contract_safety("TokenMint123")

        assert flags.has_freeze_authority is False
        assert flags.has_mint_authority is False
        assert flags.is_token_2022 is False
        assert flags.has_transfer_hook is False

    @pytest.mark.asyncio
    async def test_token_with_freeze_authority(self, checker, mock_mint_source):
        """Token with freeze authority should be flagged."""
        mock_mint_source._data["TokenMint123"] = make_mint_info(
            freeze_authority="FreezeAuth111"
        )

        flags = await checker.check_contract_safety("TokenMint123")

        assert flags.has_freeze_authority is True
        assert flags.has_mint_authority is False

    @pytest.mark.asyncio
    async def test_token_with_mint_authority(self, checker, mock_mint_source):
        """Token with mint authority should be flagged (warning only)."""
        mock_mint_source._data["TokenMint123"] = make_mint_info(
            mint_authority="MintAuth111"
        )

        flags = await checker.check_contract_safety("TokenMint123")

        assert flags.has_freeze_authority is False
        assert flags.has_mint_authority is True

    @pytest.mark.asyncio
    async def test_token_with_both_authorities(self, checker, mock_mint_source):
        """Token with both authorities should flag both."""
        mock_mint_source._data["TokenMint123"] = make_mint_info(
            freeze_authority="FreezeAuth111",
            mint_authority="MintAuth111",
        )

        flags = await checker.check_contract_safety("TokenMint123")

        assert flags.has_freeze_authority is True
        assert flags.has_mint_authority is True

    @pytest.mark.asyncio
    async def test_token_2022_without_transfer_hook(self, checker, mock_mint_source):
        """Token-2022 without TransferHook should not be blocked."""
        mock_mint_source._data["TokenMint123"] = make_mint_info(
            program=TOKEN_2022_PROGRAM,
            extensions=[{"extension": "transferFeeConfig"}],
        )

        flags = await checker.check_contract_safety("TokenMint123")

        assert flags.is_token_2022 is True
        assert flags.has_transfer_hook is False

    @pytest.mark.asyncio
    async def test_token_2022_with_transfer_hook(self, checker, mock_mint_source):
        """Token-2022 with TransferHook should be flagged."""
        mock_mint_source._data["TokenMint123"] = make_mint_info(
            program=TOKEN_2022_PROGRAM,
            extensions=[
                {"extension": "transferFeeConfig"},
                {"extension": "transferHook"},
            ],
        )

        flags = await checker.check_contract_safety("TokenMint123")

        assert flags.is_token_2022 is True
        assert flags.has_transfer_hook is True

    @pytest.mark.asyncio
    async def test_mint_not_in_cache(self, checker, mock_mint_source):
        """When mint info is unavailable, flag it instead of inventing authorities."""
        # Don't add mint to cache

        flags = await checker.check_contract_safety("UnknownMint123")

        # Fail safe through its own flag; the authorities are unknown, not observed
        assert flags.mint_info_unavailable is True
        assert flags.has_freeze_authority is False
        assert flags.has_mint_authority is False

    @pytest.mark.asyncio
    async def test_mint_not_in_cache_logging_failure_is_best_effort(
        self, checker, mock_mint_source
    ):
        """Broken warning logging must not bypass the fail-safe cache-miss contract."""
        checker.logger = MagicMock()
        checker.logger.warning.side_effect = RuntimeError("log fail")

        flags = await checker.check_contract_safety("UnknownMint123")

        assert flags.mint_info_unavailable is True


# =============================================================================
# Test: Empirical Honeypot Detection
# =============================================================================


class TestCheckEmpiricalHoneypot:
    """Tests for check_empirical_honeypot method."""

    @pytest.mark.asyncio
    async def test_pool_with_sells_not_honeypot(self, checker, mock_db_core):
        """Pool with sells in window should not be flagged as honeypot."""
        mock_db_core._results = {
            "sells": {"count": 5},
            "buys": {"count": 20},
        }

        is_suspicious, sell_count = await checker.check_empirical_honeypot(
            "PoolAddress123"
        )

        assert is_suspicious is False
        assert sell_count == 5

    @pytest.mark.asyncio
    async def test_pool_no_sells_few_buys_not_suspicious(self, checker, mock_db_core):
        """Pool with no sells but few buys (< threshold) should not be suspicious."""
        mock_db_core._results = {
            "sells": {"count": 0},
            "buys": {"count": 5},  # Less than threshold of 10
        }

        is_suspicious, sell_count = await checker.check_empirical_honeypot(
            "PoolAddress123"
        )

        assert is_suspicious is False
        assert sell_count == 0

    @pytest.mark.asyncio
    async def test_pool_no_sells_many_buys_is_suspicious(self, checker, mock_db_core):
        """Pool with no sells but many buys (>= threshold) should be flagged."""
        mock_db_core._results = {
            "sells": {"count": 0},
            "buys": {"count": 15},  # Greater than threshold of 10
        }

        is_suspicious, sell_count = await checker.check_empirical_honeypot(
            "PoolAddress123"
        )

        assert is_suspicious is True
        assert sell_count == 0

    @pytest.mark.asyncio
    async def test_pool_no_sells_exact_threshold_buys(self, checker, mock_db_core):
        """Pool with exactly threshold buys and no sells should be flagged."""
        mock_db_core._results = {
            "sells": {"count": 0},
            "buys": {"count": 10},  # Exactly at threshold
        }

        is_suspicious, sell_count = await checker.check_empirical_honeypot(
            "PoolAddress123"
        )

        assert is_suspicious is True
        assert sell_count == 0

    @pytest.mark.asyncio
    async def test_suspicious_honeypot_logging_failure_is_best_effort(
        self, checker, mock_db_core
    ):
        """Broken warning logging must not bypass suspicious honeypot detection."""
        mock_db_core._results = {
            "sells": {"count": 0},
            "buys": {"count": 15},
        }
        checker.logger = MagicMock()
        checker.logger.warning.side_effect = RuntimeError("log fail")

        is_suspicious, sell_count = await checker.check_empirical_honeypot(
            "PoolAddress123"
        )

        assert is_suspicious is True
        assert sell_count == 0

    @pytest.mark.asyncio
    async def test_db_error_fails_open(self, mock_mint_source):
        """Database error should fail open (not flag as suspicious)."""
        # Create a db_core that raises an exception
        mock_db = MockDbCore()

        async def raise_error(*args, **kwargs):
            raise Exception("DB connection error")

        mock_db._execute_query_async = raise_error

        checker = TokenSafetyChecker(
            mint_info_source=mock_mint_source,
            db_core=mock_db,
        )

        is_suspicious, sell_count = await checker.check_empirical_honeypot(
            "PoolAddress123"
        )

        # Should fail open
        assert is_suspicious is False
        assert sell_count == 0

    @pytest.mark.asyncio
    async def test_db_error_logging_failure_still_fails_open(self, mock_mint_source):
        """Broken error logging must not bypass the empirical fail-open contract."""
        mock_db = MockDbCore()

        async def raise_error(*args, **kwargs):
            raise Exception("DB connection error")

        mock_db._execute_query_async = raise_error
        checker = TokenSafetyChecker(
            mint_info_source=mock_mint_source,
            db_core=mock_db,
        )
        checker.logger = MagicMock()
        checker.logger.error.side_effect = RuntimeError("log fail")

        is_suspicious, sell_count = await checker.check_empirical_honeypot(
            "PoolAddress123"
        )

        assert is_suspicious is False
        assert sell_count == 0


# =============================================================================
# Test: Full Safety Check Integration
# =============================================================================


class TestCheckTokenSafety:
    """Tests for the full check_token_safety integration."""

    @pytest.mark.asyncio
    async def test_safe_token_passes(self, mock_mint_source):
        """Token that passes all checks should be safe."""
        mock_mint_source._data["TokenMint123"] = make_mint_info()
        mock_db = MockDbCore({"sells": {"count": 5}, "buys": {"count": 10}})

        checker = TokenSafetyChecker(
            mint_info_source=mock_mint_source,
            db_core=mock_db,
        )

        result = await checker.check_token_safety(
            token_mint="TokenMint123",
            pool_address="PoolAddress123",
        )

        assert result.safe is True
        assert len(result.block_reasons) == 0
        assert result.flags.has_freeze_authority is False
        assert result.flags.no_observed_sells is False

    @pytest.mark.asyncio
    async def test_freeze_authority_blocks(self, mock_mint_source):
        """Token with freeze authority should be blocked."""
        mock_mint_source._data["TokenMint123"] = make_mint_info(
            freeze_authority="FreezeAuth111"
        )
        mock_db = MockDbCore({"sells": {"count": 5}, "buys": {"count": 10}})

        checker = TokenSafetyChecker(
            mint_info_source=mock_mint_source,
            db_core=mock_db,
        )

        result = await checker.check_token_safety(
            token_mint="TokenMint123",
            pool_address="PoolAddress123",
        )

        assert result.safe is False
        assert "freeze_authority_present" in result.block_reasons
        assert result.flags.has_freeze_authority is True

    @pytest.mark.asyncio
    async def test_transfer_hook_blocks(self, mock_mint_source):
        """Token-2022 with TransferHook should be blocked."""
        mock_mint_source._data["TokenMint123"] = make_mint_info(
            program=TOKEN_2022_PROGRAM,
            extensions=[{"extension": "transferHook"}],
        )
        mock_db = MockDbCore({"sells": {"count": 5}, "buys": {"count": 10}})

        checker = TokenSafetyChecker(
            mint_info_source=mock_mint_source,
            db_core=mock_db,
        )

        result = await checker.check_token_safety(
            token_mint="TokenMint123",
            pool_address="PoolAddress123",
        )

        assert result.safe is False
        assert "token2022_transfer_hook" in result.block_reasons
        assert result.flags.has_transfer_hook is True

    @pytest.mark.asyncio
    async def test_empirical_honeypot_blocks(self, mock_mint_source):
        """Empirical honeypot detection should block."""
        mock_mint_source._data["TokenMint123"] = make_mint_info()
        mock_db = MockDbCore({"sells": {"count": 0}, "buys": {"count": 20}})

        checker = TokenSafetyChecker(
            mint_info_source=mock_mint_source,
            db_core=mock_db,
        )

        result = await checker.check_token_safety(
            token_mint="TokenMint123",
            pool_address="PoolAddress123",
        )

        assert result.safe is False
        assert "empirical_honeypot_no_sells" in result.block_reasons
        assert result.flags.no_observed_sells is True

    @pytest.mark.asyncio
    async def test_mint_authority_warns_only(self, mock_mint_source):
        """Mint authority should only warn, not block."""
        mock_mint_source._data["TokenMint123"] = make_mint_info(
            mint_authority="MintAuth111"
        )
        mock_db = MockDbCore({"sells": {"count": 5}, "buys": {"count": 10}})

        checker = TokenSafetyChecker(
            mint_info_source=mock_mint_source,
            db_core=mock_db,
        )

        result = await checker.check_token_safety(
            token_mint="TokenMint123",
            pool_address="PoolAddress123",
        )

        # Should pass - mint authority is warning only
        assert result.safe is True
        assert len(result.block_reasons) == 0
        assert result.flags.has_mint_authority is True

    @pytest.mark.asyncio
    async def test_mint_authority_logging_failure_still_warns_only(
        self, mock_mint_source
    ):
        """Broken info logging must not convert warn-only mint authority into a failure."""
        mock_mint_source._data["TokenMint123"] = make_mint_info(
            mint_authority="MintAuth111"
        )
        mock_db = MockDbCore({"sells": {"count": 5}, "buys": {"count": 10}})

        checker = TokenSafetyChecker(
            mint_info_source=mock_mint_source,
            db_core=mock_db,
        )
        checker.logger = MagicMock()
        checker.logger.info.side_effect = RuntimeError("log fail")

        result = await checker.check_token_safety(
            token_mint="TokenMint123",
            pool_address="PoolAddress123",
        )

        assert result.safe is True
        assert len(result.block_reasons) == 0
        assert result.flags.has_mint_authority is True

    @pytest.mark.asyncio
    async def test_multiple_issues_all_reported(self, mock_mint_source):
        """Multiple blocking issues should all be reported."""
        mock_mint_source._data["TokenMint123"] = make_mint_info(
            freeze_authority="FreezeAuth111",
            program=TOKEN_2022_PROGRAM,
            extensions=[{"extension": "transferHook"}],
        )
        mock_db = MockDbCore({"sells": {"count": 0}, "buys": {"count": 20}})

        checker = TokenSafetyChecker(
            mint_info_source=mock_mint_source,
            db_core=mock_db,
        )

        result = await checker.check_token_safety(
            token_mint="TokenMint123",
            pool_address="PoolAddress123",
        )

        assert result.safe is False
        assert len(result.block_reasons) == 3
        assert "freeze_authority_present" in result.block_reasons
        assert "token2022_transfer_hook" in result.block_reasons
        assert "empirical_honeypot_no_sells" in result.block_reasons

    @pytest.mark.asyncio
    async def test_block_logging_failure_still_returns_blocked_result(
        self, mock_mint_source
    ):
        """Broken warning logging must not replace an already-decided blocked result."""
        mock_mint_source._data["TokenMint123"] = make_mint_info(
            freeze_authority="FreezeAuth111"
        )
        mock_db = MockDbCore({"sells": {"count": 5}, "buys": {"count": 10}})

        checker = TokenSafetyChecker(
            mint_info_source=mock_mint_source,
            db_core=mock_db,
        )
        checker.logger = MagicMock()
        checker.logger.warning.side_effect = RuntimeError("log fail")

        result = await checker.check_token_safety(
            token_mint="TokenMint123",
            pool_address="PoolAddress123",
        )

        assert result.safe is False
        assert "freeze_authority_present" in result.block_reasons


# =============================================================================
# Test: Configuration Options
# =============================================================================


class TestConfigurationOptions:
    """Tests for configurable security check options."""

    @pytest.mark.asyncio
    async def test_disable_freeze_authority_check(self, mock_mint_source):
        """When block_on_freeze_authority=False, freeze authority should not block."""
        mock_mint_source._data["TokenMint123"] = make_mint_info(
            freeze_authority="FreezeAuth111"
        )
        mock_db = MockDbCore({"sells": {"count": 5}, "buys": {"count": 10}})

        checker = TokenSafetyChecker(
            mint_info_source=mock_mint_source,
            db_core=mock_db,
            block_on_freeze_authority=False,  # Disabled
        )

        result = await checker.check_token_safety(
            token_mint="TokenMint123",
            pool_address="PoolAddress123",
        )

        assert result.safe is True
        assert result.flags.has_freeze_authority is True  # Still detected

    @pytest.mark.asyncio
    async def test_disable_transfer_hook_check(self, mock_mint_source):
        """When block_on_transfer_hook=False, transfer hook should not block."""
        mock_mint_source._data["TokenMint123"] = make_mint_info(
            program=TOKEN_2022_PROGRAM,
            extensions=[{"extension": "transferHook"}],
        )
        mock_db = MockDbCore({"sells": {"count": 5}, "buys": {"count": 10}})

        checker = TokenSafetyChecker(
            mint_info_source=mock_mint_source,
            db_core=mock_db,
            block_on_transfer_hook=False,  # Disabled
        )

        result = await checker.check_token_safety(
            token_mint="TokenMint123",
            pool_address="PoolAddress123",
        )

        assert result.safe is True
        assert result.flags.has_transfer_hook is True  # Still detected

    @pytest.mark.asyncio
    async def test_disable_empirical_honeypot(self, mock_mint_source):
        """When empirical_honeypot_enabled=False, should skip empirical check."""
        mock_mint_source._data["TokenMint123"] = make_mint_info()
        mock_db = MockDbCore({"sells": {"count": 0}, "buys": {"count": 20}})

        checker = TokenSafetyChecker(
            mint_info_source=mock_mint_source,
            db_core=mock_db,
            empirical_honeypot_enabled=False,  # Disabled
        )

        result = await checker.check_token_safety(
            token_mint="TokenMint123",
            pool_address="PoolAddress123",
        )

        assert result.safe is True
        # Empirical check was skipped, so no_observed_sells should be False
        assert result.flags.no_observed_sells is False

    @pytest.mark.asyncio
    async def test_custom_empirical_thresholds(self, mock_mint_source):
        """Custom empirical thresholds should be respected."""
        mock_mint_source._data["TokenMint123"] = make_mint_info()
        mock_db = MockDbCore({"sells": {"count": 0}, "buys": {"count": 8}})

        # With default min_buys=10, 8 buys would not trigger
        checker_default = TokenSafetyChecker(
            mint_info_source=mock_mint_source,
            db_core=mock_db,
        )

        result = await checker_default.check_token_safety(
            token_mint="TokenMint123",
            pool_address="PoolAddress123",
        )
        assert result.safe is True

        # With min_buys=5, 8 buys should trigger
        checker_strict = TokenSafetyChecker(
            mint_info_source=mock_mint_source,
            db_core=mock_db,
            empirical_min_buys=5,
        )

        result = await checker_strict.check_token_safety(
            token_mint="TokenMint123",
            pool_address="PoolAddress123",
        )
        assert result.safe is False
        assert "empirical_honeypot_no_sells" in result.block_reasons

    @pytest.mark.asyncio
    @pytest.mark.parametrize("block_on_freeze_authority", [True, False])
    async def test_missing_mint_info_blocks_regardless_of_freeze_toggle(
        self, mock_mint_source, block_on_freeze_authority: bool
    ):
        """Missing mint info blocks with its own reason, whatever the freeze toggle."""
        # Mint not in the source; sells exist, so the empirical check passes
        mock_db = MockDbCore({"sells": {"count": 5}, "buys": {"count": 10}})

        checker = TokenSafetyChecker(
            mint_info_source=mock_mint_source,
            db_core=mock_db,
            block_on_freeze_authority=block_on_freeze_authority,
        )

        result = await checker.check_token_safety(
            token_mint="UnknownMint123",
            pool_address="PoolAddress123",
        )

        assert result.safe is False
        assert result.block_reasons == ["mint_info_unavailable"]
        assert result.flags.mint_info_unavailable is True


# =============================================================================
# Test: Data Classes
# =============================================================================


class TestDataClasses:
    """Tests for TokenSafetyFlags and TokenSafetyResult data classes."""

    def test_token_safety_flags_defaults(self):
        """TokenSafetyFlags should have sensible defaults."""
        flags = TokenSafetyFlags()

        assert flags.has_mint_authority is False
        assert flags.has_freeze_authority is False
        assert flags.is_token_2022 is False
        assert flags.has_transfer_hook is False
        assert flags.no_observed_sells is False
        assert flags.sell_count_30m == 0
        assert flags.mint_info_unavailable is False

    def test_token_safety_result_structure(self):
        """TokenSafetyResult should contain expected fields."""
        flags = TokenSafetyFlags(has_freeze_authority=True)
        result = TokenSafetyResult(
            safe=False,
            flags=flags,
            checked_at=datetime.now(timezone.utc),
            block_reasons=["freeze_authority_present"],
        )

        assert result.safe is False
        assert result.flags.has_freeze_authority is True
        assert isinstance(result.checked_at, datetime)
        assert "freeze_authority_present" in result.block_reasons
