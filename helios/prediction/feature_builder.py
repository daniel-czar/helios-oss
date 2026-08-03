# helios/prediction/feature_builder.py
"""FeatureBuilder: training-aligned feature computation.

Builds ML features from pool time series data matching training-time logic.
"""

import logging
import pandas as pd
import numpy as np
import hashlib
import json
from sklearn.preprocessing import minmax_scale
from datetime import datetime, timedelta
from typing import Dict, Mapping, Tuple, Union

from helios.database.prediction import PredictionDataAccess
from helios.database.exceptions import QueryError

# Module-level logger for standalone helpers
logger = logging.getLogger(__name__)


def _log_best_effort(
    logger_obj: logging.Logger,
    method_name: str,
    message: object,
    *args: object,
    **kwargs: object,
) -> None:
    """Keep logging failures from changing feature-building control flow."""
    log_method = getattr(logger_obj, method_name)
    try:
        log_method(message, *args, **kwargs)
    except Exception:
        pass


CANONICAL_DENSE_FRONTIER_FEATURE_ORDER: tuple[str, ...] = (
    "price_state_step_00",
    "price_state_step_01",
    "price_state_step_02",
    "price_state_step_03",
    "liquidity_usd_locf_step_00",
    "liquidity_usd_locf_step_01",
    "liquidity_usd_locf_step_02",
    "liquidity_usd_locf_step_03",
    "swap_count_15s_step_00",
    "swap_count_15s_step_01",
    "swap_count_15s_step_02",
    "swap_count_15s_step_03",
    "volume_15s_usd_step_00",
    "volume_15s_usd_step_01",
    "volume_15s_usd_step_02",
    "volume_15s_usd_step_03",
    "unique_traders_15s_step_00",
    "unique_traders_15s_step_01",
    "unique_traders_15s_step_02",
    "unique_traders_15s_step_03",
)

_DENSE_FRONTIER_CHANNEL_TO_SOURCE_COLUMN: tuple[tuple[str, str], ...] = (
    ("price_state", "price_state"),
    ("liquidity_usd_locf", "liquidity_usd"),
    ("swap_count_15s", "swap_count_15s"),
    ("volume_15s_usd", "volume_15s_usd"),
    ("unique_traders_15s", "unique_traders_15s"),
)
_DENSE_FRONTIER_STEP_COUNT = 4

# --- Custom Exceptions ---


class FeatureBuilderError(Exception):
    """Base exception for FeatureBuilder module operations."""

    pass


class InsufficientDataError(FeatureBuilderError):
    """Exception raised when insufficient data points for reliable feature generation."""

    pass


# --- Standalone Feature Calculation Functions (Transplanted & Hardened) ---


