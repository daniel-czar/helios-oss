# helios/prediction/workers.py
"""Prediction workers for frontier and exit signal generation.

FrontierPredictionWorker generates BUY signals at T+15m, ExitPredictionWorker
updates with SELL targets at T+30m.
"""

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Awaitable, Any

from helios.config import AppConfig
from helios.constants import (
    FRONTIER_WORKER_SLEEP_INTERVAL,
    FRONTIER_WORKER_BATCH_SIZE,
    EXIT_WORKER_SLEEP_INTERVAL,
    EXIT_WORKER_BATCH_SIZE,
)
from helios.database.exceptions import QueryError, DBConnectionError
from helios.database.prediction import (
    AUDIT_ONLY_QUEUE_DISPOSITION,
    TRADING_CLAIMABLE_QUEUE_DISPOSITION,
    PredictionDataAccess,
)
from helios.domain.tokens import determine_main_token
from helios.prediction.prediction_engine import PredictionEngine, PredictionError
from helios.prediction.metrics import PredictionMetricsManager
from helios.utils.frontier_runtime_contract import (
    DECISION_FUNNEL_V1_RUNTIME_FAMILY,
    FrontierRuntimeFamilyPolicy,
    get_frontier_runtime_family_policy,
)


# Small helper: normalize timestamp to timezone-aware datetime
def _to_datetime_utc(ts):
    if isinstance(ts, (int, float)):
        return datetime.fromtimestamp(ts, tz=timezone.utc)
    return ts


async def _await_metric_best_effort(
    logger: logging.Logger, description: str, metric_call: Awaitable[Any]
) -> None:
    """Await a metric call without allowing observability failures to steer flow."""
    try:
        await metric_call
    except Exception as metric_exc:
        try:
            logger.warning("Failed to record %s metric: %s", description, metric_exc)
        except Exception:
            pass


def _log_best_effort(
    logger: logging.Logger,
    method_name: str,
    message: str,
    *args: Any,
    exc_info: Any | None = None,
) -> None:
    """Emit a log message without letting logger failures steer worker flow."""

    try:
        method = getattr(logger, method_name)
        if exc_info is None:
            method(message, *args)
        else:
            method(message, *args, exc_info=exc_info)
    except Exception:
        pass


