# helios/pricing/price_resolver.py
"""Unified token USD price resolution from pool_timeseries snapshots with freshness enforcement."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, Optional
import logging

from helios.constants import WS1_DIRECT_USD_MINT_ADDRESSES, WSOL_MINT_ADDRESS
from helios.database.trading import TradingDataAccess

logger = logging.getLogger(__name__)


class PriceResolver:
    """Resolve token USD prices from pool_timeseries snapshots in a consistent way.

    This service provides a unified, type-safe path to derive USD prices for a
    token given its pool. It enforces freshness TTL, applies strict allowlists
    for supported quote mints (direct USD, WSOL), and returns structured results.

    Notes:
    - Only WS1 direct-USD mints (currently USDC/USD1) and WSOL quotes are
      supported. Others return None by design.
    - Decimals persistence for mints is a prerequisite elsewhere in the system.
    - For WSOL conversions, SOL/USD must be supplied by PriceOracle.
    """

    def __init__(self, trading: TradingDataAccess, oracle: Any, config: Any) -> None:
        """Initialize resolver with minimal dependencies.

        Args:
            trading: TradingDataAccess exposing async get_latest_pool_snapshot_with_tokens(pool_address).
            oracle: PriceOracle-like object exposing async get_best_effort_sol_usd().
            config: AppConfig with freshness threshold values.
        """
        self.trading = trading
        self.oracle = oracle
        self.config = config

    @staticmethod
    def calculate_usd_metrics(
        snapshot: Dict[str, Any], sol_price: Optional[Decimal]
    ) -> Dict[str, Optional[Decimal]]:
        """Pure calculation shared across layers (orientation-agnostic for liquidity).

        Args:
            snapshot: A dict with at least keys: 'tvl_quote' (Decimal|None) and
                'quote_mint' (str). `quote_mint` may come from the legacy raw
                token2 path or the phase-1 resolved settlement-side path.
            sol_price: The SOL/USD price as Decimal, or None if unavailable.

        Returns:
            Dict with key 'liquidity_usd' (Decimal or None). Additional keys may
            be added in the future, but the orchestrator only consumes 'liquidity_usd'.
        """
        tvl_quote = snapshot.get("tvl_quote")
        quote_mint = snapshot.get("quote_mint")

        liq_usd: Optional[Decimal] = None
        try:
            if quote_mint in WS1_DIRECT_USD_MINT_ADDRESSES and isinstance(
                tvl_quote, Decimal
            ):
                liq_usd = tvl_quote
            elif quote_mint == WSOL_MINT_ADDRESS and isinstance(tvl_quote, Decimal):
                if isinstance(sol_price, Decimal):
                    liq_usd = tvl_quote * sol_price
                else:
                    liq_usd = None
            else:
                liq_usd = None
        except Exception:
            liq_usd = None

        return {"liquidity_usd": liq_usd}

    async def get_token_price_usd(
        self,
        pool_address: str,
        token_mint: str,
        freshness_ttl_seconds: Optional[int] = None,
    ) -> Optional[Dict[str, Any]]:
        """Return structured token USD price if fresh and supported; otherwise None.

        `freshness_ttl_seconds` overrides the config-derived TTL when provided.
        Negative values explicitly bypass freshness enforcement for narrow
        validation/operator flows.

        Returns on success:
            {
              'price_usd': Decimal,
              'timestamp': datetime,
              'age_seconds': int,
              'quote_mint': str,
              'orientation': 't1_vs_t2' | 't2_vs_t1',
              'source': 'pool_timeseries'
            }
        """
        try:
            snap = await self.trading.get_latest_pool_snapshot_with_tokens(pool_address)
        except Exception as e:
            try:
                logger.error(f"resolver DB error for {pool_address}: {e}")
            except Exception:
                pass
            return None
        if not snap:
            return None

        ts = snap.get("timestamp")
        if not isinstance(ts, datetime):
            return None
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        now = datetime.now(timezone.utc)
        skip_freshness_check = (
            freshness_ttl_seconds is not None and freshness_ttl_seconds < 0
        )
        ttl: int | None = None
        if not skip_freshness_check:
            if freshness_ttl_seconds is not None:
                ttl = freshness_ttl_seconds
            else:
                try:
                    ttl = int(
                        getattr(
                            self.config,
                            "SOL_QUOTE_FRESHNESS_THRESHOLD",
                            getattr(
                                self.config,
                                "LIQUIDITY_FRESHNESS_THRESHOLD_SECONDS",
                                60,
                            ),
                        )
                    )
                except Exception:
                    ttl = 60
        age = (now - ts).total_seconds()
        if not skip_freshness_check and ttl is not None and age > max(0, ttl):
            try:
                logger.debug(
                    f"resolver stale snapshot age_s={int(age)} ttl={ttl} pool={pool_address}"
                )
            except Exception:
                pass
            return None

        t1 = snap.get("token1_address")
        t2 = snap.get("token2_address")
        p12 = snap.get("token1_price_vs_token2")  # token2 per token1
        p21 = snap.get("token2_price_vs_token1")  # token1 per token2

        # Determine orientation and quote mint under AMM convention (token2 as quote)
        orientation: Optional[str] = None
        quote_mint: Optional[str] = None
        price_vs_quote: Optional[Decimal] = None

        try:
            if token_mint and t1 == token_mint:
                orientation = "t1_vs_t2"
                quote_mint = t2
                price_vs_quote = p12 if isinstance(p12, Decimal) else None
            elif token_mint and t2 == token_mint:
                orientation = "t2_vs_t1"
                quote_mint = t1
                price_vs_quote = p21 if isinstance(p21, Decimal) else None
            else:
                return None
        except Exception:
            return None

        # Quote handling
        if quote_mint in WS1_DIRECT_USD_MINT_ADDRESSES and price_vs_quote is not None:
            price_usd = price_vs_quote
        elif quote_mint == WSOL_MINT_ADDRESS and price_vs_quote is not None:
            sol_price = await self.oracle.get_best_effort_sol_usd()
            if sol_price is None:
                return None
            price_usd = price_vs_quote * sol_price
        else:
            return None

        return {
            "price_usd": price_usd,
            "timestamp": ts,
            "age_seconds": int(age),
            "quote_mint": quote_mint,
            "orientation": orientation,
            "source": "pool_timeseries",
        }