def _create_baseline_features(
    pool_data: pd.DataFrame,
    token_data: pd.DataFrame,
    creation_time: datetime,
    t_predict_delta: timedelta,
) -> Dict[str, float]:
    """Calculate the 13 core baseline features from pool and token timeseries data.

    This function computes foundational metrics describing liquidity, holder count,
    price, and transaction velocity over a specified time window.

    Args:
        pool_data: DataFrame of pool timeseries data, indexed by timestamp.
        token_data: DataFrame of token timeseries data, indexed by timestamp.
        creation_time: The creation timestamp of the pool, marking the start
            of the feature window.
        t_predict_delta: The timedelta defining the end of the feature window
            (e.g., 15 minutes).

    Returns:
        A dictionary of the 13 calculated baseline features.

    Raises:
        InsufficientDataError: If there are fewer than 5 data points for any
            of the core metrics (liquidity, holders, price).
    """
    feature_window_start = creation_time
    feature_window_end = creation_time + t_predict_delta
    pool_window = pool_data[
        (pool_data.index >= feature_window_start)
        & (pool_data.index <= feature_window_end)
    ]
    token_window = token_data[
        (token_data.index >= feature_window_start)
        & (token_data.index <= feature_window_end)
    ]

    # Require minimum non-NaN points for core series to avoid unstable features
    liq_count = pool_window["liquidity_usd"].dropna().shape[0]
    holders_count = token_window["holder_count"].dropna().shape[0]
    price_count = token_window["price"].dropna().shape[0]
    if liq_count < 5 or holders_count < 5 or price_count < 5:
        _log_best_effort(
            logger,
            "warning",
            "Insufficient data for feature window (%s to %s): liq=%d, holders=%d, price=%d (need 5)",
            feature_window_start.isoformat(),
            feature_window_end.isoformat(),
            liq_count,
            holders_count,
            price_count,
        )
        raise InsufficientDataError(
            f"Insufficient core datapoints: liq={liq_count}, holders={holders_count}, price={price_count}; need 5"
        )

    features = {}
    liq = pool_window["liquidity_usd"].dropna()
    holders = token_window["holder_count"].dropna()
    price = token_window["price"].dropna()
    txns = pool_window["transaction_count_24h"].dropna()

    time_delta_seconds_h = (
        (holders.index - holders.index.min()).total_seconds()
        if not holders.empty
        else np.array([])
    )
    time_delta_seconds_l = (
        (liq.index - liq.index.min()).total_seconds() if not liq.empty else np.array([])
    )

    # --- CRITICAL FIX: Re-instated liq_initial ---
    features["liq_initial"] = liq.iloc[0] if not liq.empty else 0
    features["liq_final"] = liq.iloc[-1] if not liq.empty else 0
    features["liq_mean"] = liq.mean()
    # Match training thresholds; do not standardize epsilon
    features["liq_volatility_rel"] = (
        liq.std() / liq.mean() if liq.mean() > 0 else 0
    )  # training uses > 0
    features["liq_drawdown"] = (
        (liq.max() - features["liq_final"]) / liq.max() if liq.max() > 0 else 0
    )  # training uses > 0

    features["holders_initial"] = holders.iloc[0] if not holders.empty else 0
    features["holders_final"] = holders.iloc[-1] if not holders.empty else 0
    features["holders_growth_abs"] = (
        features["holders_final"] - features["holders_initial"]
    )

    price_time_delta = (
        (price.index - price.index.min()).total_seconds()
        if not price.empty
        else np.array([])
    )
    # Match training thresholds; do not standardize epsilon
    features["price_volatility_rel"] = (
        price.std() / price.mean() if price.mean() > 0 else 0
    )  # training uses > 0

    tx_diff = txns.diff().dropna()
    features["tx_velocity"] = tx_diff.mean() if not tx_diff.empty else 0

    # --- HARDENING: Wrap polyfit calls in try/except ---
    try:
        features["liq_slope"] = (
            np.polyfit(time_delta_seconds_l, liq.values, 1)[0]
            if len(time_delta_seconds_l) > 1
            else 0
        )
    except np.linalg.LinAlgError:
        _log_best_effort(
            logger,
            "debug",
            "polyfit failure computing liq_slope; defaulting to 0.0 (points=%d)",
            len(time_delta_seconds_l),
        )
        features["liq_slope"] = 0.0

    try:
        features["holders_slope"] = (
            np.polyfit(time_delta_seconds_h, holders.values, 1)[0]
            if len(time_delta_seconds_h) > 1
            else 0
        )
    except np.linalg.LinAlgError:
        _log_best_effort(
            logger,
            "debug",
            "polyfit failure computing holders_slope; defaulting to 0.0 (points=%d)",
            len(time_delta_seconds_h),
        )
        features["holders_slope"] = 0.0

    try:
        features["price_slope"] = (
            np.polyfit(price_time_delta, price.values, 1)[0]
            if len(price_time_delta) > 1
            else 0
        )
    except np.linalg.LinAlgError:
        _log_best_effort(
            logger,
            "debug",
            "polyfit failure computing price_slope; defaulting to 0.0 (points=%d)",
            len(price_time_delta),
        )
        features["price_slope"] = 0.0

    return features