class FrontierPredictionWorker:
    """Worker that generates initial BUY predictions for new pools.

    This worker continuously scans the `pools` table for new liquidity pools
    that have reached the T+15 minute mark since their creation. For each
    candidate, it invokes the `PredictionEngine` to generate the initial
    "frontier" prediction (which includes the BUY signal) and inserts the
    result into the `predictions_outbox` table for the trading service to consume.
    """

    def __init__(
        self,
        prediction_dal: PredictionDataAccess,
        prediction_engine: PredictionEngine,
        config: AppConfig,
        metrics: PredictionMetricsManager,
    ):
        """Initialize the frontier prediction worker.

        Args:
            prediction_dal: Prediction data access for querying candidates and inserting predictions.
            prediction_engine: The core engine for generating ML predictions.
            config: The application configuration object.
            metrics: The metrics manager for tracking performance.
        """
        self.prediction_dal = prediction_dal
        self.engine = prediction_engine
        self.config = config
        self.metrics = metrics
        self.logger = logging.getLogger(self.__class__.__name__)
        self.worker_id = f"frontier_worker_{getattr(config, 'WORKER_ID', 'default')}"
        # Exponential backoff state for unexpected failures in run loop
        self._fail_streak = 0

    def _get_frontier_result(
        self, pool_address: str, main_token_address: str, creation_time: datetime
    ):
        """Get frontier prediction result using split method if available, else adapt monolithic."""
        try:
            # Preferred: split path
            return self.engine.generate_frontier_prediction(
                pool_address, main_token_address, creation_time
            )
        except AttributeError:
            # Compatibility fallback for older monolithic engines. With the split API
            # present this path should remain dead; in frontier-only mode the
            # monolithic generate_prediction() path below now raises by design.
            # Fallback: monolithic -> slice out frontier fields only
            full = self.engine.generate_prediction(
                pool_address, main_token_address, creation_time
            )
            return {
                "buy_probability": full["buy_probability"],
                "buy_prediction_set": full["buy_prediction_set"],
                "feature_hash_t15": full.get("feature_hash_t15", ""),
                "frontier_model_version": full.get("frontier_model_version", ""),
                "entry_liquidity_usd": full.get("entry_liquidity_usd"),
            }

    def _runtime_policy(self) -> FrontierRuntimeFamilyPolicy:
        """Return the configured runtime-family policy for frontier behavior."""

        return get_frontier_runtime_family_policy(self.config)

    def _decision_funnel_version(self) -> str:
        """Return the runtime version used to key decision-funnel retry state."""

        raw_version = getattr(
            self.config,
            "PREDICTION_FUNNEL_RUNTIME_VERSION",
            getattr(self.config, "PREDICTION_FUNNEL_ARTIFACT_VERSION", "1.0.0"),
        )
        version = str(raw_version).strip()
        return version or "1.0.0"

    def _apply_queue_disposition_default(self, frontier_result: dict[str, Any]) -> None:
        """Apply decision-funnel queue defaults at the production worker boundary."""

        if "queue_disposition" in frontier_result:
            return
        runtime_policy = self._runtime_policy()
        if runtime_policy.runtime_family != DECISION_FUNNEL_V1_RUNTIME_FAMILY:
            return
        buy_prediction_set = frontier_result.get("buy_prediction_set")
        if buy_prediction_set == [0]:
            frontier_result["queue_disposition"] = AUDIT_ONLY_QUEUE_DISPOSITION
        elif buy_prediction_set == [1]:
            frontier_result["queue_disposition"] = TRADING_CLAIMABLE_QUEUE_DISPOSITION

    async def _record_decision_funnel_attempt(
        self, pool_address: str, failure: Exception
    ) -> None:
        """Record retry state for decision-funnel failures without writing outbox rows."""

        try:
            runtime_policy = self._runtime_policy()
        except Exception as policy_exc:
            _log_best_effort(
                self.logger,
                "warning",
                "Unable to load frontier runtime policy while recording retry state for %s: %s",
                pool_address,
                policy_exc,
            )
            return
        if runtime_policy.runtime_family != DECISION_FUNNEL_V1_RUNTIME_FAMILY:
            return

        failure_code = type(failure).__name__
        failure_class = (
            "retryable_no_decision"
            if isinstance(failure, PredictionError)
            else "infrastructure"
        )
        try:
            await self.prediction_dal.record_prediction_funnel_attempt(
                pool_address=pool_address,
                runtime_family=runtime_policy.runtime_family,
                funnel_version=self._decision_funnel_version(),
                failure_code=failure_code,
                failure_class=failure_class,
                retry_delay_seconds=runtime_policy.retry_grace_seconds,
                max_attempts_before_alert=(
                    runtime_policy.retry_max_attempts_before_alert
                ),
            )
        except Exception as retry_exc:
            _log_best_effort(
                self.logger,
                "warning",
                "Failed to record decision-funnel retry state for %s: %s",
                pool_address,
                retry_exc,
            )
            raise

    async def run(self):
        """Main worker loop that processes pools and generates predictions continuously.

        This loop runs indefinitely, periodically calling `_process_batch` to
        scan for and process new pools that are ready for their initial
        prediction.
        """
        self.logger.info(f"Starting {self.worker_id}...")
        while True:
            try:
                await self._process_batch()
                # Reset backoff on successful iteration
                self._fail_streak = 0
            except Exception as e:
                _log_best_effort(
                    self.logger,
                    "critical",
                    "Unhandled exception in FrontierPredictionWorker loop: %s",
                    e,
                    exc_info=True,
                )
                # Configurable backoff (default disabled to preserve behavior)
                self._fail_streak += 1
                if self.config.PREDICTION_WORKER_BACKOFF_ENABLED:
                    base = self.config.PREDICTION_WORKER_BACKOFF_BASE_SECONDS
                    cap = self.config.PREDICTION_WORKER_BACKOFF_CAP_SECONDS
                    backoff = min(base * (2 ** (self._fail_streak - 1)), cap)
                else:
                    backoff = 60
                # Circuit breaker: exit for supervisor restart if fail streak too high
                if self.config.PREDICTION_WORKER_CB_ENABLED:
                    threshold = self.config.PREDICTION_WORKER_CB_FAIL_THRESHOLD
                    if self._fail_streak >= threshold:
                        _log_best_effort(
                            self.logger,
                            "critical",
                            "Frontier worker fail streak exceeded %s, exiting for restart",
                            threshold,
                        )
                        raise SystemExit(1)
                _log_best_effort(
                    self.logger,
                    "warning",
                    "Frontier worker backing off for %ss (streak=%s)",
                    backoff,
                    self._fail_streak,
                )
                await asyncio.sleep(backoff)

            await asyncio.sleep(FRONTIER_WORKER_SLEEP_INTERVAL)

    async def _process_batch(self):
        """Process a batch of pools through the ML pipeline with error handling.

        This method fetches a batch of candidate pools, generates a prediction
        for each one, and stores the result in the database.
        """
        self.logger.debug("Scanning for new frontier prediction candidates...")
        try:
            # Get candidates
            candidates = await self.prediction_dal.get_frontier_candidates(
                limit=FRONTIER_WORKER_BATCH_SIZE
            )

            if not candidates:
                _log_best_effort(self.logger, "debug", "No frontier candidates found")
                return

            self.logger.info(f"Processing {len(candidates)} frontier candidates")

            for pool in candidates:
                try:
                    start_time = time.perf_counter()
                    # CRITICAL: Determine main token address using centralized logic
                    main_token_address = determine_main_token(
                        pool["token1_address"],
                        pool["token2_address"],
                        self.config.QUOTE_TOKEN_ADDRESSES,
                    )

                    # Get creation timestamp, handling both possible field names
                    creation_ts = pool.get("creation_time") or pool.get("created_time")
                    if creation_ts is None:
                        _log_best_effort(
                            self.logger,
                            "error",
                            "Missing creation_time for %s",
                            pool["pool_address"],
                        )
                        await _await_metric_best_effort(
                            self.logger,
                            "frontier_missing_creation_time",
                            self.metrics.increment_prediction_errors(
                                "frontier_missing_creation_time"
                            ),
                        )
                        await self._record_decision_funnel_attempt(
                            str(pool["pool_address"]),
                            PredictionError("missing_creation_time"),
                        )
                        continue

                    # Normalize timestamp to timezone-aware datetime
                    creation_ts = _to_datetime_utc(creation_ts)

                    # Generate FRONTIER prediction only (T+15)
                    frontier_result = await asyncio.to_thread(
                        self._get_frontier_result,
                        pool["pool_address"],
                        main_token_address,
                        creation_ts,
                    )

                    # Check for None return from prediction engine
                    if frontier_result is None:
                        _log_best_effort(
                            self.logger,
                            "error",
                            "Prediction engine returned None for %s",
                            pool["pool_address"],
                        )
                        await _await_metric_best_effort(
                            self.logger,
                            "frontier_processing",
                            self.metrics.increment_prediction_errors(
                                "frontier_processing"
                            ),
                        )
                        await self._record_decision_funnel_attempt(
                            str(pool["pool_address"]),
                            PredictionError("frontier_result_none"),
                        )
                        continue

                    # Ensure required identifiers for DB insert
                    # Note: split-method result does NOT include main_token_address
                    # (only the monolithic engine result does). Set both explicitly.
                    frontier_result["pool_address"] = pool["pool_address"]
                    frontier_result["main_token_address"] = main_token_address
                    self._apply_queue_disposition_default(frontier_result)

                    # Store in database
                    success = await self.prediction_dal.insert_frontier_prediction(
                        frontier_result
                    )

                    if success:
                        await _await_metric_best_effort(
                            self.logger,
                            "frontier_predictions",
                            self.metrics.increment_frontier_predictions(),
                        )
                        self.logger.info(
                            f"Frontier prediction stored for {pool['pool_address']}"
                        )
                    # Record latency regardless of outcome of insert
                    latency_ms = (time.perf_counter() - start_time) * 1000
                    await _await_metric_best_effort(
                        self.logger,
                        "prediction_latency",
                        self.metrics.record_prediction_latency(latency_ms),
                    )

                except Exception as e:
                    _log_best_effort(
                        self.logger,
                        "error",
                        "Failed to process pool %s: %s",
                        pool["pool_address"],
                        e,
                    )
                    await _await_metric_best_effort(
                        self.logger,
                        "frontier_processing",
                        self.metrics.increment_prediction_errors("frontier_processing"),
                    )
                    await self._record_decision_funnel_attempt(
                        str(pool["pool_address"]), e
                    )

        except Exception as e:
            _log_best_effort(
                self.logger,
                "error",
                "Batch processing failed: %s",
                e,
                exc_info=True,
            )
            await _await_metric_best_effort(
                self.logger,
                "frontier_batch",
                self.metrics.increment_prediction_errors("frontier_batch"),
            )
            raise


