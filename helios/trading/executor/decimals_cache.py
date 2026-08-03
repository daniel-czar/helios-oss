# helios/trading/executor/decimals_cache.py
"""Token decimals cache for efficient on-chain decimal lookups."""

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Dict, Optional

from helios.constants import (
    SOL_DECIMALS,
    USD1_DECIMALS,
    USD1_MINT_ADDRESS,
    USDC_DECIMALS,
    USDC_MINT_ADDRESS,
    USDT_DECIMALS,
    USDT_MINT_ADDRESS,
    WSOL_MINT_ADDRESS,
)
from .rpc_pool import RpcClientPool
from .types import ExecutorError

if TYPE_CHECKING:
    from solana.rpc.async_api import AsyncClient


class TokenDecimalsCache:
    """Simple cache for token decimals since Jupiter v1 doesn't return them in quotes."""

    def __init__(self) -> None:
        self._cache: Dict[str, int] = {
            USDC_MINT_ADDRESS: USDC_DECIMALS,
            USDT_MINT_ADDRESS: USDT_DECIMALS,
            USD1_MINT_ADDRESS: USD1_DECIMALS,
            WSOL_MINT_ADDRESS: SOL_DECIMALS,
        }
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

    def get(self, mint: str) -> Optional[int]:
        return self._cache.get(mint)

    def set(self, mint: str, decimals: int) -> None:
        self._cache[mint] = decimals

    async def get_or_fetch(
        self, mint: str, rpc_client: "AsyncClient | RpcClientPool"
    ) -> int:
        """Get decimals from cache or fetch from chain using getTokenSupply."""
        if mint in self._cache:
            return self._cache[mint]

        try:
            from solders.pubkey import Pubkey

            mint_pubkey = Pubkey.from_string(mint)
            if isinstance(rpc_client, RpcClientPool):
                resp = await rpc_client.read_with_failover(
                    lambda client: client.get_token_supply(mint_pubkey),
                    operation_name=f"token decimals fetch for {mint}",
                )
            else:
                resp = await rpc_client.get_token_supply(mint_pubkey)
            # Prefer attribute-style `.value` but fall back to mapping-style.
            val = getattr(resp, "value", None)
            if val is None:
                val = resp["value"]

            # Preserve legitimate `0` decimals; only treat `None` as missing.
            raw = getattr(val, "decimals", None)
            if raw is None:
                if isinstance(val, dict):
                    raw = val.get("decimals")
                else:
                    raw = getattr(val, "decimals", None)
            if raw is None:
                raise ExecutorError(
                    f"Token supply response missing decimals for {mint}"
                )

            decimals = int(raw)
            self._cache[mint] = decimals
            return decimals
        except Exception as e:
            self._log_best_effort(
                self._logger.error,
                f"Failed to fetch token decimals for {mint}; aborting trade. Error: {e}",
            )
            raise ExecutorError(f"Cannot determine token decimals for {mint}") from e
