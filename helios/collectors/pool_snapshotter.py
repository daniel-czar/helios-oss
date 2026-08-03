# helios/collectors/pool_snapshotter.py
"""Pool snapshotter for collecting price and TVL data from on-chain accounts.

This module provides functionality to snapshot pool state data including reserves,
price, and total value locked (TVL) from Solana RPC endpoints.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Dict, List, Literal, Protocol, runtime_checkable

from helios.constants import METEORA_DAMM_V2_PROGRAM_DEFAULT
from helios.providers.rpc_client import RpcClient
from helios.decoders.common import parse_spl_amount, is_allowed_vault_owner
from helios.decoders.meteora_damm import parse_meteora_pool_state_b64
from helios.decoders.raydium_clmm import parse_clmm_pool_state_b64
import logging


@runtime_checkable
class PriceModule(Protocol):
    """Protocol for price/TVL computation implementations."""

    def compute(
        self,
        kind: Literal["AMM", "CPMM", "CLMM"],
        reserves: Dict[str, Decimal | int],
        decimals: Dict[str, int],
    ) -> tuple[Decimal, Decimal]:
        """Return (price, tvl_quote)."""

        ...


@runtime_checkable
class VolumeModule(Protocol):
    """Protocol for volume computation implementations."""

    def from_swaps(self, swaps: List[Dict[str, Any]], quote_mint: str) -> Decimal:
        """Compute quote‑denominated volume for the current window."""

        ...


@dataclass(frozen=True)
class PoolContext:
    """Minimal pool context required by the snapshotter."""

    pool_id: str
    kind: Literal["AMM", "CPMM", "CLMM"]
    pool_state: str
    base_vault: str
    quote_vault: str
    base_mint: str
    quote_mint: str
    base_decimals: int
    quote_decimals: int
    state_decoder: Callable[[str, str], Any] | None = None
    program_id: str = ""


class PoolSnapshotter:
    """One batched HTTP snapshot per interval for deterministic state.

    Responsibilities:
      • Call getMultipleAccounts([pool_state, base_vault, quote_vault]) with 'finalized' commitment.
      • Decode reserves/state with your decoders (not included in scaffold).
      • Compute price/TVL via injected price module.
      • Compute volume via injected volume module (or from vault deltas upstream).
    """

    def __init__(
        self,
        rpc: RpcClient,
        price_mod: PriceModule,
        vol_mod: VolumeModule,
        *,
        config: Any | None = None,
        logger: Any | None = None,
    ) -> None:
        self._rpc = rpc
        self._price_mod = price_mod
        self._vol_mod = vol_mod
        self._logger = logger or logging.getLogger(__name__)
        self._prefetched: Dict[str, Any] | None = None
        # Optional diagnostics controls
        #
        # Config flag: DIAGNOSE_VAULT_CLASSIFICATION (bool)
        #   - Default: False (no extra RPC on failure)
        #   - When True: on vault classification failure (owner/len checks), fetch
        #     jsonParsed for base/quote vaults to log parsed.type ("account"/"mint")
        #     and decoded lengths. Useful for rapid RCA in staging/production.
        #   - Behavior remains strict (raise to skip pool for the cycle); this flag
        #     only controls additional diagnostics/logging.
        self._diagnose_vaults: bool = (
            bool(getattr(config, "DIAGNOSE_VAULT_CLASSIFICATION", False))
            if config is not None
            else False
        )

    async def tick(
        self,
        pool: PoolContext,
        window_swaps: List[Dict[str, Any]],
        *,
        current_slot: int | None = None,
    ) -> Dict[str, Any]:
        """Fetch state, compute features, and return a snapshot row.

        Args:
            pool: PoolContext with addresses and decimals.
            window_swaps: Parsed swaps for this 15s window (may be empty if you use vault deltas).
        Returns:
            Dict ready to be persisted (slot, base/quote reserves, price, tvl, volume).
        """
        # Support prefetched account data to enable cross-pool batching
        if self._prefetched is not None:
            resp = self._prefetched
            self._prefetched = None  # one-shot consume
        else:
            resp = await self._rpc.get_multiple_accounts(
                [pool.pool_state, pool.base_vault, pool.quote_vault],
                commitment="finalized",
                encoding="base64",
                min_context_slot=current_slot if current_slot is not None else None,
            )
        # Basic shape validation
        if (
            not isinstance(resp, dict)
            or "value" not in resp
            or not isinstance(resp.get("value"), list)
        ):
            raise ValueError("Invalid RPC response for getMultipleAccounts")
        vals = resp["value"]
        if len(vals) < 3 or vals[1] is None or vals[2] is None:
            raise ValueError("Missing vault account data for pool")
        slot = int(resp["context"]["slot"])

        # Decode SPL Token vault amounts (base units) and convert to UI amounts
        base_info = vals[1]
        quote_info = vals[2]
        # Classification guard: ensure vaults look like SPL Token accounts
        try:
            base_owner = base_info.get("owner")
            quote_owner = quote_info.get("owner")
            owners_ok = is_allowed_vault_owner(base_owner) and is_allowed_vault_owner(
                quote_owner
            )
        except Exception:
            owners_ok = False
        # Decode once to check data length (token account base layout is 165 bytes; mints are typically ~82)
        import base64 as _b64

        try:
            base_b64 = base_info["data"][0]
            quote_b64 = quote_info["data"][0]
            base_len = len(_b64.b64decode(base_b64)) if isinstance(base_b64, str) else 0
            quote_len = (
                len(_b64.b64decode(quote_b64)) if isinstance(quote_b64, str) else 0
            )
            lens_ok = base_len >= 165 and quote_len >= 165
        except Exception:
            lens_ok = False
        if not (owners_ok and lens_ok):
            # Optional single-account diagnostics via jsonParsed to distinguish mint vs account
            if self._diagnose_vaults:
                try:
                    base_parsed = await self._rpc.call(
                        "getAccountInfo", [pool.base_vault, {"encoding": "jsonParsed"}]
                    )
                    quote_parsed = await self._rpc.call(
                        "getAccountInfo", [pool.quote_vault, {"encoding": "jsonParsed"}]
                    )
                    base_type = None
                    quote_type = None
                    try:
                        base_type = (
                            base_parsed.get("value", {})
                            .get("data", {})
                            .get("parsed", {})
                            .get("type")
                        )
                    except Exception:
                        base_type = None
                    try:
                        quote_type = (
                            quote_parsed.get("value", {})
                            .get("data", {})
                            .get("parsed", {})
                            .get("type")
                        )
                    except Exception:
                        quote_type = None
                    try:
                        self._logger.warning(
                            f"Vault classification failed pool={pool.pool_id} base_owner={base_owner} quote_owner={quote_owner} "
                            f"base_len={base_len} quote_len={quote_len} base_type={base_type} quote_type={quote_type}"
                        )
                    except Exception:
                        pass
                except Exception:
                    # Diagnostics best‑effort only
                    pass
            raise ValueError("Vault account classification failed (owner/len)")

        # Strict parsing with length check inside decoder (amount @ 64..72 u64 LE)
        base_raw = parse_spl_amount(base_b64)
        quote_raw = parse_spl_amount(quote_b64)

        base_ui = Decimal(base_raw) / (Decimal(10) ** pool.base_decimals)
        quote_ui = Decimal(quote_raw) / (Decimal(10) ** pool.quote_decimals)

        reserves: Dict[str, Decimal | int] = {
            "base": base_ui,
            "quote": quote_ui,
        }
        pool_b64 = resp["value"][0]["data"][0]
        price_kind: Literal["AMM", "CPMM", "CLMM"] = pool.kind
        # CLMM and Meteora DAMM v2 both expose spot price via sqrt-price fields.
        if pool.kind == "CLMM":
            try:
                decoder = pool.state_decoder or parse_clmm_pool_state_b64
                clmm = decoder(pool.pool_id, pool_b64)
                reserves["sqrt_price_x64"] = int(
                    getattr(clmm, "sqrt_price_x64", 0) or 0
                )
            except Exception:
                # Leave sqrt price absent/zero if parsing fails
                pass
        elif pool.program_id == METEORA_DAMM_V2_PROGRAM_DEFAULT:
            try:
                meteora = parse_meteora_pool_state_b64(pool.pool_id, pool_b64)
                reserves["sqrt_price_x64"] = int(
                    getattr(meteora, "sqrt_price_x64_64", 0) or 0
                )
                price_kind = "CLMM"
            except Exception:
                pass
        decimals = {"base": pool.base_decimals, "quote": pool.quote_decimals}

        price, tvl_quote = self._price_mod.compute(price_kind, reserves, decimals)
        volume_quote = self._vol_mod.from_swaps(window_swaps, pool.quote_mint)

        return {
            "pool_id": pool.pool_id,
            "slot": slot,
            "base_reserve": reserves["base"],
            "quote_reserve": reserves["quote"],
            "price": price,
            "tvl_quote": tvl_quote,
            "volume_quote_15s": volume_quote,
        }

    async def tick_with_prefetched(
        self,
        pool: PoolContext,
        window_swaps: List[Dict[str, Any]],
        *,
        current_slot: int | None = None,
        prefetched: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Same as tick(), but use prefetched getMultipleAccounts response."""
        resp = prefetched
        if (
            not isinstance(resp, dict)
            or "value" not in resp
            or not isinstance(resp.get("value"), list)
        ):
            raise ValueError("Invalid prefetched response for getMultipleAccounts")
        vals = resp["value"]
        if len(vals) < 3 or vals[1] is None or vals[2] is None:
            raise ValueError("Missing vault account data for pool")
        slot = int(resp.get("context", {}).get("slot", 0) or 0)

        base_info = vals[1]
        quote_info = vals[2]
        try:
            base_owner = base_info.get("owner")
            quote_owner = quote_info.get("owner")
            owners_ok = is_allowed_vault_owner(base_owner) and is_allowed_vault_owner(
                quote_owner
            )
        except Exception:
            owners_ok = False
        import base64 as _b64

        try:
            base_b64 = base_info["data"][0]
            quote_b64 = quote_info["data"][0]
            base_len = len(_b64.b64decode(base_b64)) if isinstance(base_b64, str) else 0
            quote_len = (
                len(_b64.b64decode(quote_b64)) if isinstance(quote_b64, str) else 0
            )
            lens_ok = base_len >= 165 and quote_len >= 165
        except Exception:
            lens_ok = False
        if not (owners_ok and lens_ok):
            if self._diagnose_vaults:
                try:
                    base_parsed = await self._rpc.call(
                        "getAccountInfo", [pool.base_vault, {"encoding": "jsonParsed"}]
                    )
                    quote_parsed = await self._rpc.call(
                        "getAccountInfo", [pool.quote_vault, {"encoding": "jsonParsed"}]
                    )
                    base_type = None
                    quote_type = None
                    try:
                        base_type = (
                            base_parsed.get("value", {})
                            .get("data", {})
                            .get("parsed", {})
                            .get("type")
                        )
                    except Exception:
                        base_type = None
                    try:
                        quote_type = (
                            quote_parsed.get("value", {})
                            .get("data", {})
                            .get("parsed", {})
                            .get("type")
                        )
                    except Exception:
                        quote_type = None
                    try:
                        self._logger.warning(
                            f"Vault classification failed pool={pool.pool_id} base_owner={base_owner} quote_owner={quote_owner} "
                            f"base_len={base_len} quote_len={quote_len} base_type={base_type} quote_type={quote_type}"
                        )
                    except Exception:
                        pass
                except Exception:
                    pass
            raise ValueError("Vault account classification failed (owner/len)")

        base_raw = parse_spl_amount(base_b64)
        quote_raw = parse_spl_amount(quote_b64)
        base_ui = Decimal(base_raw) / (Decimal(10) ** pool.base_decimals)
        quote_ui = Decimal(quote_raw) / (Decimal(10) ** pool.quote_decimals)
        reserves: Dict[str, Decimal | int] = {"base": base_ui, "quote": quote_ui}
        pool_b64 = resp["value"][0]["data"][0]
        price_kind: Literal["AMM", "CPMM", "CLMM"] = pool.kind
        if pool.kind == "CLMM":
            try:
                decoder = pool.state_decoder or parse_clmm_pool_state_b64
                clmm = decoder(pool.pool_id, pool_b64)
                reserves["sqrt_price_x64"] = int(
                    getattr(clmm, "sqrt_price_x64", 0) or 0
                )
            except Exception:
                pass
        elif pool.program_id == METEORA_DAMM_V2_PROGRAM_DEFAULT:
            try:
                meteora = parse_meteora_pool_state_b64(pool.pool_id, pool_b64)
                reserves["sqrt_price_x64"] = int(
                    getattr(meteora, "sqrt_price_x64_64", 0) or 0
                )
                price_kind = "CLMM"
            except Exception:
                pass
        decimals = {"base": pool.base_decimals, "quote": pool.quote_decimals}
        price, tvl_quote = self._price_mod.compute(price_kind, reserves, decimals)
        volume_quote = self._vol_mod.from_swaps(window_swaps, pool.quote_mint)
        return {
            "pool_id": pool.pool_id,
            "slot": slot,
            "base_reserve": reserves["base"],
            "quote_reserve": reserves["quote"],
            "price": price,
            "tvl_quote": tvl_quote,
            "volume_quote_15s": volume_quote,
        }
