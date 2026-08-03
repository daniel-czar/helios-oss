# helios/trading/engine.py
import logging
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from typing import Optional, TYPE_CHECKING
from dataclasses import dataclass

from helios.config import AppConfig
from helios.constants import (
    POSITION_COOLDOWN_MINUTES,
    POSITION_STATUS_EXIT_AMBIGUOUS,
)
from helios.database.trading import TradingDataAccess
from helios.database.exceptions import QueryError
from helios.trading.bankroll import BankrollManager
from helios.trading.live_buy_capital import (
    LiveBuyCapitalProvider,
    LiveBuyCapitalSnapshot,
    build_ledger_live_buy_capital_snapshot,
    build_unavailable_live_buy_capital_snapshot,
)
from helios.trading.schemas.prediction_signal import PredictionSignal
from helios.utils.frontier_runtime_contract import get_frontier_runtime_family_policy

if TYPE_CHECKING:
    from helios.trading.metrics import TradingMetricsManager


@dataclass
class BuyDecision:
    """Represents a trading decision with detailed reasoning."""

    should_buy: bool
    reason: str
    trade_size_usd: Decimal


class DecisionAndRiskEngine:
    """Engine for making trading decisions based on ML signals and risk parameters.

    This class encapsulates the core business logic for approving or rejecting
    a trade. It performs a series of checks against a prediction signal, including:
    - Bankroll and capital availability (respecting reserves).
    - Conformal live-entry eligibility checks.
    - Pool trading cooldowns to prevent re-trading the same asset too quickly.
    - Liquidity freshness and minimum liquidity thresholds.
    """

    def __init__(
        self,
        db_handler: TradingDataAccess,
        bankroll_manager: BankrollManager,
        config: AppConfig,
        metrics: "TradingMetricsManager | None" = None,
        live_buy_capital_provider: LiveBuyCapitalProvider | None = None,
    ):
        """Initialize the decision engine.

        Args:
            db_handler: Database handler for liquidity checks.
            bankroll_manager: Manager for capital checks and sizing.
            config: The application configuration object.
        """
        self.db = db_handler
        self.bankroll = bankroll_manager
        self.config = config
        self.metrics = metrics
        self.live_buy_capital_provider = live_buy_capital_provider
        self.logger = logging.getLogger(self.__class__.__name__)
        self.entry_liquidity_floor_usd = self._load_entry_liquidity_floor()

    def _log_best_effort(
        self, method_name: str, message: object, *args: object, **kwargs: object
    ) -> None:
        """Keep observability failures from changing trading decisions."""
        log_method = getattr(self.logger, method_name)
        try:
            log_method(message, *args, **kwargs)
        except Exception:
            pass

    def _load_entry_liquidity_floor(self) -> Decimal:
        """Return the configured ex-ante liquidity floor for live entry eligibility."""
        raw_floor = getattr(
            self.config,
            "ENTRY_ELIGIBILITY_MIN_LIQUIDITY_USD",
            Decimal("5000.0"),
        )
        floor = self._parse_finite_decimal(raw_floor)
        if floor is None:
            self._log_best_effort(
                "warning",
                "Invalid ENTRY_ELIGIBILITY_MIN_LIQUIDITY_USD=%r; defaulting to 5000.0",
                raw_floor,
            )
            return Decimal("5000.0")
        return floor

    def _liquidity_freshness_threshold_seconds(self) -> int:
        """Return the runtime-specific liquidity freshness threshold for BUY entry."""

        return get_frontier_runtime_family_policy(
            self.config
        ).entry_liquidity_freshness_threshold_seconds

    @staticmethod
    def _parse_finite_decimal(raw_value: object) -> Decimal | None:
        """Parse a Decimal-like value and reject non-finite sentinels."""
        try:
            value = Decimal(str(raw_value))
        except Exception:
            return None
        if not value.is_finite():
            return None
        return value

    @staticmethod
    def _parse_entry_liquidity_usd(prediction: PredictionSignal) -> Optional[Decimal]:
        """Parse the frozen ex-ante entry liquidity field from the prediction payload."""
        raw_value = prediction.get("entry_liquidity_usd")
        if raw_value is None:
            return None
        return DecisionAndRiskEngine._parse_finite_decimal(raw_value)

    @staticmethod
    def _is_exact_singleton_buy_prediction_set(raw_value: object) -> bool:
        """Return True only for the live-entry singleton `[1]` contract."""

        return (
            isinstance(raw_value, list)
            and len(raw_value) == 1
            and type(raw_value[0]) is int
            and raw_value[0] == 1
        )

    @staticmethod
    def _prediction_set_reject_reason(raw_value: object) -> str:
        """Classify malformed prediction-set payloads for existing reject reasons."""

        if raw_value == [] or raw_value == [0]:
            return "prediction_set_reject"
        return "prediction_set_ambiguous"

    def _live_buy_capital_source(self) -> str:
        """Return the active BUY-capital source mode."""
        return str(getattr(self.config, "LIVE_BUY_CAPITAL_SOURCE", "ledger")).lower()

    async def _get_buy_capital_snapshot(self) -> LiveBuyCapitalSnapshot:
        """Return the active BUY-capital snapshot for this decision."""
        reserve_policy_usd = self.config.MIN_RESERVE_CAPITAL_USD
        if self._live_buy_capital_source() == "wallet_reconciled":
            if self.live_buy_capital_provider is None:
                self._log_best_effort(
                    "warning",
                    "LIVE_BUY_CAPITAL_SOURCE=wallet_reconciled but no live-buy capital provider is wired",
                )
                return build_unavailable_live_buy_capital_snapshot(
                    capital_source="wallet_reconciled",
                    reserve_policy_usd=reserve_policy_usd,
                    degraded_reason="capital_snapshot_unavailable",
                )
            return await self.live_buy_capital_provider.get_wallet_reconciled_snapshot()

        available_capital = await self.bankroll.get_available_capital()
        return build_ledger_live_buy_capital_snapshot(
            ledger_bankroll_usd=available_capital,
            reserve_policy_usd=reserve_policy_usd,
        )

    async def _record_entry_liquidity_gate_skip(
        self,
        *,
        prediction: PredictionSignal,
    ) -> None:
        """Record the low-liquidity confident-buy cohort via existing metrics."""
        if self.metrics is None:
            return
        quote = str(prediction.get("quote_mint") or "UNKNOWN")
        try:
            await self.metrics.increment_low_liquidity_confident_buy_candidates()
            await self.metrics.increment_entry_liquidity_gate_skips()
            await self.metrics.increment_trade_skip(
                side="BUY",
                quote=quote,
                reason="entry_liquidity_below_floor",
            )
        except Exception:
            self._log_best_effort(
                "exception",
                "Failed to record entry liquidity gate metrics for %s",
                prediction.get("pool_address"),
            )

    async def should_buy(self, prediction: PredictionSignal) -> BuyDecision:
        """Determine if a trade should be executed based on an ML signal and risk parameters.

        This method runs through a series of validation checks. If any check fails,
        it returns a decision to not buy with a corresponding reason. If all checks
        pass, it calculates the appropriate trade size and returns an approval.

        Args:
            prediction: A dictionary containing the prediction details from the
                `predictions_outbox` table.

        Returns:
            A `BuyDecision` dataclass instance containing the outcome and reasoning.
        """
        pool_address = prediction.get("pool_address")
        if not pool_address:
            # Critical data integrity issue - should never happen
            self._log_best_effort(
                "error", f"CRITICAL: Prediction missing pool_address: {prediction}"
            )
            return BuyDecision(
                should_buy=False,
                reason="data_integrity_error",
                trade_size_usd=Decimal(0),
            )
        self._log_best_effort(
            "debug", f"Evaluating should_buy for pool {pool_address}."
        )

        snapshot = await self._get_buy_capital_snapshot()
        capital_source = snapshot.capital_source
        available_capital = (
            snapshot.ledger_bankroll_usd
            if capital_source == "ledger"
            else snapshot.wallet_spendable_capital_usd
        )
        usable_capital = snapshot.deployable_capital_usd

        if capital_source == "wallet_reconciled" and (
            snapshot.is_degraded or usable_capital is None or available_capital is None
        ):
            self._log_best_effort(
                "warning",
                "REJECTED %s: wallet-reconciled capital snapshot unavailable (%s)",
                pool_address,
                snapshot.degraded_reason or "unknown",
            )
            return BuyDecision(
                should_buy=False,
                reason="capital_snapshot_unavailable",
                trade_size_usd=Decimal(0),
            )

        if available_capital is None or usable_capital is None:
            self._log_best_effort(
                "warning",
                "REJECTED %s: live BUY capital snapshot unavailable for source %s",
                pool_address,
                capital_source,
            )
            return BuyDecision(
                should_buy=False,
                reason="capital_snapshot_unavailable",
                trade_size_usd=Decimal(0),
            )

        # Check 1: Are we at or below the minimum reserve?
        if available_capital <= self.config.MIN_RESERVE_CAPITAL_USD:
            self._log_best_effort(
                "warning",
                f"REJECTED {pool_address}: At or below minimum reserve capital. "
                f"Available: ${available_capital:.2f}, Reserve: ${self.config.MIN_RESERVE_CAPITAL_USD:.2f}",
            )
            return BuyDecision(
                should_buy=False,
                reason="below_reserve_capital",
                trade_size_usd=Decimal(0),
            )

        # Check 2: Do we have enough usable capital for minimum trade?
        # This prevents approving trades that would size below MIN_TRADE_SIZE_USD
        if usable_capital < self.config.MIN_TRADE_SIZE_USD:
            self._log_best_effort(
                "info",
                f"REJECTED {pool_address}: Insufficient usable capital for minimum trade. "
                f"Usable: ${usable_capital:.2f} (Available: ${available_capital:.2f} - "
                f"Reserve: ${self.config.MIN_RESERVE_CAPITAL_USD:.2f}), "
                f"Minimum trade: ${self.config.MIN_TRADE_SIZE_USD:.2f}",
            )
            return BuyDecision(
                should_buy=False,
                reason="insufficient_bankroll",
                trade_size_usd=Decimal(0),
            )

        # Check 3a: Prediction-set buy gate
        raw_prediction_set = prediction.get("buy_prediction_set", [])
        if not self._is_exact_singleton_buy_prediction_set(raw_prediction_set):
            reason = self._prediction_set_reject_reason(raw_prediction_set)
            self._log_best_effort(
                "info",
                f"REJECTED {pool_address}: Prediction-set buy gate failed. "
                f"Prediction set: {raw_prediction_set!r}, Reason: {reason}",
            )
            return BuyDecision(
                should_buy=False, reason=reason, trade_size_usd=Decimal(0)
            )

        # Observability-only: keep the underlying buy probability for logs, but
        # do not use it as an extra live-entry gate on top of the prediction-set rule.
        raw_buy_probability = prediction.get("buy_probability")
        buy_probability_display = (
            raw_buy_probability if raw_buy_probability is not None else "n/a"
        )
        if raw_buy_probability is not None:
            self._log_best_effort(
                "debug",
                "Prediction-set buy gate passed for %s with buy_probability=%s",
                pool_address,
                raw_buy_probability,
            )

        # Check 3b: Ex-ante live-entry liquidity eligibility contract
        entry_liquidity_usd = self._parse_entry_liquidity_usd(prediction)
        if entry_liquidity_usd is None:
            self._log_best_effort(
                "warning",
                "REJECTED %s: Missing ex-ante entry liquidity for live-entry contract. "
                "Floor: $%.2f",
                pool_address,
                self.entry_liquidity_floor_usd,
            )
            if self.metrics is not None:
                quote = str(prediction.get("quote_mint") or "UNKNOWN")
                try:
                    await self.metrics.increment_trade_skip(
                        side="BUY",
                        quote=quote,
                        reason="entry_liquidity_contract_missing",
                    )
                except Exception:
                    self._log_best_effort(
                        "exception",
                        "Failed to record missing entry liquidity contract metric for %s",
                        pool_address,
                    )
            return BuyDecision(
                should_buy=False,
                reason="entry_liquidity_contract_missing",
                trade_size_usd=Decimal(0),
            )

        if entry_liquidity_usd < self.entry_liquidity_floor_usd:
            self._log_best_effort(
                "info",
                "REJECTED %s: Ex-ante entry liquidity below live-entry floor. "
                "Entry liquidity: $%.2f, Floor: $%.2f",
                pool_address,
                entry_liquidity_usd,
                self.entry_liquidity_floor_usd,
            )
            await self._record_entry_liquidity_gate_skip(prediction=prediction)
            return BuyDecision(
                should_buy=False,
                reason="entry_liquidity_below_floor",
                trade_size_usd=Decimal(0),
            )

        # Check 4: Cooldown check
        if await self._is_cooldown_active(pool_address):
            self._log_best_effort(
                "debug", f"REJECTED {pool_address}: Still on cooldown."
            )
            return BuyDecision(
                should_buy=False, reason="on_cooldown", trade_size_usd=Decimal(0)
            )

        # Check 5: Liquidity freshness check
        try:
            liquidity_result = await self.db.get_latest_liquidity_with_timestamp(
                pool_address
            )
            if liquidity_result:
                current_time = datetime.now(timezone.utc)
                ts = liquidity_result.get("timestamp")
                # Normalize timestamp to tz-aware UTC
                if isinstance(ts, (int, float)):
                    ts_norm = datetime.fromtimestamp(ts, tz=timezone.utc)
                elif isinstance(ts, datetime):
                    ts_norm = (
                        ts if ts.tzinfo is not None else ts.replace(tzinfo=timezone.utc)
                    )
                else:
                    self._log_best_effort(
                        "warning",
                        f"Unrecognized liquidity timestamp type {type(ts)} for pool {pool_address}; rejecting as stale",
                    )
                    return BuyDecision(
                        should_buy=False,
                        reason="stale_liquidity_data",
                        trade_size_usd=Decimal(0),
                    )

                data_age_seconds = (current_time - ts_norm).total_seconds()

                # Bypass freshness check in validation mode
                if not getattr(self.config, "SKIP_LIQUIDITY_FRESHNESS_CHECK", False):
                    liquidity_freshness_threshold = (
                        self._liquidity_freshness_threshold_seconds()
                    )
                    if data_age_seconds > liquidity_freshness_threshold:
                        self._log_best_effort(
                            "warning",
                            f"REJECTED {pool_address}: Stale liquidity data. "
                            f"Age: {data_age_seconds:.1f}s, Threshold: {liquidity_freshness_threshold}s",
                        )
                        # Note: metrics.increment_stale_liquidity_rejections() would go here if metrics was available
                        return BuyDecision(
                            should_buy=False,
                            reason="stale_liquidity_data",
                            trade_size_usd=Decimal(0),
                        )

                liquidity_usd = Decimal(str(liquidity_result["liquidity_usd"]))
            else:
                self._log_best_effort(
                    "warning", f"REJECTED {pool_address}: No liquidity data available."
                )
                return BuyDecision(
                    should_buy=False,
                    reason="no_liquidity_data",
                    trade_size_usd=Decimal(0),
                )
        except QueryError as e:
            self._log_best_effort(
                "error", f"Could not check liquidity for {pool_address}: {e}"
            )
            return BuyDecision(
                should_buy=False,
                reason="liquidity_check_error",
                trade_size_usd=Decimal(0),
            )

        # Check 6: Minimum liquidity threshold
        if liquidity_usd < self.config.MIN_LIQ_USD:
            self._log_best_effort(
                "info",
                f"REJECTED {pool_address}: Insufficient liquidity. "
                f"Have: ${liquidity_usd:.2f}, Need: ${self.config.MIN_LIQ_USD:.2f}",
            )
            return BuyDecision(
                should_buy=False,
                reason="insufficient_liquidity",
                trade_size_usd=Decimal(0),
            )

        # All checks passed - calculate trade size
        trade_size = await self.size_trade(snapshot)

        # Final validation: ensure calculated size meets minimum
        # (This should not happen if size_trade is implemented correctly, but acts as a safety net)
        if trade_size < self.config.MIN_TRADE_SIZE_USD:
            self._log_best_effort(
                "error",
                f"REJECTED {pool_address}: size_trade returned ${trade_size:.2f} "
                f"below MIN_TRADE_SIZE_USD ${self.config.MIN_TRADE_SIZE_USD:.2f}. "
                f"This indicates a bug in size_trade().",
            )
            return BuyDecision(
                should_buy=False, reason="sizing_error", trade_size_usd=Decimal(0)
            )

        # APPROVED
        self._log_best_effort(
            "info",
            f"✅ APPROVED {pool_address}: Trade size ${trade_size:.2f}, "
            f"Capital source {capital_source}, "
            f"ML probability {buy_probability_display}, Entry liquidity ${entry_liquidity_usd:.2f}, "
            f"Current liquidity ${liquidity_usd:.2f}",
        )

        return BuyDecision(
            should_buy=True, reason="all_checks_passed", trade_size_usd=trade_size
        )

    async def size_trade(
        self, snapshot: LiveBuyCapitalSnapshot | None = None
    ) -> Decimal:
        """Calculate trade size based on configuration and available capital.

        This method implements the trade sizing logic, supporting both a fixed
        trade size and a percentage-based risk model. It consistently applies
        safety constraints such as minimum/maximum trade sizes and ensures the
        trade size never exceeds the usable capital (total capital minus reserve).

        Returns:
            The calculated trade size in USD as a Decimal, or Decimal('0') if
            conditions (like minimum size) cannot be met.
        """
        capital_snapshot = snapshot or await self._get_buy_capital_snapshot()
        usable_capital = capital_snapshot.deployable_capital_usd
        if usable_capital is None:
            self._log_best_effort(
                "warning",
                "Live BUY capital snapshot unavailable for sizing (source=%s, reason=%s)",
                capital_snapshot.capital_source,
                capital_snapshot.degraded_reason or "unknown",
            )
            return Decimal("0")

        # Early return if we can't meet minimum trade size
        if usable_capital < self.config.MIN_TRADE_SIZE_USD:
            self._log_best_effort(
                "warning",
                f"Usable capital ${usable_capital:.2f} below minimum trade size "
                f"${self.config.MIN_TRADE_SIZE_USD:.2f}",
            )
            return Decimal("0")

        # Determine base size (fixed or percentage)
        if (
            self.config.FIXED_TRADE_SIZE_USD
            and self.config.FIXED_TRADE_SIZE_USD > Decimal("0")
        ):
            # Fixed sizing mode
            base_size = self.config.FIXED_TRADE_SIZE_USD
            sizing_mode = "FIXED"
            self._log_best_effort("debug", f"Using fixed trade size: ${base_size:.2f}")
        else:
            # Percentage-based sizing mode
            base_size = usable_capital * self.config.RISK_PCT
            sizing_mode = "PERCENTAGE"
            self._log_best_effort(
                "debug",
                f"Using percentage-based sizing: {self.config.RISK_PCT * 100:.1f}% "
                f"of ${usable_capital:.2f} = ${base_size:.2f}",
            )

        # Apply universal safety constraints (same for both modes)
        # Step 1: Cannot exceed usable capital
        size_after_capital = min(base_size, usable_capital)

        # Step 2: Apply maximum trade size limit
        size_after_max = min(size_after_capital, self.config.MAX_TRADE_SIZE_USD)

        # Step 3: Apply minimum trade size limit
        # If we can't meet minimum, return 0 (will be rejected by should_buy)
        if size_after_max < self.config.MIN_TRADE_SIZE_USD:
            self._log_best_effort(
                "warning",
                f"Computed size ${size_after_max:.2f} below minimum "
                f"${self.config.MIN_TRADE_SIZE_USD:.2f}. Returning 0.",
            )
            return Decimal("0")

        final_size = size_after_max

        # Log the sizing decision with all constraints applied
        self._log_best_effort(
            "info",
            f"Trade sizing ({sizing_mode}, source={capital_snapshot.capital_source}): "
            f"Base=${base_size:.2f}, "
            f"Usable=${usable_capital:.2f}, "
            f"Min=${self.config.MIN_TRADE_SIZE_USD:.2f}, "
            f"Max=${self.config.MAX_TRADE_SIZE_USD:.2f}, "
            f"Final=${final_size:.2f}",
        )

        return final_size

    async def _is_cooldown_active(self, pool_address: str) -> bool:
        """Check if a pool is on cooldown based on recent trading activity.

        This prevents the bot from immediately re-entering a position in a pool
        it has recently traded.

        Args:
            pool_address: The address of the pool to check.

        Returns:
            True if the pool is currently within its cooldown period, False otherwise.
        """
        try:
            # Check if cooldown is configured (0 means disabled)
            if POSITION_COOLDOWN_MINUTES <= 0:
                return False

            # Query recent positions for this pool within cooldown window
            pool_positions = await self.db.get_recent_positions_for_pool(
                pool_address,
                [
                    "SOLD",
                    "ERROR",
                    "OPEN",
                    "PENDING_EXIT",
                    POSITION_STATUS_EXIT_AMBIGUOUS,
                ],
                since_minutes=POSITION_COOLDOWN_MINUTES,
                limit=100,
            )

            if not pool_positions:
                return False  # No positions for this pool

            # Check if any position was opened within cooldown period
            current_time = datetime.now(timezone.utc)
            cooldown_duration = timedelta(minutes=POSITION_COOLDOWN_MINUTES)

            for position in pool_positions:
                opened_ts = position.get("opened_ts")
                if not opened_ts:
                    continue
                # Normalize to timezone-aware UTC datetime to avoid naive/aware arithmetic errors
                if isinstance(opened_ts, (int, float)):
                    opened_ts = datetime.fromtimestamp(opened_ts, tz=timezone.utc)
                elif isinstance(opened_ts, datetime):
                    if opened_ts.tzinfo is None:
                        opened_ts = opened_ts.replace(tzinfo=timezone.utc)
                else:
                    # Unrecognized type; log and skip for visibility
                    self._log_best_effort(
                        "warning",
                        f"Unrecognized opened_ts type {type(opened_ts)} for position in pool {pool_address}",
                    )
                    continue

                if (current_time - opened_ts) < cooldown_duration:
                    self._log_best_effort(
                        "debug",
                        f"Pool {pool_address} on cooldown until {opened_ts + cooldown_duration}",
                    )
                    return True

            return False

        except Exception as e:
            # Log prominently but don't block trades - aligns with moonshot hunting strategy
            self._log_best_effort(
                "warning",
                f"⚠️ COOLDOWN CHECK FAILED for {pool_address}: {e}. "
                f"Proceeding with trade evaluation (database issue should not block opportunities)",
            )
            # Return False - allow trade to proceed since we're hunting rare opportunities
            # The risk of a duplicate trade is acceptable vs missing a moonshot
            return False