class ExitPredictionWorker:
    """Worker that enriches existing predictions with SELL signals.

    This worker scans the `predictions_outbox` table for predictions that
    were made 15 minutes ago (i.e., the pool is now at the T+30 minute mark).
    For each such record, it invokes the `PredictionEngine` again to generate
    the "exit" prediction (the `exit_bucket`) and updates the existing record
    in the outbox.
    """

    def __init__(
        self,
        prediction_dal: PredictionDataAccess,
        prediction_engine: PredictionEngine,
        config: AppConfig,
        metrics: PredictionMetricsManager,
    ):
        """Initialize the exit prediction worker.

        Args:
            prediction_dal: Prediction data access for querying and updating predictions.
            prediction_engine: The core engine for generating ML predictions.
            config: The application configuration object.
            metrics: The metrics manager for tracking performance.
        """
        self.prediction_dal = prediction_dal
        self.engine = prediction_engine
        self.config = config
        self.metrics = metrics
        self.logger = logging.getLogger(self.__class__.__name__)
        self.worker_id = f"exit_worker_{getattr(config, 'WORKER_ID', 'default')}"
        # Exponential backoff state for unexpected failures in run loop
        self._fail_streak = 0

    def _get_exit_result(
        self, pool_address: str, main_token_address: str, creation_time: datetime
    ):
        """Get exit prediction result using split method if available, else adapt monolithic."""
        try:
            # Preferred: split path
            return self.engine.generate_exit_prediction(
                pool_address, main_token_address, creation_time
            )
        except AttributeError:
            # Fallback: monolithic -> slice out exit fields only
            full = self.engine.generate_prediction(
                pool_address, main_token_address, creation_time
            )
            return {
                "exit_bucket": int(full["exit_bucket"]),
                "feature_hash_t30": full.get("feature_hash_t30", ""),
                "exit_model_version": full.get("exit_model_version", ""),
            }

    async def run(self):
        """Main worker loop that enriches predictions with exit signals.

        This loop runs indefinitely, periodically calling `_process_batch` to
        find and update predictions that are ready for their sell-side signal
        generation.
        """
        if not self.config.ENABLE_EXIT_MODEL_PREDICTIONS:
            raise RuntimeError(
                "ExitPredictionWorker should not run when exit-model predictions are disabled"
            )
        self.logger.info(f"Starting {self.worker_id}...")
        while True:
            try:
                await self._process_batch()
                self._fail_streak = 0
            except Exception as e:
                _log_best_effort(
                    self.logger,
                    "critical",
                    "Unhandled exception in ExitPredictionWorker loop: %s",
                    e,
                    exc_info=True,
                )
                self._fail_streak += 1
                if self.config.PREDICTION_WORKER_BACKOFF_ENABLED:
                    base = self.config.PREDICTION_WORKER_BACKOFF_BASE_SECONDS
                    cap = self.config.PREDICTION_WORKER_BACKOFF_CAP_SECONDS
                    backoff = min(base * (2 ** (self._fail_streak - 1)), cap)
                else:
                    backoff = 60
                # Circuit breaker: exit for supervisor restart if fail streak too high
                if self.config.PREDICTION_WORKER_CB_ENABLED:
                    threshold = self.config.PREDICTION_WORKER_CB_FAIL_THRESHOLD
                    if self._fail_streak >= threshold:
                        _log_best_effort(
                            self.logger,
                            "critical",
                            "Exit worker fail streak exceeded %s, exiting for restart",
                            threshold,
                        )
                        raise SystemExit(1)
                _log_best_effort(
                    self.logger,
                    "warning",
                    "Exit worker backing off for %ss (streak=%s)",
                    backoff,
                    self._fail_streak,
                )
                await asyncio.sleep(backoff)

            await asyncio.sleep(EXIT_WORKER_SLEEP_INTERVAL)

    async def _process_batch(self):
        """Fetch and process a batch of predictions needing exit signal enrichment.

        This method fetches predictions that are old enough for an exit signal,
        generates the signal using the prediction engine, and updates the record.
        """
        self.logger.debug("Scanning for new exit prediction candidates...")
        try:
            candidates = await self.prediction_dal.get_exit_candidates(
                limit=EXIT_WORKER_BATCH_SIZE
            )
            if not candidates:
                return

            self.logger.info(f"Found {len(candidates)} new exit candidates to process.")
            for record in candidates:
                start_time = time.perf_counter()
                try:
                    # Get creation timestamp, handling both possible field names
                    creation_ts = record.get("creation_time") or record.get(
                        "created_time"
                    )
                    if creation_ts is None:
                        _log_best_effort(
                            self.logger,
                            "error",
                            "Missing creation_time for %s",
                            record["pool_address"],
                        )
                        await _await_metric_best_effort(
                            self.logger,
                            "exit_missing_creation_time",
                            self.metrics.increment_prediction_errors(
                                "exit_missing_creation_time"
                            ),
                        )
                        continue

                    # Normalize timestamp to timezone-aware datetime
                    creation_ts = _to_datetime_utc(creation_ts)

                    # Generate EXIT prediction only (T+30)
                    exit_result = await asyncio.to_thread(
                        self._get_exit_result,
                        record["pool_address"],
                        record["main_token_address"],
                        creation_ts,
                    )

                    updated = await self.prediction_dal.update_exit_prediction(
                        record["pool_address"],
                        exit_result["exit_bucket"],
                        exit_result["exit_model_version"],
                        exit_result["feature_hash_t30"],
                    )

                    if updated:
                        await _await_metric_best_effort(
                            self.logger,
                            "exit_predictions",
                            self.metrics.increment_exit_predictions(),
                        )
                        self.logger.info(
                            f"Successfully updated exit prediction for {record['pool_address']}."
                        )
                    else:
                        # Before healing, check if another worker already updated the exit bucket
                        try:
                            if hasattr(self.prediction_dal, "get_exit_bucket_status"):
                                status = (
                                    await self.prediction_dal.get_exit_bucket_status(
                                        record["pool_address"]
                                    )
                                )
                                if status and status.get("exit_bucket") is not None:
                                    _log_best_effort(
                                        self.logger,
                                        "debug",
                                        "Exit prediction already set by another worker for %s",
                                        record["pool_address"],
                                    )
                                    await _await_metric_best_effort(
                                        self.logger,
                                        "exit_predictions",
                                        self.metrics.increment_exit_predictions(),
                                    )
                                    continue
                        except Exception:
                            # Non-fatal: fall through to healing
                            pass
                        # Truly missing/corrupted - needs healing
                        _log_best_effort(
                            self.logger,
                            "warning",
                            "Exit prediction record missing/corrupted for %s. Healing by inserting complete prediction.",
                            record["pool_address"],
                        )
                        # Legacy-mode-only self-healing path. This intentionally
                        # depends on the monolithic engine method remaining available
                        # when exit predictions are explicitly enabled.
                        full_result = await asyncio.to_thread(
                            self.engine.generate_prediction,
                            record["pool_address"],
                            record["main_token_address"],
                            creation_ts,  # Already converted above
                        )
                        await self.prediction_dal.insert_complete_prediction(
                            full_result
                        )

                        await _await_metric_best_effort(
                            self.logger,
                            "exit_predictions",
                            self.metrics.increment_exit_predictions(),
                        )

                    latency_ms = (time.perf_counter() - start_time) * 1000
                    await _await_metric_best_effort(
                        self.logger,
                        "prediction_latency",
                        self.metrics.record_prediction_latency(latency_ms),
                    )

                except (PredictionError, QueryError) as e:
                    await _await_metric_best_effort(
                        self.logger,
                        "prediction_failure",
                        self.metrics.increment_prediction_errors(
                            error_type="prediction_failure"
                        ),
                    )
                    _log_best_effort(
                        self.logger,
                        "error",
                        "Failed to process exit candidate %s: %s",
                        record["pool_address"],
                        e,
                    )
                except Exception:
                    await _await_metric_best_effort(
                        self.logger,
                        "unexpected",
                        self.metrics.increment_prediction_errors(
                            error_type="unexpected"
                        ),
                    )
                    _log_best_effort(
                        self.logger,
                        "exception",
                        "Unexpected error processing exit candidate %s",
                        record["pool_address"],
                    )

        except (QueryError, DBConnectionError) as e:
            await _await_metric_best_effort(
                self.logger,
                "db_fetch",
                self.metrics.increment_prediction_errors(error_type="db_fetch"),
            )
            _log_best_effort(
                self.logger,
                "error",
                "Database error while fetching exit candidates: %s",
                e,
            )
            raise
        except Exception as e:
            # Catch psycopg2.OperationalError and other DB-related exceptions
            await _await_metric_best_effort(
                self.logger,
                "db_fetch",
                self.metrics.increment_prediction_errors(error_type="db_fetch"),
            )
            _log_best_effort(
                self.logger,
                "error",
                "Unexpected error while fetching exit candidates: %s",
                e,
            )
            raise
