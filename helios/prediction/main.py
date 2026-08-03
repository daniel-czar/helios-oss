# helios/prediction/main.py
"""Main entrypoint for the prediction service."""

import asyncio
import json
import logging
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import List

from helios.config import AppConfig
from helios.database.prediction import PredictionDataAccess
from helios.database.core import DbCore
from helios.monitoring.metrics_base import init_metrics
from helios.prediction.prediction_engine import PredictionEngine
from helios.prediction.model_loader import ModelLoader, ModelLoaderError
from helios.prediction.workers import FrontierPredictionWorker, ExitPredictionWorker
from helios.prediction.metrics import PredictionMetricsManager
from helios.prediction.http_server import setup_http_server as setup_metrics_http
from helios.monitoring.monitoring_utils import setup_logging
from helios.prediction.funnel.activation import (
    DecisionFunnelTopologySummary,
    verify_decision_funnel_activation,
)
from helios.utils.frontier_runtime_contract import (
    FrontierRuntimeContractError,
    FrontierRuntimeFamilyPolicy,
    get_frontier_runtime_family_policy,
)


def _log_best_effort(
    log_call: Callable[..., object], message: str, *args: object, **kwargs: object
) -> None:
    try:
        log_call(message, *args, **kwargs)
    except Exception:
        pass


def _json_preflight_artifacts(
    config: AppConfig, policy: FrontierRuntimeFamilyPolicy
) -> dict[str, str]:
    """Return local JSON artifacts that must be readable before startup proceeds."""

    required: dict[str, str] = {}
    if policy.preflight_frozen_runtime_metadata_json:
        required["FRONTIER_RUNTIME_METADATA_PATH"] = (
            config.FRONTIER_RUNTIME_METADATA_PATH
        )
    if policy.preflight_legacy_feature_order_json:
        required["FEATURE_ORDER_PATH"] = config.FEATURE_ORDER_PATH
    if policy.supports_legacy_faiss_artifacts and config.FRONTIER_USE_FAISS:
        required["EMBEDDING_PARAMS_PATH"] = config.EMBEDDING_PARAMS_PATH
    return required


def _registry_preflight_artifacts(
    config: AppConfig, policy: FrontierRuntimeFamilyPolicy
) -> list[tuple[str, str]]:
    """Return registry artifacts required by the active runtime-family policy."""

    if policy.preflight_decision_funnel_manifest:
        return [
            (
                config.PREDICTION_FUNNEL_ARTIFACT_NAME,
                config.PREDICTION_FUNNEL_ARTIFACT_VERSION,
            )
        ]

    artifacts: list[tuple[str, str]] = []
    if policy.preflight_legacy_frontier_model:
        artifacts.append(
            (
                config.FRONTIER_MODEL_ARTIFACT_NAME,
                config.FRONTIER_MODEL_VERSION,
            )
        )
    if policy.preflight_legacy_calibration:
        artifacts.append(
            (
                config.FRONTIER_CALIBRATION_ARTIFACT_NAME,
                config.FRONTIER_MODEL_VERSION,
            )
        )
    if (
        config.ENABLE_EXIT_MODEL_PREDICTIONS
        and policy.supports_legacy_exit_model_predictions
    ):
        artifacts.append(("exit_model_mcc", config.EXIT_MODEL_VERSION))
    if policy.supports_legacy_faiss_artifacts and config.FRONTIER_USE_FAISS:
        artifacts.extend(
            [
                ("faiss_index", config.FAISS_INDEX_VERSION),
                ("faiss_embedding_labels", config.FAISS_LABELS_VERSION),
            ]
        )
    return artifacts


