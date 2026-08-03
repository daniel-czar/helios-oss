# helios/trading/executor/jito_adapter.py
"""Jito integration adapter for MEV-protected transaction submission."""

import logging
from collections.abc import Callable
from decimal import Decimal
from typing import TYPE_CHECKING, Optional, Tuple

if TYPE_CHECKING:
    from helios.config import AppConfig
    from helios.trading.price_oracle import PriceOracle
    from solders.keypair import Keypair

try:
    from helios.trading.jito import (
        AdaptiveTipStrategy,
        HeliusSender,
        JitoCircuitOpenError as _JitoCircuitOpenError,
        JitoExecutorIntegration,
        JitoTipOracle,
        SenderError as _SenderError,
        TransactionTooLargeError as _TransactionTooLargeError,
        c_jito_fallback_total,
        jito_safe_label,
    )

    JitoCircuitOpenError: type[Exception] = _JitoCircuitOpenError
    SenderError: type[Exception] = _SenderError
    TransactionTooLargeError: type[Exception] = _TransactionTooLargeError
    JITO_AVAILABLE = True
except ImportError:
    JITO_AVAILABLE = False
    JitoCircuitOpenError = Exception
    SenderError = Exception
    TransactionTooLargeError = Exception


class JitoAdapter:
    """Adapter for Jito MEV protection integration."""

    def __init__(self, config: "AppConfig") -> None:
        self._config = config
        self._logger = logging.getLogger(self.__class__.__name__)
        self._price_oracle: Optional["PriceOracle"] = None
        self._config_enabled = getattr(config, "JITO_ENABLED", False) and JITO_AVAILABLE
        self._integration: Optional["JitoExecutorIntegration"] = None

        if self._config_enabled:
            self._initialize_jito(config)
        elif getattr(config, "JITO_ENABLED", False) and not JITO_AVAILABLE:
            self._log_best_effort(
                self._logger.warning, "JITO_ENABLED=true but Jito module not available."
            )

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

    def _initialize_jito(self, config: "AppConfig") -> None:
        try:
            oracle = JitoTipOracle(
                cache_ttl_seconds=getattr(config, "JITO_TIP_CACHE_TTL_SECONDS", 30)
            )
            strategy = AdaptiveTipStrategy(
                tip_percentiles=getattr(
                    config, "JITO_TIP_PERCENTILES", ["p50", "p50", "p75", "p95"]
                ),
                max_tip_pct=Decimal(
                    str(getattr(config, "JITO_MAX_TIP_PCT", Decimal("0.05")))
                ),
                min_tip_lamports=getattr(config, "JITO_MIN_TIP_LAMPORTS", 10000),
            )
            rpc_url = getattr(
                config, "HELIUS_RPC_URL", "https://mainnet.helius-rpc.com"
            )
            api_key = getattr(config, "HELIUS_API_KEY", "")
            if api_key and "?api-key=" not in rpc_url:
                rpc_url = f"{rpc_url}?api-key={api_key}"

            sender = HeliusSender(
                rpc_url=rpc_url,
                sender_endpoint=getattr(
                    config,
                    "HELIUS_SENDER_ENDPOINT",
                    "https://ewr-sender.helius-rpc.com/fast",
                ),
            )
            self._integration = JitoExecutorIntegration(
                oracle,
                strategy,
                sender,
                cb_failure_threshold=getattr(config, "JITO_CB_FAILURE_THRESHOLD", 3),
                cb_suspension_seconds=getattr(config, "JITO_CB_SUSPENSION_SECONDS", 60),
            )
            self._log_best_effort(
                self._logger.info,
                f"Jito/Helius Sender enabled: endpoint={config.HELIUS_SENDER_ENDPOINT}",
            )
        except Exception as e:
            self._log_best_effort(
                self._logger.error,
                f"Failed to initialize Jito: {e}. Falling back to standard RPC.",
            )
            self._config_enabled = False

    def set_price_oracle(self, price_oracle: "PriceOracle") -> None:
        self._price_oracle = price_oracle
        self._log_best_effort(
            self._logger.debug, "PriceOracle set for Jito tip calculations"
        )

    def is_available(self) -> bool:
        if not self._config_enabled or self._integration is None:
            return False
        return self._integration.is_available()

    @property
    def is_configured(self) -> bool:
        return self._config_enabled and self._integration is not None

    async def get_effective_sol_price(
        self, sol_price_usd: Decimal | float | None = None
    ) -> Decimal:
        if sol_price_usd is not None:
            return Decimal(str(sol_price_usd))
        if self._price_oracle is not None:
            try:
                oracle_price = await self._price_oracle.get_best_effort_sol_usd()
                if oracle_price is not None:
                    return oracle_price
            except Exception as e:
                self._log_best_effort(self._logger.debug, f"PriceOracle failed: {e}")
        fallback_price = float(self._config.SOL_USD_FALLBACK_DISPLAY)
        self._log_best_effort(
            self._logger.debug, f"Using fallback SOL price: ${fallback_price}"
        )
        return Decimal(str(fallback_price))

    async def send(
        self,
        swap_tx_b64: str,
        wallet: "Keypair",
        trade_value_usd: Decimal,
        sol_price_usd: Optional[Decimal] = None,
        attempt: int = 0,
    ) -> Tuple[str, int]:
        if not self.is_available() or self._integration is None:
            raise RuntimeError("Jito is not available")
        if sol_price_usd is None:
            sol_price_usd = await self.get_effective_sol_price()

        tx_sig, tip_paid = await self._integration.send_with_mev_protection(
            swap_tx_base64=swap_tx_b64,
            wallet=wallet,
            trade_value_usd=trade_value_usd,
            sol_price_usd=sol_price_usd,
            attempt=attempt,
        )
        self._log_best_effort(
            self._logger.info,
            f"Transaction sent via Jito: {tx_sig}, tip={tip_paid} lamports",
        )
        return tx_sig, 0 if tip_paid is None else tip_paid

    def record_fallback(self, reason: str) -> None:
        if JITO_AVAILABLE:
            try:
                jito_safe_label(c_jito_fallback_total, reason=reason).inc()
            except Exception:
                pass


__all__ = [
    "JitoAdapter",
    "JITO_AVAILABLE",
    "JitoCircuitOpenError",
    "SenderError",
    "TransactionTooLargeError",
]
