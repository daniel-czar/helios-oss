"""Rail-aware wallet balance cache for trading inventory reads."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass
from typing import Optional, TypeVar
from urllib.parse import urlparse

from solders.pubkey import Pubkey
from solders.rpc.errors import InvalidParamsMessage
from solana.rpc.async_api import AsyncClient
from solana.rpc.core import RPCException
from spl.token.instructions import get_associated_token_address

from helios.constants import USDC_MINT_ADDRESS, USD1_MINT_ADDRESS

_T = TypeVar("_T")


class FreshSolBalanceUnavailableError(RuntimeError):
    """Raised when a fresh native SOL balance cannot be obtained."""


class FreshWalletBalancesUnavailableError(RuntimeError):
    """Raised when a fresh wallet balance snapshot cannot be obtained."""


@dataclass(frozen=True, eq=False)
class WalletBalanceSnapshot:
    """Snapshot of wallet SOL plus per-stable-rail balances."""

    sol_lamports: int
    stable_balances_lamports: dict[str, int]

    def get_stable_balance(self, mint: str) -> int:
        """Return the cached lamport balance for a settlement rail."""
        return int(self.stable_balances_lamports.get(mint, 0))

    @property
    def usdc_lamports(self) -> int:
        """Return the cached USDC lamport balance."""
        return self.get_stable_balance(USDC_MINT_ADDRESS)

    @property
    def usd1_lamports(self) -> int:
        """Return the cached USD1 lamport balance."""
        return self.get_stable_balance(USD1_MINT_ADDRESS)

    def as_legacy_tuple(self) -> tuple[int, int]:
        """Return the historic `(usdc_lamports, sol_lamports)` shape."""
        return (self.usdc_lamports, self.sol_lamports)

    def __iter__(self) -> Iterator[int]:
        """Support legacy tuple unpacking while callers migrate."""
        return iter(self.as_legacy_tuple())

    def __eq__(self, other: object) -> bool:
        """Preserve direct tuple assertions from legacy tests/callers."""
        if isinstance(other, WalletBalanceSnapshot):
            return (
                self.sol_lamports == other.sol_lamports
                and self.stable_balances_lamports == other.stable_balances_lamports
            )
        if isinstance(other, tuple):
            return self.as_legacy_tuple() == other
        return False


def _is_missing_token_account_error(exc: Exception) -> bool:
    """Return whether an exception represents a genuinely missing token account."""

    if isinstance(exc, RPCException) and exc.args:
        rpc_error = exc.args[0]
        if isinstance(rpc_error, InvalidParamsMessage):
            return "could not find account" in rpc_error.message.lower()

    message = str(exc).lower()
    return "account not found" in message or "could not find account" in message


def _rpc_endpoint_label(endpoint: str, index: int) -> str:
    """Return a secret-safe human label for an RPC endpoint."""
    parsed = urlparse(endpoint)
    host = parsed.hostname or endpoint
    return f"{host}[#{index + 1}]"


class WalletBalanceCache:
    """In-process cache for wallet SOL plus configured stable settlement rails."""

    def __init__(
        self,
        rpc_client: AsyncClient,
        wallet_pubkey: Pubkey,
        stable_mints: tuple[str, ...] | None = None,
        ttl_seconds: int = 15,
        usdc_mint: str | None = None,
        rpc_clients: tuple[AsyncClient, ...] | list[AsyncClient] | None = None,
        rpc_endpoints: tuple[str, ...] | list[str] | None = None,
        promote_rpc_endpoint: Callable[[int], None] | None = None,
        fresh_read_max_rounds: int = 1,
        fresh_read_retry_delay_seconds: float = 0.0,
    ):
        """Initialize the wallet balance cache.

        Args:
            rpc_client: Solana RPC client for balance queries.
            wallet_pubkey: The trading wallet's public key.
            stable_mints: Stable settlement rail mints to cache.
            ttl_seconds: Cache TTL in seconds.
            usdc_mint: Legacy compatibility override for the primary USDC mint.
            rpc_clients: Ordered raw-RPC clients for fresh-read failover.
            rpc_endpoints: Ordered endpoint labels matching ``rpc_clients``.
            promote_rpc_endpoint: Optional callback to promote a healthy endpoint
                to the wider runtime after wallet-read failover.
            fresh_read_max_rounds: Number of full endpoint sweeps before giving up.
            fresh_read_retry_delay_seconds: Delay between full sweep retries.
        """
        self._rpc = rpc_client
        self._wallet = wallet_pubkey
        self._legacy_usdc_mint = usdc_mint or USDC_MINT_ADDRESS
        configured_stable_mints = stable_mints or (self._legacy_usdc_mint,)
        deduped_stable_mints = tuple(dict.fromkeys(configured_stable_mints))
        if not deduped_stable_mints:
            raise ValueError("WalletBalanceCache requires at least one stable mint")
        self._stable_mints = deduped_stable_mints
        self._ttl = ttl_seconds
        configured_rpc_clients = tuple(rpc_clients or (rpc_client,))
        if not configured_rpc_clients:
            configured_rpc_clients = (rpc_client,)
        if not any(client is rpc_client for client in configured_rpc_clients):
            configured_rpc_clients = (rpc_client, *configured_rpc_clients)
        self._rpc_clients = configured_rpc_clients
        configured_rpc_endpoints = tuple(
            str(endpoint).strip()
            for endpoint in (rpc_endpoints or ())
            if str(endpoint).strip()
        )
        if len(configured_rpc_endpoints) == len(self._rpc_clients):
            self._rpc_endpoint_labels = tuple(
                _rpc_endpoint_label(endpoint, index)
                for index, endpoint in enumerate(configured_rpc_endpoints)
            )
        else:
            self._rpc_endpoint_labels = tuple(
                f"rpc[{index + 1}]" for index in range(len(self._rpc_clients))
            )
        self._promote_rpc_endpoint = promote_rpc_endpoint
        self._fresh_read_max_rounds = max(1, int(fresh_read_max_rounds))
        self._fresh_read_retry_delay_seconds = max(
            0.0, float(fresh_read_retry_delay_seconds)
        )
        self._current_rpc_index = 0
        for index, client in enumerate(self._rpc_clients):
            if client is rpc_client:
                self._current_rpc_index = index
                break

        self._stable_lamports_by_mint: Optional[dict[str, int]] = None
        self._sol_lamports: Optional[int] = None
        self._last_fetch: float = 0

        self.logger = logging.getLogger(self.__class__.__name__)

    @property
    def stable_mints(self) -> tuple[str, ...]:
        """Return the configured stable settlement rails."""
        return self._stable_mints

    @property
    def current_rpc_index(self) -> int:
        """Return the preferred fresh-read RPC index."""
        return self._current_rpc_index

    def _log_best_effort(
        self,
        log_method: Callable[..., object],
        message: str,
        *args: object,
        **kwargs: object,
    ) -> None:
        """Emit a log message without letting logger failures alter behavior."""
        try:
            log_method(message, *args, **kwargs)
        except Exception:
            pass

    async def get_usdc_balance(self, force_refresh: bool = False) -> int:
        """Return the cached USDC balance in lamports."""
        return await self.get_stable_balance(
            self._legacy_usdc_mint,
            force_refresh=force_refresh,
        )

    async def get_stable_balance(self, mint: str, force_refresh: bool = False) -> int:
        """Return the cached balance for a configured stable rail in lamports."""
        if force_refresh:
            self._last_fetch = 0
        await self._refresh_if_stale()
        return self._current_snapshot().get_stable_balance(mint)

    async def get_stable_balances(self, force_refresh: bool = False) -> dict[str, int]:
        """Return cached per-rail stable balances in lamports."""
        if force_refresh:
            self._last_fetch = 0
        await self._refresh_if_stale()
        return dict(self._current_snapshot().stable_balances_lamports)

    async def get_sol_balance(self, force_refresh: bool = False) -> int:
        """Return the cached SOL balance in lamports."""
        if force_refresh:
            self._last_fetch = 0
        await self._refresh_if_stale()
        return self._current_snapshot().sol_lamports

    async def get_fresh_sol_balance(self) -> int:
        """Return a fresh SOL balance without stale cache fallback."""
        try:
            sol_lamports = await self._read_with_rpc_failover(
                self._read_sol_balance_from_client,
                operation_name="fresh SOL balance",
                error_factory=FreshSolBalanceUnavailableError,
            )
        except FreshSolBalanceUnavailableError as exc:
            self._log_best_effort(
                self.logger.error, "Failed to fetch fresh SOL balance: %s", exc
            )
            raise

        self._sol_lamports = sol_lamports
        return self._sol_lamports or 0

    async def get_fresh_balances(self) -> WalletBalanceSnapshot:
        """Return a fresh rail-aware balance snapshot.

        Raises:
            FreshWalletBalancesUnavailableError: If a fresh snapshot cannot be
                obtained for every configured stable rail.
        """
        try:
            snapshot = await self._read_with_rpc_failover(
                self._read_balances_from_client,
                operation_name="fresh wallet balances",
                error_factory=FreshWalletBalancesUnavailableError,
            )
        except FreshWalletBalancesUnavailableError as exc:
            self._log_best_effort(
                self.logger.error, "Failed to fetch fresh wallet balances: %s", exc
            )
            raise

        self._apply_snapshot(snapshot, advance_ttl=True)
        return snapshot

    async def get_balances(self, force_refresh: bool = False) -> WalletBalanceSnapshot:
        """Return the cached rail-aware balance snapshot."""
        if force_refresh:
            self._last_fetch = 0
        await self._refresh_if_stale()
        return self._current_snapshot()

    async def _read_sol_balance_from_client(self, rpc_client: AsyncClient) -> int:
        """Read native SOL balance from a specific RPC client."""
        sol_resp = await rpc_client.get_balance(self._wallet)
        return int(sol_resp.value)

    async def _read_balances_from_client(
        self, rpc_client: AsyncClient
    ) -> WalletBalanceSnapshot:
        """Read SOL and all configured stable rails from RPC."""
        sol_lamports = await self._read_sol_balance_from_client(rpc_client)

        stable_balances_lamports: dict[str, int] = {}
        for stable_mint in self._stable_mints:
            stable_balances_lamports[stable_mint] = await self._read_token_balance(
                rpc_client,
                stable_mint,
            )

        return WalletBalanceSnapshot(
            sol_lamports=sol_lamports,
            stable_balances_lamports=stable_balances_lamports,
        )

    async def _read_token_balance(self, rpc_client: AsyncClient, mint: str) -> int:
        """Read one stable rail balance from its ATA, treating missing ATA as zero."""
        token_account = get_associated_token_address(
            self._wallet,
            Pubkey.from_string(mint),
        )
        try:
            token_resp = await rpc_client.get_token_account_balance(token_account)
            return int(token_resp.value.amount)
        except Exception as exc:
            if _is_missing_token_account_error(exc):
                self._log_best_effort(
                    self.logger.debug,
                    "%s ATA missing; treating balance as zero: %s",
                    mint,
                    exc,
                )
                return 0
            raise

    def _rpc_attempt_order(self) -> list[int]:
        """Return the preferred sweep order for fresh RPC reads."""
        if not self._rpc_clients:
            return []
        start_index = self._current_rpc_index
        if not 0 <= start_index < len(self._rpc_clients):
            start_index = 0
        return list(range(start_index, len(self._rpc_clients))) + list(
            range(0, start_index)
        )

    def _promote_active_rpc_index(self, rpc_index: int, *, operation_name: str) -> None:
        """Persist the latest healthy endpoint and optionally promote it upstream."""
        if not 0 <= rpc_index < len(self._rpc_clients):
            return

        switched = rpc_index != self._current_rpc_index
        self._current_rpc_index = rpc_index
        self._rpc = self._rpc_clients[rpc_index]

        if switched:
            self._log_best_effort(
                self.logger.warning,
                "%s switched RPC endpoint to %s after earlier failures",
                operation_name,
                self._rpc_endpoint_labels[rpc_index],
            )
            if self._promote_rpc_endpoint is not None:
                try:
                    self._promote_rpc_endpoint(rpc_index)
                except Exception as exc:
                    self._log_best_effort(
                        self.logger.warning,
                        "Failed to promote runtime RPC endpoint %s after %s: %s",
                        self._rpc_endpoint_labels[rpc_index],
                        operation_name,
                        exc.__class__.__name__,
                    )

    async def _read_with_rpc_failover(
        self,
        reader: Callable[[AsyncClient], Awaitable[_T]],
        *,
        operation_name: str,
        error_factory: Callable[[str], Exception],
    ) -> _T:
        """Execute a fresh RPC read across configured endpoints with retries."""
        failures: list[str] = []

        for round_index in range(self._fresh_read_max_rounds):
            for rpc_index in self._rpc_attempt_order():
                rpc_client = self._rpc_clients[rpc_index]
                rpc_label = self._rpc_endpoint_labels[rpc_index]
                try:
                    result = await reader(rpc_client)
                except Exception as exc:
                    failures.append(f"{rpc_label}={exc.__class__.__name__}")
                    self._log_best_effort(
                        self.logger.warning,
                        "%s failed via %s: %s",
                        operation_name,
                        rpc_label,
                        exc.__class__.__name__,
                    )
                    continue

                self._promote_active_rpc_index(rpc_index, operation_name=operation_name)
                return result

            if (
                round_index + 1 < self._fresh_read_max_rounds
                and self._fresh_read_retry_delay_seconds > 0
            ):
                self._log_best_effort(
                    self.logger.warning,
                    "%s failed across all configured RPC endpoints; retrying in %.1fs (round %s/%s)",
                    operation_name,
                    self._fresh_read_retry_delay_seconds,
                    round_index + 2,
                    self._fresh_read_max_rounds,
                )
                await asyncio.sleep(self._fresh_read_retry_delay_seconds)

        failure_summary = (
            ", ".join(failures) if failures else "no RPC attempts recorded"
        )
        raise error_factory(
            f"{operation_name} unavailable after RPC failover: {failure_summary}"
        )

    async def _refresh_if_stale(self) -> None:
        """Refresh balances if TTL exceeded."""
        if time.monotonic() - self._last_fetch < self._ttl:
            return

        self._log_best_effort(
            self.logger.debug,
            "Cache stale or empty, refreshing rail-aware wallet balances",
        )

        try:
            snapshot = await self._read_with_rpc_failover(
                self._read_balances_from_client,
                operation_name="cached wallet balance refresh",
                error_factory=FreshWalletBalancesUnavailableError,
            )
            self._apply_snapshot(snapshot, advance_ttl=True)
        except Exception as exc:
            self._log_best_effort(
                self.logger.error, "Failed to refresh wallet balances: %s", exc
            )
            if self._stable_lamports_by_mint is None and self._sol_lamports is None:
                raise

    def _apply_snapshot(
        self, snapshot: WalletBalanceSnapshot, *, advance_ttl: bool
    ) -> None:
        """Apply a fresh snapshot to the cache."""
        self._sol_lamports = snapshot.sol_lamports
        self._stable_lamports_by_mint = dict(snapshot.stable_balances_lamports)
        if advance_ttl:
            self._last_fetch = time.monotonic()

    def _current_snapshot(self) -> WalletBalanceSnapshot:
        """Return the current cached snapshot, defaulting missing rails to zero."""
        stable_balances_lamports = {
            stable_mint: 0 for stable_mint in self._stable_mints
        }
        stable_balances_lamports.update(self._stable_lamports_by_mint or {})
        return WalletBalanceSnapshot(
            sol_lamports=self._sol_lamports or 0,
            stable_balances_lamports=stable_balances_lamports,
        )

    def invalidate(self) -> None:
        """Force refresh on next access."""
        self._log_best_effort(self.logger.debug, "Cache invalidated")
        self._last_fetch = 0

    def get_cache_age_seconds(self) -> float:
        """Return the age of cached data in seconds."""
        if self._last_fetch == 0:
            return float("inf")
        return time.monotonic() - self._last_fetch
