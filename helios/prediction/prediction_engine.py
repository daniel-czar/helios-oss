# helios/prediction/prediction_engine.py
"""Prediction engine supporting both legacy and frozen frontier runtimes."""

import asyncio
import logging
import pandas as pd
import numpy as np
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, NotRequired, SupportsFloat, TypedDict, cast

from helios.database.prediction import PredictionDataAccess
from helios.config import AppConfig
from helios.constants import EXIT_WINDOW_MINUTES
from helios.prediction.dense_frame_shadow import shadow_fetch_dense_15s_base_frame
import mapie
from mapie.classification import SplitConformalClassifier

from .model_loader import ModelLoader, ModelLoaderError
from .feature_builder import (
    CANONICAL_DENSE_FRONTIER_FEATURE_ORDER,
    FeatureBuilder,
    FeatureBuilderError,
)
from .frozen_t2_model_inference import (
    FEATURE_COLS_V3_K4,
    REQUIRED_WINDOW_COLS,
    apply_entry_gate,
    compute_features,
    decide,
    resolve_price_direction,
    score_pool,
)
from .runtime_companion import (
    RuntimeCompanionError,
    build_runtime_prediction_set_classifier,
)
from helios.prediction.funnel.contracts import (
    DecisionFunnelExecutionError,
    DecisionFunnelRetryableNoDecisionError,
)
from helios.prediction.funnel.runner import DecisionFunnelRunner
from helios.utils.frontier_runtime_contract import (
    DECISION_FUNNEL_V1_RUNTIME_FAMILY,
    FROZEN_T2_BINARY_RUNTIME_FAMILY,
    FrontierRuntimeContract,
    FrontierRuntimeContractError,
    load_frontier_runtime_contract,
    get_frontier_runtime_family_policy,
)

# --- Custom Data Structures ---


class PredictionResult(TypedDict):
    """A structured dictionary for the complete two-stage prediction result.

    This TypedDict defines the data structure that `generate_prediction` returns,
    which contains all the necessary information to populate a record in the
    `predictions_outbox` table.
    """

    pool_address: str
    buy_probability: float | None
    buy_prediction_set: List[int]
    exit_bucket: int
    frontier_model_version: str | None
    exit_model_version: str | None
    feature_hash_t15: str | None
    feature_hash_t30: str | None
    main_token_address: str
    entry_liquidity_usd: float | None
    queue_disposition: NotRequired[str]
    decision_funnel_version: NotRequired[str | None]
    decision_route: NotRequired[str | None]
    decision_reason: NotRequired[str | None]
    decision_trace: NotRequired[dict[str, object] | None]
    sidecar_versions: NotRequired[dict[str, object] | None]
    sidecar_provenance: NotRequired[list[dict[str, object]] | None]
    exit_policy_id: NotRequired[str | None]
    exit_policy_version: NotRequired[str | None]
    exit_target_multiple: NotRequired[float | None]
    exit_max_hold_seconds: NotRequired[int | None]


class PredictionError(Exception):
    """Base exception for the PredictionEngine module."""

    pass


# --- PredictionEngine Class ---


