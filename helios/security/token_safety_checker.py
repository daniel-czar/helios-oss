# helios/security/token_safety_checker.py
"""In-house token safety checks using existing RPC data.

Replaces external providers (TokenSniffer, RugCheck) with native detection
that leverages DecimalsCache/MintInfoProvider for contract-level checks
and swap_transactions for empirical honeypot detection.

Key safety rules:
- mint account unavailable -> BLOCK trade (always, fail safe)
- freezeAuthority present -> BLOCK trade
- Token-2022 with TransferHook -> BLOCK trade
- mintAuthority present -> WARN only (log, don't block)
- Empirical honeypot (10+ buys, 0 sells in 30 min) -> BLOCK trade
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import (
    Any,
    Dict,
    List,
    Optional,
    Protocol,
    TYPE_CHECKING,
    Union,
    runtime_checkable,
)

if TYPE_CHECKING:
    from helios.orchestrator.state.decimals_cache import DecimalsCache
    from helios.security.mint_info_provider import MintInfoProvider
    from helios.database.core import DbCore

logger = logging.getLogger(__name__)


def _log_best_effort(
    logger_obj: logging.Logger, method_name: str, message: str
) -> None:
    """Emit a log message without letting logger failures alter control flow."""

    try:
        method = getattr(logger_obj, method_name)
        method(message)
    except Exception:
        pass


@runtime_checkable
class MintInfoSource(Protocol):
    """Protocol for mint info providers.

    Both DecimalsCache and MintInfoProvider implement this interface.
    """

    def get_mint_info(self, mint: str) -> Optional[Dict[str, Any]]:
        """Get cached mint info (synchronous)."""
        ...

    async def ensure_mint_info(self, mint: str) -> Optional[Dict[str, Any]]:
        """Ensure mint info is available, fetching if necessary."""
        ...


# Token program IDs
SPL_TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022_PROGRAM = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"


@dataclass
class TokenSafetyFlags:
    """Detailed breakdown of token safety checks.

    Attributes:
        has_mint_authority: True if mintAuthority is set (can mint new tokens).
        has_freeze_authority: True if freezeAuthority is set (can freeze accounts).
        is_token_2022: True if using Token-2022 program.
        has_transfer_hook: True if Token-2022 has TransferHook extension.
        no_observed_sells: True if empirical honeypot detected (many buys, no sells).
        sell_count_30m: Number of sell transactions in last 30 minutes.
        mint_info_unavailable: True if the mint account could not be read; the
            contract-level flags above are then unknown and the token is blocked.
    """

    has_mint_authority: bool = False
    has_freeze_authority: bool = False
    is_token_2022: bool = False
    has_transfer_hook: bool = False
    no_observed_sells: bool = False
    sell_count_30m: int = 0
    mint_info_unavailable: bool = False


@dataclass
class TokenSafetyResult:
    """Result of token safety checks.

    Attributes:
        safe: Overall verdict - True if token passes all blocking checks.
        flags: Detailed breakdown of individual checks.
        checked_at: Timestamp of when checks were performed.
        block_reasons: List of reasons if token is blocked (empty if safe).
    """

    safe: bool
    flags: TokenSafetyFlags
    checked_at: datetime
    block_reasons: List[str] = field(default_factory=list)


class TokenSafetyChecker:
    """In-house token safety checks using existing RPC data.

    This replaces external security providers (TokenSniffer, RugCheck) with
    native checks that leverage:
    - DecimalsCache/MintInfoProvider: For mint account data (freeze/mint authority, Token-2022 extensions)
    - swap_transactions table: For empirical honeypot detection

    Designed to work with both:
    - Orchestrator's DecimalsCache (in pipeline context)
    - Trading service's MintInfoProvider (in trading context)
    """

    def __init__(
        self,
        mint_info_source: Union["DecimalsCache", "MintInfoProvider", MintInfoSource],
        db_core: "DbCore",
        *,
        block_on_freeze_authority: bool = True,
        block_on_transfer_hook: bool = True,
        warn_on_mint_authority: bool = True,
        empirical_honeypot_enabled: bool = True,
        empirical_min_buys: int = 10,
        empirical_window_minutes: int = 30,
    ):
        """Initialize TokenSafetyChecker.

        Args:
            mint_info_source: Source for mint account data (DecimalsCache or MintInfoProvider).
            db_core: DbCore instance for database queries.
            block_on_freeze_authority: Block trades if freeze authority present.
            block_on_transfer_hook: Block trades if Token-2022 has transfer hook.
            warn_on_mint_authority: Log warning if mint authority present.
            empirical_honeypot_enabled: Enable empirical honeypot detection.
            empirical_min_buys: Minimum buys before flagging zero-sells as suspicious.
            empirical_window_minutes: Lookback window for sell count.
        """
        self._mint_info_source = mint_info_source
        self._db_core = db_core

        # Configuration
        self._block_on_freeze_authority = block_on_freeze_authority
        self._block_on_transfer_hook = block_on_transfer_hook
        self._warn_on_mint_authority = warn_on_mint_authority
        self._empirical_honeypot_enabled = empirical_honeypot_enabled
        self._empirical_min_buys = empirical_min_buys
        self._empirical_window_minutes = empirical_window_minutes

        self.logger = logging.getLogger(self.__class__.__name__)

    async def check_token_safety(
        self,
        token_mint: str,
        pool_address: str,
    ) -> TokenSafetyResult:
        """Perform all safety checks for a token.

        Args:
            token_mint: Base token mint address.
            pool_address: Pool address for empirical checks.

        Returns:
            TokenSafetyResult with safe verdict and detailed flags.
        """
        # Contract-level checks (from cache)
        flags = await self.check_contract_safety(token_mint)

        # Empirical checks (from DB)
        if self._empirical_honeypot_enabled:
            is_suspicious, sell_count = await self.check_empirical_honeypot(
                pool_address,
                min_buys=self._empirical_min_buys,
                window_minutes=self._empirical_window_minutes,
            )
            flags.no_observed_sells = is_suspicious
            flags.sell_count_30m = sell_count

        # Determine overall safety
        reasons: List[str] = []

        # Fail safe: without the mint account no contract check ran, so block
        # regardless of the per-check toggles.
        if flags.mint_info_unavailable:
            reasons.append("mint_info_unavailable")

        if flags.has_freeze_authority and self._block_on_freeze_authority:
            reasons.append("freeze_authority_present")

        if flags.has_transfer_hook and self._block_on_transfer_hook:
            reasons.append("token2022_transfer_hook")

        if flags.no_observed_sells:
            reasons.append("empirical_honeypot_no_sells")

        # Mint authority is warning only
        if flags.has_mint_authority and self._warn_on_mint_authority:
            _log_best_effort(
                self.logger,
                "info",
                f"Token {token_mint} has mint authority (warning only)",
            )

        safe = len(reasons) == 0

        if not safe:
            _log_best_effort(
                self.logger,
                "warning",
                f"Token {token_mint} blocked: {', '.join(reasons)}",
            )

        return TokenSafetyResult(
            safe=safe,
            flags=flags,
            checked_at=datetime.now(timezone.utc),
            block_reasons=reasons,
        )

    async def check_contract_safety(self, token_mint: str) -> TokenSafetyFlags:
        """Check contract-level safety from mint account data.

        Uses cached mint info - no additional RPC calls if already cached.

        Args:
            token_mint: Token mint address to check.

        Returns:
            TokenSafetyFlags with contract-level check results.
        """
        # Get mint info from source (DecimalsCache or MintInfoProvider)
        mint_info = await self._mint_info_source.ensure_mint_info(token_mint)

        if mint_info is None:
            # Cache miss - this shouldn't happen in normal flow
            # DecimalsCache should have fetched during pool processing
            _log_best_effort(
                self.logger, "warning", f"Mint info not in cache: {token_mint}"
            )
            # Fail safe: the authorities are unknown, so report the miss itself;
            # check_token_safety blocks on it whatever the per-check toggles.
            return TokenSafetyFlags(mint_info_unavailable=True)

        parsed = mint_info.get("parsed", {}).get("info", {})
        program = mint_info.get("owner", "")

        # Check authorities
        has_mint_authority = parsed.get("mintAuthority") is not None
        has_freeze_authority = parsed.get("freezeAuthority") is not None

        # Check Token-2022
        is_token_2022 = program == TOKEN_2022_PROGRAM

        # Check TransferHook extension (Token-2022 only)
        has_transfer_hook = False
        if is_token_2022:
            extensions = parsed.get("extensions", [])
            # Extensions can be list of dicts with "extension" key
            if isinstance(extensions, list):
                for ext in extensions:
                    if isinstance(ext, dict) and ext.get("extension") == "transferHook":
                        has_transfer_hook = True
                        break

        return TokenSafetyFlags(
            has_mint_authority=has_mint_authority,
            has_freeze_authority=has_freeze_authority,
            is_token_2022=is_token_2022,
            has_transfer_hook=has_transfer_hook,
            no_observed_sells=False,  # Set by empirical check
            sell_count_30m=0,
        )

    async def check_empirical_honeypot(
        self,
        pool_address: str,
        min_buys: int = 10,
        window_minutes: int = 30,
    ) -> tuple[bool, int]:
        """Check if pool shows honeypot behaviour (buys but no sells).

        Uses swap_transactions table to check for empirical evidence of honeypot:
        - If there are sells, it's not a honeypot
        - If there are many buys (>= min_buys) but zero sells, flag as suspicious

        Args:
            pool_address: Pool address to check.
            min_buys: Minimum buys before flagging zero-sells as suspicious.
            window_minutes: Lookback window in minutes.

        Returns:
            Tuple of (is_suspicious, sell_count).
        """
        try:
            # Count sells in window
            # direction = 1 means BASE_TO_QUOTE = sell
            sell_query = """
                SELECT COUNT(*) as count
                FROM swap_transactions
                WHERE pool_id = %s
                  AND direction = 1
                  AND timestamp > NOW() - INTERVAL '%s minutes'
            """
            sell_result = await self._db_core._execute_query_async(
                sell_query, (pool_address, window_minutes), fetch="one"
            )
            sell_count = int(sell_result["count"]) if sell_result else 0

            if sell_count > 0:
                # Sells exist - not a honeypot
                return (False, sell_count)

            # No sells - check if there are enough buys to be suspicious
            # direction = 2 means QUOTE_TO_BASE = buy
            buy_query = """
                SELECT COUNT(*) as count
                FROM swap_transactions
                WHERE pool_id = %s
                  AND direction = 2
                  AND timestamp > NOW() - INTERVAL '%s minutes'
            """
            buy_result = await self._db_core._execute_query_async(
                buy_query, (pool_address, window_minutes), fetch="one"
            )
            buy_count = int(buy_result["count"]) if buy_result else 0

            is_suspicious = buy_count >= min_buys

            if is_suspicious:
                _log_best_effort(
                    self.logger,
                    "warning",
                    f"Potential honeypot: {pool_address} has {buy_count} buys "
                    f"but 0 sells in {window_minutes}m window",
                )

            return (is_suspicious, 0)

        except Exception as e:
            # If query fails, log and don't flag as suspicious (fail open for empirical)
            _log_best_effort(
                self.logger,
                "error",
                f"Empirical honeypot check failed for {pool_address}: {e}",
            )
            return (False, 0)


__all__ = ["TokenSafetyChecker", "TokenSafetyResult", "TokenSafetyFlags"]
