# helios/validation/prediction_runner.py
"""Direct prediction invocation for validation harness."""

import logging
from typing import Dict, List, Optional, Any

from helios.config import AppConfig
from helios.database.core import DbCore
from helios.database.prediction import PredictionDataAccess
from helios.domain.tokens import determine_main_token
from helios.prediction.prediction_engine import PredictionEngine


def _buy_probability_for_log(result: dict[str, Any]) -> str:
    """Return a logging-safe probability label for nullable funnel rows."""

    raw_value = result.get("buy_probability")
    if raw_value is None:
        return "n/a"
    return f"{float(raw_value):.3f}"


class PredictionRunner:
    """Runs predictions directly for specified pools."""

    def __init__(self, db_core: DbCore, config: AppConfig):
        self.db_core = db_core
        self.config = config
        self.logger = logging.getLogger(self.__class__.__name__)

        # Initialize prediction components
        self.db = PredictionDataAccess(db_core)
        self.engine = PredictionEngine(self.db, config)

    async def run_for_pools(self, pool_addresses: List[str]) -> Dict:
        """Generate predictions for specified pools.

        Args:
            pool_addresses: List of pool addresses to generate predictions for

        Returns:
            Dict with counts of generated, skipped, and error predictions
        """
        generated = 0
        skipped = 0
        errors = 0

        for pool_address in pool_addresses:
            try:
                # Get pool details
                pool = await self._get_pool(pool_address)
                if not pool:
                    try:
                        self.logger.warning(f"Pool not found: {pool_address}")
                    except Exception:
                        pass
                    skipped += 1
                    continue

                existing = await self._get_existing_prediction_status(pool_address)

                # Determine main token
                main_token = determine_main_token(
                    pool["token1_address"],
                    pool["token2_address"],
                    self.config.QUOTE_TOKEN_ADDRESSES,
                )

                if not self.config.ENABLE_EXIT_MODEL_PREDICTIONS:
                    if existing is not None:
                        try:
                            self.logger.debug(
                                "Prediction exists for %s in frontier-only mode, skipping",
                                pool_address,
                            )
                        except Exception:
                            pass
                        skipped += 1
                        continue

                    frontier_result = self.engine.generate_frontier_prediction(
                        pool_address,
                        main_token,
                        pool["created_time"],
                    )
                    if frontier_result:
                        frontier_result["pool_address"] = pool_address
                        frontier_result["main_token_address"] = main_token
                        await self.db.insert_frontier_prediction(frontier_result)
                        generated += 1
                        try:
                            self.logger.info(
                                "Generated frontier-only prediction for %s: buy_prob=%s",
                                pool_address,
                                _buy_probability_for_log(frontier_result),
                            )
                        except Exception:
                            pass
                    else:
                        try:
                            self.logger.warning(
                                "Frontier prediction returned None for %s",
                                pool_address,
                            )
                        except Exception:
                            pass
                        skipped += 1
                    continue

                if existing is None:
                    result = self.engine.generate_prediction(
                        pool_address,
                        main_token,
                        pool["created_time"],
                    )
                    if result:
                        await self.db.insert_complete_prediction(dict(result))
                        generated += 1
                        try:
                            self.logger.info(
                                "Generated legacy prediction for %s: buy_prob=%s, exit_bucket=%s",
                                pool_address,
                                _buy_probability_for_log(dict(result)),
                                result.get("exit_bucket", "N/A"),
                            )
                        except Exception:
                            pass
                    else:
                        try:
                            self.logger.warning(
                                "Legacy prediction returned None for %s",
                                pool_address,
                            )
                        except Exception:
                            pass
                        skipped += 1
                    continue

                if existing.get("exit_bucket") is not None:
                    try:
                        self.logger.debug(
                            "Fully enriched legacy prediction exists for %s, skipping",
                            pool_address,
                        )
                    except Exception:
                        pass
                    skipped += 1
                    continue

                exit_result = self.engine.generate_exit_prediction(
                    pool_address,
                    main_token,
                    pool["created_time"],
                )
                if not exit_result:
                    try:
                        self.logger.warning(
                            "Exit enrichment returned None for %s",
                            pool_address,
                        )
                    except Exception:
                        pass
                    skipped += 1
                    continue

                updated = await self.db.update_exit_prediction(
                    pool_address,
                    exit_result["exit_bucket"],
                    exit_result["exit_model_version"],
                    exit_result["feature_hash_t30"],
                )
                if not updated:
                    full_result = self.engine.generate_prediction(
                        pool_address,
                        main_token,
                        pool["created_time"],
                    )
                    if not full_result:
                        try:
                            self.logger.warning(
                                "Legacy self-heal prediction returned None for %s",
                                pool_address,
                            )
                        except Exception:
                            pass
                        skipped += 1
                        continue
                    await self.db.insert_complete_prediction(dict(full_result))

                generated += 1
                try:
                    self.logger.info(
                        "Enriched legacy prediction for %s with exit_bucket=%s",
                        pool_address,
                        exit_result["exit_bucket"],
                    )
                except Exception:
                    pass

            except Exception as e:
                try:
                    self.logger.error(f"Prediction failed for {pool_address}: {e}")
                except Exception:
                    pass
                errors += 1

        return {
            "generated": generated,
            "skipped": skipped,
            "errors": errors,
        }

    async def _get_pool(self, pool_address: str) -> Optional[Dict[str, Any]]:
        """Fetch pool from database.

        Args:
            pool_address: The pool address to fetch

        Returns:
            Dict with pool details or None if not found
        """
        query = """
            SELECT pool_address, token1_address, token2_address, created_time
            FROM pools WHERE pool_address = %s
        """
        result = await self.db_core._execute_query_async(
            query, (pool_address,), fetch="one"
        )
        return result

    async def _get_existing_prediction_status(
        self, pool_address: str
    ) -> Optional[Dict[str, Any]]:
        """Fetch the current prediction row status for a pool."""

        query = """
            SELECT pool_address, exit_bucket
            FROM predictions_outbox
            WHERE pool_address = %s
        """
        return await self.db_core._execute_query_async(
            query, (pool_address,), fetch="one"
        )

    async def _check_existing_prediction(self, pool_address: str) -> bool:
        """Backward-compatible existence helper for callers/tests."""

        result = await self._get_existing_prediction_status(pool_address)
        return result is not None