class PredictionEngine:
    """Core ML prediction engine that generates trading signals from feature data.

    This class acts as the central orchestrator for generating a complete, two-stage
    prediction for a single liquidity pool. It integrates the `FeatureBuilder`
    and `ModelLoader` to perform the end-to-end prediction process:
    1.  Generates features for the T+15 minute window (for the BUY signal).
    2.  Generates features for the T+30 minute window (for the SELL signal).
    3.  Loads the appropriate ML models and artifacts.
    4.  Runs inference to produce a BUY probability, a runtime prediction set,
        and a SELL target (exit_bucket).

    Adheres to WP-P3 and ADR-41.
    """

    frontier_bundle_feature_columns: list[str] | None
    frontier_imputation_values: dict[str, float]
    frontier_model: Any
    _base_frontier_model: Any

    def _log_best_effort(
        self, method_name: str, message: object, *args: object, **kwargs: object
    ) -> None:
        """Keep logging failures from changing prediction control flow."""
        log_method = getattr(self.logger, method_name)
        try:
            log_method(message, *args, **kwargs)
        except Exception:
            pass

    @staticmethod
    def _extract_entry_liquidity_usd(features: Dict[str, Any]) -> float | None:
        """Extract the frozen ex-ante entry liquidity from the frontier feature set."""
        raw_value = features.get("entry_liquidity_usd")
        if raw_value is None:
            raw_value = features.get("liq_at_cutoff")
        if raw_value is None:
            raw_value = features.get("liquidity_usd_locf_step_03")
        if raw_value is None:
            return None
        try:
            return float(raw_value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _coerce_optional_float(raw_value: object) -> float | None:
        """Parse one numeric feature value while preserving missingness."""

        if raw_value is None:
            return None
        if isinstance(raw_value, (int, float, str)):
            try:
                return float(raw_value)
            except (TypeError, ValueError):
                return None
        if hasattr(raw_value, "__float__"):
            try:
                return float(cast(SupportsFloat, raw_value))
            except (TypeError, ValueError):
                return None
        try:
            return float(str(raw_value))
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _frozen_t2_dense_rows(cutoff_minutes: int) -> int:
        """Return a safe dense-frame row count for the frozen T+2 runtime."""

        return max(12, int((cutoff_minutes * 60) / 15) + 4)

    def _build_frozen_t2_windows_df(
        self,
        *,
        dense_frame: pd.DataFrame,
        creation_time: datetime,
        pool_metadata: Mapping[str, Any],
    ) -> pd.DataFrame:
        """Adapt the dense 15s base frame to the frozen T+2 window schema."""

        required_dense_columns = {
            "grid_ts",
            "price_state",
            "price_state_inverse",
            "liquidity_usd",
            "volume_15s_usd",
            "buy_volume_15s_usd",
            "sell_volume_15s_usd",
            "swap_count_15s",
            "unique_traders_15s",
            "unique_traders_24h",
        }
        missing_columns = required_dense_columns.difference(dense_frame.columns)
        if missing_columns:
            raise FeatureBuilderError(
                "Frozen T+2 dense frame is missing required columns: "
                f"{sorted(missing_columns)}"
            )

        creation_time_utc = (
            creation_time
            if creation_time.tzinfo is not None
            else creation_time.replace(tzinfo=timezone.utc)
        )

        windows_df = dense_frame.copy()
        windows_df["timestamp"] = pd.to_datetime(windows_df["grid_ts"], utc=True)
        windows_df["seconds_since_creation"] = (
            windows_df["timestamp"] - creation_time_utc
        ).dt.total_seconds()
        windows_df = windows_df[windows_df["seconds_since_creation"] >= 0].copy()

        price_column = resolve_price_direction(dict(pool_metadata))
        source_price_column = (
            "price_state"
            if price_column == "token1_price_vs_token2"
            else "price_state_inverse"
        )
        windows_df["price_memecoin_in_sol"] = windows_df[source_price_column]
        windows_df["tx_count_15s"] = windows_df["swap_count_15s"]

        return windows_df[list(REQUIRED_WINDOW_COLS)].sort_values("timestamp")

    def _generate_frozen_t2_frontier_prediction(
        self,
        pool_address: str,
        creation_time: datetime,
    ) -> Dict[str, Any]:
        """Generate one frozen T+2 frontier prediction using the vendored contract."""

        contract = self.frontier_runtime_contract
        if contract is None:
            raise PredictionError("Frozen T+2 runtime contract was not initialized")

        pool_metadata = self.prediction_dal.get_pool_frontier_metadata(pool_address)
        dense_frame = self.prediction_dal.get_dense_15s_base_frame_df(
            pool_id=pool_address,
            grid_ts_end=creation_time + timedelta(minutes=contract.cutoff_minutes),
            rows=self._frozen_t2_dense_rows(contract.cutoff_minutes),
        )
        if dense_frame.empty:
            raise FeatureBuilderError(
                f"No dense 15s frame rows found for frozen T+2 pool {pool_address}"
            )

        windows_df = self._build_frozen_t2_windows_df(
            dense_frame=dense_frame,
            creation_time=creation_time,
            pool_metadata=pool_metadata,
        )
        if windows_df.empty:
            raise FeatureBuilderError(
                f"Frozen T+2 window assembly produced zero rows for {pool_address}"
            )

        features = compute_features(
            windows_df,
            cutoff_minutes=contract.cutoff_minutes,
        )
        feature_payload = {
            feature_name: self._coerce_optional_float(features.get(feature_name))
            for feature_name in FEATURE_COLS_V3_K4
        }
        feature_hash = FeatureBuilder._calculate_feature_hash(feature_payload)

        gate = apply_entry_gate(
            features,
            min_liq_usd=contract.thresholds.entry_liq_min_usd,
        )
        if gate["decision"] == "skip":
            raise PredictionError(
                "Frozen T+2 entry gate rejected a pool that should have been filtered before scoring"
            )

        score = score_pool(features, self._base_frontier_model)
        decision_payload = decide(
            score,
            threshold=contract.thresholds.decision_threshold_p,
        )
        buy_prediction_set = [1] if decision_payload["decision"] == "trade" else [0]

        return {
            "buy_probability": score,
            "buy_prediction_set": buy_prediction_set,
            "feature_hash_t15": feature_hash,
            "frontier_model_version": self.config.FRONTIER_MODEL_VERSION,
            # Compatibility note: the field name remains `feature_hash_t15`
            # for storage/reporting continuity, but the hash now covers the
            # frozen T+2 34-feature vector.
            "entry_liquidity_usd": self._extract_entry_liquidity_usd(
                {"liq_at_cutoff": gate.get("liq_at_cutoff")}
            ),
        }

    @staticmethod
    def _ensure_mapie_v1_available() -> None:
        """Require MAPIE v1 only when the parquet-calibration path is active."""

        try:
            mapie_ver = tuple(int(x) for x in mapie.__version__.split(".")[:2])
        except Exception:
            mapie_ver = (0, 0)
        if mapie_ver < (1, 0):
            raise RuntimeError(
                f"MAPIE>=1.0.0 required; found {mapie.__version__}. "
                "Please pin mapie>=1.0.0,<1.1.0 and rebuild the image/environment."
            )

    def _resolve_positive_class_index(self) -> None:
        """Cache the positive-class probability column for the frontier model."""

        classes = getattr(self._base_frontier_model, "classes_", None)
        if classes is None and hasattr(self._base_frontier_model, "named_steps"):
            for step in self._base_frontier_model.named_steps.values():
                if hasattr(step, "classes_"):
                    classes = step.classes_
                    break
        if classes is None:
            self._log_best_effort(
                "warning",
                "Unable to locate `classes_` on base model, assuming binary [0,1]",
            )
            self._pos_idx = 1
            return

        try:
            arr = np.atleast_1d(np.asarray(classes))
            idxs = np.flatnonzero(arr == 1)
            if idxs.size:
                self._pos_idx = int(idxs[0])
                return
            idxs_true = np.flatnonzero(arr == True)  # noqa: E712
            if idxs_true.size:
                self._pos_idx = int(idxs_true[0])
                return
            if arr.size == 2 and np.issubdtype(arr.dtype, np.number):
                self._pos_idx = int(np.argmax(arr))
                return
        except Exception:
            pass

        self._pos_idx = 1

    def _extract_frontier_estimator(self, artifact: Any) -> Any:
        """Resolve the serving estimator from either a direct artifact or bundle."""

        if isinstance(artifact, dict):
            models_by_head = artifact.get("models_by_head")
            if (
                not isinstance(models_by_head, dict)
                or "buy_binary" not in models_by_head
            ):
                raise PredictionError(
                    "Frontier model bundle is missing models_by_head['buy_binary']"
                )
            feature_columns = artifact.get("feature_columns")
            if not isinstance(feature_columns, list):
                raise PredictionError(
                    "Frontier model bundle is missing feature_columns metadata"
                )
            self.frontier_bundle_feature_columns = [
                str(value) for value in feature_columns
            ]
            preprocessing_state = artifact.get("preprocessing_state")
            if isinstance(preprocessing_state, dict):
                raw_imputation_values = preprocessing_state.get("imputation_values", {})
                if isinstance(raw_imputation_values, dict):
                    self.frontier_imputation_values = {
                        str(key): float(value)
                        for key, value in raw_imputation_values.items()
                    }
            return models_by_head["buy_binary"]
        return artifact

    def _prepare_frontier_features(self, features: pd.DataFrame) -> pd.DataFrame:
        """Apply artifact-declared frontier preprocessing before inference."""

        prepared = features.copy()
        if self.frontier_imputation_values:
            fill_values = {
                column: value
                for column, value in self.frontier_imputation_values.items()
                if column in prepared.columns
            }
            if fill_values:
                prepared = prepared.fillna(value=fill_values)
        return prepared

    def __init__(self, prediction_dal: PredictionDataAccess, config: AppConfig):
        """Initialize the prediction engine with models and feature builder.

        This constructor is responsible for loading all necessary artifacts
        (models, companions, FAISS index) using the `ModelLoader`, initializing
        the frontier prediction-set wrapper, and setting up the `FeatureBuilder`.
        """
        self.config = config
        self.prediction_dal = prediction_dal
        self.logger = logging.getLogger(__name__)
        self._log_best_effort("info", "Initializing PredictionEngine...")
        self.enable_exit_model_predictions = config.ENABLE_EXIT_MODEL_PREDICTIONS
        requested_frontier_use_faiss = bool(config.FRONTIER_USE_FAISS)
        self.frontier_use_faiss = requested_frontier_use_faiss
        self.frontier_runtime_policy = get_frontier_runtime_family_policy(config)
        self.frontier_runtime_family_is_frozen_t2 = (
            self.frontier_runtime_policy.runtime_family
            == FROZEN_T2_BINARY_RUNTIME_FAMILY
        )
        self.frontier_runtime_family_is_decision_funnel_v1 = (
            self.frontier_runtime_policy.runtime_family
            == DECISION_FUNNEL_V1_RUNTIME_FAMILY
        )
        self.frontier_model_artifact_name = config.FRONTIER_MODEL_ARTIFACT_NAME
        self.frontier_calibration_artifact_name = (
            config.FRONTIER_CALIBRATION_ARTIFACT_NAME
        )
        self.frontier_bundle_feature_columns = None
        self.frontier_imputation_values = {}
        self.frontier_runtime_contract: FrontierRuntimeContract | None = None
        self.decision_funnel_runner: DecisionFunnelRunner | None = None
        self.exit_model = None

        try:
            # 1. Initialize the model loader
            self.model_loader = ModelLoader(prediction_dal, config.MODEL_DIR)

            if self.frontier_runtime_family_is_decision_funnel_v1:
                if self.enable_exit_model_predictions:
                    raise PredictionError(
                        "ENABLE_EXIT_MODEL_PREDICTIONS=true is unsupported for decision_funnel_v1 frontier runtime"
                    )
                manifest_payload = self.model_loader.get_artifact(
                    config.PREDICTION_FUNNEL_ARTIFACT_NAME,
                    config.PREDICTION_FUNNEL_ARTIFACT_VERSION,
                )
                self.decision_funnel_runner = (
                    DecisionFunnelRunner.from_manifest_payload(
                        manifest_payload,
                        model_artifact_loader=self.model_loader.get_artifact,
                        package_loader=self.model_loader.get_artifact,
                    )
                )
                setattr(
                    self.config,
                    "PREDICTION_FUNNEL_RUNTIME_VERSION",
                    self.decision_funnel_runner.runtime_version,
                )
                self.frontier_model = None
                self._base_frontier_model = None
                self.frontier_uses_dense_trajectory = False
                self.frontier_use_faiss = False
                self.embedding_params = None
                self._log_best_effort(
                    "info",
                    "PredictionEngine initialized in decision_funnel_v1 frontier runtime family",
                )
                self._log_best_effort(
                    "info", "PredictionEngine initialized successfully"
                )
                return

            # 2. Load the base frontier model (not prediction-set wrapped yet)
            # Keep a direct handle for probabilities to avoid wrapper internals.
            frontier_model_artifact = self.model_loader.get_artifact(
                self.frontier_model_artifact_name,
                config.FRONTIER_MODEL_VERSION,
            )
            if self.frontier_runtime_family_is_frozen_t2:
                base_frontier_model = frontier_model_artifact
            else:
                base_frontier_model = self._extract_frontier_estimator(
                    frontier_model_artifact
                )
            self._base_frontier_model = (
                base_frontier_model  # Store reference for probability extraction
            )
            self._resolve_positive_class_index()

            if self.frontier_runtime_family_is_frozen_t2:
                if self.enable_exit_model_predictions:
                    raise PredictionError(
                        "ENABLE_EXIT_MODEL_PREDICTIONS=true is unsupported for frozen_t2_binary frontier runtime"
                    )
                self.frontier_runtime_contract = load_frontier_runtime_contract(
                    config.FRONTIER_RUNTIME_METADATA_PATH
                )
                if (
                    config.FRONTIER_WINDOW_MINUTES
                    != self.frontier_runtime_contract.cutoff_minutes
                ):
                    raise PredictionError(
                        "Frozen T+2 runtime contract mismatch: "
                        f"FRONTIER_WINDOW_MINUTES={config.FRONTIER_WINDOW_MINUTES} "
                        f"but metadata cutoff_minutes={self.frontier_runtime_contract.cutoff_minutes}"
                    )
                self.feature_builder = FeatureBuilder(prediction_dal)
                self.frontier_model = self._base_frontier_model
                self.frontier_uses_dense_trajectory = False
                self.frontier_use_faiss = False
                self.embedding_params = None
                self._log_best_effort(
                    "info",
                    "PredictionEngine initialized in frozen_t2_binary frontier runtime family",
                )
            else:
                # 3. Load the frontier companion artifact
                frontier_companion = self.model_loader.get_artifact(
                    self.frontier_calibration_artifact_name,
                    config.FRONTIER_MODEL_VERSION,
                )

                # 4. Load the canonical feature order
                with open(config.FEATURE_ORDER_PATH, "r") as f:
                    self.feature_order = json.load(f)

                # Verify frontier feature order against the selected runtime family
                expected_features = self.feature_order["frontier_model"]
                if (
                    self.frontier_bundle_feature_columns is not None
                    and self.frontier_bundle_feature_columns != expected_features
                ):
                    raise PredictionError(
                        "Frontier model bundle feature order mismatch. "
                        f"Expected: {expected_features}, Got: {self.frontier_bundle_feature_columns}"
                    )
                self.frontier_uses_dense_trajectory = (
                    tuple(expected_features) == CANONICAL_DENSE_FRONTIER_FEATURE_ORDER
                )
                frontier_requires_faiss = "winner_neighbor_ratio" in expected_features
                if frontier_requires_faiss and not requested_frontier_use_faiss:
                    raise PredictionError(
                        "Frontier artifact configuration mismatch: "
                        f"feature_order requires winner_neighbor_ratio={frontier_requires_faiss} "
                        f"but FRONTIER_USE_FAISS={requested_frontier_use_faiss}."
                    )
                self.frontier_use_faiss = (
                    requested_frontier_use_faiss
                    and not self.frontier_uses_dense_trajectory
                )

                # 5. Load optional FAISS artifacts
                faiss_index = None
                faiss_embedding_labels = None
                self.embedding_params = None
                if self.frontier_use_faiss:
                    faiss_index = self.model_loader.get_artifact(
                        "faiss_index", config.FAISS_INDEX_VERSION
                    )
                    faiss_embedding_labels = self.model_loader.get_artifact(
                        "faiss_embedding_labels", config.FAISS_LABELS_VERSION
                    )
                    with open(config.EMBEDDING_PARAMS_PATH, "r") as f:
                        self.embedding_params = json.load(f)

                # 6. Initialize FeatureBuilder with optional FAISS components
                self.feature_builder = FeatureBuilder(
                    prediction_dal,
                    faiss_index,
                    faiss_embedding_labels,
                    embedding_params=self.embedding_params,
                )

                # 7. Create the frontier prediction-set wrapper
                try:
                    if isinstance(frontier_companion, pd.DataFrame):
                        self._ensure_mapie_v1_available()
                        X_calib = frontier_companion.drop("label", axis=1)
                        y_calib = frontier_companion["label"].values
                        if len(X_calib) == 0:
                            raise PredictionError(
                                "Calibration set is empty. Cannot initialize frontier prediction sets without calibration data."
                            )
                        calib_features = X_calib.columns.tolist()
                        if calib_features != expected_features:
                            raise PredictionError(
                                f"Calibration set feature mismatch. "
                                f"Expected: {expected_features}, Got: {calib_features}"
                            )

                        self.frontier_model = SplitConformalClassifier(
                            estimator=base_frontier_model,
                            prefit=True,
                            conformity_score="lac",
                            confidence_level=getattr(config, "CONFIDENCE_LEVEL", 0.95),
                        )
                        self.frontier_model.conformalize(X_calib, y_calib)
                        for attr in ("predict_set", "conformalize"):
                            if not hasattr(self.frontier_model, attr):
                                raise RuntimeError(
                                    f"MAPIE v1 API missing: `{attr}` not found."
                                )
                        self._log_best_effort(
                            "info",
                            "Frontier model initialized successfully from parquet calibration companion",
                        )
                    elif isinstance(frontier_companion, dict):
                        companion_feature_order = frontier_companion.get(
                            "feature_order"
                        )
                        if (
                            companion_feature_order is not None
                            and list(companion_feature_order) != expected_features
                        ):
                            raise PredictionError(
                                "Runtime companion feature order mismatch. "
                                f"Expected: {expected_features}, Got: {companion_feature_order}"
                            )
                        self.frontier_model = build_runtime_prediction_set_classifier(
                            estimator=base_frontier_model,
                            payload=frontier_companion,
                            positive_class_index=self._pos_idx,
                        )
                        self._log_best_effort(
                            "info",
                            "Frontier model initialized from runtime companion payload",
                        )
                    else:
                        raise PredictionError(
                            "Unsupported frontier companion artifact type: "
                            f"{type(frontier_companion).__name__}"
                        )
                except (RuntimeCompanionError, KeyError, ValueError) as e:
                    self._log_best_effort(
                        "critical",
                        "Failed to initialize frontier runtime companion: %s",
                        e,
                    )
                    raise PredictionError(
                        "Frontier prediction-set initialization failed - check runtime companion compatibility"
                    ) from e
                except RuntimeError:
                    raise
                except PredictionError:
                    raise
                except Exception as e:
                    self._log_best_effort(
                        "critical", f"Failed to initialize frontier prediction set: {e}"
                    )
                    raise PredictionError(
                        "Frontier prediction-set initialization failed - check calibration set compatibility"
                    ) from e

                # 8. Load the exit model (no prediction-set wrapper needed)
                if self.enable_exit_model_predictions:
                    self.exit_model = self.model_loader.get_artifact(
                        "exit_model_mcc", config.EXIT_MODEL_VERSION
                    )
                else:
                    self._log_best_effort(
                        "info",
                        "Exit model predictions disabled; skipping exit artifact load.",
                    )

                # Note: embedding_params already loaded above for FeatureBuilder

            self._log_best_effort("info", "PredictionEngine initialized successfully")

        except (
            DecisionFunnelExecutionError,
            FrontierRuntimeContractError,
            ModelLoaderError,
            FileNotFoundError,
            json.JSONDecodeError,
        ) as e:
            self._log_best_effort(
                "critical",
                f"CRITICAL: Failed to initialize PredictionEngine: {e}",
                exc_info=True,
            )
            raise PredictionError(
                "Failed to initialize PredictionEngine due to artifact loading error"
            ) from e

    def _require_exit_predictions_enabled(self) -> None:
        """Fail loudly when legacy exit prediction is disabled."""

        if not self.enable_exit_model_predictions or self.exit_model is None:
            raise PredictionError(
                "Exit model predictions disabled by ENABLE_EXIT_MODEL_PREDICTIONS=false"
            )

    def _maybe_schedule_dense_15s_shadow_fetch(
        self,
        *,
        pool_address: str,
        creation_time: datetime,
    ) -> None:
        if not getattr(self.config, "PREDICTION_USE_DENSE_15S_FRAME", False):
            return

        async def _run() -> None:
            await shadow_fetch_dense_15s_base_frame(
                dal=self.prediction_dal,
                pool_id=pool_address,
                creation_time=creation_time,
                frontier_window_minutes=self.config.FRONTIER_WINDOW_MINUTES,
            )

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

        if loop and loop.is_running():
            loop.create_task(_run())
            return

        # Sync contexts (e.g., CLI/manual calls): do nothing.
        # The prediction service runs via async workers where a loop is present.

    def generate_prediction(
        self, pool_address: str, main_token_address: str, creation_time: datetime
    ) -> PredictionResult:
        """Generate a complete two-stage ML prediction for a given pool.

        This is the main public method of the engine. It performs the full,
        end-to-end prediction pipeline for a single pool, encompassing both the
        T+15 "frontier" (buy) prediction and the T+30 "exit" (sell) prediction.

        Args:
            pool_address: The address of the liquidity pool.
            main_token_address: The address of the non-quote token.
            creation_time: The creation timestamp of the pool.

        Returns:
            A `PredictionResult` TypedDict containing all prediction outputs.

        Raises:
            PredictionError: If any stage of the feature building or model
                inference process fails.
        """
        if (
            self.frontier_runtime_family_is_frozen_t2
            or self.frontier_runtime_family_is_decision_funnel_v1
        ):
            raise PredictionError(
                "generate_prediction() is unsupported for this frontier runtime"
            )
        self._require_exit_predictions_enabled()
        self._log_best_effort(
            "info", f"Generating full prediction for pool {pool_address}..."
        )

        try:
            self._maybe_schedule_dense_15s_shadow_fetch(
                pool_address=pool_address,
                creation_time=creation_time,
            )

            # 1. Generate features for Frontier Model (t=FRONTIER_WINDOW), including FAISS
            frontier_delta = timedelta(minutes=self.config.FRONTIER_WINDOW_MINUTES)
            if self.frontier_uses_dense_trajectory:
                features_t15_dict = (
                    self.feature_builder.build_dense_frontier_features_for_pool(
                        pool_address,
                        creation_time,
                        frontier_delta,
                    )
                )
            else:
                features_t15_dict = self.feature_builder.build_features_for_pool(
                    pool_address,
                    main_token_address,
                    creation_time,
                    t_predict_delta=frontier_delta,
                    include_faiss_feature=self.frontier_use_faiss,
                )

            # 2. Generate features for Exit Model (t=EXIT_WINDOW), excluding FAISS
            features_t30_dict = self.feature_builder.build_features_for_pool(
                pool_address,
                main_token_address,
                creation_time,
                t_predict_delta=timedelta(minutes=EXIT_WINDOW_MINUTES),
                include_faiss_feature=False,  # Exit model doesn't use FAISS
            )

            # 3. Prepare DataFrames with enforced column order
            frontier_order = self.feature_order["frontier_model"]
            features_t15_df = pd.DataFrame([features_t15_dict])[frontier_order]
            frontier_features_prepared = self._prepare_frontier_features(
                features_t15_df
            )

            exit_order = self.feature_order["exit_model"]
            features_t30_df = pd.DataFrame([features_t30_dict])[exit_order]

            # 4. Run inference for Frontier Model (prediction-set companion)
            self._log_best_effort(
                "debug", f"Running Frontier Model inference for {pool_address}"
            )

            # Prediction set from the configured runtime companion
            y_pred, buy_prediction_set_raw = self.frontier_model.predict_set(
                frontier_features_prepared
            )
            buy_prediction_set = [
                i
                for i, present in enumerate(buy_prediction_set_raw[0, :, 0])
                if present
            ]

            # Probability from the ORIGINAL base estimator (decoupled from wrapper internals)
            try:
                base_probs = self._base_frontier_model.predict_proba(
                    frontier_features_prepared
                )
            except Exception as e:
                self._log_best_effort(
                    "error",
                    f"Frontier base model predict_proba failed for {pool_address}: {e}",
                )
                raise PredictionError("Frontier model prediction failed") from e
            buy_probability = float(base_probs[0, self._pos_idx])

            # 5. Run inference for Exit Model (standard multiclass)
            self._log_best_effort(
                "debug", f"Running Exit Model inference for {pool_address}"
            )
            exit_model = self.exit_model
            if exit_model is None:
                raise PredictionError(
                    "Exit model artifact unavailable during full prediction"
                )
            exit_bucket = exit_model.predict(features_t30_df)[0]

            # 6. Package and return result
            result: PredictionResult = {
                "pool_address": pool_address,
                "buy_probability": buy_probability,
                "buy_prediction_set": buy_prediction_set,
                "exit_bucket": int(exit_bucket),
                "frontier_model_version": self.config.FRONTIER_MODEL_VERSION,
                "exit_model_version": self.config.EXIT_MODEL_VERSION,
                "feature_hash_t15": str(
                    features_t15_dict.get("feature_hash", "")
                ),  # Defensive .get() for non-critical metadata - hash is audit-only, not used in trading decisions,
                "feature_hash_t30": str(
                    features_t30_dict.get("feature_hash", "")
                ),  # Defensive .get() for non-critical metadata - hash is audit-only, not used in trading decisions,
                "main_token_address": main_token_address,
                "entry_liquidity_usd": self._extract_entry_liquidity_usd(
                    features_t15_dict
                ),
            }

            self._log_best_effort(
                "info", f"Successfully generated full prediction for {pool_address}"
            )
            return result

        except (FeatureBuilderError, KeyError, IndexError) as e:
            self._log_best_effort("error", f"Prediction failed for {pool_address}: {e}")
            raise PredictionError(f"Prediction failed for {pool_address}") from e

    def generate_frontier_prediction(
        self, pool_address: str, main_token_address: str, creation_time: datetime
    ) -> Dict[str, Any]:
        """Generate frontier (T+15) prediction for buy decision.

        This method generates only the frontier model prediction at T+15,
        which is used for the initial buy decision.

        Args:
            pool_address: The address of the liquidity pool.
            main_token_address: The address of the non-quote token.
            creation_time: The creation timestamp of the pool.

        Returns:
            A dictionary containing frontier prediction outputs:
            - buy_probability: Float probability of positive class
            - buy_prediction_set: List of predicted class labels from the runtime companion
            - feature_hash_t15: Hash of the T+15 feature set
            - frontier_model_version: Version of the frontier model used
        """
        self._log_best_effort(
            "info", f"Generating frontier prediction for pool {pool_address}..."
        )

        try:
            if self.frontier_runtime_family_is_decision_funnel_v1:
                if self.decision_funnel_runner is None:
                    raise PredictionError(
                        "decision_funnel_v1 runner is unavailable after startup"
                    )
                try:
                    return self.decision_funnel_runner.generate_frontier_prediction(
                        pool_address,
                        main_token_address,
                        creation_time,
                    )
                except (
                    DecisionFunnelRetryableNoDecisionError,
                    NotImplementedError,
                ) as e:
                    raise PredictionError(str(e)) from e

            if self.frontier_runtime_family_is_frozen_t2:
                return self._generate_frozen_t2_frontier_prediction(
                    pool_address,
                    creation_time,
                )

            self._maybe_schedule_dense_15s_shadow_fetch(
                pool_address=pool_address,
                creation_time=creation_time,
            )

            # 1. Generate features for Frontier Model (t=FRONTIER_WINDOW), including FAISS
            frontier_delta = timedelta(minutes=self.config.FRONTIER_WINDOW_MINUTES)
            if self.frontier_uses_dense_trajectory:
                features_t15_dict = (
                    self.feature_builder.build_dense_frontier_features_for_pool(
                        pool_address,
                        creation_time,
                        frontier_delta,
                    )
                )
            else:
                features_t15_dict = self.feature_builder.build_features_for_pool(
                    pool_address,
                    main_token_address,
                    creation_time,
                    t_predict_delta=frontier_delta,
                    include_faiss_feature=self.frontier_use_faiss,
                )

            # 2. Prepare DataFrame with enforced column order
            frontier_order = self.feature_order["frontier_model"]
            features_t15_df = pd.DataFrame([features_t15_dict])[frontier_order]
            frontier_features_prepared = self._prepare_frontier_features(
                features_t15_df
            )

            # 3. Run inference for Frontier Model (prediction-set companion)
            self._log_best_effort(
                "debug", f"Running Frontier Model inference for {pool_address}"
            )

            # Prediction set from the configured runtime companion
            y_pred, buy_prediction_set_raw = self.frontier_model.predict_set(
                frontier_features_prepared
            )
            buy_prediction_set = [
                i
                for i, present in enumerate(buy_prediction_set_raw[0, :, 0])
                if present
            ]

            # Probability from the ORIGINAL base estimator (decoupled from wrapper internals)
            try:
                base_probs = self._base_frontier_model.predict_proba(
                    frontier_features_prepared
                )
            except Exception as e:
                self._log_best_effort(
                    "error",
                    f"Frontier base model predict_proba failed for {pool_address}: {e}",
                )
                raise PredictionError("Frontier model prediction failed") from e
            buy_probability = float(base_probs[0, self._pos_idx])

            # 4. Package and return result
            result = {
                "buy_probability": buy_probability,
                "buy_prediction_set": buy_prediction_set,
                "feature_hash_t15": str(
                    features_t15_dict.get("feature_hash", "")
                ),  # Defensive .get() for non-critical metadata - hash is audit-only, not used in trading decisions,
                "frontier_model_version": self.config.FRONTIER_MODEL_VERSION,
                "entry_liquidity_usd": self._extract_entry_liquidity_usd(
                    features_t15_dict
                ),
            }

            self._log_best_effort(
                "info", f"Successfully generated frontier prediction for {pool_address}"
            )
            return result

        except (FeatureBuilderError, KeyError, IndexError) as e:
            self._log_best_effort(
                "error", f"Frontier prediction failed for {pool_address}: {e}"
            )
            raise PredictionError(
                f"Frontier prediction failed for {pool_address}"
            ) from e

    def generate_exit_prediction(
        self, pool_address: str, main_token_address: str, creation_time: datetime
    ) -> Dict[str, Any]:
        """Generate exit (T+30) prediction for sell timing.

        This method generates only the exit model prediction at T+30,
        which is used to determine optimal exit timing.

        Args:
            pool_address: The address of the liquidity pool.
            main_token_address: The address of the non-quote token.
            creation_time: The creation timestamp of the pool.

        Returns:
            A dictionary containing exit prediction outputs:
            - exit_bucket: Integer representing the optimal exit time bucket
            - feature_hash_t30: Hash of the T+30 feature set
            - exit_model_version: Version of the exit model used
        """
        if (
            self.frontier_runtime_family_is_frozen_t2
            or self.frontier_runtime_family_is_decision_funnel_v1
        ):
            raise PredictionError(
                "generate_exit_prediction() is unsupported for this frontier runtime"
            )
        self._require_exit_predictions_enabled()
        self._log_best_effort(
            "info", f"Generating exit prediction for pool {pool_address}..."
        )

        try:
            # 1. Generate features for Exit Model (t=EXIT_WINDOW), excluding FAISS
            features_t30_dict = self.feature_builder.build_features_for_pool(
                pool_address,
                main_token_address,
                creation_time,
                t_predict_delta=timedelta(minutes=EXIT_WINDOW_MINUTES),
                include_faiss_feature=False,  # Exit model doesn't use FAISS
            )

            # 2. Prepare DataFrame with enforced column order
            exit_order = self.feature_order["exit_model"]
            features_t30_df = pd.DataFrame([features_t30_dict])[exit_order]

            # 3. Run inference for Exit Model (standard multiclass)
            self._log_best_effort(
                "debug", f"Running Exit Model inference for {pool_address}"
            )
            exit_model = self.exit_model
            if exit_model is None:
                raise PredictionError(
                    "Exit model artifact unavailable during exit prediction"
                )
            exit_bucket = exit_model.predict(features_t30_df)[0]

            # 4. Package and return result
            result = {
                "exit_bucket": int(exit_bucket),
                "feature_hash_t30": str(
                    features_t30_dict.get("feature_hash", "")
                ),  # Defensive .get() for non-critical metadata - hash is audit-only, not used in trading decisions,
                "exit_model_version": self.config.EXIT_MODEL_VERSION,
            }

            self._log_best_effort(
                "info", f"Successfully generated exit prediction for {pool_address}"
            )
            return result

        except (FeatureBuilderError, KeyError, IndexError) as e:
            self._log_best_effort(
                "error", f"Exit prediction failed for {pool_address}: {e}"
            )
            raise PredictionError(f"Exit prediction failed for {pool_address}") from e