async def _preflight_db(
    core: DbCore, config: AppConfig, logger: logging.Logger
) -> None:
    """Lightweight DB preflight: verify required tables and uniqueness invariants.

    Fails fast with a clear log if critical schema elements are missing.
    """
    # 1) Required tables used by prediction layer
    required_tables: List[str] = [
        "pools",
        "pool_timeseries",
        "volume_windows_15s",
        "predictions_outbox",
    ]
    # to_regclass returns NULL if the relation doesn't exist
    table_missing = []
    for t in required_tables:
        row = await core._execute_query_async(
            "SELECT to_regclass(%s) AS r", (f"public.{t}",), fetch="one"
        )
        if not row or row.get("r") is None:
            table_missing.append(t)
    if table_missing:
        raise RuntimeError(f"Missing required tables: {', '.join(table_missing)}")

    # 2) Uniqueness constraints
    # predictions_outbox.pool_address must be unique (enables ON CONFLICT and prevents dupes)
    uniq_po = await core._execute_query_async(
        """
        SELECT COUNT(*) AS cnt
        FROM information_schema.table_constraints tc
        JOIN information_schema.constraint_column_usage ccu
          ON tc.constraint_name = ccu.constraint_name
        WHERE tc.table_name = 'predictions_outbox'
          AND tc.constraint_type IN ('UNIQUE','PRIMARY KEY')
          AND ccu.column_name = 'pool_address'
        """,
        fetch="one",
    )
    if not uniq_po or int(uniq_po["cnt"]) < 1:
        raise RuntimeError("Unique constraint missing: predictions_outbox.pool_address")

    # pool_timeseries unique over (pool_address, timestamp)
    uniq_pt = await core._execute_query_async(
        """
        SELECT tc.constraint_name
        FROM information_schema.table_constraints tc
        JOIN information_schema.constraint_column_usage ccu
          ON tc.constraint_name = ccu.constraint_name
        WHERE tc.table_name = 'pool_timeseries'
          AND tc.constraint_type = 'UNIQUE'
        GROUP BY tc.constraint_name
        HAVING SUM(CASE WHEN ccu.column_name = 'pool_address' THEN 1 ELSE 0 END) > 0
           AND SUM(CASE WHEN ccu.column_name = 'timestamp' THEN 1 ELSE 0 END) > 0
        """,
        fetch="one",
    )
    if not uniq_pt:
        raise RuntimeError(
            "Unique constraint missing: pool_timeseries (pool_address,timestamp)"
        )

    required_prediction_columns = ["entry_liquidity_usd", "queue_disposition"]
    pred_cols = await core._execute_query_async(
        """
        SELECT column_name
        FROM information_schema.columns
        WHERE table_name = 'predictions_outbox'
          AND column_name = ANY(%s)
        """,
        (required_prediction_columns,),
        fetch="all",
    )
    pred_present = {row["column_name"] for row in (pred_cols or [])}
    missing_prediction_cols = [
        column for column in required_prediction_columns if column not in pred_present
    ]
    if missing_prediction_cols:
        raise RuntimeError(
            "Missing required columns on predictions_outbox: "
            f"{', '.join(missing_prediction_cols)}"
        )

    _log_best_effort(
        logger.info,
        "DB preflight OK: canonical dense prediction tables and constraints present",
    )


