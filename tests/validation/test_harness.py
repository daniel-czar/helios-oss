"""
Unit tests for `helios.validation.harness`.

These tests focus on orchestration logic and boundary interactions:
- CSV parsing into `PoolInput`
- Phase control flow (skip flags, success determination)
- Dependency wiring (DbCore, runners/evaluators, report writer)
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest.mock import ANY, AsyncMock, MagicMock, patch

import pytest

from helios.validation.harness import PoolInput, ValidationHarness
from helios.validation.report import EnhancedValidationResult, PhaseValidation

_FRESHNESS_BYPASS_FLAGS = (
    "SKIP_PREDICTION_TIME_WINDOW",
    "SKIP_LIQUIDITY_FRESHNESS_CHECK",
    "SKIP_PRICE_FRESHNESS_CHECK",
)


@pytest.fixture
def validation_config(mock_app_config: MagicMock) -> MagicMock:
    """Return an AppConfig-like mock with validation harness flags enabled."""
    mock_app_config.VALIDATION_HARNESS_MODE = True
    mock_app_config.SKIP_PREDICTION_TIME_WINDOW = True
    mock_app_config.SKIP_LIQUIDITY_FRESHNESS_CHECK = True
    mock_app_config.SKIP_PRICE_FRESHNESS_CHECK = True
    return mock_app_config


@pytest.fixture
def harness_factory(
    validation_config: MagicMock,
) -> Iterator[Callable[..., ValidationHarness]]:
    """Create ValidationHarness with AppConfig patched to a stable mock.

    The harness writes its settings into ``os.environ``; the environment is
    restored after each test so they do not leak into later tests.
    """

    def _make(
        *,
        csv_path: Path,
        db_url: str = "postgresql://test:test@localhost:5432/test",
        backfill_minutes: int = 45,
        skip_backfill: bool = False,
        skip_trading: bool = False,
        output_path: Path | None = None,
    ) -> ValidationHarness:
        with patch(
            "helios.validation.harness.AppConfig", return_value=validation_config
        ):
            return ValidationHarness(
                csv_path=csv_path,
                db_url=db_url,
                backfill_minutes=backfill_minutes,
                skip_backfill=skip_backfill,
                skip_trading=skip_trading,
                output_path=output_path,
            )

    with patch.dict(os.environ):
        yield _make


class TestPoolLoading:
    def test_load_pools_parses_defaults_and_optional_exit_multiple(
        self, tmp_path: Path, harness_factory
    ):
        """Defaults `dex_type` when the column is absent and parses optional `exit_multiple`."""
        csv_path = tmp_path / "pools.csv"
        csv_path.write_text(
            "\n".join(
                [
                    "pool_address,creation_time,exit_multiple",
                    "PoolA,2024-01-01T00:00:00Z,",
                    "PoolB,2024-01-01 00:00:00,2.5",
                ]
            )
            + "\n"
        )

        harness = harness_factory(csv_path=csv_path)
        pools = harness._load_pools()

        assert pools == [
            PoolInput(
                pool_address="PoolA",
                creation_time="2024-01-01T00:00:00Z",
                dex_type="raydium_v4",
                exit_multiple=None,
            ),
            PoolInput(
                pool_address="PoolB",
                creation_time="2024-01-01 00:00:00",
                dex_type="raydium_v4",
                exit_multiple=2.5,
            ),
        ]

    def test_load_pools_keeps_empty_dex_type_when_column_present(
        self, tmp_path: Path, harness_factory
    ):
        """Treats an explicit empty `dex_type` value as an empty string (no coercion to default)."""
        csv_path = tmp_path / "pools.csv"
        csv_path.write_text(
            "\n".join(
                [
                    "pool_address,creation_time,dex_type",
                    "PoolA,2024-01-01T00:00:00Z,",
                ]
            )
            + "\n"
        )

        harness = harness_factory(csv_path=csv_path)
        pools = harness._load_pools()

        assert pools == [
            PoolInput(
                pool_address="PoolA",
                creation_time="2024-01-01T00:00:00Z",
                dex_type="",
                exit_multiple=None,
            )
        ]

    def test_init_sets_environment_variables(
        self, tmp_path: Path, harness_factory, monkeypatch: pytest.MonkeyPatch
    ):
        """Sets `DATABASE_URL` and enables `VALIDATION_HARNESS_MODE` for the process."""
        monkeypatch.delenv("DATABASE_URL", raising=False)
        monkeypatch.delenv("VALIDATION_HARNESS_MODE", raising=False)

        csv_path = tmp_path / "pools.csv"
        csv_path.write_text("pool_address,creation_time\nPoolA,2024-01-01T00:00:00Z\n")

        db_url = "postgresql://user:pass@localhost:5432/validation"
        _ = harness_factory(csv_path=csv_path, db_url=db_url)

        assert os.environ["DATABASE_URL"] == db_url
        assert os.environ["VALIDATION_HARNESS_MODE"] == "true"

    def test_init_config_enables_freshness_bypasses(self, tmp_path: Path) -> None:
        """The harness's own AppConfig sees the three SKIP_* bypasses as on."""
        csv_path = tmp_path / "pools.csv"
        csv_path.write_text("pool_address,creation_time\nPoolA,2024-01-01T00:00:00Z\n")

        with patch.dict(os.environ):
            for flag in _FRESHNESS_BYPASS_FLAGS:
                os.environ.pop(flag, None)
            harness = ValidationHarness(
                csv_path=csv_path,
                db_url="postgresql://user:pass@localhost:5432/validation",
            )
            env_values = {
                flag: os.environ.get(flag) for flag in _FRESHNESS_BYPASS_FLAGS
            }

        assert env_values == {flag: "true" for flag in _FRESHNESS_BYPASS_FLAGS}
        assert harness.config.VALIDATION_HARNESS_MODE is True
        assert harness.config.SKIP_PREDICTION_TIME_WINDOW is True
        assert harness.config.SKIP_LIQUIDITY_FRESHNESS_CHECK is True
        assert harness.config.SKIP_PRICE_FRESHNESS_CHECK is True

    def test_init_keeps_operator_value_for_freshness_bypass(
        self, tmp_path: Path, harness_factory, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An explicit operator value (shell or .env) wins over the harness default."""
        monkeypatch.setenv("SKIP_PRICE_FRESHNESS_CHECK", "false")
        monkeypatch.delenv("SKIP_LIQUIDITY_FRESHNESS_CHECK", raising=False)

        csv_path = tmp_path / "pools.csv"
        csv_path.write_text("pool_address,creation_time\nPoolA,2024-01-01T00:00:00Z\n")

        _ = harness_factory(csv_path=csv_path)

        assert os.environ["SKIP_PRICE_FRESHNESS_CHECK"] == "false"
        assert os.environ["SKIP_LIQUIDITY_FRESHNESS_CHECK"] == "true"


class TestRunOrchestration:
    @pytest.mark.asyncio
    async def test_run_skip_backfill_and_skip_trading_writes_report_and_succeeds(
        self, tmp_path: Path, harness_factory
    ):
        """Skips phases when requested, still runs predictions, and writes JSON report."""
        csv_path = tmp_path / "pools.csv"
        csv_path.write_text("pool_address,creation_time\nPoolA,2024-01-01T00:00:00Z\n")
        output_path = tmp_path / "report.json"

        harness = harness_factory(
            csv_path=csv_path,
            skip_backfill=True,
            skip_trading=True,
            output_path=output_path,
        )
        pools = [PoolInput("PoolA", "2024-01-01T00:00:00Z", "raydium_v4")]

        db_core = AsyncMock()
        db_core.close_pool = MagicMock()

        prediction_runner = MagicMock()
        prediction_runner.run_for_pools = AsyncMock(return_value={"generated": 1})

        with (
            patch.object(harness, "_load_pools", return_value=pools),
            patch("helios.validation.harness.DbCore", return_value=db_core),
            patch(
                "helios.validation.harness.PipelineDataAccess", return_value=AsyncMock()
            ),
            patch(
                "helios.validation.harness.PredictionRunner",
                return_value=prediction_runner,
            ),
            patch.object(
                harness,
                "_validate_predictions",
                AsyncMock(return_value=PhaseValidation("Predictions", True, 1, 1)),
            ),
            patch.object(harness, "_collect_pool_results", AsyncMock()),
            patch("helios.validation.harness.write_json_report") as write_json_report,
        ):
            result = await harness.run()

        assert isinstance(result, EnhancedValidationResult)
        assert result.backfill_success == 1
        assert result.backfill_failed == 0
        assert result.predictions_generated == 1
        assert result.buy_signals == 0
        assert result.rejections == 0
        assert result.success is True
        assert len(result.phase_validations) == 3

        db_core.close_pool.assert_called_once()
        prediction_runner.run_for_pools.assert_awaited_once_with(["PoolA"])
        write_json_report.assert_called_once()
        assert write_json_report.call_args.args[1] == output_path

    @pytest.mark.asyncio
    async def test_run_full_flow_calls_components_and_sets_counts(
        self, tmp_path: Path, harness_factory
    ):
        """Runs all phases and reflects component results in the final `EnhancedValidationResult`."""
        csv_path = tmp_path / "pools.csv"
        csv_path.write_text("pool_address,creation_time\nPoolA,2024-01-01T00:00:00Z\n")

        harness = harness_factory(
            csv_path=csv_path, skip_backfill=False, skip_trading=False
        )
        pools = [PoolInput("PoolA", "2024-01-01T00:00:00Z", "raydium_v4")]

        db_core = AsyncMock()
        db_core.close_pool = MagicMock()

        prediction_runner = MagicMock()
        prediction_runner.run_for_pools = AsyncMock(return_value={"generated": 1})

        evaluator = MagicMock()
        evaluator.evaluate_predictions = AsyncMock(
            return_value={"buy_signals": 1, "rejections": 0, "rejection_reasons": {}}
        )

        with (
            patch.object(harness, "_load_pools", return_value=pools),
            patch("helios.validation.harness.DbCore", return_value=db_core),
            patch(
                "helios.validation.harness.PipelineDataAccess", return_value=AsyncMock()
            ),
            patch.object(
                harness,
                "_run_backfill",
                AsyncMock(return_value={"success": 1, "failed": 0}),
            ),
            patch.object(
                harness,
                "_validate_backfill",
                AsyncMock(return_value=PhaseValidation("Backfill", True, 2, 2)),
            ),
            patch(
                "helios.validation.harness.PredictionRunner",
                return_value=prediction_runner,
            ),
            patch.object(
                harness,
                "_validate_predictions",
                AsyncMock(return_value=PhaseValidation("Predictions", True, 1, 1)),
            ),
            patch.object(harness, "_collect_pool_results", AsyncMock()),
            patch("helios.validation.harness.TradingEvaluator", return_value=evaluator),
        ):
            result = await harness.run()

        assert result.backfill_success == 1
        assert result.backfill_failed == 0
        assert result.predictions_generated == 1
        assert result.buy_signals == 1
        assert result.rejections == 0
        assert result.success is True
        assert [p.phase_name for p in result.phase_validations] == [
            "Backfill",
            "Predictions",
            "Trading Evaluation",
        ]

        db_core.close_pool.assert_called_once()
        prediction_runner.run_for_pools.assert_awaited_once_with(["PoolA"])
        evaluator.evaluate_predictions.assert_awaited_once_with()

        trading_phase = result.phase_validations[-1]
        assert trading_phase.passed is True
        assert trading_phase.checks_performed == 2
        assert trading_phase.checks_passed == 2

    @pytest.mark.asyncio
    async def test_run_closes_db_core_when_prediction_runner_raises(
        self, tmp_path: Path, harness_factory
    ):
        """Always closes DbCore in the `finally` block, even when a phase raises."""
        csv_path = tmp_path / "pools.csv"
        csv_path.write_text("pool_address,creation_time\nPoolA,2024-01-01T00:00:00Z\n")

        harness = harness_factory(csv_path=csv_path, skip_backfill=True)
        pools = [PoolInput("PoolA", "2024-01-01T00:00:00Z", "raydium_v4")]

        db_core = AsyncMock()
        db_core.close_pool = MagicMock()

        prediction_runner = MagicMock()
        prediction_runner.run_for_pools = AsyncMock(side_effect=RuntimeError("boom"))

        with (
            patch.object(harness, "_load_pools", return_value=pools),
            patch("helios.validation.harness.DbCore", return_value=db_core),
            patch(
                "helios.validation.harness.PipelineDataAccess", return_value=AsyncMock()
            ),
            patch(
                "helios.validation.harness.PredictionRunner",
                return_value=prediction_runner,
            ),
        ):
            with pytest.raises(RuntimeError, match="boom"):
                await harness.run()

        db_core.close_pool.assert_called_once()


class TestPhaseValidationHelpers:
    @pytest.mark.asyncio
    async def test_validate_backfill_records_issues_for_missing_pool_and_insufficient_timeseries(
        self, tmp_path: Path, harness_factory
    ):
        """Fails backfill validation when a pool is missing or has too few timeseries rows."""
        csv_path = tmp_path / "pools.csv"
        csv_path.write_text("pool_address,creation_time\nPoolA,2024-01-01T00:00:00Z\n")
        harness = harness_factory(csv_path=csv_path)

        pools = [
            PoolInput("PoolA", "2024-01-01T00:00:00Z", "raydium_v4"),
            PoolInput("PoolB", "2024-01-01T00:00:00Z", "raydium_v4"),
        ]

        with (
            patch.object(
                harness, "_check_pool_exists", AsyncMock(side_effect=[True, False])
            ),
            patch.object(harness, "_count_timeseries", AsyncMock(return_value=4)),
        ):
            phase = await harness._validate_backfill(pools, db_core=AsyncMock())

        assert phase.phase_name == "Backfill"
        assert phase.passed is False
        assert phase.checks_performed == 4
        assert (
            phase.checks_passed == 1
        )  # PoolA exists, but timeseries insufficient; PoolB missing
        assert "Insufficient timeseries for PoolA: 4 rows" in phase.issues
        assert "Pool not found in DB: PoolB" in phase.issues

    @pytest.mark.asyncio
    async def test_validate_backfill_passes_when_pool_exists_and_has_min_timeseries(
        self, tmp_path: Path, harness_factory
    ):
        """Passes backfill validation when pool exists and meets the minimum timeseries threshold."""
        csv_path = tmp_path / "pools.csv"
        csv_path.write_text("pool_address,creation_time\nPoolA,2024-01-01T00:00:00Z\n")
        harness = harness_factory(csv_path=csv_path)

        pools = [PoolInput("PoolA", "2024-01-01T00:00:00Z", "raydium_v4")]

        with (
            patch.object(harness, "_check_pool_exists", AsyncMock(return_value=True)),
            patch.object(harness, "_count_timeseries", AsyncMock(return_value=5)),
        ):
            phase = await harness._validate_backfill(pools, db_core=AsyncMock())

        assert phase.phase_name == "Backfill"
        assert phase.passed is True
        assert phase.checks_performed == 2
        assert phase.checks_passed == 2
        assert phase.issues == []

    @pytest.mark.asyncio
    async def test_validate_predictions_reports_missing_prediction(
        self, tmp_path: Path, harness_factory
    ):
        """Fails predictions validation when a pool has no prediction record."""
        csv_path = tmp_path / "pools.csv"
        csv_path.write_text("pool_address,creation_time\nPoolA,2024-01-01T00:00:00Z\n")
        harness = harness_factory(csv_path=csv_path)

        pools = [
            PoolInput("PoolA", "2024-01-01T00:00:00Z", "raydium_v4"),
            PoolInput("PoolB", "2024-01-01T00:00:00Z", "raydium_v4"),
        ]

        with patch.object(
            harness,
            "_get_prediction_details",
            AsyncMock(
                side_effect=[
                    {
                        "buy_prediction_set": [1],
                        "entry_liquidity_usd": 1234.0,
                        "exit_bucket": None,
                    },
                    None,
                ]
            ),
        ):
            phase = await harness._validate_predictions(pools, db_core=AsyncMock())

        assert phase.phase_name == "Predictions"
        assert phase.passed is False
        assert phase.checks_performed == 2
        assert phase.checks_passed == 1
        assert phase.issues == ["No prediction generated for PoolB"]

    @pytest.mark.asyncio
    async def test_validate_predictions_passes_when_all_pools_have_predictions(
        self, tmp_path: Path, harness_factory
    ):
        """Passes predictions validation when every pool has a prediction record."""
        csv_path = tmp_path / "pools.csv"
        csv_path.write_text("pool_address,creation_time\nPoolA,2024-01-01T00:00:00Z\n")
        harness = harness_factory(csv_path=csv_path)

        pools = [
            PoolInput("PoolA", "2024-01-01T00:00:00Z", "raydium_v4"),
            PoolInput("PoolB", "2024-01-01T00:00:00Z", "raydium_v4"),
        ]

        with patch.object(
            harness,
            "_get_prediction_details",
            AsyncMock(
                side_effect=[
                    {
                        "buy_prediction_set": [1],
                        "entry_liquidity_usd": 1234.0,
                        "exit_bucket": None,
                    },
                    {
                        "buy_prediction_set": [],
                        "entry_liquidity_usd": 5678.0,
                        "exit_bucket": None,
                    },
                ]
            ),
        ):
            phase = await harness._validate_predictions(pools, db_core=AsyncMock())

        assert phase.phase_name == "Predictions"
        assert phase.passed is True
        assert phase.checks_performed == 2
        assert phase.checks_passed == 2
        assert phase.issues == []

    @pytest.mark.asyncio
    async def test_validate_predictions_legacy_mode_requires_exit_enrichment_evidence(
        self, tmp_path: Path, harness_factory, validation_config: MagicMock
    ):
        """Legacy mode fails if exit enrichment metadata is absent."""
        csv_path = tmp_path / "pools.csv"
        csv_path.write_text("pool_address,creation_time\nPoolA,2024-01-01T00:00:00Z\n")
        validation_config.ENABLE_EXIT_MODEL_PREDICTIONS = True
        harness = harness_factory(csv_path=csv_path)

        pools = [PoolInput("PoolA", "2024-01-01T00:00:00Z", "raydium_v4")]

        with patch.object(
            harness,
            "_get_prediction_details",
            AsyncMock(
                return_value={
                    "buy_prediction_set": [1],
                    "entry_liquidity_usd": 1234.0,
                    "exit_bucket": None,
                }
            ),
        ):
            phase = await harness._validate_predictions(pools, db_core=AsyncMock())

        assert phase.passed is False
        assert phase.checks_performed == 1
        assert phase.checks_passed == 0
        assert "Exit enrichment missing for PoolA" in phase.issues
        assert "Exit model version missing for PoolA" in phase.issues
        assert "Exit feature hash missing for PoolA" in phase.issues

    @pytest.mark.asyncio
    async def test_validate_predictions_requires_entry_liquidity_evidence(
        self, tmp_path: Path, harness_factory
    ):
        """Fails prediction validation when frontier entry liquidity was not persisted."""
        csv_path = tmp_path / "pools.csv"
        csv_path.write_text("pool_address,creation_time\nPoolA,2024-01-01T00:00:00Z\n")
        harness = harness_factory(csv_path=csv_path)

        pools = [PoolInput("PoolA", "2024-01-01T00:00:00Z", "raydium_v4")]

        with patch.object(
            harness,
            "_get_prediction_details",
            AsyncMock(
                return_value={
                    "buy_prediction_set": [1],
                    "entry_liquidity_usd": None,
                    "exit_bucket": None,
                }
            ),
        ):
            phase = await harness._validate_predictions(pools, db_core=AsyncMock())

        assert phase.passed is False
        assert phase.checks_performed == 1
        assert phase.checks_passed == 0
        assert phase.issues == ["Entry liquidity missing for PoolA"]

    def test_validate_trading_requires_decisions_and_rejection_reasons(
        self, tmp_path: Path, harness_factory
    ):
        """Validates minimum trading evaluation criteria based on result counters."""
        csv_path = tmp_path / "pools.csv"
        csv_path.write_text("pool_address,creation_time\nPoolA,2024-01-01T00:00:00Z\n")
        harness = harness_factory(csv_path=csv_path)

        no_decisions = EnhancedValidationResult(
            success=True,
            pools_processed=1,
            backfill_success=1,
            backfill_failed=0,
            predictions_generated=1,
            buy_signals=0,
            rejections=0,
        )
        phase = harness._validate_trading(no_decisions)
        assert phase.passed is False
        assert "No trading decisions were made" in phase.issues

        missing_reasons = EnhancedValidationResult(
            success=True,
            pools_processed=1,
            backfill_success=1,
            backfill_failed=0,
            predictions_generated=1,
            buy_signals=0,
            rejections=2,
            rejection_reasons={},
        )
        phase = harness._validate_trading(missing_reasons)
        assert phase.passed is False
        assert "Rejections occurred but no reasons were recorded" in phase.issues

        ok = EnhancedValidationResult(
            success=True,
            pools_processed=1,
            backfill_success=1,
            backfill_failed=0,
            predictions_generated=1,
            buy_signals=1,
            rejections=0,
        )
        phase = harness._validate_trading(ok)
        assert phase.passed is True
        assert phase.checks_passed == 2

        rejected_with_reasons = EnhancedValidationResult(
            success=True,
            pools_processed=1,
            backfill_success=1,
            backfill_failed=0,
            predictions_generated=1,
            buy_signals=0,
            rejections=1,
            rejection_reasons={"insufficient_liquidity": 1},
        )
        phase = harness._validate_trading(rejected_with_reasons)
        assert phase.passed is True
        assert phase.checks_passed == 2


class TestResultCollectionAndSuccess:
    @pytest.mark.asyncio
    async def test_collect_pool_results_sets_backfill_and_prediction_status(
        self, tmp_path: Path, harness_factory
    ):
        """Populates `result.pool_results` with per-pool backfill/prediction status details."""
        csv_path = tmp_path / "pools.csv"
        csv_path.write_text("pool_address,creation_time\nPoolA,2024-01-01T00:00:00Z\n")
        harness = harness_factory(csv_path=csv_path)

        pools = [
            PoolInput("PoolA", "2024-01-01T00:00:00Z", "raydium_v4", exit_multiple=2.0),
            PoolInput(
                "PoolB", "2024-01-01T00:00:00Z", "orca_whirlpool", exit_multiple=None
            ),
        ]
        result = EnhancedValidationResult(
            success=True,
            pools_processed=2,
            backfill_success=2,
            backfill_failed=0,
            predictions_generated=1,
            buy_signals=0,
            rejections=0,
        )

        with (
            patch.object(harness, "_count_timeseries", AsyncMock(side_effect=[10, 0])),
            patch.object(
                harness,
                "_get_prediction_details",
                AsyncMock(
                    side_effect=[
                        {
                            "buy_probability": 0.75,
                            "exit_bucket": "2-3x",
                            "buy_prediction_set": "full",
                        },
                        None,
                    ]
                ),
            ),
        ):
            await harness._collect_pool_results(
                pools, db_core=AsyncMock(), result=result
            )

        assert result.pool_results == [
            {
                "pool_address": "PoolA",
                "dex_type": "raydium_v4",
                "expected_exit_multiple": 2.0,
                "timeseries_count": 10,
                "backfill_status": "success",
                "prediction_status": "generated",
                "buy_probability": 0.75,
                "exit_bucket": "2-3x",
                "buy_prediction_set": "full",
                "exit_model_version": None,
                "feature_hash_t30": None,
                "exit_enrichment_status": "not_expected",
            },
            {
                "pool_address": "PoolB",
                "dex_type": "orca_whirlpool",
                "expected_exit_multiple": None,
                "timeseries_count": 0,
                "backfill_status": "failed",
                "prediction_status": "missing",
            },
        ]

    def test_determine_overall_success_matches_phase_and_metric_gates(
        self, tmp_path: Path, harness_factory
    ):
        """Requires all phases pass, and at least predictions (and backfill unless skipped)."""
        csv_path = tmp_path / "pools.csv"
        csv_path.write_text("pool_address,creation_time\nPoolA,2024-01-01T00:00:00Z\n")

        harness = harness_factory(csv_path=csv_path, skip_backfill=False)
        result = EnhancedValidationResult(
            success=False,
            pools_processed=1,
            backfill_success=1,
            backfill_failed=0,
            predictions_generated=1,
            buy_signals=0,
            rejections=0,
            phase_validations=[
                PhaseValidation("Backfill", True, 2, 2),
                PhaseValidation("Predictions", True, 1, 1),
            ],
        )
        assert harness._determine_overall_success(result) is True

        result.predictions_generated = 0
        assert harness._determine_overall_success(result) is False

        result.predictions_generated = 1
        result.backfill_success = 0
        assert harness._determine_overall_success(result) is False

        harness.skip_backfill = True
        assert harness._determine_overall_success(result) is True


class TestBackfillRunner:
    @pytest.mark.asyncio
    async def test_run_backfill_writes_expected_csv_and_invokes_orchestrator(
        self, tmp_path: Path, harness_factory
    ):
        """Formats a backfill CSV for the orchestrator and cleans it up afterward."""
        csv_path = tmp_path / "pools.csv"
        csv_path.write_text("pool_address,creation_time\nPoolA,2024-01-01T00:00:00Z\n")
        harness = harness_factory(csv_path=csv_path)

        pools = [
            PoolInput("PoolA", "2024-01-01 00:00:00", "raydium_v4", exit_multiple=2.5),
            PoolInput(
                "PoolB", "2024-01-01T00:00:00Z", "orca_whirlpool", exit_multiple=None
            ),
        ]

        captured: dict[str, Any] = {}
        harness.config.METRICS_ENABLED = False

        async def _capture_csv(path: str, dry_run: bool) -> None:
            captured["path"] = path
            captured["dry_run"] = dry_run
            captured["content"] = Path(path).read_text()

        orchestrator = MagicMock()
        orchestrator.run_csv = AsyncMock(side_effect=_capture_csv)

        helius_client = MagicMock()
        helius_client.rpc = MagicMock()

        with (
            patch("helios.validation.harness.HeliusConfig") as helius_config,
            patch(
                "helios.validation.harness.HeliusClient", return_value=helius_client
            ) as helius_client_cls,
            patch(
                "helios.validation.harness.BackfillOrchestrator",
                return_value=orchestrator,
            ) as orchestrator_cls,
        ):
            pipeline = AsyncMock()
            result = await harness._run_backfill(pools, pipeline=pipeline)

        assert result == {"success": 2, "failed": 0}

        helius_config.assert_called_once_with(
            api_key=harness.config.HELIUS_API_KEY, rpc_url=harness.config.HELIUS_RPC_URL
        )
        helius_client_cls.assert_called_once()
        orchestrator_cls.assert_called_once_with(
            helius_client.rpc,
            pipeline,
            run_id=ANY,
            duration_minutes=harness.backfill_minutes,
            max_concurrency=25,
            metrics_enabled=harness.config.METRICS_ENABLED,
        )

        assert captured["dry_run"] is False
        assert "pool_address,dex_type,t_inception_utc,note" in captured["content"]
        assert (
            "PoolA,raydium_v4,2024-01-01T00:00:00+00:00,exit_multiple=2.5"
            in captured["content"]
        )
        assert "PoolB,orca_whirlpool,2024-01-01T00:00:00Z," in captured["content"]

        assert not Path(captured["path"]).exists()

    @pytest.mark.asyncio
    async def test_run_backfill_falls_back_to_raw_creation_time_when_parsing_fails(
        self, tmp_path: Path, harness_factory
    ):
        """Keeps the original creation_time when it cannot be parsed into ISO format."""
        csv_path = tmp_path / "pools.csv"
        csv_path.write_text("pool_address,creation_time\nPoolA,not-a-datetime\n")
        harness = harness_factory(csv_path=csv_path)

        pools = [PoolInput("PoolA", "not-a-datetime", "raydium_v4", exit_multiple=None)]
        captured: dict[str, Any] = {}

        async def _capture_csv(path: str, dry_run: bool) -> None:
            captured["path"] = path
            captured["content"] = Path(path).read_text()

        orchestrator = MagicMock()
        orchestrator.run_csv = AsyncMock(side_effect=_capture_csv)

        helius_client = MagicMock()
        helius_client.rpc = MagicMock()

        with (
            patch("helios.validation.harness.HeliusClient", return_value=helius_client),
            patch(
                "helios.validation.harness.BackfillOrchestrator",
                return_value=orchestrator,
            ),
        ):
            await harness._run_backfill(pools, pipeline=AsyncMock())

        assert "PoolA,raydium_v4,not-a-datetime," in captured["content"]
        assert not Path(captured["path"]).exists()

    @pytest.mark.asyncio
    async def test_run_backfill_returns_failure_when_orchestrator_raises_and_cleanup_failure_is_swallowed(
        self, tmp_path: Path, harness_factory
    ):
        """Returns a failure summary on orchestrator errors and never raises on temp-file cleanup errors."""
        csv_path = tmp_path / "pools.csv"
        csv_path.write_text("pool_address,creation_time\nPoolA,2024-01-01T00:00:00Z\n")
        harness = harness_factory(csv_path=csv_path)

        pools = [PoolInput("PoolA", "2024-01-01T00:00:00Z", "raydium_v4")]
        captured: dict[str, Any] = {}

        async def _raise_after_capture(path: str, dry_run: bool) -> None:
            captured["path"] = path
            raise RuntimeError("orchestrator boom")

        orchestrator = MagicMock()
        orchestrator.run_csv = AsyncMock(side_effect=_raise_after_capture)

        helius_client = MagicMock()
        helius_client.rpc = MagicMock()

        with (
            patch("helios.validation.harness.HeliusClient", return_value=helius_client),
            patch(
                "helios.validation.harness.BackfillOrchestrator",
                return_value=orchestrator,
            ),
            patch("helios.validation.harness.os.unlink", side_effect=OSError("nope")),
        ):
            result = await harness._run_backfill(pools, pipeline=AsyncMock())

        assert result == {"success": 0, "failed": 1}
        assert Path(captured["path"]).exists()
        Path(captured["path"]).unlink(missing_ok=True)


class TestDbQueryHelpers:
    @pytest.mark.asyncio
    async def test_check_pool_exists_executes_expected_query(
        self, tmp_path: Path, harness_factory
    ):
        """Queries for pool existence and returns True/False based on results."""
        csv_path = tmp_path / "pools.csv"
        csv_path.write_text("pool_address,creation_time\nPoolA,2024-01-01T00:00:00Z\n")
        harness = harness_factory(csv_path=csv_path)

        db_core = AsyncMock()
        db_core._execute_query_async = AsyncMock(return_value={"1": 1})

        exists = await harness._check_pool_exists("PoolA", db_core=db_core)

        assert exists is True
        db_core._execute_query_async.assert_awaited_once_with(
            "SELECT 1 FROM pools WHERE pool_address = %s", ("PoolA",), fetch="one"
        )

        db_core._execute_query_async.reset_mock()
        db_core._execute_query_async = AsyncMock(return_value=None)
        exists = await harness._check_pool_exists("PoolA", db_core=db_core)
        assert exists is False

    @pytest.mark.asyncio
    async def test_count_timeseries_returns_count_or_zero(
        self, tmp_path: Path, harness_factory
    ):
        """Returns timeseries count when present, otherwise 0."""
        csv_path = tmp_path / "pools.csv"
        csv_path.write_text("pool_address,creation_time\nPoolA,2024-01-01T00:00:00Z\n")
        harness = harness_factory(csv_path=csv_path)

        db_core = AsyncMock()
        db_core._execute_query_async = AsyncMock(return_value={"count": 7})
        count = await harness._count_timeseries("PoolA", db_core=db_core)
        assert count == 7
        db_core._execute_query_async.assert_awaited_once_with(
            "SELECT COUNT(*) as count FROM pool_timeseries WHERE pool_address = %s",
            ("PoolA",),
            fetch="one",
        )

        db_core._execute_query_async.reset_mock()
        db_core._execute_query_async = AsyncMock(return_value=None)
        count = await harness._count_timeseries("PoolA", db_core=db_core)
        assert count == 0

    @pytest.mark.asyncio
    async def test_check_prediction_exists_executes_expected_query(
        self, tmp_path: Path, harness_factory
    ):
        """Queries for prediction existence and returns True/False based on results."""
        csv_path = tmp_path / "pools.csv"
        csv_path.write_text("pool_address,creation_time\nPoolA,2024-01-01T00:00:00Z\n")
        harness = harness_factory(csv_path=csv_path)

        db_core = AsyncMock()
        db_core._execute_query_async = AsyncMock(return_value={"1": 1})
        exists = await harness._check_prediction_exists("PoolA", db_core=db_core)
        assert exists is True
        db_core._execute_query_async.assert_awaited_once_with(
            "SELECT 1 FROM predictions_outbox WHERE pool_address = %s",
            ("PoolA",),
            fetch="one",
        )

        db_core._execute_query_async.reset_mock()
        db_core._execute_query_async = AsyncMock(return_value=None)
        exists = await harness._check_prediction_exists("PoolA", db_core=db_core)
        assert exists is False

    @pytest.mark.asyncio
    async def test_get_prediction_details_executes_expected_query(
        self, tmp_path: Path, harness_factory
    ):
        """Fetches prediction detail row (or None) using the correct DB query."""
        csv_path = tmp_path / "pools.csv"
        csv_path.write_text("pool_address,creation_time\nPoolA,2024-01-01T00:00:00Z\n")
        harness = harness_factory(csv_path=csv_path)

        row = {
            "buy_probability": 0.5,
            "buy_prediction_set": "full",
            "entry_liquidity_usd": 1234.0,
            "exit_bucket": "2-3x",
        }
        db_core = AsyncMock()
        db_core._execute_query_async = AsyncMock(return_value=row)

        result = await harness._get_prediction_details("PoolA", db_core=db_core)

        assert result == row
        called_query = db_core._execute_query_async.call_args.args[0]
        assert "buy_probability" in called_query
        assert "entry_liquidity_usd" in called_query
        assert "feature_hash_t30" in called_query
        assert "FROM predictions_outbox" in called_query
        assert "WHERE pool_address = %s" in called_query
        assert db_core._execute_query_async.call_args.args[1] == ("PoolA",)
        assert db_core._execute_query_async.call_args.kwargs["fetch"] == "one"