def _create_advanced_features(
    pool_data: pd.DataFrame,
    token_data: pd.DataFrame,
    creation_time: datetime,
    baseline_features: Dict[str, float],
    t_predict_delta: timedelta,
) -> Dict[str, float]:
    """Calculate the 10 advanced hand-crafted features using baseline feature inputs.

    These features are designed to capture more nuanced dynamics, such as the
    consistency of growth, momentum divergence, and capital distribution.

    Args:
        pool_data: DataFrame of pool timeseries data.
        token_data: DataFrame of token timeseries data.
        creation_time: The start of the feature window.
        baseline_features: A dictionary of pre-computed baseline features, used
            as inputs for some advanced calculations.
        t_predict_delta: The duration of the feature window.

    Returns:
        A dictionary of the 10 calculated advanced features.
    """
    feature_window_start = creation_time
    feature_window_end = creation_time + t_predict_delta
    pool_window = pool_data[
        (pool_data.index >= feature_window_start)
        & (pool_data.index <= feature_window_end)
    ]
    token_window = token_data[
        (token_data.index >= feature_window_start)
        & (token_data.index <= feature_window_end)
    ]

    adv_features = {}
    liq = pool_window["liquidity_usd"].dropna()
    holders = token_window["holder_count"].dropna()
    price = token_window["price"].dropna()

    def calculate_r_squared(series: pd.Series) -> float:
        if len(series) < 2:
            return 0.0
        x = np.arange(len(series))
        y = series.values
        try:
            slope, intercept = np.polyfit(x, y, 1)
            y_pred = slope * x + intercept
            ss_res: float = float(np.sum((y - y_pred) ** 2))
            ss_tot: float = float(np.sum((y - np.mean(y)) ** 2))
            return 1 - (ss_res / ss_tot) if ss_tot > 0 else 0  # training uses > 0
        except np.linalg.LinAlgError:
            _log_best_effort(
                logger,
                "debug",
                "polyfit failure computing R^2; returning 0.0 (n=%d)",
                len(series),
            )
            return 0.0

    r2_holders = calculate_r_squared(holders)
    r2_liq = calculate_r_squared(liq)
    adv_features["adjusted_holders_consistency"] = r2_holders * baseline_features.get(
        "holders_slope", 0
    )
    adv_features["adjusted_liq_consistency"] = r2_liq * baseline_features.get(
        "liq_slope", 0
    )

    if not liq.empty:
        running_max = liq.expanding().max()
        drawdown = (running_max - liq) / running_max
        adv_features["max_intra_window_liq_drawdown_pct"] = (
            drawdown.max() if not drawdown.empty else 0
        )
        liq_diff = liq.diff()
        decline_streaks = (liq_diff < 0).astype(int)
        streaks = decline_streaks.groupby(
            (decline_streaks != decline_streaks.shift()).cumsum()
        ).cumsum()
        adv_features["longest_liquidity_decline_streak"] = (
            streaks.max() if not streaks.empty else 0
        )
    else:
        adv_features["max_intra_window_liq_drawdown_pct"] = 0
        adv_features["longest_liquidity_decline_streak"] = 0

    # holders_final is an integer; training logic uses > 0 exactly
    if baseline_features.get("holders_final", 0) > 0:
        adv_features["capital_per_holder_final"] = (
            baseline_features.get("liq_final", 0) / baseline_features["holders_final"]
        )
    else:
        adv_features["capital_per_holder_final"] = 0

    holders_slope = baseline_features.get("holders_slope", 0)
    # Keep training epsilon for slope stability
    if abs(holders_slope) > 1e-9:
        adv_features["price_momentum_per_capita"] = (
            baseline_features.get("price_slope", 0) / holders_slope
        )
    else:
        adv_features["price_momentum_per_capita"] = 0

    # Match training thresholds; do not standardize epsilon
    if not holders.empty and holders.mean() > 0:
        adv_features["holder_growth_stability"] = (
            np.std(holders.diff().dropna()) / holders.mean()
        )
    else:
        adv_features["holder_growth_stability"] = 0

    # --- CRITICAL FIX: Now uses the correct liq_initial from baseline_features ---
    # Match training thresholds for normalization guards
    norm_liq_slope = (
        baseline_features.get("liq_slope", 0) / baseline_features.get("liq_initial", 1)
        if baseline_features.get("liq_initial", 0) > 0
        else 0
    )
    norm_holders_slope = (
        baseline_features.get("holders_slope", 0)
        / baseline_features.get("holders_initial", 1)
        if baseline_features.get("holders_initial", 0) > 0
        else 0
    )
    adv_features["liq_vs_holder_divergence"] = norm_liq_slope - norm_holders_slope

    if not price.empty:
        price_range = price.max() - price.min()
        if price_range > 1e-9:  # keep training epsilon
            total_abs_change = abs(price.diff().dropna()).sum()
            adv_features["price_choppiness"] = total_abs_change / price_range
        else:
            adv_features["price_choppiness"] = 0
    else:
        adv_features["price_choppiness"] = 0
    return adv_features


