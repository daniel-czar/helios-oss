# helios/validation/trading_evaluator.py
"""Trading decision evaluation for validation harness."""

import logging
from typing import Any, cast

from helios.config import AppConfig
from helios.database.core import DbCore
from helios.database.trading import TradingDataAccess
from helios.trading.bankroll import BankrollManager
from helios.trading.engine import DecisionAndRiskEngine
from helios.trading.schemas.prediction_signal import PredictionSignal


class TradingEvaluator:
    """Evaluates trading decisions for predictions."""

    def __init__(self, db_core: DbCore, config: AppConfig):
        self.db_core = db_core
        self.config = config
        self.logger = logging.getLogger(self.__class__.__name__)

        # Initialize trading components
        self.db = TradingDataAccess(db_core)
        self.bankroll = BankrollManager(self.db, config)
        self.engine = DecisionAndRiskEngine(self.db, self.bankroll, config)

    async def evaluate_predictions(self) -> dict[str, Any]:
        """Evaluate all predictions in outbox.

        Returns:
            Dict with counts of buy signals, rejections, and rejection reasons
        """
        buy_signals = 0
        rejections = 0
        rejection_reasons: dict[str, int] = {}

        # Fetch all predictions from outbox
        predictions = await self._fetch_predictions()

        if not predictions:
            try:
                self.logger.warning("No predictions found to evaluate")
            except Exception:
                pass
            return {
                "buy_signals": 0,
                "rejections": 0,
                "rejection_reasons": {},
            }

        try:
            self.logger.info(f"Evaluating {len(predictions)} predictions")
        except Exception:
            pass

        for pred in predictions:
            try:
                # Evaluate trading decision
                decision = await self.engine.should_buy(pred)

                if decision.should_buy:
                    buy_signals += 1
                    try:
                        self.logger.info(
                            f"✅ BUY: {pred['pool_address']} - "
                            f"size=${decision.trade_size_usd:.2f}"
                        )
                    except Exception:
                        pass
                else:
                    rejections += 1
                    rejection_reasons[decision.reason] = (
                        rejection_reasons.get(decision.reason, 0) + 1
                    )
                    try:
                        self.logger.info(
                            f"❌ REJECT: {pred['pool_address']} - {decision.reason}"
                        )
                    except Exception:
                        pass

            except Exception as e:
                try:
                    self.logger.error(
                        f"Evaluation failed for {pred['pool_address']}: {e}"
                    )
                except Exception:
                    pass
                rejections += 1
                rejection_reasons["evaluation_error"] = (
                    rejection_reasons.get("evaluation_error", 0) + 1
                )

        return {
            "buy_signals": buy_signals,
            "rejections": rejections,
            "rejection_reasons": dict(rejection_reasons),
        }

    async def _fetch_predictions(self) -> list[PredictionSignal]:
        """Fetch all predictions from the outbox.

        Returns:
            List of prediction dictionaries
        """
        query = """
            SELECT 
                pool_address,
                main_token_address,
                buy_probability,
                buy_prediction_set,
                entry_liquidity_usd,
                exit_bucket,
                frontier_model_version,
                exit_model_version,
                feature_hash_t15,
                feature_hash_t30,
                created_at,
                updated_at
            FROM predictions_outbox
            WHERE buy_probability IS NOT NULL
            ORDER BY created_at DESC
        """
        results = await self.db_core._execute_query_async(query, fetch="all")
        return cast(list[PredictionSignal], results or [])
