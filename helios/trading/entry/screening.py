# helios/trading/entry/screening.py
"""Pre-trade security screening using in-house TokenSafetyChecker.

Replaces external providers (TokenSniffer, RugCheck) with native detection
that leverages existing RPC data and swap transaction history.
"""

import logging
from typing import Tuple, Optional, Dict, Any

from helios.config import AppConfig
from helios.trading.metrics import TradingMetricsManager
from helios.security.token_safety_checker import TokenSafetyChecker, TokenSafetyResult


class TradeScreener:
    """Handles pre-trade security screening using in-house TokenSafetyChecker.

    This class encapsulates the security check logic that determines whether
    a token is safe to trade based on:
    - Contract-level checks (freeze authority, Token-2022 transfer hooks)
    - Empirical honeypot detection (many buys, no sells)

    Policy:
    - Freeze authority present -> BLOCK
    - Token-2022 TransferHook -> BLOCK
    - Empirical honeypot (10+ buys, 0 sells) -> BLOCK
    - Mint authority present -> WARN only (log, don't block)
    """

    def __init__(
        self,
        config: AppConfig,
        checker: Optional[TokenSafetyChecker],
        metrics: TradingMetricsManager,
    ):
        """Initialize TradeScreener.

        Args:
            config: Application configuration.
            checker: TokenSafetyChecker instance (or None if disabled).
            metrics: Metrics manager for tracking security check statistics.
        """
        self.config = config
        self.checker = checker
        self.metrics = metrics
        self.logger = logging.getLogger(self.__class__.__name__)

    def _warn_best_effort(self, message: str, *args: object) -> None:
        """Emit a warning without letting logger failures affect control flow."""
        try:
            self.logger.warning(message, *args)
        except Exception:
            pass

    def _error_best_effort(
        self, message: str, *args: object, exc_info: bool = False
    ) -> None:
        """Emit an error without letting logger failures affect control flow."""
        try:
            self.logger.error(message, *args, exc_info=exc_info)
        except Exception:
            pass

    async def cleanup(self):
        """Clean up resources (no-op for in-house checker)."""
        # TokenSafetyChecker doesn't own external resources
        pass

    async def check_token_security(
        self, token_address: str, pool_address: str
    ) -> Tuple[bool, Optional[str], Dict[str, Any]]:
        """Check token security using in-house TokenSafetyChecker.

        Args:
            token_address: The token mint address to check.
            pool_address: The pool address for empirical checks.

        Returns:
            Tuple of (passes_check, blocked_reason, result_dict).
        """
        # Check if security checks are enabled
        if not getattr(self.config, "SECURITY_CHECK_ENABLED", True):
            return True, None, {"status": "disabled"}

        if not self.checker:
            self._warn_best_effort(
                "TokenSafetyChecker not initialized, bypassing security check"
            )
            return True, None, {"status": "not_initialized"}

        try:
            # Run in-house security checks
            result: TokenSafetyResult = await self.checker.check_token_safety(
                token_mint=token_address,
                pool_address=pool_address,
            )

        except Exception as e:
            self._error_best_effort(
                f"Security check error for {pool_address}: {e}", exc_info=True
            )
            try:
                await self.metrics.increment_sniffer_errors()
            except Exception as metric_exc:
                self._warn_best_effort(
                    "Failed to record security checker error metric for %s: %s",
                    pool_address,
                    metric_exc,
                )
            # Fail safe on errors - block trade
            return False, "security_check_error", {"status": "error", "message": str(e)}

        try:
            await self.metrics.increment_sniffer_checks()
        except Exception as metric_exc:
            self._warn_best_effort(
                "Failed to record sniffer-check metric for %s: %s",
                pool_address,
                metric_exc,
            )

        # Convert result to dict for logging/storage
        result_dict = {
            "safe": result.safe,
            "checked_at": result.checked_at.isoformat(),
            "block_reasons": result.block_reasons,
            "flags": {
                "has_mint_authority": result.flags.has_mint_authority,
                "has_freeze_authority": result.flags.has_freeze_authority,
                "is_token_2022": result.flags.is_token_2022,
                "has_transfer_hook": result.flags.has_transfer_hook,
                "no_observed_sells": result.flags.no_observed_sells,
                "sell_count_30m": result.flags.sell_count_30m,
                "mint_info_unavailable": result.flags.mint_info_unavailable,
            },
            "provider": "inhouse",
        }

        if result.safe:
            return True, None, result_dict

        # Token blocked - return first block reason
        blocked_reason = (
            result.block_reasons[0] if result.block_reasons else "security_blocked"
        )
        self._warn_best_effort(
            f"Security blocked {pool_address}: {blocked_reason} "
            f"(flags: freeze={result.flags.has_freeze_authority}, "
            f"hook={result.flags.has_transfer_hook}, "
            f"honeypot={result.flags.no_observed_sells})"
        )

        return False, blocked_reason, result_dict