def _extract_entry_liquidity_feature(
    pool_data: pd.DataFrame,
    creation_time: datetime,
    t_predict_delta: timedelta,
) -> float | None:
    """Freeze the ex-ante liquidity value seen at the frontier cutoff."""
    feature_window_end = creation_time + t_predict_delta
    pool_window = pool_data[
        (pool_data.index >= creation_time) & (pool_data.index <= feature_window_end)
    ]
    liquidity_series = pool_window["liquidity_usd"].dropna()
    if liquidity_series.empty:
        return None
    return float(liquidity_series.iloc[-1])


def _coerce_optional_float(value: object) -> float | None:
    """Return a JSON-/DataFrame-safe float while preserving missing values."""

    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except TypeError:
        pass
    try:
        return float(str(value))
    except (TypeError, ValueError):
        return None


def _coerce_quality_flags(value: object) -> Mapping[str, object]:
    """Normalize dense-frame quality flags from DB/DataFrame shapes."""

    if isinstance(value, Mapping):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, Mapping) else {}
    return {}


def _dense_row_has_unpriced_activity(row: pd.Series) -> bool:
    """Return True when swap activity lacks usable priced USD volume."""

    quality_flags = _coerce_quality_flags(row.get("quality_flags"))
    if quality_flags.get("priced_volume_available") is False:
        return True

    try:
        has_swap = bool(row.get("has_swap"))
    except Exception:
        has_swap = False
    if not has_swap:
        try:
            has_swap = int(row.get("swap_count_15s") or 0) > 0
        except (TypeError, ValueError):
            has_swap = False
    if not has_swap:
        return False

    volume_usd = _coerce_optional_float(row.get("volume_15s_usd"))
    return volume_usd is None or volume_usd <= 0


def _create_dense_frontier_features(
    dense_frame: pd.DataFrame,
) -> Dict[str, float | None]:
    """Return the canonical 4-step dense-trajectory frontier feature block."""

    if dense_frame.empty:
        raise InsufficientDataError("Dense 15s frame resolved to zero rows")

    sort_column = "grid_ts" if "grid_ts" in dense_frame.columns else "window_start"
    ordered_rows = dense_frame.sort_values(sort_column).tail(_DENSE_FRONTIER_STEP_COUNT)
    ordered_rows = ordered_rows.reset_index(drop=True)
    for _, row in ordered_rows.iterrows():
        if _dense_row_has_unpriced_activity(row):
            raise InsufficientDataError(
                "Dense 15s frame has swap activity without priced USD volume"
            )

    missing_lead_steps = max(_DENSE_FRONTIER_STEP_COUNT - len(ordered_rows), 0)
    features: Dict[str, float | None] = {}
    for channel_name, source_column in _DENSE_FRONTIER_CHANNEL_TO_SOURCE_COLUMN:
        if source_column not in ordered_rows.columns:
            raise InsufficientDataError(
                f"Dense 15s frame missing required column '{source_column}'"
            )
        for step_index in range(_DENSE_FRONTIER_STEP_COUNT):
            feature_name = f"{channel_name}_step_{step_index:02d}"
            if step_index < missing_lead_steps:
                features[feature_name] = None
                continue
            row_index = step_index - missing_lead_steps
            features[feature_name] = _coerce_optional_float(
                ordered_rows.iloc[row_index][source_column]
            )
    return features


# --- FeatureBuilder Class ---


