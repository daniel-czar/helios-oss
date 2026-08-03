"""
Unit tests for `helios.trading.wallet.WalletBalanceCache`.

Covers:
- Basic balance retrieval (SOL + USDC)
- TTL caching, force refresh, invalidation
- Error handling on refresh (cold start vs warm cache)
- Cache age utility
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, create_autospec

import pytest
from solders.rpc.errors import InvalidParamsMessage
from solders.pubkey import Pubkey
from solana.rpc.async_api import AsyncClient
from solana.rpc.core import RPCException

import helios.trading.wallet as wallet_module
from helios.constants import USDC_MINT_ADDRESS, USD1_MINT_ADDRESS
from helios.trading.wallet import (
    FreshSolBalanceUnavailableError,
    FreshWalletBalancesUnavailableError,
    WalletBalanceCache,
)


def _balance_resp(lamports: int) -> SimpleNamespace:
    return SimpleNamespace(value=lamports)


def _token_balance_resp(lamports: int) -> SimpleNamespace:
    return SimpleNamespace(value=SimpleNamespace(amount=str(lamports)))


@pytest.fixture
def monotonic_clock(monkeypatch):
    """Deterministic monotonic clock for TTL tests (no sleeps)."""
    clock = {"now": 1_000.0}

    def _monotonic() -> float:
        return float(clock["now"])

    monkeypatch.setattr(wallet_module.time, "monotonic", _monotonic)
    return clock


@pytest.fixture
def mock_rpc():
    """Mock Solana `AsyncClient` RPC."""
    return create_autospec(AsyncClient, instance=True, spec_set=True)


@pytest.fixture
def wallet_pubkey():
    """Test wallet public key."""
    return Pubkey.from_string("11111111111111111111111111111111")


@pytest.fixture
def wallet_cache(mock_rpc, wallet_pubkey, monotonic_clock):
    """WalletBalanceCache with a short TTL for tests."""
    return WalletBalanceCache(
        rpc_client=mock_rpc,
        wallet_pubkey=wallet_pubkey,
        usdc_mint=USDC_MINT_ADDRESS,
        ttl_seconds=2,
        fresh_read_max_rounds=1,
        fresh_read_retry_delay_seconds=0.0,
    )


class TestBasicOperations:
    """TC-1.1: Basic operations."""

    @pytest.mark.asyncio
    async def test_get_sol_balance_refreshes_and_returns_lamports(
        self, wallet_cache, mock_rpc
    ):
        mock_rpc.get_balance.return_value = _balance_resp(1_000_000_000)  # 1 SOL
        mock_rpc.get_token_account_balance.return_value = _token_balance_resp(0)

        balance = await wallet_cache.get_sol_balance()

        assert balance == 1_000_000_000
        mock_rpc.get_balance.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_get_usdc_balance_refreshes_and_returns_lamports(
        self, wallet_cache, mock_rpc, wallet_pubkey
    ):
        mock_rpc.get_balance.return_value = _balance_resp(1_000_000_000)
        mock_rpc.get_token_account_balance.return_value = _token_balance_resp(
            1_000_000
        )  # 1 USDC

        usdc = await wallet_cache.get_usdc_balance()

        assert usdc == 1_000_000
        mock_rpc.get_balance.assert_awaited_once_with(wallet_pubkey)

        expected_ata = wallet_module.get_associated_token_address(
            wallet_pubkey, Pubkey.from_string(USDC_MINT_ADDRESS)
        )
        mock_rpc.get_token_account_balance.assert_awaited_once_with(expected_ata)

    @pytest.mark.asyncio
    async def test_get_balances_returns_usdc_then_sol(self, wallet_cache, mock_rpc):
        mock_rpc.get_balance.return_value = _balance_resp(2_000_000_000)  # 2 SOL
        mock_rpc.get_token_account_balance.return_value = _token_balance_resp(
            3_000_000
        )  # 3 USDC

        usdc, sol = await wallet_cache.get_balances()

        assert usdc == 3_000_000
        assert sol == 2_000_000_000

    @pytest.mark.asyncio
    async def test_missing_usdc_ata_returns_zero(self, wallet_cache, mock_rpc):
        mock_rpc.get_balance.return_value = _balance_resp(1_000_000_000)
        mock_rpc.get_token_account_balance.side_effect = Exception("Account not found")

        usdc = await wallet_cache.get_usdc_balance()

        assert usdc == 0
        mock_rpc.get_balance.assert_awaited_once()
        mock_rpc.get_token_account_balance.assert_awaited_once()


class TestCachingBehavior:
    """TC-1.2: TTL caching behavior."""

    @pytest.mark.asyncio
    async def test_second_call_within_ttl_uses_cache(self, wallet_cache, mock_rpc):
        mock_rpc.get_balance.return_value = _balance_resp(1_000_000_000)
        mock_rpc.get_token_account_balance.return_value = _token_balance_resp(1_000_000)

        first = await wallet_cache.get_sol_balance()
        second = await wallet_cache.get_sol_balance()

        assert first == second
        mock_rpc.get_balance.assert_awaited_once()
        mock_rpc.get_token_account_balance.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_call_after_ttl_expires_refreshes(
        self, wallet_cache, mock_rpc, monotonic_clock
    ):
        mock_rpc.get_balance.return_value = _balance_resp(1_000_000_000)
        mock_rpc.get_token_account_balance.return_value = _token_balance_resp(1_000_000)

        await wallet_cache.get_sol_balance()

        monotonic_clock["now"] += 2.1
        mock_rpc.get_balance.return_value = _balance_resp(2_000_000_000)

        refreshed = await wallet_cache.get_sol_balance()

        assert refreshed == 2_000_000_000
        assert mock_rpc.get_balance.await_count == 2

    @pytest.mark.asyncio
    async def test_force_refresh_bypasses_cache(self, wallet_cache, mock_rpc):
        mock_rpc.get_balance.return_value = _balance_resp(1_000_000_000)
        mock_rpc.get_token_account_balance.return_value = _token_balance_resp(1_000_000)

        await wallet_cache.get_sol_balance()

        mock_rpc.get_balance.return_value = _balance_resp(2_000_000_000)
        refreshed = await wallet_cache.get_sol_balance(force_refresh=True)

        assert refreshed == 2_000_000_000
        assert mock_rpc.get_balance.await_count == 2

    @pytest.mark.asyncio
    async def test_force_refresh_on_get_usdc_balance_bypasses_cache(
        self, wallet_cache, mock_rpc
    ):
        mock_rpc.get_balance.return_value = _balance_resp(1_000_000_000)
        mock_rpc.get_token_account_balance.return_value = _token_balance_resp(1_000_000)

        first = await wallet_cache.get_usdc_balance()
        assert first == 1_000_000

        mock_rpc.get_token_account_balance.return_value = _token_balance_resp(2_000_000)
        refreshed = await wallet_cache.get_usdc_balance(force_refresh=True)

        assert refreshed == 2_000_000
        assert mock_rpc.get_balance.await_count == 2
        assert mock_rpc.get_token_account_balance.await_count == 2

    @pytest.mark.asyncio
    async def test_force_refresh_on_get_balances_bypasses_cache(
        self, wallet_cache, mock_rpc
    ):
        mock_rpc.get_balance.return_value = _balance_resp(1_000_000_000)
        mock_rpc.get_token_account_balance.return_value = _token_balance_resp(1_000_000)

        first_usdc, first_sol = await wallet_cache.get_balances()
        assert (first_usdc, first_sol) == (1_000_000, 1_000_000_000)

        mock_rpc.get_balance.return_value = _balance_resp(2_000_000_000)
        mock_rpc.get_token_account_balance.return_value = _token_balance_resp(3_000_000)
        refreshed_usdc, refreshed_sol = await wallet_cache.get_balances(
            force_refresh=True
        )

        assert (refreshed_usdc, refreshed_sol) == (3_000_000, 2_000_000_000)
        assert mock_rpc.get_balance.await_count == 2
        assert mock_rpc.get_token_account_balance.await_count == 2

    @pytest.mark.asyncio
    async def test_invalidate_forces_refresh_on_next_access(
        self, wallet_cache, mock_rpc
    ):
        mock_rpc.get_balance.return_value = _balance_resp(1_000_000_000)
        mock_rpc.get_token_account_balance.return_value = _token_balance_resp(1_000_000)

        await wallet_cache.get_sol_balance()
        wallet_cache.invalidate()

        mock_rpc.get_balance.return_value = _balance_resp(2_000_000_000)
        refreshed = await wallet_cache.get_sol_balance()

        assert refreshed == 2_000_000_000
        assert mock_rpc.get_balance.await_count == 2

    @pytest.mark.asyncio
    async def test_get_fresh_sol_balance_bypasses_warm_cache(
        self, wallet_cache, mock_rpc
    ):
        mock_rpc.get_balance.return_value = _balance_resp(1_000_000_000)
        mock_rpc.get_token_account_balance.return_value = _token_balance_resp(1_000_000)

        await wallet_cache.get_sol_balance()

        mock_rpc.get_balance.return_value = _balance_resp(2_000_000_000)
        refreshed = await wallet_cache.get_fresh_sol_balance()

        assert refreshed == 2_000_000_000
        assert mock_rpc.get_balance.await_count == 2

    @pytest.mark.asyncio
    async def test_get_fresh_balances_bypasses_warm_cache(self, wallet_cache, mock_rpc):
        mock_rpc.get_balance.return_value = _balance_resp(1_000_000_000)
        mock_rpc.get_token_account_balance.return_value = _token_balance_resp(1_000_000)

        await wallet_cache.get_balances()

        mock_rpc.get_balance.return_value = _balance_resp(2_000_000_000)
        mock_rpc.get_token_account_balance.return_value = _token_balance_resp(3_000_000)
        refreshed = await wallet_cache.get_fresh_balances()

        assert refreshed == (3_000_000, 2_000_000_000)
        assert mock_rpc.get_balance.await_count == 2
        assert mock_rpc.get_token_account_balance.await_count == 2


class TestErrorHandling:
    """Refresh error handling contracts."""

    @pytest.mark.asyncio
    async def test_refresh_raises_on_cold_start_rpc_error(self, wallet_cache, mock_rpc):
        mock_rpc.get_balance.side_effect = Exception("RPC down")

        with pytest.raises(
            FreshWalletBalancesUnavailableError,
            match="cached wallet balance refresh unavailable",
        ):
            await wallet_cache.get_sol_balance()

        mock_rpc.get_token_account_balance.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_refresh_keeps_stale_values_on_warm_cache_rpc_error(
        self, wallet_cache, mock_rpc, monotonic_clock
    ):
        mock_rpc.get_balance.return_value = _balance_resp(1_000_000_000)
        mock_rpc.get_token_account_balance.return_value = _token_balance_resp(1_000_000)

        initial = await wallet_cache.get_sol_balance()
        assert initial == 1_000_000_000

        monotonic_clock["now"] += 10.0
        mock_rpc.get_balance.side_effect = Exception("RPC down")

        stale = await wallet_cache.get_sol_balance()

        assert stale == 1_000_000_000
        assert mock_rpc.get_balance.await_count == 2
        assert mock_rpc.get_token_account_balance.await_count == 1

    @pytest.mark.asyncio
    async def test_get_fresh_sol_balance_raises_on_warm_cache_rpc_error(
        self, wallet_cache, mock_rpc
    ):
        mock_rpc.get_balance.return_value = _balance_resp(1_000_000_000)
        mock_rpc.get_token_account_balance.return_value = _token_balance_resp(1_000_000)

        initial = await wallet_cache.get_sol_balance()
        assert initial == 1_000_000_000

        mock_rpc.get_balance.side_effect = Exception("RPC down")

        with pytest.raises(FreshSolBalanceUnavailableError, match="unavailable"):
            await wallet_cache.get_fresh_sol_balance()

        assert wallet_cache.get_cache_age_seconds() == pytest.approx(0.0)
        assert mock_rpc.get_balance.await_count == 2
        assert mock_rpc.get_token_account_balance.await_count == 1

    @pytest.mark.asyncio
    async def test_get_fresh_sol_balance_logger_failure_still_raises_on_rpc_error(
        self, wallet_cache, mock_rpc
    ):
        """Logger failures must not override the fresh-SOL error contract."""
        wallet_cache.logger = MagicMock()
        wallet_cache.logger.error.side_effect = RuntimeError("logger broken")
        mock_rpc.get_balance.side_effect = Exception("RPC down")

        with pytest.raises(FreshSolBalanceUnavailableError, match="unavailable"):
            await wallet_cache.get_fresh_sol_balance()

    @pytest.mark.asyncio
    async def test_get_fresh_balances_raises_on_rpc_error(self, wallet_cache, mock_rpc):
        mock_rpc.get_balance.side_effect = Exception("RPC down")

        with pytest.raises(FreshWalletBalancesUnavailableError, match="unavailable"):
            await wallet_cache.get_fresh_balances()

        mock_rpc.get_token_account_balance.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_get_fresh_balances_raises_when_usdc_refresh_fails(
        self, wallet_cache, mock_rpc
    ):
        """A fresh snapshot should not silently turn a token RPC failure into zero USDC."""
        mock_rpc.get_balance.return_value = _balance_resp(1_000_000_000)
        mock_rpc.get_token_account_balance.side_effect = RuntimeError("RPC down")

        with pytest.raises(FreshWalletBalancesUnavailableError, match="unavailable"):
            await wallet_cache.get_fresh_balances()

    @pytest.mark.asyncio
    async def test_get_fresh_balances_treats_missing_usdc_ata_as_zero(
        self, wallet_cache, mock_rpc
    ):
        mock_rpc.get_balance.return_value = _balance_resp(1_000_000_000)
        mock_rpc.get_token_account_balance.side_effect = RPCException(
            InvalidParamsMessage("Invalid param: could not find account")
        )

        usdc, sol = await wallet_cache.get_fresh_balances()

        assert usdc == 0
        assert sol == 1_000_000_000

    @pytest.mark.asyncio
    async def test_get_fresh_balances_missing_ata_logger_failure_still_returns_zero(
        self, wallet_cache, mock_rpc
    ):
        """Logger failures must not override the missing-ATA-as-zero contract."""
        wallet_cache.logger = MagicMock()
        wallet_cache.logger.debug.side_effect = RuntimeError("logger broken")
        mock_rpc.get_balance.return_value = _balance_resp(1_000_000_000)
        mock_rpc.get_token_account_balance.side_effect = RPCException(
            InvalidParamsMessage("Invalid param: could not find account")
        )

        usdc, sol = await wallet_cache.get_fresh_balances()

        assert usdc == 0
        assert sol == 1_000_000_000

    @pytest.mark.asyncio
    async def test_token_balance_error_sets_usdc_to_zero(self, wallet_cache, mock_rpc):
        mock_rpc.get_balance.return_value = _balance_resp(1_000_000_000)
        mock_rpc.get_token_account_balance.side_effect = Exception("Account not found")

        usdc, sol = await wallet_cache.get_balances()

        assert usdc == 0
        assert sol == 1_000_000_000
        mock_rpc.get_balance.assert_awaited_once()
        mock_rpc.get_token_account_balance.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_refresh_warm_cache_logger_failure_still_keeps_stale_values(
        self, wallet_cache, mock_rpc, monotonic_clock
    ):
        """Logger failures must not override stale-cache fallback on warm cache."""
        wallet_cache.logger = MagicMock()
        wallet_cache.logger.error.side_effect = RuntimeError("logger broken")
        wallet_cache.logger.debug.side_effect = RuntimeError("logger broken")
        mock_rpc.get_balance.return_value = _balance_resp(1_000_000_000)
        mock_rpc.get_token_account_balance.return_value = _token_balance_resp(1_000_000)

        initial = await wallet_cache.get_sol_balance()
        assert initial == 1_000_000_000

        monotonic_clock["now"] += 10.0
        mock_rpc.get_balance.side_effect = Exception("RPC down")

        stale = await wallet_cache.get_sol_balance()

        assert stale == 1_000_000_000

    @pytest.mark.asyncio
    async def test_get_fresh_sol_balance_fails_over_to_secondary_rpc_and_promotes(
        self, wallet_pubkey, monotonic_clock
    ):
        primary_rpc = create_autospec(AsyncClient, instance=True, spec_set=True)
        secondary_rpc = create_autospec(AsyncClient, instance=True, spec_set=True)
        primary_rpc.get_balance.side_effect = RuntimeError("primary down")
        secondary_rpc.get_balance.side_effect = [
            _balance_resp(2_000_000_000),
            _balance_resp(3_000_000_000),
        ]

        promoted_indices: list[int] = []
        wallet_cache = WalletBalanceCache(
            rpc_client=primary_rpc,
            rpc_clients=(primary_rpc, secondary_rpc),
            rpc_endpoints=(
                "https://dead-rpc.example.com/secret-token",
                "https://healthy-rpc.example.com/another-secret",
            ),
            wallet_pubkey=wallet_pubkey,
            usdc_mint=USDC_MINT_ADDRESS,
            ttl_seconds=2,
            promote_rpc_endpoint=promoted_indices.append,
            fresh_read_max_rounds=1,
            fresh_read_retry_delay_seconds=0.0,
        )

        first = await wallet_cache.get_fresh_sol_balance()
        second = await wallet_cache.get_fresh_sol_balance()

        assert first == 2_000_000_000
        assert second == 3_000_000_000
        assert promoted_indices == [1]
        assert wallet_cache.current_rpc_index == 1
        primary_rpc.get_balance.assert_awaited_once()
        assert secondary_rpc.get_balance.await_count == 2

    @pytest.mark.asyncio
    async def test_get_fresh_balances_retries_after_full_sweep_failure(
        self, wallet_pubkey, monotonic_clock
    ):
        primary_rpc = create_autospec(AsyncClient, instance=True, spec_set=True)
        secondary_rpc = create_autospec(AsyncClient, instance=True, spec_set=True)
        primary_rpc.get_balance.side_effect = RuntimeError("primary down")
        secondary_rpc.get_balance.side_effect = [
            RuntimeError("secondary first failure"),
            _balance_resp(1_000_000_000),
        ]
        secondary_rpc.get_token_account_balance.return_value = _token_balance_resp(
            1_500_000
        )

        wallet_cache = WalletBalanceCache(
            rpc_client=primary_rpc,
            rpc_clients=(primary_rpc, secondary_rpc),
            rpc_endpoints=(
                "https://dead-rpc.example.com/secret-token",
                "https://healthy-rpc.example.com/another-secret",
            ),
            wallet_pubkey=wallet_pubkey,
            usdc_mint=USDC_MINT_ADDRESS,
            ttl_seconds=2,
            fresh_read_max_rounds=2,
            fresh_read_retry_delay_seconds=0.0,
        )

        snapshot = await wallet_cache.get_fresh_balances()

        assert snapshot == (1_500_000, 1_000_000_000)
        assert wallet_cache.current_rpc_index == 1
        assert primary_rpc.get_balance.await_count == 2
        assert secondary_rpc.get_balance.await_count == 2
        secondary_rpc.get_token_account_balance.assert_awaited_once()


class TestUtilities:
    """Utility methods."""

    @pytest.mark.asyncio
    async def test_get_cache_age_seconds_tracks_time_and_invalidate_resets(
        self, wallet_cache, mock_rpc, monotonic_clock
    ):
        assert wallet_cache.get_cache_age_seconds() == float("inf")

        mock_rpc.get_balance.return_value = _balance_resp(1_000_000_000)
        mock_rpc.get_token_account_balance.return_value = _token_balance_resp(0)

        await wallet_cache.get_sol_balance()
        assert wallet_cache.get_cache_age_seconds() == pytest.approx(0.0)

        monotonic_clock["now"] += 5.0
        assert wallet_cache.get_cache_age_seconds() == pytest.approx(5.0)

        wallet_cache.invalidate()
        assert wallet_cache.get_cache_age_seconds() == float("inf")


class TestRailAwareBalances:
    """Multi-rail balance snapshot behavior for WS2-1 foundations."""

    @pytest.mark.asyncio
    async def test_get_balances_returns_sol_plus_per_stable_rails(
        self, mock_rpc, wallet_pubkey, monotonic_clock
    ):
        wallet_cache = WalletBalanceCache(
            rpc_client=mock_rpc,
            wallet_pubkey=wallet_pubkey,
            stable_mints=(USDC_MINT_ADDRESS, USD1_MINT_ADDRESS),
            ttl_seconds=2,
        )
        mock_rpc.get_balance.return_value = _balance_resp(2_000_000_000)
        mock_rpc.get_token_account_balance.side_effect = [
            _token_balance_resp(3_000_000),
            _token_balance_resp(4_000_000),
        ]

        snapshot = await wallet_cache.get_balances()

        assert snapshot.sol_lamports == 2_000_000_000
        assert snapshot.usdc_lamports == 3_000_000
        assert snapshot.usd1_lamports == 4_000_000
        assert snapshot.stable_balances_lamports == {
            USDC_MINT_ADDRESS: 3_000_000,
            USD1_MINT_ADDRESS: 4_000_000,
        }

    @pytest.mark.asyncio
    async def test_missing_secondary_stable_ata_returns_zero(
        self, mock_rpc, wallet_pubkey, monotonic_clock
    ):
        wallet_cache = WalletBalanceCache(
            rpc_client=mock_rpc,
            wallet_pubkey=wallet_pubkey,
            stable_mints=(USDC_MINT_ADDRESS, USD1_MINT_ADDRESS),
            ttl_seconds=2,
        )
        mock_rpc.get_balance.return_value = _balance_resp(1_000_000_000)
        mock_rpc.get_token_account_balance.side_effect = [
            _token_balance_resp(500_000),
            RPCException(InvalidParamsMessage("Invalid param: could not find account")),
        ]

        snapshot = await wallet_cache.get_fresh_balances()

        assert snapshot.usdc_lamports == 500_000
        assert snapshot.usd1_lamports == 0
        assert snapshot.stable_balances_lamports == {
            USDC_MINT_ADDRESS: 500_000,
            USD1_MINT_ADDRESS: 0,
        }