async def _main_async() -> None:
    """
    Initializes and runs the concurrent prediction workers and metrics manager.
    """
    worker_id = str(uuid.uuid4())[:8]
    logger = logging.getLogger(__name__)
    core = None  # Ensure core is defined for the finally block

    try:
        config = AppConfig()
        config.WORKER_ID = worker_id  # Inject worker ID for logging

        # setup_logging must be called after config is loaded
        setup_logging(config)
        runtime_policy = get_frontier_runtime_family_policy(config)

        _log_best_effort(
            logger.info, f"Starting Prediction Service with instance ID: {worker_id}"
        )
        _log_best_effort(
            logger.info,
            "Prediction mode resolved to %s",
            (
                "legacy_exit_enabled"
                if config.ENABLE_EXIT_MODEL_PREDICTIONS
                else "frontier_only"
            ),
        )
        _log_best_effort(
            logger.info,
            "Frontier runtime family resolved to %s",
            runtime_policy.runtime_family,
        )

        # Preflight: validate required local JSON artifacts exist and are readable
        try:
            if (
                config.ENABLE_EXIT_MODEL_PREDICTIONS
                and not runtime_policy.supports_legacy_exit_model_predictions
            ):
                raise RuntimeError(
                    "ENABLE_EXIT_MODEL_PREDICTIONS=true is unsupported for "
                    f"{runtime_policy.runtime_family} frontier runtime"
                )
            required = _json_preflight_artifacts(config, runtime_policy)
            json_checked: list[str] = []
            for name, path in required.items():
                p = Path(path)
                if not p.exists():
                    raise FileNotFoundError(
                        f"Missing required artifact {name} at '{path}'. "
                        f"MODEL_DIR={getattr(config, 'MODEL_DIR', '')}."
                    )
                # Basic JSON sanity to fail fast on broken mounts
                with p.open("r") as f:
                    json.load(f)
                json_checked.append(f"{name}:{path}")
        except Exception as e:
            _log_best_effort(logger.critical, f"Prediction preflight failed: {e}")
            raise

        core = DbCore(config.DATABASE_URL, config)
        init_metrics("prediction", enabled=config.METRICS_ENABLED)
        # DB schema preflight
        await _preflight_db(core, config, logger)
        prediction_dal = PredictionDataAccess(core)

        # Preflight: verify registry-backed model artifacts are present and intact
        validated: list[str] = []
        decision_funnel_summary: DecisionFunnelTopologySummary | None = None
        try:
            loader = ModelLoader(prediction_dal, config.MODEL_DIR)
            artifacts = _registry_preflight_artifacts(config, runtime_policy)
            for name, version in artifacts:
                artifact = loader.get_artifact(name, version)
                if runtime_policy.preflight_decision_funnel_manifest:
                    verification = verify_decision_funnel_activation(
                        artifact,
                        artifact_loader=loader.get_artifact,
                    )
                    if not verification.ok:
                        raise RuntimeError(
                            "Decision funnel activation verification failed: "
                            + "; ".join(verification.issues)
                        )
                    decision_funnel_summary = verification.summary
                validated.append(f"{name}:{version}")
        except (
            FrontierRuntimeContractError,
            ModelLoaderError,
            RuntimeError,
        ) as e:
            _log_best_effort(
                logger.critical, f"Prediction artifact preflight failed: {e}"
            )
            raise

        # Single preflight summary
        try:
            json_summary = ", ".join(json_checked) if json_checked else "<none>"
            art_summary = ", ".join(validated) if validated else "<none>"
            _log_best_effort(
                logger.info,
                "Prediction preflight summary: MODEL_DIR=%s | JSON=[%s] | artifacts=[%s]",
                getattr(config, "MODEL_DIR", ""),
                json_summary,
                art_summary,
            )
            if decision_funnel_summary is not None:
                _log_best_effort(
                    logger.info,
                    "Decision funnel activation summary: %s",
                    decision_funnel_summary.compact_log_line(),
                )
        except Exception:
            # Best-effort summary; ignore formatting issues
            pass

        prediction_engine = PredictionEngine(prediction_dal, config)

        # Instantiate and inject the Metrics Manager
        metrics_manager = PredictionMetricsManager(config)
        if decision_funnel_summary is not None:
            metrics_manager.set_decision_funnel_topology_summary(
                decision_funnel_summary
            )

        frontier_worker = FrontierPredictionWorker(
            prediction_dal, prediction_engine, config, metrics_manager
        )
        coroutines = [
            frontier_worker.run(),
            metrics_manager.run_heartbeat_loop(),
        ]
        if config.ENABLE_EXIT_MODEL_PREDICTIONS:
            exit_worker = ExitPredictionWorker(
                prediction_dal, prediction_engine, config, metrics_manager
            )
            coroutines.insert(1, exit_worker.run())
        else:
            _log_best_effort(
                logger.info,
                "Exit model predictions disabled; running frontier-only prediction service.",
            )

        # Start metrics HTTP server (minimal FastAPI app)
        try:
            await setup_metrics_http(config)
        except Exception as e:
            _log_best_effort(
                logger.warning,
                f"Prediction metrics HTTP server failed to start: {e}",
            )

        # Run workers and heartbeat concurrently
        await asyncio.gather(*coroutines)

    except Exception as e:
        _log_best_effort(
            logger.critical,
            f"Prediction Service failed to start or crashed: {e}",
            exc_info=True,
        )
    finally:
        _log_best_effort(logger.info, "Prediction Service is shutting down.")
        if "core" in locals() and core:
            core.close_pool()


def main() -> None:
    """Synchronous wrapper for the main async function."""
    try:
        asyncio.run(_main_async())
    except KeyboardInterrupt:
        print("\nPrediction Service stopped by user.")


if __name__ == "__main__":
    main()