class FeatureBuilder:
    """Feature extraction engine for ML model input generation from timeseries data.

    This class orchestrates the process of fetching raw timeseries data from the
    database, calculating baseline and advanced features, generating a similarity
    feature using a FAISS index, and computing a deterministic hash of the
    final feature set.
    """

    def __init__(
        self,
        prediction_dal: PredictionDataAccess,
        faiss_index=None,
        faiss_labels=None,
        embedding_params=None,
    ):
        """Initialize with prediction data access and optional FAISS components.

        Args:
            prediction_dal: An instance of prediction data access for database operations.
            faiss_index: A pre-trained FAISS index object for similarity search.
            faiss_labels: A numpy array of labels corresponding to the FAISS index.
            embedding_params: Dictionary containing embedding generation parameters
                (series_order, resample_points, normalize flags, etc.)
        """
        self.prediction_dal = prediction_dal
        self.logger = logging.getLogger(__name__)

        # FAISS components for similarity feature
        self.faiss_index = faiss_index
        self.faiss_labels = faiss_labels

        # Embedding generation parameters with defaults
        self.embedding_params = embedding_params or {
            "feature_order": ["price", "holder_count", "liquidity_usd"],
            "resample_points": 60,
            "normalization": "minmax",
        }
        # Reduce log spam: only warn once per dataframe type when applying positional columns
        self._warned_positional_pool = False
        self._warned_positional_token = False

    def _log_best_effort(
        self, method_name: str, message: object, *args: object, **kwargs: object
    ) -> None:
        """Keep logger failures from mutating feature-builder behavior."""
        _log_best_effort(self.logger, method_name, message, *args, **kwargs)

    def build_features_for_pool(
        self,
        pool_address: str,
        main_token_address: str,
        creation_time: datetime,
        t_predict_delta: timedelta,
        include_faiss_feature: bool = False,
    ) -> Dict[str, Union[float, str, None]]:
        """Build the complete feature set for a given pool and time window.

        This is the main public method of the class. It fetches data, computes
        all feature types, and returns them as a single dictionary.

        Args:
            pool_address: The address of the liquidity pool.
            main_token_address: The address of the non-quote token in the pool.
            creation_time: The creation time of the pool, serving as the anchor
                for the feature calculation window.
            t_predict_delta: The time delta from creation (e.g., 15min) to define
                the end of the feature window.
            include_faiss_feature: If True, generates and includes the
                'winner_neighbor_ratio' similarity feature.

        Returns:
            A dictionary containing all calculated feature values, plus a
            'feature_hash' for the set.
        """
        self._log_best_effort(
            "info",
            f"Building features for pool {pool_address} with delta {t_predict_delta}...",
        )
        try:
            pool_ts_df, token_ts_df = self._fetch_timeseries_data(
                pool_address, main_token_address, creation_time, t_predict_delta
            )

            baseline_features = _create_baseline_features(
                pool_ts_df, token_ts_df, creation_time, t_predict_delta
            )

            # --- CRITICAL FIX: Pass baseline_features to the advanced function ---
            advanced_features = _create_advanced_features(
                pool_ts_df,
                token_ts_df,
                creation_time,
                baseline_features,
                t_predict_delta,
            )

            full_features = {**baseline_features, **advanced_features}

            if include_faiss_feature:
                faiss_feature = self._generate_faiss_feature(
                    pool_ts_df, token_ts_df, creation_time, t_predict_delta
                )
                full_features["winner_neighbor_ratio"] = faiss_feature

            feature_hash = self._calculate_feature_hash(full_features)
            entry_liquidity_usd = _extract_entry_liquidity_feature(
                pool_ts_df,
                creation_time,
                t_predict_delta,
            )

            self._log_best_effort(
                "info",
                f"Successfully built {len(full_features)} features for pool {pool_address}.",
            )
            return {
                **full_features,
                "feature_hash": feature_hash,
                "entry_liquidity_usd": entry_liquidity_usd,
            }

        except (InsufficientDataError, QueryError) as e:
            self._log_best_effort(
                "warning", f"Feature generation failed for {pool_address}: {e}"
            )
            raise FeatureBuilderError(
                f"Could not generate features for {pool_address}"
            ) from e
        except Exception as e:
            self._log_best_effort(
                "exception",
                f"An unexpected error occurred during feature generation for {pool_address}",
            )
            raise FeatureBuilderError(f"Unexpected error for {pool_address}") from e

    def build_dense_frontier_features_for_pool(
        self,
        pool_address: str,
        creation_time: datetime,
        t_predict_delta: timedelta,
    ) -> Dict[str, Union[float, str, None]]:
        """Build the canonical no-FAISS dense-trajectory frontier feature block."""

        self._log_best_effort(
            "info",
            "Building dense frontier features for pool %s with delta %s...",
            pool_address,
            t_predict_delta,
        )
        try:
            dense_frame = self.prediction_dal.get_dense_15s_base_frame_df(
                pool_id=pool_address,
                grid_ts_end=creation_time + t_predict_delta,
                rows=_DENSE_FRONTIER_STEP_COUNT,
            )
            if dense_frame.empty:
                raise InsufficientDataError(
                    f"No dense 15s frame rows found for pool {pool_address}"
                )

            full_features = _create_dense_frontier_features(dense_frame)
            feature_hash = self._calculate_feature_hash(full_features)
            entry_liquidity_usd = _coerce_optional_float(
                full_features.get("liquidity_usd_locf_step_03")
            )

            self._log_best_effort(
                "info",
                "Successfully built %d dense frontier features for pool %s.",
                len(full_features),
                pool_address,
            )
            return {
                **full_features,
                "feature_hash": feature_hash,
                "entry_liquidity_usd": entry_liquidity_usd,
            }
        except (InsufficientDataError, QueryError) as e:
            self._log_best_effort(
                "warning",
                "Dense frontier feature generation failed for %s: %s",
                pool_address,
                e,
            )
            raise FeatureBuilderError(
                f"Could not generate dense frontier features for {pool_address}"
            ) from e
        except Exception as e:
            self._log_best_effort(
                "exception",
                "An unexpected error occurred during dense frontier feature generation for %s",
                pool_address,
            )
            raise FeatureBuilderError(
                f"Unexpected dense frontier error for {pool_address}"
            ) from e

    def _fetch_timeseries_data(
        self, pool_addr: str, token_addr: str, create_time: datetime, delta: timedelta
    ) -> Tuple[pd.DataFrame, pd.DataFrame]:
        """Fetch and prepare pool and token timeseries data for feature extraction.

        Queries the database for the required time-series data within the
        specified window, converts it to pandas DataFrames, and sets a
        datetime index.

        Args:
            pool_addr: The pool's address.
            token_addr: The token's address.
            create_time: The start time for the data fetch window.
            delta: The duration of the data fetch window.

        Returns:
            A tuple containing two pandas DataFrames: (pool_timeseries, token_timeseries).
        """
        # Fetch with a ±1 minute buffer to absorb clock skew and edge sampling,
        # but downstream feature calculations use the strict [creation_time, creation_time+delta] window.
        start_time = create_time - timedelta(minutes=1)
        end_time = create_time + delta + timedelta(minutes=1)
        pool_query = """
            SELECT timestamp, liquidity_usd, transaction_count_24h, unique_traders_24h
            FROM pool_timeseries 
            WHERE pool_address = %s AND timestamp BETWEEN %s AND %s 
            ORDER BY timestamp
        """
        pool_ts = self.prediction_dal.query_to_df(
            pool_query, params=(pool_addr, start_time, end_time)
        )
        token_query = """
            SELECT timestamp, price, holder_count 
            FROM token_timeseries 
            WHERE token_address = %s AND timestamp BETWEEN %s AND %s 
            ORDER BY timestamp
        """
        token_ts = self.prediction_dal.query_to_df(
            token_query, params=(token_addr, start_time, end_time)
        )
        if pool_ts.empty or token_ts.empty:
            raise InsufficientDataError(
                f"No time-series data found for pool {pool_addr} in window {start_time} to {end_time}"
            )

        # Normalize timestamp column name in case of schema drift or cursor differences
        def _ensure_timestamp(
            df: pd.DataFrame, expected: str, fallback_order: list[str], kind: str
        ) -> pd.DataFrame:
            if expected in df.columns:
                return df
            # Try common alternate names first
            for alt in ("ts", "ts_utc", "created_at", "block_time"):
                if alt in df.columns:
                    self._log_best_effort(
                        "warning",
                        f"Renaming '{alt}' column to '{expected}' for timeseries dataframe",
                    )
                    return df.rename(columns={alt: expected})
            # If we received positional columns (e.g., tuples cursor), map by order
            if isinstance(df.columns, pd.RangeIndex) and len(df.columns) >= len(
                fallback_order
            ):
                rename_map = {i: name for i, name in enumerate(fallback_order)}
                # Warn once per kind, then switch to debug to avoid log spam
                if kind == "pool":
                    if not self._warned_positional_pool:
                        self._log_best_effort(
                            "warning",
                            "Applying positional column names for timeseries dataframe: %s",
                            fallback_order,
                        )
                        self._warned_positional_pool = True
                    else:
                        self._log_best_effort(
                            "debug",
                            "Applying positional column names for timeseries dataframe: %s",
                            fallback_order,
                        )
                else:
                    if not self._warned_positional_token:
                        self._log_best_effort(
                            "warning",
                            "Applying positional column names for timeseries dataframe: %s",
                            fallback_order,
                        )
                        self._warned_positional_token = True
                    else:
                        self._log_best_effort(
                            "debug",
                            "Applying positional column names for timeseries dataframe: %s",
                            fallback_order,
                        )
                return df.rename(columns=rename_map)
            return df

        pool_ts = _ensure_timestamp(
            pool_ts,
            "timestamp",
            ["timestamp", "liquidity_usd", "transaction_count_24h"],
            kind="pool",
        )
        token_ts = _ensure_timestamp(
            token_ts, "timestamp", ["timestamp", "price", "holder_count"], kind="token"
        )

        # Coerce numeric columns from Decimal/object to float to avoid pandas
        # nanops TypeErrors (float vs Decimal) during std/mean/polyfit operations.
        def _coerce_numeric(df: pd.DataFrame, cols: list[str]) -> pd.DataFrame:
            for c in cols:
                if c in df.columns:
                    df[c] = pd.to_numeric(df[c], errors="coerce")
            return df

        pool_ts = _coerce_numeric(
            pool_ts, ["liquidity_usd", "transaction_count_24h", "unique_traders_24h"]
        )
        token_ts = _coerce_numeric(token_ts, ["price", "holder_count"])

        pool_ts["timestamp"] = pd.to_datetime(
            pool_ts["timestamp"], utc=True, errors="coerce"
        )
        token_ts["timestamp"] = pd.to_datetime(
            token_ts["timestamp"], utc=True, errors="coerce"
        )
        # Set index and deduplicate timestamps; log if duplicates were dropped
        pool_ts = pool_ts.set_index("timestamp")
        dup_pool = int(pool_ts.index.duplicated(keep="first").sum())
        if dup_pool:
            _log_best_effort(
                logger,
                "warning",
                "Deduplicated %d duplicate timestamps in pool_timeseries for %s between %s and %s (keeping first)",
                dup_pool,
                pool_addr,
                start_time.isoformat(),
                end_time.isoformat(),
            )
        pool_ts = pool_ts.loc[lambda df: ~df.index.duplicated(keep="first")]

        token_ts = token_ts.set_index("timestamp")
        dup_token = int(token_ts.index.duplicated(keep="first").sum())
        if dup_token:
            _log_best_effort(
                logger,
                "warning",
                "Deduplicated %d duplicate timestamps in token_timeseries for %s between %s and %s (keeping first)",
                dup_token,
                token_addr,
                start_time.isoformat(),
                end_time.isoformat(),
            )
        token_ts = token_ts.loc[lambda df: ~df.index.duplicated(keep="first")]
        # Optional migration: feature flag gating for holder feature
        try:
            from helios.config import AppConfig

            cfg = AppConfig()
            use_legacy = bool(getattr(cfg, "USE_LEGACY_HOLDER_FEATURES", True))
        except Exception:
            # Default safe behavior: keep legacy holders
            use_legacy = True

        def _ensure_holder_series(
            token_df: pd.DataFrame, pool_df: pd.DataFrame
        ) -> pd.DataFrame:
            # If legacy path requested and valid holder_count exists, keep it
            if (
                use_legacy
                and "holder_count" in token_df.columns
                and token_df["holder_count"].notna().sum() > 0
            ):
                return token_df
            # Otherwise, attempt to approximate using unique_traders_24h from pool_timeseries
            if (
                "unique_traders_24h" in pool_df.columns
                and not pool_df["unique_traders_24h"].empty
            ):
                try:
                    # Align by nearest timestamp to avoid empty joins
                    prox = pool_df["unique_traders_24h"].reindex(
                        token_df.index, method="nearest"
                    )
                except Exception:
                    prox = pool_df["unique_traders_24h"].reindex(
                        token_df.index, method="ffill"
                    )
                token_df = token_df.copy()
                token_df["holder_count"] = pd.to_numeric(prox, errors="coerce").fillna(
                    0
                )
                if use_legacy:
                    _log_best_effort(
                        logger,
                        "warning",
                        "Using unique_traders_24h as holder_count proxy (legacy holders missing)",
                    )
                else:
                    _log_best_effort(
                        logger,
                        "info",
                        "Using unique_traders_24h as holder feature (new models path)",
                    )
                return token_df
            # Last resort: create zero-filled series to keep pipeline resilient
            token_df = token_df.copy()
            token_df["holder_count"] = 0
            _log_best_effort(
                logger,
                "warning",
                "holder_count unavailable and unique_traders_24h missing; using zeros (requires model retrain)",
            )
            return token_df

        token_ts = _ensure_holder_series(token_ts, pool_ts)
        return pool_ts, token_ts

    def _generate_embedding_for_pool(
        self, pool_data, token_data, creation_time, t_predict_delta
    ):
        """Generate a timeseries embedding for a pool for FAISS lookup.

        This method must exactly replicate the logic from the training pipeline
        (resampling to 60 points, interpolating, normalizing, and concatenating)
        to ensure consistency between training and inference embeddings.
        """
        feature_window_end = creation_time + t_predict_delta

        # Filter data to the prediction window
        pool_window = pool_data[creation_time:feature_window_end]
        token_window = token_data[creation_time:feature_window_end]

        # Create resample index using configured points
        resample_points = self.embedding_params.get("resample_points", 60)
        resample_index = pd.date_range(
            start=creation_time, end=feature_window_end, periods=resample_points
        )

        # Get configured series order
        series_order = self.embedding_params.get(
            "feature_order", ["price", "holder_count", "liquidity_usd"]
        )

        # Map series names to data sources
        series_mapping = {
            "price": (token_window, "price"),
            "holder_count": (token_window, "holder_count"),
            "liquidity_usd": (pool_window, "liquidity_usd"),
            "transaction_count_24h": (
                pool_window,
                "transaction_count_24h",
            ),  # if ever added
        }

        # Process each series in the configured order
        normalized_series = []
        for series_name in series_order:
            if series_name not in series_mapping:
                self._log_best_effort(
                    "warning", f"Unknown series '{series_name}' in embedding_params"
                )
                continue

            data_window, column_name = series_mapping[series_name]
            # Validate column presence to avoid KeyError and allow graceful degradation
            if column_name not in data_window.columns:
                self._log_best_effort(
                    "warning",
                    "Missing column '%s' for series '%s' in embedding source; skipping",
                    column_name,
                    series_name,
                )
                continue
            series = data_window[column_name].reindex(resample_index)
            series = series.interpolate(method="linear").bfill().ffill().fillna(0)

            # Normalize based on configuration
            if self.embedding_params.get("normalization") == "minmax":
                series_norm = minmax_scale(series.values)
            else:
                # Could add other normalization methods here
                series_norm = series.values

            normalized_series.append(series_norm)

        # If no valid series were available, fail loudly to avoid silent FAISS searches
        if not normalized_series:
            self._log_best_effort(
                "error", "No valid series for embedding - data pipeline issue"
            )
            raise FeatureBuilderError(
                "Cannot generate embedding: no valid series found"
            )

        # Concatenate in the configured order
        embedding = np.concatenate(normalized_series)

        return embedding.astype("float32")

    def _generate_faiss_feature(
        self, pool_data, token_data, creation_time, t_predict_delta
    ):
        """Generate the 'winner_neighbor_ratio' similarity feature using FAISS."""
        if self.faiss_index is None or self.faiss_labels is None:
            self._log_best_effort(
                "warning", "FAISS index or labels not loaded, returning 0.0"
            )
            return 0.0

        # Generate embedding for this pool
        pool_embedding = self._generate_embedding_for_pool(
            pool_data, token_data, creation_time, t_predict_delta
        )

        # Reshape for FAISS (needs 2D array)
        pool_embedding = pool_embedding.reshape(1, -1)

        # Search for 11 nearest neighbors
        _, indices = self.faiss_index.search(pool_embedding, 11)

        # Calculate winner ratio from neighbors (excluding self)
        valid_neighbors = [idx for idx in indices[0] if idx != -1][:10]

        if valid_neighbors:
            winner_ratio = np.mean(self.faiss_labels[valid_neighbors])
        else:
            winner_ratio = 0.0

        return float(winner_ratio)

    @staticmethod
    def _calculate_feature_hash(features: Mapping[str, float | None]) -> str:
        """Calculate a deterministic hash of a feature vector.

        This creates a deterministic SHA-1 hash of the feature dictionary by
        first sorting it by key and then serializing it to a compact JSON string.
        This is used for caching and deduplication.

        Args:
            features: A dictionary of feature names to float values.

        Returns:
            A SHA-1 hash string.
        """
        # --- HARDENING: Use compact, key-sorted JSON for deterministic hash ---
        # Convert numpy types to native Python types
        clean_features: dict[str, float | None] = {}
        for key, value in features.items():
            # Convert numpy int64/float64 to native Python types
            if value is not None and hasattr(value, "item"):
                value = value.item()
            clean_features[key] = None if value is None else float(value)
        sorted_features = sorted(clean_features.items())
        feature_string = json.dumps(sorted_features, separators=(",", ":"))
        return hashlib.sha1(feature_string.encode()).hexdigest()
