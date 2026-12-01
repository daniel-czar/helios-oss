# helios/trading/price_oracle.py
"""
Price Oracle for SOL/USD conversions using multi-protocol on-chain oracle.
"""

import asyncio
import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal, Protocol

from helios.config import AppConfig
from helios.constants import LAMPORTS_PER_SOL, ORACLE_COMMITTEE_POOLS
from helios.pricing.sol_usd_committee import (
    OracleResult,
    SolUsdCommitteeSnapshot,
    compute_sol_usd_oracle,
)


class CommitteeSnapshotReader(Protocol):
    """Minimal DB-backed snapshot reader contract."""

    async def get_latest_oracle_committee_snapshots(
        self,
        pool_addresses: tuple[str, ...],
    ) -> list[SolUsdCommitteeSnapshot]:
        """Return the latest persisted committee snapshots."""


@dataclass(frozen=True)
class SolUsdQuote:
    """Structured SOL/USD quote plus freshness metadata."""

    price: Decimal
    timestamp: datetime
    confidence: str | None
    pools_used: tuple[str, ...]
    source: Literal["in_memory_canary", "db_committee_snapshots"]
    source_age_seconds: float
    cache_age_seconds: float | None


@dataclass(frozen=True)
class _SharedQuoteState:
    """Cached DB-backed shared quote state."""

    price: Decimal
    timestamp: datetime
    freshness_anchor_timestamp: datetime
    confidence: str | None
    pools_used: tuple[str, ...]


