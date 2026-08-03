# helios/trading/executor/quote_service.py
"""Jupiter quote and swap transaction service (pure HTTP, no RPC dependency)."""

import logging
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Dict, Union

from solders.pubkey import Pubkey
from spl.token.instructions import get_associated_token_address

from helios.constants import WSOL_MINT_ADDRESS

from .types import ApiError

if TYPE_CHECKING:
    from helios.config import AppConfig
    from helios.trading.metrics import TradingMetricsManager
    from .http_client import JupiterHttpClient


class JupiterQuoteService:
    """Service for fetching Jupiter quotes and building swap transactions.

    NOTE: Dust checking is NOT performed here. The orchestrator (TradeExecutor)
    is responsible for dust validation since it requires decimals lookup.
    """

    def __init__(
        self,
        config: "AppConfig",
        http_client: "JupiterHttpClient",
        metrics: "TradingMetricsManager",
    ) -> None:
        self._config = config
        self._http = http_client
        self._metrics = metrics
        self._logger = logging.getLogger(self.__class__.__name__)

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

    def _resolve_fee_account(
        self, quote_response: Dict[str, Any], user_pubkey: str
    ) -> str | None:
        """Return a valid fee-account ATA when the quote carries a platform fee."""

        platform_fee = quote_response.get("platformFee")
        if not isinstance(platform_fee, dict):
            return None

        fee_amount = str(platform_fee.get("amount") or "")
        if not fee_amount.isdigit() or int(fee_amount) <= 0:
            return None

        input_mint = str(quote_response.get("inputMint") or "")
        output_mint = str(quote_response.get("outputMint") or "")
        if not input_mint or not output_mint:
            return None

        enabled_stable_mints = tuple(
            str(mint)
            for mint in getattr(self._config, "ENABLED_STABLE_SETTLEMENT_MINTS", ())
        )
        candidate_mints: list[str] = []
        for mint in (output_mint, input_mint):
            if mint in enabled_stable_mints and mint not in candidate_mints:
                candidate_mints.append(mint)
        for mint in (input_mint, output_mint):
            if mint and mint not in candidate_mints:
                candidate_mints.append(mint)

        try:
            owner = Pubkey.from_string(user_pubkey)
        except Exception:
            return None

        for mint in candidate_mints:
            try:
                fee_account = get_associated_token_address(
                    owner,
                    Pubkey.from_string(mint),
                )
            except Exception:
                continue
            return str(fee_account)

        return None

    async def get_quote(
        self, input_mint: str, output_mint: str, amount: int, slippage_bps: int
    ) -> Dict[str, Any]:
        """Get a swap quote from Jupiter aggregator v1."""
        url = f"{self._http.base_url}/quote"
        params: Dict[str, Any] = {
            "inputMint": input_mint,
            "outputMint": output_mint,
            "amount": amount,
            "slippageBps": slippage_bps,
        }

        self._log_best_effort(
            self._logger.info, f"Requesting quote with slippage_bps={slippage_bps}"
        )

        if getattr(self._config, "DYNAMIC_SLIPPAGE", False):
            params["dynamicSlippage"] = "true"

        # TODO(deferred): We intentionally do not inspect the returned
        # ``routePlan`` here. WS2 only requires that we request restricted
        # routing for enabled stable-settlement inputs; routePlan parsing would
        # be a second enforcement layer. Revisit only if Jupiter starts
        # violating the flag in practice or we adopt a stricter routing policy.
        # This is deferred hardening, not a known correctness bug.
        restrict_override = getattr(self._config, "RESTRICT_INTERMEDIATE_TOKENS", None)
        if restrict_override is True:
            params["restrictIntermediateTokens"] = "true"
        elif restrict_override is None:
            # For stable-settled BUYs, the aggregator must not
            # silently route through a different stable. Auto-enable
            # restrictIntermediateTokens when the input mint is an enabled
            # stable settlement rail, unless the operator has explicitly
            # opted out via RESTRICT_INTERMEDIATE_TOKENS=False. Keep maintenance
            # routes off that contract: stable->WSOL and stable->stable swaps may
            # use broader routing without changing hot-path entry semantics.
            enabled_stable_mints = tuple(
                str(mint)
                for mint in getattr(self._config, "ENABLED_STABLE_SETTLEMENT_MINTS", ())
            )
            is_hot_path_stable_entry = (
                input_mint in enabled_stable_mints
                and output_mint not in enabled_stable_mints
                and output_mint != WSOL_MINT_ADDRESS
            )
            if is_hot_path_stable_entry:
                params["restrictIntermediateTokens"] = "true"

        if getattr(self._config, "ONLY_DIRECT_ROUTES", None) is True:
            params["onlyDirectRoutes"] = "true"

        t0 = time.perf_counter()
        quote = await self._http.make_request("GET", url, params=params)

        try:
            if self._metrics and hasattr(self._metrics, "h_executor_latency"):
                self._metrics.h_executor_latency.labels(op="route").observe(
                    max(0.0, time.perf_counter() - t0)
                )
        except Exception:
            pass

        self._log_best_effort(
            self._logger.info,
            f"Jupiter quote response slippageBps={quote.get('slippageBps', 'MISSING')}",
        )
        return quote

    async def build_swap_transaction(
        self, quote_response: Dict[str, Any], user_pubkey: str
    ) -> str:
        """Get the serialized swap transaction from Jupiter v1."""
        url = f"{self._http.base_url}/swap"

        _prio: Union[str, Dict[str, Any]]
        priority_level = self._config.PRIORITY_LEVEL
        _level = priority_level.lower()
        if _level == "auto":
            _prio = "auto"
        else:
            _prio = {
                "priorityLevelWithMaxLamports": {
                    "priorityLevel": priority_level,
                    "maxLamports": int(self._config.PRIORITY_FEE_MAX_LAMPORTS),
                    "global": False,
                }
            }

        payload: Dict[str, Any] = {
            "quoteResponse": quote_response,
            "userPublicKey": user_pubkey,
            "wrapAndUnwrapSol": True,
            "dynamicComputeUnitLimit": bool(
                getattr(self._config, "DYNAMIC_COMPUTE_UNIT_LIMIT", True)
            ),
            "prioritizationFeeLamports": _prio,
        }

        if getattr(self._config, "DYNAMIC_SLIPPAGE", False):
            payload["dynamicSlippage"] = True

        fee_account = self._resolve_fee_account(quote_response, user_pubkey)
        if fee_account is not None:
            payload["feeAccount"] = fee_account

        self._log_best_effort(
            self._logger.info,
            f"Swap payload slippage: quote has {quote_response.get('slippageBps', 'MISSING')}",
        )

        data = await self._http.make_request("POST", url, json=payload)
        tx = data.get("swapTransaction")
        if not tx:
            raise ApiError("Jupiter /swap returned no swapTransaction field")
        return tx
