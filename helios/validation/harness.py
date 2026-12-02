# helios/validation/harness.py
"""Validation Harness orchestration."""

import csv
import logging
import os
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

from helios.config import AppConfig
from helios.database.core import DbCore
from helios.database.pipeline import PipelineDataAccess
from helios.providers.helius_client import HeliusClient, HeliusConfig
from helios.backfill.orchestrator import BackfillOrchestrator
from helios.validation.prediction_runner import PredictionRunner
from helios.validation.trading_evaluator import TradingEvaluator
from helios.validation.report import (
    EnhancedValidationResult,
    PhaseValidation,
    write_json_report,
)


# ValidationResult is now replaced by EnhancedValidationResult from report module


@dataclass
class PoolInput:
    """Pool from input CSV."""

    pool_address: str
    creation_time: str
    dex_type: str
    exit_multiple: Optional[float] = None


class ValidationHarness:
    """Orchestrates full-stack validation."""

    def __init__(
        self,
        csv_path: Path,
        db_url: str,
        backfill_minutes: int = 45,
        skip_backfill: bool = False,
        skip_trading: bool = False,
        output_path: Optional[Path] = None,
    ):
        self.csv_path = csv_path
        self.db_url = db_url
        self.backfill_minutes = backfill_minutes
        self.skip_backfill = skip_backfill
        self.skip_trading = skip_trading
        self.output_path = output_path
        self.logger = logging.getLogger(self.__class__.__name__)

        # Override DATABASE_URL for this process
        os.environ["DATABASE_URL"] = db_url
        os.environ["VALIDATION_HARNESS_MODE"] = "true"
        # Historical pools fail the live freshness guards, so the harness turns
        # the bypasses on for its own process. setdefault keeps an operator's
        # explicit value (shell or .env, loaded when helios.config is imported).
        for flag in (
            "SKIP_PREDICTION_TIME_WINDOW",
            "SKIP_LIQUIDITY_FRESHNESS_CHECK",
            "SKIP_PRICE_FRESHNESS_CHECK",
        ):
            os.environ.setdefault(flag, "true")

        # Reinitialize config with overrides
        self.config = AppConfig()

    def _load_pools(self) -> List[PoolInput]:
        """Load pools from CSV."""
        pools = []
        with open(self.csv_path) as f:
            reader = csv.DictReader(f)
            for row in reader:
                pools.append(
                    PoolInput(
                        pool_address=row["pool_address"],
                        creation_time=row["creation_time"],
                        dex_type=row.get("dex_type", "raydium_v4"),
                        exit_multiple=(
                            float(row["exit_multiple"])
                            if row.get("exit_multiple")
                            else None
                        ),
                    )
                )
        try:
            self.logger.info(f"Loaded {len(pools)} pools from {self.csv_path}")
        except Exception:
            pass
        return pools

    async def run(self) -> EnhancedValidationResult:
        """Run the full validation harness."""
        start_time = datetime.now(timezone.utc)
        phase_start = time.time()

        pools = self._load_pools()
        result = EnhancedValidationResult(
            success=True,
            pools_processed=len(pools),
            backfill_success=0,
            backfill_failed=0,
            predictions_generated=0,
            buy_signals=0,
            rejections=0,
            start_time=start_time,
            config_flags={
                "VALIDATION_HARNESS_MODE": self.config.VALIDATION_HARNESS_MODE,
                "SKIP_PREDICTION_TIME_WINDOW": self.config.SKIP_PREDICTION_TIME_WINDOW,
                "SKIP_LIQUIDITY_FRESHNESS_CHECK": self.config.SKIP_LIQUIDITY_FRESHNESS_CHECK,
                "SKIP_PRICE_FRESHNESS_CHECK": self.config.SKIP_PRICE_FRESHNESS_CHECK,
                "ENABLE_EXIT_MODEL_PREDICTIONS": self.config.ENABLE_EXIT_MODEL_PREDICTIONS,
                "backfill_minutes": self.backfill_minutes,
                "skip_backfill": self.skip_backfill,
                "skip_trading": self.skip_trading,
            },
            pool_results=[],
        )

        # Initialize DbCore early (needed for all phases)
        db_core = DbCore(self.db_url, self.config)

        # Initialize pipeline DAL
        pipeline = PipelineDataAccess(db_core)

        try:
            # Phase 1: Backfill
            phase1_start = time.time()
            if not self.skip_backfill:
                try:
                    self.logger.info("=" * 40)
                    self.logger.info("PHASE 1: BACKFILL")
                    self.logger.info("=" * 40)
                except Exception:
                    pass
                backfill_result = await self._run_backfill(pools, pipeline)
                result.backfill_success = backfill_result["success"]
                result.backfill_failed = backfill_result["failed"]

                # Validate backfill phase
                phase1_validation = await self._validate_backfill(pools, db_core)
                result.phase_validations.append(phase1_validation)
                phase1_validation.duration_seconds = time.time() - phase1_start
            else:
                try:
                    self.logger.info("Skipping backfill phase (--skip-backfill)")
                except Exception:
                    pass
                result.backfill_success = len(pools)
                # Add skipped phase validation
                result.phase_validations.append(
                    PhaseValidation(
                        phase_name="Backfill",
                        passed=True,
                        checks_performed=0,
                        checks_passed=0,
                        issues=["Phase skipped by user request"],
                        duration_seconds=0,
                    )
                )

            # Phase 2: Predictions
            phase2_start = time.time()
            try:
                self.logger.info("=" * 40)
                self.logger.info("PHASE 2: PREDICTIONS")
                self.logger.info("=" * 40)
            except Exception:
                pass

            prediction_runner = PredictionRunner(db_core, self.config)
            pred_result = await prediction_runner.run_for_pools(
                [p.pool_address for p in pools]
            )
            result.predictions_generated = pred_result["generated"]

            # Validate prediction phase
            phase2_validation = await self._validate_predictions(pools, db_core)
            result.phase_validations.append(phase2_validation)
            phase2_validation.duration_seconds = time.time() - phase2_start

            # Collect per-pool prediction results
            await self._collect_pool_results(pools, db_core, result)

            # Phase 3: Trading evaluation
            phase3_start = time.time()
            if not self.skip_trading:
                try:
                    self.logger.info("=" * 40)
                    self.logger.info("PHASE 3: TRADING EVALUATION")
                    self.logger.info("=" * 40)
                except Exception:
                    pass
                evaluator = TradingEvaluator(db_core, self.config)
                trade_result = await evaluator.evaluate_predictions()
                result.buy_signals = trade_result["buy_signals"]
                result.rejections = trade_result["rejections"]
                result.rejection_reasons = trade_result["rejection_reasons"]

                # Validate trading phase
                phase3_validation = self._validate_trading(result)
                result.phase_validations.append(phase3_validation)
                phase3_validation.duration_seconds = time.time() - phase3_start
            else:
                try:
                    self.logger.info("Skipping trading phase (--skip-trading)")
                except Exception:
                    pass
                result.phase_validations.append(
                    PhaseValidation(
                        phase_name="Trading Evaluation",
                        passed=True,
                        checks_performed=0,
                        checks_passed=0,
                        issues=["Phase skipped by user request"],
                        duration_seconds=0,
                    )
                )

            # Determine overall success
            result.success = self._determine_overall_success(result)

        finally:
            db_core.close_pool()

        # Record end time and duration
        result.end_time = datetime.now(timezone.utc)
        result.total_duration_seconds = time.time() - phase_start

        # Write output if requested
        if self.output_path:
            write_json_report(result, self.output_path)
            try:
                self.logger.info(f"Wrote JSON report to {self.output_path}")
            except Exception:
                pass

        return result

    async def _run_backfill(
        self, pools: List[PoolInput], pipeline: PipelineDataAccess
    ) -> Dict:
        """Run backfill for pools using BackfillOrchestrator."""
        # Create a temporary CSV file for the backfill orchestrator
        import tempfile

        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".csv", delete=False
        ) as tmp_csv:
            # Write CSV header and rows in the format expected by BackfillOrchestrator
            writer = csv.writer(tmp_csv)
            writer.writerow(["pool_address", "dex_type", "t_inception_utc", "note"])

            for pool in pools:
                # Parse creation_time and format it as ISO string with timezone
                try:
                    # Try parsing various formats
                    if "T" in pool.creation_time and (
                        "Z" in pool.creation_time or "+" in pool.creation_time
                    ):
                        # Already ISO format with timezone
                        creation_iso = pool.creation_time
                    else:
                        # Try to parse and add timezone
                        dt = datetime.fromisoformat(
                            pool.creation_time.replace("Z", "+00:00")
                        )
                        if dt.tzinfo is None:
                            dt = dt.replace(tzinfo=timezone.utc)
                        creation_iso = dt.isoformat()
                except Exception as e:
                    try:
                        self.logger.warning(
                            f"Failed to parse creation_time for {pool.pool_address}: {e}"
                        )
                    except Exception:
                        pass
                    # Use a fallback format
                    creation_iso = pool.creation_time

                writer.writerow(
                    [
                        pool.pool_address,
                        pool.dex_type,
                        creation_iso,
                        (
                            f"exit_multiple={pool.exit_multiple}"
                            if pool.exit_multiple
                            else ""
                        ),
                    ]
                )

            tmp_csv_path = tmp_csv.name

        try:
            # Initialize Helius client
            helius_client = HeliusClient(
                HeliusConfig(
                    api_key=self.config.HELIUS_API_KEY,
                    rpc_url=self.config.HELIUS_RPC_URL,
                )
            )

            # Create BackfillOrchestrator
            orchestrator = BackfillOrchestrator(
                helius_client.rpc,
                pipeline,
                run_id=f"validation_{datetime.now().strftime('%Y%m%d_%H%M%S')}",
                duration_minutes=self.backfill_minutes,
                max_concurrency=25,
                metrics_enabled=self.config.METRICS_ENABLED,
            )

            # Run the backfill
            await orchestrator.run_csv(tmp_csv_path, dry_run=False)

            # Since BackfillOrchestrator doesn't return detailed results,
            # we'll assume all succeeded if no exception was raised
            return {"success": len(pools), "failed": 0}

        except Exception as e:
            try:
                self.logger.error(f"Backfill failed: {e}")
            except Exception:
                pass
            return {"success": 0, "failed": len(pools)}
        finally:
            # Clean up temporary CSV
            try:
                os.unlink(tmp_csv_path)
            except Exception:
                pass

    async def _validate_backfill(
        self, pools: List[PoolInput], db_core: DbCore
    ) -> PhaseValidation:
        """Validate backfill phase results."""
        issues = []
        checks_performed = 0
        checks_passed = 0

        for pool in pools:
            checks_performed += 2  # Pool exists + timeseries data

            # Check pool exists
            pool_exists = await self._check_pool_exists(pool.pool_address, db_core)
            if pool_exists:
                checks_passed += 1
            else:
                issues.append(f"Pool not found in DB: {pool.pool_address}")
                continue

            # Check timeseries data exists
            ts_count = await self._count_timeseries(pool.pool_address, db_core)
            if ts_count >= 5:  # Minimum threshold
                checks_passed += 1
            else:
                issues.append(
                    f"Insufficient timeseries for {pool.pool_address}: {ts_count} rows"
                )

        return PhaseValidation(
            phase_name="Backfill",
            passed=(len(issues) == 0),
            checks_performed=checks_performed,
            checks_passed=checks_passed,
            issues=issues,
        )

    async def _validate_predictions(
        self, pools: List[PoolInput], db_core: DbCore
    ) -> PhaseValidation:
        """Validate prediction phase results."""
        issues = []
        checks_performed = 0
        checks_passed = 0

        for pool in pools:
            checks_performed += 1

            prediction = await self._get_prediction_details(pool.pool_address, db_core)
            if prediction is None:
                issues.append(f"No prediction generated for {pool.pool_address}")
                continue

            if prediction.get("buy_prediction_set") is None:
                issues.append(f"Frontier fields missing for {pool.pool_address}")
                continue

            if prediction.get("entry_liquidity_usd") is None:
                issues.append(f"Entry liquidity missing for {pool.pool_address}")
                continue

            if not self.config.ENABLE_EXIT_MODEL_PREDICTIONS:
                checks_passed += 1
                continue

            missing_legacy_evidence = False
            if prediction.get("exit_bucket") is None:
                issues.append(f"Exit enrichment missing for {pool.pool_address}")
                missing_legacy_evidence = True
            if not prediction.get("exit_model_version"):
                issues.append(f"Exit model version missing for {pool.pool_address}")
                missing_legacy_evidence = True
            if not prediction.get("feature_hash_t30"):
                issues.append(f"Exit feature hash missing for {pool.pool_address}")
                missing_legacy_evidence = True

            if not missing_legacy_evidence:
                checks_passed += 1

        return PhaseValidation(
            phase_name="Predictions",
            passed=(len(issues) == 0),
            checks_performed=checks_performed,
            checks_passed=checks_passed,
            issues=issues,
        )

    def _validate_trading(self, result: EnhancedValidationResult) -> PhaseValidation:
        """Validate trading evaluation phase."""
        issues = []
        checks_performed = 2
        checks_passed = 0

        # Check that decisions were made
        total_decisions = result.buy_signals + result.rejections
        if total_decisions > 0:
            checks_passed += 1
        else:
            issues.append("No trading decisions were made")

        # Check that rejection reasons are populated when there are rejections
        if result.rejections > 0 and result.rejection_reasons:
            checks_passed += 1
        elif result.rejections > 0:
            issues.append("Rejections occurred but no reasons were recorded")
        else:
            checks_passed += 1  # No rejections is valid

        return PhaseValidation(
            phase_name="Trading Evaluation",
            passed=(len(issues) == 0),
            checks_performed=checks_performed,
            checks_passed=checks_passed,
            issues=issues,
        )

    async def _collect_pool_results(
        self, pools: List[PoolInput], db_core: DbCore, result: EnhancedValidationResult
    ) -> None:
        """Collect detailed per-pool results."""
        for pool in pools:
            pool_result = {
                "pool_address": pool.pool_address,
                "dex_type": pool.dex_type,
                "expected_exit_multiple": pool.exit_multiple,
            }

            # Check backfill status
            ts_count = await self._count_timeseries(pool.pool_address, db_core)
            pool_result["timeseries_count"] = ts_count
            pool_result["backfill_status"] = "success" if ts_count > 0 else "failed"

            # Check prediction status
            prediction = await self._get_prediction_details(pool.pool_address, db_core)
            if prediction:
                pool_result["prediction_status"] = "generated"
                buy_probability = prediction.get("buy_probability")
                pool_result["buy_probability"] = (
                    None if buy_probability is None else float(buy_probability)
                )
                pool_result["exit_bucket"] = prediction.get("exit_bucket")
                pool_result["buy_prediction_set"] = prediction.get("buy_prediction_set")
                pool_result["exit_model_version"] = prediction.get("exit_model_version")
                pool_result["feature_hash_t30"] = prediction.get("feature_hash_t30")
                if not self.config.ENABLE_EXIT_MODEL_PREDICTIONS:
                    pool_result["exit_enrichment_status"] = "not_expected"
                elif prediction.get("exit_bucket") is None:
                    pool_result["exit_enrichment_status"] = "missing"
                else:
                    pool_result["exit_enrichment_status"] = "present"
            else:
                pool_result["prediction_status"] = "missing"

            result.pool_results.append(pool_result)

    async def _check_pool_exists(self, pool_address: str, db_core: DbCore) -> bool:
        """Check if pool exists in database."""
        query = "SELECT 1 FROM pools WHERE pool_address = %s"
        result = await db_core._execute_query_async(query, (pool_address,), fetch="one")
        return result is not None

    async def _count_timeseries(self, pool_address: str, db_core: DbCore) -> int:
        """Count timeseries records for a pool."""
        query = "SELECT COUNT(*) as count FROM pool_timeseries WHERE pool_address = %s"
        result = await db_core._execute_query_async(query, (pool_address,), fetch="one")
        return result["count"] if result else 0

    async def _check_prediction_exists(
        self, pool_address: str, db_core: DbCore
    ) -> bool:
        """Check if prediction exists for a pool."""
        query = "SELECT 1 FROM predictions_outbox WHERE pool_address = %s"
        result = await db_core._execute_query_async(query, (pool_address,), fetch="one")
        return result is not None

    async def _get_prediction_details(
        self, pool_address: str, db_core: DbCore
    ) -> Optional[Dict]:
        """Get prediction details for a pool."""
        query = """
            SELECT
                buy_probability,
                buy_prediction_set,
                entry_liquidity_usd,
                exit_bucket,
                exit_model_version,
                feature_hash_t30
            FROM predictions_outbox 
            WHERE pool_address = %s
        """
        result = await db_core._execute_query_async(query, (pool_address,), fetch="one")
        return result

    def _determine_overall_success(self, result: EnhancedValidationResult) -> bool:
        """Determine overall success based on phase validations and results."""
        # Check if all phases passed
        all_phases_passed = all(phase.passed for phase in result.phase_validations)

        # Check critical metrics
        has_backfill = result.backfill_success > 0
        has_predictions = result.predictions_generated > 0

        # Overall success requires all phases to pass and some results
        return (
            all_phases_passed
            and (has_backfill or self.skip_backfill)
            and has_predictions
        )