class PriceOracle:
    """Provides SOL/USD price conversions using multi-protocol on-chain oracle.

    This class receives SOL/USD prices from the RPC pipeline's MultiPoolOracleStage,
    which aggregates data from a five-pool committee (Raydium V4, Raydium CLMM,
    Meteora DAMM v2 and Orca Whirlpool SOL/USDC pools, plus a Raydium CLMM
    WSOL/USD1 pool). The price is stored in-memory (canary) and
    updated every 15 seconds.

    For trading decisions, returns None when price is unavailable to force explicit
    handling. For non-critical operations (fee calculations, display), falls back
    to a configurable constant when the canary is stale.
    """

    def __init__(
        self,
        config: AppConfig,
        metrics=None,
        logger=None,
        committee_snapshot_reader: CommitteeSnapshotReader | None = None,
    ) -> None:
        """Initialize the PriceOracle.

        Args:
            config: Application configuration
            metrics: Optional metrics collector
            logger: Optional logger instance
            committee_snapshot_reader: Optional DB-backed reader for shared
                committee snapshots. Trading should pass this; pipeline should not.
        """
        self.config = config
        self.metrics = metrics  # optional
        self.logger = logger or logging.getLogger(__name__)
        self._committee_snapshot_reader = committee_snapshot_reader

        # Canary (in-memory) — thread-safe fields
        self._canary_lock = threading.Lock()
        self._sol_price_canary: Decimal | None = None
        self._canary_timestamp: datetime | None = None
        self._canary_confidence: str | None = None
        self._canary_pools_used: list[str] | None = None
        self._canary_ttl = int(getattr(self.config, "SOL_USD_CANARY_TTL_SECONDS", 300))
        self._shared_refresh_interval_seconds = max(
            0,
            int(
                getattr(
                    self.config,
                    "SOL_USD_SHARED_ORACLE_CACHE_REFRESH_SECONDS",
                    30,
                )
            ),
        )
        self._shared_source_freshness_seconds = max(
            0,
            int(getattr(self.config, "ORACLE_POOL_FRESHNESS_SECONDS", 60)),
        )
        self._shared_max_outlier_dev = Decimal(
            str(getattr(self.config, "MAX_ORACLE_OUTLIER_DEVIATION", 0.025))
        )
        self._shared_max_pair_dev = Decimal(
            str(getattr(self.config, "MAX_ORACLE_POOL_DEVIATION", 0.04))
        )
        self._committee_pool_addresses = tuple(
            str(address) for address in ORACLE_COMMITTEE_POOLS
        )
        self._shared_quote_state: _SharedQuoteState | None = None
        self._shared_quote_cached_monotonic: float | None = None
        self._shared_last_refresh_attempt_monotonic: float | None = None
        self._shared_refresh_lock: asyncio.Lock | None = None

    def _warn_best_effort(self, message: str) -> None:
        """Emit a warning without letting logger failures affect control flow."""
        try:
            self.logger.warning(message)
        except Exception:
            pass

    def _debug_best_effort(self, message: str, *args: object) -> None:
        """Emit a debug log without risking control-flow changes."""
        try:
            self.logger.debug(message, *args)
        except Exception:
            pass

    def _record_unavailable_metric(self) -> None:
        """Increment the shared unavailable metric when present."""
        try:
            if self.metrics and hasattr(self.metrics, "c_sol_usd_unavailable_total"):
                self.metrics.c_sol_usd_unavailable_total.inc()
        except Exception:
            pass

    def _shared_lock(self) -> asyncio.Lock:
        """Create the shared refresh lock lazily."""
        if self._shared_refresh_lock is None:
            self._shared_refresh_lock = asyncio.Lock()
        return self._shared_refresh_lock

    def _build_canary_quote(self) -> SolUsdQuote | None:
        """Return a structured quote from the in-memory canary when fresh."""
        canary = self.get_canary_with_confidence()
        if canary is None:
            return None
        price, timestamp, confidence, pools_used = canary
        now = datetime.now(timezone.utc)
        return SolUsdQuote(
            price=price,
            timestamp=timestamp,
            confidence=confidence,
            pools_used=tuple(pools_used or ()),
            source="in_memory_canary",
            source_age_seconds=max(0.0, (now - timestamp).total_seconds()),
            cache_age_seconds=None,
        )

    def _build_shared_quote(
        self,
        state: _SharedQuoteState,
        *,
        now: datetime,
    ) -> SolUsdQuote:
        """Build a structured quote from cached shared DB state."""
        cache_age_seconds: float | None = None
        if self._shared_quote_cached_monotonic is not None:
            cache_age_seconds = max(
                0.0, time.monotonic() - self._shared_quote_cached_monotonic
            )
        return SolUsdQuote(
            price=state.price,
            timestamp=state.timestamp,
            confidence=state.confidence,
            pools_used=state.pools_used,
            source="db_committee_snapshots",
            source_age_seconds=max(
                0.0, (now - state.freshness_anchor_timestamp).total_seconds()
            ),
            cache_age_seconds=cache_age_seconds,
        )

    def _is_shared_quote_fresh(
        self,
        state: _SharedQuoteState,
        *,
        now: datetime,
    ) -> bool:
        """Return whether the cached shared quote is still source-fresh."""
        age_seconds = (now - state.freshness_anchor_timestamp).total_seconds()
        return age_seconds <= self._shared_source_freshness_seconds

    def _should_reuse_cached_shared_quote(
        self,
        *,
        now: datetime,
    ) -> bool:
        """Return whether local refresh TTL still permits cache reuse."""
        if (
            self._shared_quote_state is None
            or self._shared_quote_cached_monotonic is None
        ):
            return False
        if not self._is_shared_quote_fresh(self._shared_quote_state, now=now):
            return False
        return (
            time.monotonic() - self._shared_quote_cached_monotonic
            <= self._shared_refresh_interval_seconds
        )

    def _should_attempt_shared_refresh(self) -> bool:
        """Return whether the local refresh cadence permits a DB refresh."""
        if self._shared_last_refresh_attempt_monotonic is None:
            return True
        return (
            time.monotonic() - self._shared_last_refresh_attempt_monotonic
            >= self._shared_refresh_interval_seconds
        )

    async def _refresh_shared_quote(self) -> _SharedQuoteState | None:
        """Read committee snapshots from the shared DB source and recompute locally."""
        if self._committee_snapshot_reader is None:
            return None
        snapshots = (
            await self._committee_snapshot_reader.get_latest_oracle_committee_snapshots(
                self._committee_pool_addresses
            )
        )
        cycle_ts = datetime.now(timezone.utc)
        result: OracleResult = compute_sol_usd_oracle(
            snapshots,
            cycle_ts,
            freshness_seconds=self._shared_source_freshness_seconds,
            max_outlier_dev=self._shared_max_outlier_dev,
            max_pair_dev=self._shared_max_pair_dev,
        )
        if result.price is None:
            return None
        freshness_anchor_timestamp = (
            result.freshness_anchor_timestamp or result.timestamp
        )
        return _SharedQuoteState(
            price=result.price,
            timestamp=result.timestamp,
            freshness_anchor_timestamp=freshness_anchor_timestamp,
            confidence=result.confidence,
            pools_used=tuple(result.pools_used),
        )

    # --------------------- Canary API ---------------------
    def update_canary(
        self,
        price: Decimal,
        timestamp: datetime,
        *,
        confidence: str | None = None,
        pools_used: list[str] | None = None,
    ) -> None:
        """Thread-safe canary update from orchestrator."""
        try:
            if not isinstance(price, Decimal):
                price = Decimal(str(price))
        except Exception:
            price = None  # type: ignore
        if price is None:
            return
        with self._canary_lock:
            self._sol_price_canary = price
            # Ensure tz-aware
            if isinstance(timestamp, datetime) and timestamp.tzinfo is None:
                timestamp = timestamp.replace(tzinfo=timezone.utc)
            self._canary_timestamp = timestamp
            self._canary_confidence = confidence
            self._canary_pools_used = (
                list(pools_used) if pools_used is not None else None
            )
            try:
                self.logger.debug(f"Canary updated: ${price} at {timestamp}")
            except Exception:
                pass

    def get_canary(self) -> tuple[Decimal, datetime] | None:
        """Return (price, timestamp) if canary is fresh; else None."""
        with self._canary_lock:
            price = self._sol_price_canary
            ts = self._canary_timestamp
        if not price or not ts:
            return None
        age = (datetime.now(timezone.utc) - ts).total_seconds()
        if age > max(0, self._canary_ttl):
            return None
        return (price, ts)

    def get_canary_with_confidence(
        self,
    ) -> tuple[Decimal, datetime, str | None, list[str] | None] | None:
        """Return (price, timestamp, confidence, pools_used) if canary is fresh; else None."""
        with self._canary_lock:
            price = self._sol_price_canary
            ts = self._canary_timestamp
            conf = self._canary_confidence
        if not price or not ts:
            return None
        age = (datetime.now(timezone.utc) - ts).total_seconds()
        if age > max(0, self._canary_ttl):
            return None
        return (price, ts, conf, self._canary_pools_used)

    async def get_best_effort_sol_usd_quote(self) -> SolUsdQuote | None:
        """Return a structured best-effort quote with source freshness metadata."""
        if self._committee_snapshot_reader is None:
            quote = self._build_canary_quote()
            if quote is None:
                self._record_unavailable_metric()
            return quote

        now = datetime.now(timezone.utc)
        if (
            self._shared_quote_state is not None
            and self._should_reuse_cached_shared_quote(now=now)
        ):
            return self._build_shared_quote(self._shared_quote_state, now=now)
        if not self._should_attempt_shared_refresh():
            if self._shared_quote_state is not None and self._is_shared_quote_fresh(
                self._shared_quote_state, now=now
            ):
                return self._build_shared_quote(self._shared_quote_state, now=now)
            self._record_unavailable_metric()
            return None

        async with self._shared_lock():
            now = datetime.now(timezone.utc)
            if (
                self._shared_quote_state is not None
                and self._should_reuse_cached_shared_quote(now=now)
            ):
                return self._build_shared_quote(self._shared_quote_state, now=now)
            if not self._should_attempt_shared_refresh():
                if (
                    self._shared_quote_state is not None
                    and self._is_shared_quote_fresh(self._shared_quote_state, now=now)
                ):
                    return self._build_shared_quote(self._shared_quote_state, now=now)
                self._record_unavailable_metric()
                return None

            refresh_failed = False
            try:
                self._shared_last_refresh_attempt_monotonic = time.monotonic()
                refreshed_state = await self._refresh_shared_quote()
            except Exception as exc:
                refresh_failed = True
                self._warn_best_effort(
                    f"Shared SOL/USD oracle refresh failed; attempting cached reuse ({exc})"
                )
                refreshed_state = None

            if refreshed_state is not None:
                self._shared_quote_state = refreshed_state
                self._shared_quote_cached_monotonic = time.monotonic()
                now = datetime.now(timezone.utc)
                return self._build_shared_quote(refreshed_state, now=now)

            now = datetime.now(timezone.utc)
            if (
                refresh_failed
                and self._shared_quote_state is not None
                and self._is_shared_quote_fresh(self._shared_quote_state, now=now)
            ):
                return self._build_shared_quote(self._shared_quote_state, now=now)

            self._shared_quote_state = None
            self._shared_quote_cached_monotonic = None

        self._record_unavailable_metric()
        return None

    async def get_best_effort_sol_usd(self) -> Decimal | None:
        """
        Best-effort SOL/USD for trading decisions.

        Uses the in-memory canary maintained by the RPC pipeline (multi-pool
        on-chain oracle). Returns None when the canary is unavailable or stale;
        there are no degraded fallbacks in this path unless validation harness
        mode is explicitly enabled.
        """
        quote = await self.get_best_effort_sol_usd_quote()
        if quote is not None:
            return quote.price
        if getattr(self.config, "VALIDATION_HARNESS_MODE", False):
            try:
                fallback = Decimal(str(self.config.SOL_USD_FALLBACK_DISPLAY))
            except Exception:
                return None
            self._warn_best_effort(
                "SOL/USD canary unavailable in validation harness mode; "
                f"using fallback ${fallback}"
            )
            return fallback
        return None

    async def get_sol_usd_display(self) -> Decimal:
        """Display-only SOL/USD price (may fall back to constant)."""
        val = await self.get_best_effort_sol_usd()
        if val is not None:
            return val
        try:
            return Decimal(str(self.config.SOL_USD_FALLBACK_DISPLAY))
        except Exception:
            return Decimal("0")

    async def lamports_to_usd(self, lamports: int) -> Decimal:
        """Convert lamports to USD using multi-protocol oracle.

        Uses canary price if fresh; falls back to SOL_USD_FALLBACK_DISPLAY
        when unavailable. Callers are fee USD and live WSOL-leg volume.

        Args:
            lamports: The amount in lamports.

        Returns:
            The equivalent value in USD as a Decimal.
        """
        if lamports < 0:
            self._warn_best_effort(
                f"lamports_to_usd called with negative value: {lamports}"
            )
            return Decimal("0")

        sol_amount = Decimal(lamports) / Decimal(LAMPORTS_PER_SOL)

        sol_price = await self.get_best_effort_sol_usd()
        if sol_price is None:
            sol_price = Decimal(str(self.config.SOL_USD_FALLBACK_DISPLAY))
            self._warn_best_effort(
                f"SOL price unavailable for lamports_to_usd; using fallback ${sol_price}"
            )

        return sol_amount * sol_price

    async def close(self):
        """Release resources (no-op after CoinGecko removal)."""
        pass  # No HTTP client to close
