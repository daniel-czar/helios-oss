# helios/validators/pool_validator.py
"""Pool validation against quality criteria including freeze authority and liquidity thresholds."""

from __future__ import annotations

from decimal import Decimal
from typing import List, Tuple

from helios.schemas.pool_discovery import (
    DiscoveredPoolEnhanced,
    PoolValidationStatus,
)
from helios.domain.pool_roles import (
    PoolRoleResolutionError,
    ResolvedTradablePoolRole,
    resolve_tradable_pool_role,
)
from helios.constants import (
    USDC_MINT_ADDRESS,
    USDT_MINT_ADDRESS,
    USD1_MINT_ADDRESS,
    WSOL_MINT_ADDRESS,
    USDC_DECIMALS,
    USD1_DECIMALS,
    SOL_DECIMALS,
    PUMPSWAP_AMM_PROGRAM_DEFAULT,
    RAYDIUM_CLMM_PROGRAM_DEFAULT,
    RAYDIUM_CPMM_PROGRAM_DEFAULT,
    METEORA_DAMM_V2_PROGRAM_DEFAULT,
)


class PoolValidator:
    """Validate discovered pools against quality criteria.

    Fetches base/quote mint metadata, computes UI amounts, and checks:
      - Base token has no freeze authority
      - Initial liquidity threshold depending on quote token
      - Creation fee within tolerance
      - OpenBook market account exists
    """

    QUOTE_TOKENS = {
        # mint: (symbol, decimals)
        WSOL_MINT_ADDRESS: ("SOL", SOL_DECIMALS),
        USDC_MINT_ADDRESS: ("USDC", USDC_DECIMALS),
        USDT_MINT_ADDRESS: ("USDT", 6),  # USDT decimals are 6 on mainnet
        USD1_MINT_ADDRESS: ("USD1", USD1_DECIMALS),
    }
    DIRECT_USD_QUOTE_SYMBOLS = frozenset(("USDC", "USDT", "USD1"))

    def __init__(self, rpc_client, config) -> None:
        self.rpc = rpc_client
        self.config = config
        # Program ids for which certain Raydium‑specific checks do not apply.
        self._pumpswap_program_id: str = getattr(
            config,
            "PUMPSWAP_AMM_PROGRAM",
            PUMPSWAP_AMM_PROGRAM_DEFAULT,
        )
        # Raydium CLMM uses a different init path (no Raydium V4 creation-fee convention
        # and no external OpenBook market). Validation must bypass fee/market checks.
        self._clmm_program_id: str = getattr(
            config,
            "RAYDIUM_CLMM_PROGRAM",
            RAYDIUM_CLMM_PROGRAM_DEFAULT,
        )
        self._cpmm_program_id: str = getattr(
            config,
            "RAYDIUM_CPMM_PROGRAM",
            RAYDIUM_CPMM_PROGRAM_DEFAULT,
        )
        self._meteora_program_id: str = getattr(
            config,
            "METEORA_DAMM_V2_PROGRAM",
            METEORA_DAMM_V2_PROGRAM_DEFAULT,
        )

    async def validate_pool(
        self, pool: DiscoveredPoolEnhanced
    ) -> Tuple[PoolValidationStatus, List[str]]:
        errors: List[str] = []
        resolved_role: ResolvedTradablePoolRole | None = None
        should_enforce_canonical_tradable_shape = bool(
            getattr(self.config, "TOKEN_AGE_USE_RESOLVED_RISK_MINT", False)
            or getattr(self.config, "POOL_ROLE_DUAL_WRITE_ENABLED", False)
        )

        if should_enforce_canonical_tradable_shape:
            try:
                resolved_role = resolve_tradable_pool_role(
                    pool.base_mint,
                    pool.quote_mint,
                    quote_mints=self._get_quote_mints(),
                    is_reference_pool=False,
                    parser_base_mint=pool.base_mint,
                    parser_quote_mint=pool.quote_mint,
                )
            except PoolRoleResolutionError as exc:
                errors.append(str(exc))
                return PoolValidationStatus.INVALID_TRANSACTION, errors

            if not getattr(self.config, "TOKEN_AGE_USE_RESOLVED_RISK_MINT", False):
                resolved_role = None

        await self._enrich_token_metadata(pool)

        if not await self._validate_freeze_authority(pool, resolved_role):
            errors.append("Tradable token has active freeze authority")
            return PoolValidationStatus.INVALID_FREEZE, errors

        if not self._validate_liquidity(pool, resolved_role):
            errors.append(
                "Insufficient initial liquidity: "
                f"{pool.init_base_ui} {pool.base_symbol}, {pool.init_quote_ui} {pool.quote_symbol}"
            )
            return PoolValidationStatus.INVALID_LIQUIDITY, errors

        if not self._validate_fee(pool):
            errors.append(f"Invalid creation fee: {pool.creation_fee} SOL")
            return PoolValidationStatus.INVALID_FEE, errors

        if not await self._validate_market(pool):
            errors.append("Invalid or missing OpenBook market")
            return PoolValidationStatus.INVALID_MARKET, errors

        return PoolValidationStatus.VALID, errors

    def _get_quote_mints(self) -> tuple[str, ...]:
        """Return configured quote mints with a safe default for validator use."""

        configured = tuple(getattr(self.config, "QUOTE_TOKEN_ADDRESSES", ()))
        if configured:
            return configured
        return tuple(self.QUOTE_TOKENS.keys())

    async def _enrich_token_metadata(self, pool: DiscoveredPoolEnhanced) -> None:
        try:
            mints = await self.rpc.get_multiple_accounts(
                [pool.base_mint, pool.quote_mint], encoding="jsonParsed"
            )
            base_data = mints.get("value", [None, None])[0]
            if base_data:
                parsed = base_data["data"]["parsed"]["info"]
                pool.base_decimals = int(parsed.get("decimals", 0))
                pool.base_freeze_authority = parsed.get("freezeAuthority")
                pool.init_base_ui = Decimal(pool.init_base_amount) / Decimal(
                    10**pool.base_decimals
                )

            quote_data = mints.get("value", [None, None])[1]
            if quote_data:
                parsed = quote_data["data"]["parsed"]["info"]
                pool.quote_decimals = int(parsed.get("decimals", 0))
                pool.quote_freeze_authority = parsed.get("freezeAuthority")
                pool.init_quote_ui = Decimal(pool.init_quote_amount) / Decimal(
                    10**pool.quote_decimals
                )

            # Map quote symbol if known
            if pool.quote_mint in self.QUOTE_TOKENS:
                pool.quote_symbol = self.QUOTE_TOKENS[pool.quote_mint][0]
        except Exception as e:
            pool.validation_errors.append(f"Metadata fetch error: {e}")

    async def _validate_freeze_authority(
        self,
        pool: DiscoveredPoolEnhanced,
        role: ResolvedTradablePoolRole | None = None,
    ) -> bool:
        # Only the tradable/risky token must have freeze disabled.
        if role is None:
            return pool.base_freeze_authority is None
        if role.main_token_side == "token1":
            return pool.base_freeze_authority is None
        return pool.quote_freeze_authority is None

    def _validate_liquidity(
        self,
        pool: DiscoveredPoolEnhanced,
        role: ResolvedTradablePoolRole | None = None,
    ) -> bool:
        quote_symbol, quote_ui, base_ui = self._get_liquidity_inputs(pool, role)
        if quote_symbol == "SOL":
            return quote_ui >= getattr(
                self.config, "POOL_MIN_INIT_LIQ_SOL", Decimal("0.5")
            )
        elif quote_symbol in self.DIRECT_USD_QUOTE_SYMBOLS:
            return quote_ui >= getattr(
                self.config, "POOL_MIN_INIT_LIQ_USDC", Decimal("100")
            )
        return quote_ui > 0 and base_ui > 0

    def _get_liquidity_inputs(
        self,
        pool: DiscoveredPoolEnhanced,
        role: ResolvedTradablePoolRole | None,
    ) -> tuple[str | None, Decimal, Decimal]:
        """Return quote-side symbol and UI amounts for liquidity validation."""

        if role is None or role.settlement_side == "token2":
            return pool.quote_symbol, pool.init_quote_ui, pool.init_base_ui

        settlement_symbol = self.QUOTE_TOKENS.get(pool.base_mint, (None, 0))[0]
        return settlement_symbol, pool.init_base_ui, pool.init_quote_ui

    def _validate_fee(self, pool: DiscoveredPoolEnhanced) -> bool:
        # Pump.fun, Raydium CLMM, and Meteora do not follow the Raydium V4
        # creation‑fee convention; skip fee validation to avoid false negatives.
        if pool.program_id in (
            self._pumpswap_program_id,
            self._clmm_program_id,
            self._cpmm_program_id,
            self._meteora_program_id,
        ):
            return True
        expected = getattr(self.config, "POOL_EXPECTED_CREATION_FEE", Decimal("0.7"))
        tolerance = getattr(self.config, "POOL_CREATION_FEE_TOLERANCE", Decimal("0.1"))
        diff = pool.creation_fee - expected
        if diff < 0:
            diff = -diff
        return diff <= tolerance

    async def _validate_market(self, pool: DiscoveredPoolEnhanced) -> bool:
        # Pump.fun, Raydium CLMM/CPMM, and Meteora pools do not have an external
        # OpenBook market; accept.
        if pool.program_id in (
            self._pumpswap_program_id,
            self._clmm_program_id,
            self._cpmm_program_id,
            self._meteora_program_id,
        ):
            return True
        try:
            result = await self.rpc.call(
                "getAccountInfo", [pool.market_id, {"encoding": "base64"}]
            )
            return bool(result and result.get("value"))
        except Exception:
            return False
