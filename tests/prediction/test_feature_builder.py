# tests/prediction/test_feature_builder.py
"""
Comprehensive tests for the FeatureBuilder in helios.prediction.feature_builder.
Tests feature calculation correctness, edge cases, and error handling.
"""

import pytest
import pandas as pd
import numpy as np
from unittest.mock import MagicMock, patch
from datetime import datetime, timedelta, timezone
import logging

import helios.prediction.feature_builder as feature_builder_module
from helios.prediction.feature_builder import (
    FeatureBuilder,
    FeatureBuilderError,
    InsufficientDataError,
    _create_baseline_features,
    _create_advanced_features,
    _create_dense_frontier_features,
    _extract_entry_liquidity_feature,
)
from helios.database.prediction import PredictionDataAccess
from helios.database.exceptions import QueryError

# Define a consistent creation time for all tests
CREATION_TIME = datetime(2023, 10, 26, 10, 0, 0, tzinfo=timezone.utc)


# ============================================================================
# FIXTURES
# ============================================================================


@pytest.fixture
def mock_db_handler() -> MagicMock:
    """
    Mocks the PredictionDataAccess for FeatureBuilder.
    Includes the query_to_df method that FeatureBuilder expects.
    """
    mock = MagicMock(spec=PredictionDataAccess)
    mock.query_to_df = MagicMock()
    return mock


@pytest.fixture
def mock_faiss_index() -> MagicMock:
    """Mock FAISS index with proper spec."""
    mock = MagicMock()
    mock.search = MagicMock()
    return mock


@pytest.fixture
def feature_builder(mock_db_handler: MagicMock) -> FeatureBuilder:
    """
    Provides a FeatureBuilder instance with mocked prediction DAL.
    """
    return FeatureBuilder(prediction_dal=mock_db_handler)


@pytest.fixture
def feature_builder_with_faiss(
    mock_db_handler: MagicMock, mock_faiss_index: MagicMock
) -> FeatureBuilder:
    """
    Provides a FeatureBuilder instance with FAISS components.
    """
    mock_labels = np.array([0, 1, 1, 0, 1, 0, 1, 1, 0, 1] * 10)  # 100 labels
    return FeatureBuilder(
        prediction_dal=mock_db_handler,
        faiss_index=mock_faiss_index,
        faiss_labels=mock_labels,
    )


@pytest.fixture
def sample_timeseries_data() -> tuple[pd.DataFrame, pd.DataFrame]:
    """Provides sample timeseries data matching database query structure."""
    # Create a 20-minute time range with 15-second intervals (81 data points)
    timestamps = pd.date_range(start=CREATION_TIME, periods=81, freq="15s")

    # Pool data: liquidity grows linearly
    pool_data = pd.DataFrame(
        {
            "timestamp": timestamps,
            "liquidity_usd": np.linspace(10000, 15000, 81),
            "transaction_count_24h": np.linspace(10, 100, 81).astype(int),
        }
    )

    # Token data: holders grow, price has some volatility
    np.random.seed(42)  # Deterministic random values
    token_data = pd.DataFrame(
        {
            "timestamp": timestamps,
            "holder_count": np.linspace(50, 200, 81).astype(int),
            "price": np.linspace(0.1, 0.15, 81) + np.random.normal(0, 0.005, 81),
            "supply": np.full(81, 1000000000),  # Fixed supply of 1 billion tokens
        }
    )

    return pool_data, token_data


@pytest.fixture
def minimal_timeseries_data() -> tuple[pd.DataFrame, pd.DataFrame]:
    """Provides minimal valid timeseries data (exactly 5 points)."""
    timestamps = pd.date_range(start=CREATION_TIME, periods=5, freq="15s")

    pool_data = pd.DataFrame(
        {
            "timestamp": timestamps,
            "liquidity_usd": [10000, 10100, 10200, 10300, 10400],
            "transaction_count_24h": [10, 11, 12, 13, 14],
        }
    )

    token_data = pd.DataFrame(
        {
            "timestamp": timestamps,
            "holder_count": [50, 51, 52, 53, 54],
            "price": [0.1, 0.101, 0.102, 0.103, 0.104],
            "supply": [1000000000] * 5,
        }
    )

    return pool_data, token_data


# ============================================================================
# TESTS: Main FeatureBuilder Class
# ============================================================================


class TestFeatureBuilderMainFunctionality:
    """Tests for the main FeatureBuilder.build_features_for_pool method."""

    def test_build_features_success(
        self,
        feature_builder: FeatureBuilder,
        mock_db_handler: MagicMock,
        sample_timeseries_data: tuple[pd.DataFrame, pd.DataFrame],
    ):
        """
        GIVEN: Valid timeseries data with sufficient points
        WHEN: Features are built for a 15-minute window
        THEN: Should return complete feature dictionary with correct values
        """
        # GIVEN
        pool_df, token_df = sample_timeseries_data
        mock_db_handler.query_to_df.side_effect = [pool_df, token_df]

        # WHEN
        t_predict_delta = timedelta(minutes=15)
        features = feature_builder.build_features_for_pool(
            pool_address="test_pool",
            main_token_address="test_token",
            creation_time=CREATION_TIME,
            t_predict_delta=t_predict_delta,
        )

        # THEN - Structure validation
        assert isinstance(features, dict)
        assert "feature_hash" in features
        assert len(features["feature_hash"]) == 40  # SHA-1 hash length

        # THEN - Baseline features exist and have correct types
        assert "liq_initial" in features
        assert "liq_final" in features
        assert "liq_mean" in features
        assert "holders_slope" in features
        assert isinstance(features["liq_initial"], (int, float))
        # Accept numpy types as well as Python types
        assert isinstance(
            features["holders_initial"], (int, float, np.integer, np.floating)
        )

        # THEN - Advanced features exist
        assert "adjusted_liq_consistency" in features
        assert "adjusted_holders_consistency" in features

        # THEN - Verify specific calculated values
        assert features["liq_initial"] == pytest.approx(10000.0, abs=0.01)
        assert features["holders_initial"] == 50
        assert features["liq_final"] > features["liq_initial"]  # Should grow
        assert features["holders_final"] > features["holders_initial"]  # Should grow

        # THEN - Verify database was queried correctly
        assert mock_db_handler.query_to_df.call_count == 2
        # Check query parameters
        calls = mock_db_handler.query_to_df.call_args_list
        assert "pool_timeseries" in calls[0][0][0]
        assert "token_timeseries" in calls[1][0][0]

    def test_build_features_with_minimal_data(
        self,
        feature_builder: FeatureBuilder,
        mock_db_handler: MagicMock,
        minimal_timeseries_data: tuple[pd.DataFrame, pd.DataFrame],
    ):
        """
        GIVEN: Minimal valid data (exactly 5 points)
        WHEN: Features are built
        THEN: Should succeed with valid features
        """
        # GIVEN
        pool_df, token_df = minimal_timeseries_data
        mock_db_handler.query_to_df.side_effect = [pool_df, token_df]

        # WHEN
        features = feature_builder.build_features_for_pool(
            pool_address="test_pool",
            main_token_address="test_token",
            creation_time=CREATION_TIME,
            t_predict_delta=timedelta(minutes=15),
        )

        # THEN
        assert isinstance(features, dict)
        assert "feature_hash" in features
        assert features["liq_initial"] == 10000.0
        assert features["liq_final"] == 10400.0
        assert features["holders_growth_abs"] == 4  # 54 - 50

    def test_insufficient_data_error(
        self, feature_builder: FeatureBuilder, mock_db_handler: MagicMock
    ):
        """
        GIVEN: Insufficient data (less than 5 points)
        WHEN: Building features
        THEN: Should raise FeatureBuilderError
        """
        # GIVEN - Only 3 data points
        timestamps = pd.date_range(start=CREATION_TIME, periods=3, freq="15s")
        sparse_pool_df = pd.DataFrame(
            {
                "timestamp": timestamps,
                "liquidity_usd": [10000, 10100, 10200],
                "transaction_count_24h": [10, 11, 12],
            }
        )
        sparse_token_df = pd.DataFrame(
            {
                "timestamp": timestamps,
                "holder_count": [50, 51, 52],
                "price": [0.1, 0.101, 0.102],
                "supply": [1000000000] * 3,
            }
        )
        mock_db_handler.query_to_df.side_effect = [sparse_pool_df, sparse_token_df]

        # WHEN/THEN
        with pytest.raises(FeatureBuilderError, match="Could not generate features"):
            feature_builder.build_features_for_pool(
                pool_address="test_pool",
                main_token_address="test_token",
                creation_time=CREATION_TIME,
                t_predict_delta=timedelta(minutes=15),
            )

    def test_empty_dataframe_error(
        self, feature_builder: FeatureBuilder, mock_db_handler: MagicMock
    ):
        """
        GIVEN: Database returns empty dataframes
        WHEN: Building features
        THEN: Should raise FeatureBuilderError
        """
        # GIVEN
        mock_db_handler.query_to_df.return_value = pd.DataFrame()

        # WHEN/THEN
        with pytest.raises(FeatureBuilderError, match="Could not generate features"):
            feature_builder.build_features_for_pool(
                pool_address="test_pool",
                main_token_address="test_token",
                creation_time=CREATION_TIME,
                t_predict_delta=timedelta(minutes=15),
            )

    def test_database_query_error(
        self, feature_builder: FeatureBuilder, mock_db_handler: MagicMock
    ):
        """
        GIVEN: Database query raises an exception
        WHEN: Building features
        THEN: Should raise FeatureBuilderError with proper context
        """
        # GIVEN
        mock_db_handler.query_to_df.side_effect = QueryError("Database connection lost")

        # WHEN/THEN
        with pytest.raises(FeatureBuilderError, match="Could not generate features"):
            feature_builder.build_features_for_pool(
                pool_address="test_pool",
                main_token_address="test_token",
                creation_time=CREATION_TIME,
                t_predict_delta=timedelta(minutes=15),
            )

    def test_large_time_delta(
        self, feature_builder: FeatureBuilder, mock_db_handler: MagicMock
    ):
        """
        GIVEN: A very large time delta (2 hours)
        WHEN: Building features
        THEN: Should handle correctly without overflow
        """
        # GIVEN - 2 hours of data
        timestamps = pd.date_range(
            start=CREATION_TIME, periods=480, freq="15s"
        )  # 2 hours

        pool_df = pd.DataFrame(
            {
                "timestamp": timestamps,
                "liquidity_usd": np.linspace(10000, 50000, 480),
                "transaction_count_24h": np.linspace(10, 500, 480).astype(int),
            }
        )

        token_df = pd.DataFrame(
            {
                "timestamp": timestamps,
                "holder_count": np.linspace(50, 1000, 480).astype(int),
                "price": np.linspace(0.1, 0.5, 480),
                "supply": [1000000000] * 480,
            }
        )

        mock_db_handler.query_to_df.side_effect = [pool_df, token_df]

        # WHEN
        features = feature_builder.build_features_for_pool(
            pool_address="test_pool",
            main_token_address="test_token",
            creation_time=CREATION_TIME,
            t_predict_delta=timedelta(hours=2),
        )

        # THEN
        assert isinstance(features, dict)
        assert features["liq_initial"] == 10000.0
        assert features["liq_final"] == 50000.0
        assert features["holders_growth_abs"] == 950  # 1000 - 50


# ============================================================================
# TESTS: Private Methods
# ============================================================================


class TestPrivateMethods:
    """Tests for private methods that contain critical logic."""

    def test_fetch_timeseries_data_success(
        self,
        feature_builder: FeatureBuilder,
        mock_db_handler: MagicMock,
        sample_timeseries_data: tuple[pd.DataFrame, pd.DataFrame],
    ):
        """
        GIVEN: Valid database responses
        WHEN: Fetching timeseries data
        THEN: Should return properly indexed DataFrames
        """
        # GIVEN
        pool_df, token_df = sample_timeseries_data
        mock_db_handler.query_to_df.side_effect = [pool_df, token_df]

        # WHEN
        pool_result, token_result = feature_builder._fetch_timeseries_data(
            pool_addr="test_pool",
            token_addr="test_token",
            create_time=CREATION_TIME,
            delta=timedelta(minutes=15),
        )

        # THEN
        assert isinstance(pool_result.index, pd.DatetimeIndex)
        assert isinstance(token_result.index, pd.DatetimeIndex)
        assert len(pool_result) == 81
        assert len(token_result) == 81
        assert pool_result.index.tz is not None  # Should be timezone-aware

    def test_fetch_timeseries_data_with_duplicates(
        self, feature_builder: FeatureBuilder, mock_db_handler: MagicMock
    ):
        """
        GIVEN: Database returns data with duplicate timestamps
        WHEN: Fetching timeseries data
        THEN: Should deduplicate keeping first occurrence
        """
        # GIVEN - Data with duplicate timestamps
        timestamps = pd.date_range(start=CREATION_TIME, periods=5, freq="15s")
        duplicate_timestamps = list(timestamps) + [
            timestamps[2],
            timestamps[3],
        ]  # Add duplicates

        pool_df = pd.DataFrame(
            {
                "timestamp": duplicate_timestamps,
                "liquidity_usd": [10000, 10100, 10200, 10300, 10400, 99999, 88888],
                "transaction_count_24h": [10, 11, 12, 13, 14, 999, 888],
            }
        )

        token_df = pd.DataFrame(
            {
                "timestamp": duplicate_timestamps,
                "holder_count": [50, 51, 52, 53, 54, 999, 888],
                "price": [0.1, 0.101, 0.102, 0.103, 0.104, 9.99, 8.88],
                "supply": [1000000000] * 7,
            }
        )

        mock_db_handler.query_to_df.side_effect = [pool_df, token_df]

        # WHEN
        pool_result, token_result = feature_builder._fetch_timeseries_data(
            pool_addr="test_pool",
            token_addr="test_token",
            create_time=CREATION_TIME,
            delta=timedelta(minutes=15),
        )

        # THEN
        assert len(pool_result) == 5  # Duplicates removed
        assert len(token_result) == 5
        # Verify first values were kept
        assert pool_result.loc[timestamps[2], "liquidity_usd"] == 10200
        assert token_result.loc[timestamps[3], "holder_count"] == 53

    def test_fetch_timeseries_data_renames_alternate_timestamp_columns(
        self,
        feature_builder: FeatureBuilder,
        mock_db_handler: MagicMock,
        sample_timeseries_data: tuple[pd.DataFrame, pd.DataFrame],
        caplog: pytest.LogCaptureFixture,
    ):
        """
        GIVEN: Timeseries data with schema-drifted timestamp column names
        WHEN: Fetching timeseries data
        THEN: Should rename alternate timestamp columns and index correctly
        """
        pool_df, token_df = sample_timeseries_data
        pool_df = pool_df.rename(columns={"timestamp": "ts"})
        token_df = token_df.rename(columns={"timestamp": "created_at"})

        mock_db_handler.query_to_df.side_effect = [pool_df, token_df]

        caplog.set_level(logging.WARNING, logger="helios.prediction.feature_builder")

        pool_result, token_result = feature_builder._fetch_timeseries_data(
            pool_addr="test_pool",
            token_addr="test_token",
            create_time=CREATION_TIME,
            delta=timedelta(minutes=15),
        )

        assert isinstance(pool_result.index, pd.DatetimeIndex)
        assert isinstance(token_result.index, pd.DatetimeIndex)
        assert pool_result.index.tz is not None
        assert "Renaming 'ts' column to 'timestamp'" in caplog.text
        assert "Renaming 'created_at' column to 'timestamp'" in caplog.text

    def test_fetch_timeseries_data_positional_columns_are_mapped(
        self,
        feature_builder: FeatureBuilder,
        mock_db_handler: MagicMock,
        sample_timeseries_data: tuple[pd.DataFrame, pd.DataFrame],
        caplog: pytest.LogCaptureFixture,
    ):
        """
        GIVEN: Timeseries data returned with positional columns (RangeIndex)
        WHEN: Fetching timeseries data
        THEN: Should apply fallback column mapping and index correctly
        """
        pool_df, token_df = sample_timeseries_data
        pool_df_positional = pd.DataFrame(
            pool_df[["timestamp", "liquidity_usd", "transaction_count_24h"]].to_numpy()
        )
        token_df_positional = pd.DataFrame(
            token_df[["timestamp", "price", "holder_count"]].to_numpy()
        )

        mock_db_handler.query_to_df.side_effect = [
            pool_df_positional,
            token_df_positional,
        ]

        caplog.set_level(logging.WARNING, logger="helios.prediction.feature_builder")

        pool_result, token_result = feature_builder._fetch_timeseries_data(
            pool_addr="test_pool",
            token_addr="test_token",
            create_time=CREATION_TIME,
            delta=timedelta(minutes=15),
        )

        assert (
            "Applying positional column names for timeseries dataframe" in caplog.text
        )
        assert isinstance(pool_result.index, pd.DatetimeIndex)
        assert isinstance(token_result.index, pd.DatetimeIndex)
        assert "liquidity_usd" in pool_result.columns
        assert "transaction_count_24h" in pool_result.columns
        assert "price" in token_result.columns
        assert "holder_count" in token_result.columns

    def test_fetch_timeseries_data_missing_holder_count_uses_unique_traders_proxy(
        self,
        feature_builder: FeatureBuilder,
        mock_db_handler: MagicMock,
        sample_timeseries_data: tuple[pd.DataFrame, pd.DataFrame],
        caplog: pytest.LogCaptureFixture,
    ):
        """
        GIVEN: Token timeseries missing valid holder_count but pool has unique_traders_24h
        WHEN: Fetching timeseries data in legacy holder mode
        THEN: Should proxy holder_count from unique_traders_24h and warn
        """
        pool_df, token_df = sample_timeseries_data
        pool_df = pool_df.assign(
            unique_traders_24h=np.linspace(100, 500, len(pool_df)).astype(int)
        )
        token_df = token_df.assign(holder_count=np.nan)

        mock_db_handler.query_to_df.side_effect = [pool_df, token_df]

        caplog.set_level(logging.WARNING, logger="helios.prediction.feature_builder")
        with patch("helios.config.AppConfig") as mock_app_config:
            cfg = MagicMock()
            cfg.USE_LEGACY_HOLDER_FEATURES = True
            mock_app_config.return_value = cfg

            pool_result, token_result = feature_builder._fetch_timeseries_data(
                pool_addr="test_pool",
                token_addr="test_token",
                create_time=CREATION_TIME,
                delta=timedelta(minutes=15),
            )

        assert "Using unique_traders_24h as holder_count proxy" in caplog.text
        assert token_result["holder_count"].notna().all()
        assert np.allclose(
            token_result["holder_count"].to_numpy(),
            pool_result["unique_traders_24h"].to_numpy(),
        )

    def test_fetch_timeseries_data_new_models_path_uses_unique_traders_holder_feature(
        self,
        feature_builder: FeatureBuilder,
        mock_db_handler: MagicMock,
        sample_timeseries_data: tuple[pd.DataFrame, pd.DataFrame],
        caplog: pytest.LogCaptureFixture,
    ):
        """
        GIVEN: New-models holder mode enabled and unique_traders_24h is available
        WHEN: Fetching timeseries data
        THEN: Should use unique_traders_24h as the holder feature and log info
        """
        pool_df, token_df = sample_timeseries_data
        pool_df = pool_df.assign(
            unique_traders_24h=np.linspace(1000, 2000, len(pool_df)).astype(int)
        )
        original_holders = token_df["holder_count"].copy()

        mock_db_handler.query_to_df.side_effect = [pool_df, token_df]

        caplog.set_level(logging.INFO, logger="helios.prediction.feature_builder")
        with patch("helios.config.AppConfig") as mock_app_config:
            cfg = MagicMock()
            cfg.USE_LEGACY_HOLDER_FEATURES = False
            mock_app_config.return_value = cfg

            pool_result, token_result = feature_builder._fetch_timeseries_data(
                pool_addr="test_pool",
                token_addr="test_token",
                create_time=CREATION_TIME,
                delta=timedelta(minutes=15),
            )

        assert (
            "Using unique_traders_24h as holder feature (new models path)"
            in caplog.text
        )
        assert not np.allclose(
            token_result["holder_count"].to_numpy(), original_holders.to_numpy()
        )
        assert np.allclose(
            token_result["holder_count"].to_numpy(),
            pool_result["unique_traders_24h"].to_numpy(),
        )

    def test_fetch_timeseries_data_config_load_failure_defaults_to_legacy_holders(
        self,
        feature_builder: FeatureBuilder,
        mock_db_handler: MagicMock,
        sample_timeseries_data: tuple[pd.DataFrame, pd.DataFrame],
    ):
        """
        GIVEN: AppConfig cannot be instantiated
        WHEN: Fetching timeseries data
        THEN: Should default to legacy holder_count behavior without crashing
        """
        pool_df, token_df = sample_timeseries_data
        pool_df = pool_df.assign(
            unique_traders_24h=np.linspace(1000, 2000, len(pool_df)).astype(int)
        )
        original_holders = token_df["holder_count"].copy()

        mock_db_handler.query_to_df.side_effect = [pool_df, token_df]

        with patch(
            "helios.config.AppConfig", side_effect=RuntimeError("config load failed")
        ):
            _, token_result = feature_builder._fetch_timeseries_data(
                pool_addr="test_pool",
                token_addr="test_token",
                create_time=CREATION_TIME,
                delta=timedelta(minutes=15),
            )

        assert np.allclose(
            token_result["holder_count"].to_numpy(), original_holders.to_numpy()
        )

    def test_generate_embedding_for_pool(
        self,
        feature_builder: FeatureBuilder,
        sample_timeseries_data: tuple[pd.DataFrame, pd.DataFrame],
    ):
        """
        GIVEN: Valid pool and token data
        WHEN: Generating embedding for FAISS
        THEN: Should return correctly shaped and normalized embedding
        """
        # GIVEN
        pool_df, token_df = sample_timeseries_data
        pool_df = pool_df.set_index("timestamp")
        token_df = token_df.set_index("timestamp")

        # WHEN
        embedding = feature_builder._generate_embedding_for_pool(
            pool_data=pool_df,
            token_data=token_df,
            creation_time=CREATION_TIME,
            t_predict_delta=timedelta(minutes=15),
        )

        # THEN
        assert isinstance(embedding, np.ndarray)
        assert embedding.shape == (180,)  # 60 * 3 features
        assert embedding.dtype == np.float32
        # Check normalization (should be between 0 and 1)
        assert np.all(embedding >= 0)
        assert np.all(embedding <= 1)
        # Check structure: [price_60, holder_60, liq_60]
        assert len(embedding) == 180

    def test_generate_embedding_missing_column_is_skipped_with_warning(
        self,
        feature_builder: FeatureBuilder,
        sample_timeseries_data: tuple[pd.DataFrame, pd.DataFrame],
        caplog: pytest.LogCaptureFixture,
    ):
        """
        GIVEN: Token data missing a configured embedding series column
        WHEN: Generating an embedding
        THEN: Should skip the missing series, warn, and still return an embedding
        """
        pool_df, token_df = sample_timeseries_data
        pool_df = pool_df.set_index("timestamp")
        token_df = token_df.set_index("timestamp").drop(columns=["holder_count"])

        caplog.set_level(logging.WARNING, logger="helios.prediction.feature_builder")

        embedding = feature_builder._generate_embedding_for_pool(
            pool_data=pool_df,
            token_data=token_df,
            creation_time=CREATION_TIME,
            t_predict_delta=timedelta(minutes=15),
        )

        assert (
            "Missing column 'holder_count' for series 'holder_count' in embedding source; skipping"
            in caplog.text
        )
        assert isinstance(embedding, np.ndarray)
        assert embedding.shape == (120,)  # 60 points * 2 remaining series
        assert embedding.dtype == np.float32

    def test_generate_embedding_no_valid_series_raises(
        self,
        feature_builder: FeatureBuilder,
        caplog: pytest.LogCaptureFixture,
    ):
        """
        GIVEN: No valid embedding series are available in the timeseries inputs
        WHEN: Generating an embedding
        THEN: Should raise FeatureBuilderError to avoid silent FAISS searches
        """
        timestamps = pd.date_range(start=CREATION_TIME, periods=81, freq="15s")
        pool_df = pd.DataFrame(index=timestamps)
        token_df = pd.DataFrame(index=timestamps)

        caplog.set_level(logging.ERROR, logger="helios.prediction.feature_builder")

        with pytest.raises(
            FeatureBuilderError,
            match="Cannot generate embedding: no valid series found",
        ):
            feature_builder._generate_embedding_for_pool(
                pool_data=pool_df,
                token_data=token_df,
                creation_time=CREATION_TIME,
                t_predict_delta=timedelta(minutes=15),
            )

        assert "No valid series for embedding - data pipeline issue" in caplog.text


# ============================================================================
# TESTS: Static Methods
# ============================================================================


class TestStaticMethods:
    """Tests for static methods."""

    def test_calculate_feature_hash_deterministic(self):
        """
        GIVEN: Same feature dictionary
        WHEN: Calculating hash multiple times
        THEN: Should produce identical hash
        """
        # GIVEN
        features = {
            "liq_initial": 10000.0,
            "liq_final": 15000.0,
            "holders_initial": 50,
            "price_slope": 0.001,
        }

        # WHEN
        hash1 = FeatureBuilder._calculate_feature_hash(features)
        hash2 = FeatureBuilder._calculate_feature_hash(features)

        # THEN
        assert hash1 == hash2
        assert len(hash1) == 40  # SHA-1 hash

    def test_calculate_feature_hash_different_values(self):
        """
        GIVEN: Different feature dictionaries
        WHEN: Calculating hashes
        THEN: Should produce different hashes
        """
        # GIVEN
        features1 = {"liq_initial": 10000.0, "holders_initial": 50}
        features2 = {
            "liq_initial": 10001.0,
            "holders_initial": 50,
        }  # Slightly different

        # WHEN
        hash1 = FeatureBuilder._calculate_feature_hash(features1)
        hash2 = FeatureBuilder._calculate_feature_hash(features2)

        # THEN
        assert hash1 != hash2

    def test_calculate_feature_hash_numpy_types(self):
        """
        GIVEN: Features with numpy data types
        WHEN: Calculating hash
        THEN: Should handle conversion properly
        """
        # GIVEN
        features = {
            "liq_initial": np.float64(10000.0),
            "holders_initial": np.int64(50),
            "price_array_mean": np.float32(0.1),
        }

        # WHEN/THEN - Should not raise exception
        hash_result = FeatureBuilder._calculate_feature_hash(features)
        assert isinstance(hash_result, str)
        assert len(hash_result) == 40

    def test_calculate_feature_hash_order_independence(self):
        """
        GIVEN: Same features in different order
        WHEN: Calculating hash
        THEN: Should produce same hash (order-independent)
        """
        # GIVEN
        features1 = {"a": 1, "b": 2, "c": 3}
        features2 = {"c": 3, "a": 1, "b": 2}  # Different order

        # WHEN
        hash1 = FeatureBuilder._calculate_feature_hash(features1)
        hash2 = FeatureBuilder._calculate_feature_hash(features2)

        # THEN
        assert hash1 == hash2  # Should be same despite order


# ============================================================================
# TESTS: FAISS Feature Generation
# ============================================================================


class TestFAISSFeatureGeneration:
    """Tests for FAISS similarity feature generation."""

    def test_faiss_feature_generation_success(
        self,
        mock_db_handler: MagicMock,
        mock_faiss_index: MagicMock,
        sample_timeseries_data: tuple[pd.DataFrame, pd.DataFrame],
    ):
        """
        GIVEN: Valid FAISS index and labels
        WHEN: Building features with FAISS enabled
        THEN: Should calculate winner_neighbor_ratio correctly
        """
        # GIVEN - Mock FAISS components
        # Return 11 neighbors (first is self, next 10 are actual neighbors)
        mock_faiss_index.search.return_value = (
            None,
            np.array([[0, 10, 20, 30, 40, 50, 60, 70, 80, 90, -1]]),
        )

        # Create labels: 10, 30, 50 are winners (1), others are losers (0)
        mock_faiss_labels = np.zeros(100)
        mock_faiss_labels[[10, 30, 50]] = 1

        pool_df, token_df = sample_timeseries_data
        mock_db_handler.query_to_df.side_effect = [pool_df, token_df]

        # Create builder with FAISS components
        builder = FeatureBuilder(
            prediction_dal=mock_db_handler,
            faiss_index=mock_faiss_index,
            faiss_labels=mock_faiss_labels,
        )

        # WHEN
        features = builder.build_features_for_pool(
            "pool1",
            "token1",
            CREATION_TIME,
            timedelta(minutes=15),
            include_faiss_feature=True,
        )

        # THEN
        assert "winner_neighbor_ratio" in features
        # Expected: 3 winners out of 10 neighbors (excluding -1)
        expected_ratio = 3 / 10
        assert features["winner_neighbor_ratio"] == pytest.approx(expected_ratio)

        # Verify FAISS search was called with correct shape
        mock_faiss_index.search.assert_called_once()
        call_args = mock_faiss_index.search.call_args[0]
        assert call_args[0].shape == (1, 180)  # 60*3 features
        assert call_args[1] == 11  # k=11

    def test_faiss_feature_with_no_index(
        self,
        mock_db_handler: MagicMock,
        sample_timeseries_data: tuple[pd.DataFrame, pd.DataFrame],
    ):
        """
        GIVEN: FAISS components not loaded (None)
        WHEN: Building features with FAISS enabled
        THEN: Should return 0.0 for winner_neighbor_ratio
        """
        # GIVEN
        pool_df, token_df = sample_timeseries_data
        mock_db_handler.query_to_df.side_effect = [pool_df, token_df]

        # Builder without FAISS components
        builder = FeatureBuilder(
            prediction_dal=mock_db_handler,
            faiss_index=None,
            faiss_labels=None,
        )

        # WHEN
        features = builder.build_features_for_pool(
            "pool1",
            "token1",
            CREATION_TIME,
            timedelta(minutes=15),
            include_faiss_feature=True,
        )

        # THEN
        assert features["winner_neighbor_ratio"] == 0.0

    def test_faiss_feature_all_invalid_neighbors(
        self,
        mock_db_handler: MagicMock,
        mock_faiss_index: MagicMock,
        sample_timeseries_data: tuple[pd.DataFrame, pd.DataFrame],
    ):
        """
        GIVEN: FAISS returns all invalid neighbors (-1)
        WHEN: Building features with FAISS
        THEN: Should return 0.0 for winner_neighbor_ratio
        """
        # GIVEN
        # All neighbors are invalid
        mock_faiss_index.search.return_value = (
            None,
            np.array([[-1, -1, -1, -1, -1, -1, -1, -1, -1, -1, -1]]),
        )
        mock_faiss_labels = np.zeros(100)

        pool_df, token_df = sample_timeseries_data
        mock_db_handler.query_to_df.side_effect = [pool_df, token_df]

        builder = FeatureBuilder(
            prediction_dal=mock_db_handler,
            faiss_index=mock_faiss_index,
            faiss_labels=mock_faiss_labels,
        )

        # WHEN
        features = builder.build_features_for_pool(
            "pool1",
            "token1",
            CREATION_TIME,
            timedelta(minutes=15),
            include_faiss_feature=True,
        )

        # THEN
        assert features["winner_neighbor_ratio"] == 0.0

    def test_faiss_feature_empty_search_results(
        self,
        mock_db_handler: MagicMock,
        mock_faiss_index: MagicMock,
        sample_timeseries_data: tuple[pd.DataFrame, pd.DataFrame],
    ):
        """
        GIVEN: FAISS returns empty search results
        WHEN: Building features with FAISS
        THEN: Should handle gracefully and return 0.0
        """
        # GIVEN
        # Empty results
        mock_faiss_index.search.return_value = (None, np.array([[]]))
        mock_faiss_labels = np.zeros(100)

        pool_df, token_df = sample_timeseries_data
        mock_db_handler.query_to_df.side_effect = [pool_df, token_df]

        builder = FeatureBuilder(
            prediction_dal=mock_db_handler,
            faiss_index=mock_faiss_index,
            faiss_labels=mock_faiss_labels,
        )

        # WHEN
        features = builder.build_features_for_pool(
            "pool1",
            "token1",
            CREATION_TIME,
            timedelta(minutes=15),
            include_faiss_feature=True,
        )

        # THEN
        assert features["winner_neighbor_ratio"] == 0.0


# ============================================================================
# TESTS: Standalone Feature Functions
# ============================================================================


class TestStandaloneFeatureFunctions:
    """Tests for _create_baseline_features and _create_advanced_features."""

    def test_baseline_features_correct_calculations(self):
        """
        GIVEN: Known input data
        WHEN: Creating baseline features
        THEN: Should calculate exact expected values
        """
        # GIVEN - Simple linear data for easy verification
        timestamps = pd.date_range(start=CREATION_TIME, periods=10, freq="15s")

        pool_data = pd.DataFrame(
            {
                "liquidity_usd": [
                    1000,
                    2000,
                    3000,
                    4000,
                    5000,
                    6000,
                    7000,
                    8000,
                    9000,
                    10000,
                ],
                "transaction_count_24h": [10, 20, 30, 40, 50, 60, 70, 80, 90, 100],
            },
            index=timestamps,
        )

        token_data = pd.DataFrame(
            {
                "holder_count": [100, 110, 120, 130, 140, 150, 160, 170, 180, 190],
                "price": [1.0, 1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 1.7, 1.8, 1.9],
                "supply": [1000000000] * 10,
            },
            index=timestamps,
        )

        # WHEN
        features = _create_baseline_features(
            pool_data,
            token_data,
            CREATION_TIME,
            timedelta(minutes=2),  # Use all 10 points
        )

        # THEN - Verify exact calculations
        assert features["liq_initial"] == 1000
        # Window is 120s, but data spans 135s, so last point at 135s is excluded
        assert features["liq_final"] == 9000  # 9th point, not 10th
        assert features["liq_mean"] == 5000.0  # Mean of 1000-9000 (9 points)
        assert features["holders_initial"] == 100
        assert features["holders_final"] == 180  # 9th point, not 10th
        assert features["holders_growth_abs"] == 80  # 180 - 100
        # Slopes should be positive for increasing data
        assert features["liq_slope"] > 0
        assert features["holders_slope"] > 0
        assert features["price_slope"] > 0

    def test_baseline_features_with_edge_cases(self):
        """
        GIVEN: Edge case data (zeros, constants)
        WHEN: Creating baseline features
        THEN: Should handle division by zero and return safe values
        """
        # GIVEN
        timestamps = pd.date_range(start=CREATION_TIME, periods=10, freq="15s")

        # Zero liquidity case
        pool_data = pd.DataFrame(
            {"liquidity_usd": [0] * 10, "transaction_count_24h": [5] * 10},
            index=timestamps,
        )

        token_data = pd.DataFrame(
            {
                "holder_count": [100] * 10,
                "price": [0.1] * 10,
                "supply": [1000000000] * 10,
            },
            index=timestamps,
        )

        # WHEN
        features = _create_baseline_features(
            pool_data, token_data, CREATION_TIME, timedelta(minutes=5)
        )

        # THEN
        assert features["liq_initial"] == 0
        assert features["liq_final"] == 0
        assert features["liq_mean"] == 0
        assert features["liq_volatility_rel"] == 0  # Should handle division by zero
        assert features["liq_drawdown"] == 0  # Should handle division by zero
        assert features["liq_slope"] == 0  # Constant values
        # Use approximate equality for floating point comparisons
        assert features["holders_slope"] == pytest.approx(
            0, abs=1e-10
        )  # Constant values
        assert features["price_volatility_rel"] == 0  # No volatility

    def test_advanced_features_correct_calculations(self):
        """
        GIVEN: Known baseline features and data
        WHEN: Creating advanced features
        THEN: Should calculate expected values
        """
        # GIVEN
        timestamps = pd.date_range(start=CREATION_TIME, periods=10, freq="15s")

        # Data with known pattern for testing
        pool_data = pd.DataFrame(
            {
                "liquidity_usd": [
                    10000,
                    11000,
                    12000,
                    11000,
                    10000,
                    9000,
                    8000,
                    9000,
                    10000,
                    11000,
                ],
                "transaction_count_24h": [10] * 10,
            },
            index=timestamps,
        )

        token_data = pd.DataFrame(
            {
                "holder_count": [100, 105, 110, 115, 120, 125, 130, 135, 140, 145],
                "price": [0.1] * 10,
                "supply": [1000000000] * 10,
            },
            index=timestamps,
        )

        baseline_features = {
            "liq_initial": 10000,
            "liq_final": 11000,
            "holders_initial": 100,
            "holders_final": 145,
            "holders_slope": 5,  # Positive growth
            "liq_slope": 100,
            "price_slope": 0,
        }

        # WHEN
        features = _create_advanced_features(
            pool_data,
            token_data,
            CREATION_TIME,
            baseline_features,
            timedelta(minutes=2),
        )

        # THEN
        assert "capital_per_holder_final" in features
        assert features["capital_per_holder_final"] == pytest.approx(
            11000 / 145, abs=0.01
        )
        assert "max_intra_window_liq_drawdown_pct" in features
        # Peak was 12000, low was 8000, drawdown = (12000-8000)/12000 = 0.333
        assert features["max_intra_window_liq_drawdown_pct"] == pytest.approx(
            0.333, abs=0.01
        )

    def test_advanced_features_empty_liquidity_sets_drawdown_and_streak_zero(self):
        """
        GIVEN: A window with all-NaN liquidity values
        WHEN: Creating advanced features
        THEN: Should default intra-window liquidity metrics to zero
        """
        timestamps = pd.date_range(start=CREATION_TIME, periods=10, freq="15s")

        pool_data = pd.DataFrame(
            {
                "liquidity_usd": [np.nan] * 10,
                "transaction_count_24h": [10] * 10,
            },
            index=timestamps,
        )
        token_data = pd.DataFrame(
            {
                "holder_count": [100] * 10,
                "price": [0.1] * 10,
                "supply": [1000000000] * 10,
            },
            index=timestamps,
        )
        baseline_features = {
            "liq_initial": 0,
            "liq_final": 0,
            "holders_initial": 0,
            "holders_final": 0,
            "holders_slope": 0,
            "liq_slope": 0,
            "price_slope": 0,
        }

        features = _create_advanced_features(
            pool_data,
            token_data,
            CREATION_TIME,
            baseline_features,
            timedelta(minutes=2),
        )

        assert features["max_intra_window_liq_drawdown_pct"] == 0
        assert features["longest_liquidity_decline_streak"] == 0

    def test_advanced_features_empty_price_sets_choppiness_zero(self):
        """
        GIVEN: A window with all-NaN price values
        WHEN: Creating advanced features
        THEN: Should default price_choppiness to zero
        """
        timestamps = pd.date_range(start=CREATION_TIME, periods=10, freq="15s")

        pool_data = pd.DataFrame(
            {
                "liquidity_usd": np.linspace(10_000, 11_000, 10),
                "transaction_count_24h": [10] * 10,
            },
            index=timestamps,
        )
        token_data = pd.DataFrame(
            {
                "holder_count": [100] * 10,
                "price": [np.nan] * 10,
                "supply": [1000000000] * 10,
            },
            index=timestamps,
        )
        baseline_features = {
            "liq_initial": 0,
            "liq_final": 0,
            "holders_initial": 0,
            "holders_final": 0,
            "holders_slope": 0,
            "liq_slope": 0,
            "price_slope": 0,
        }

        features = _create_advanced_features(
            pool_data,
            token_data,
            CREATION_TIME,
            baseline_features,
            timedelta(minutes=2),
        )

        assert features["price_choppiness"] == 0

    def test_advanced_features_division_by_zero(self):
        """
        GIVEN: Edge case data with zero values
        WHEN: Creating advanced features
        THEN: Should handle all division by zero cases
        """
        # GIVEN
        timestamps = pd.date_range(start=CREATION_TIME, periods=10, freq="15s")

        pool_data = pd.DataFrame(
            {
                "liquidity_usd": [10000] * 10,  # Constant
                "transaction_count_24h": [10] * 10,
            },
            index=timestamps,
        )

        token_data = pd.DataFrame(
            {
                "holder_count": [0] * 10,  # Zero holders
                "price": [0.1] * 10,
                "supply": [1000000000] * 10,
            },
            index=timestamps,
        )

        baseline_features = {
            "liq_initial": 10000,
            "liq_final": 10000,
            "holders_initial": 0,
            "holders_final": 0,
            "holders_slope": 0,
            "liq_slope": 0,
            "price_slope": 0,
        }

        # WHEN
        features = _create_advanced_features(
            pool_data,
            token_data,
            CREATION_TIME,
            baseline_features,
            timedelta(minutes=5),
        )

        # THEN
        assert features["capital_per_holder_final"] == 0  # Division by zero handled
        assert features["price_momentum_per_capita"] == 0  # Division by zero handled
        assert features["holder_growth_stability"] == 0  # Zero holders handled
        assert features["liq_vs_holder_divergence"] == 0  # Zero initial values handled
        assert features["price_choppiness"] == 0  # No price movement

    def test_division_boundaries_critical(self):
        """
        CRITICAL MUTATION TEST: Test exact boundary conditions for divisions
        Kills mutations: > 0 to >= 0, > 0 to > 1
        """
        timestamps = pd.date_range(start=CREATION_TIME, periods=10, freq="15s")

        # Test case 1: mean exactly 0
        pool_data = pd.DataFrame(
            {
                "liquidity_usd": [-5, -3, -1, 0, 1, 3, 5, 0, -2, 2],  # mean = 0
                "transaction_count_24h": [10] * 10,
            },
            index=timestamps,
        )

        token_data = pd.DataFrame(
            {
                "holder_count": [100] * 10,
                "price": [-0.5, -0.3, -0.1, 0, 0.1, 0.3, 0.5, 0, -0.2, 0.2],  # mean = 0
                "supply": [1e9] * 10,
            },
            index=timestamps,
        )

        features = _create_baseline_features(
            pool_data, token_data, CREATION_TIME, timedelta(minutes=2)
        )

        # When mean is exactly 0, volatility_rel should be 0 (not divide)
        assert features["liq_volatility_rel"] == 0
        assert features["price_volatility_rel"] == 0

        # Test case 2: mean between 0 and 1 (tests > 0 vs > 1 boundary)
        pool_data["liquidity_usd"] = [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0]
        features2 = _create_baseline_features(
            pool_data, token_data, CREATION_TIME, timedelta(minutes=2)
        )

        # Should calculate volatility when mean is 0.55 (between 0 and 1)
        assert features2["liq_volatility_rel"] != 0
        assert not np.isnan(features2["liq_volatility_rel"])

    def test_baseline_features_none_window_would_crash(self):
        """
        MUTATION VERIFICATION: Confirm that None windows would produce wrong results
        This test documents why the mutations are critical
        """
        timestamps = pd.date_range(start=CREATION_TIME, periods=10, freq="15s")
        pool_data = pd.DataFrame(
            {
                "liquidity_usd": [
                    1000,
                    2000,
                    3000,
                    4000,
                    5000,
                    6000,
                    7000,
                    8000,
                    9000,
                    10000,
                ],
                "transaction_count_24h": [10] * 10,
            },
            index=timestamps,
        )

        # Test that None would produce different results than proper time windows
        # None in pandas slicing means "from beginning" or "to end"
        window_start = CREATION_TIME
        window_end = CREATION_TIME + timedelta(minutes=2)

        # Proper window
        proper_window_data = pool_data[window_start:window_end]
        assert len(proper_window_data) > 0
        assert len(proper_window_data) < len(pool_data)

        # If start was None (mutation), would get all data from beginning
        none_start_data = pool_data[None:window_end]
        assert len(none_start_data) == len(proper_window_data)  # In this case same

        # If end was None (mutation), would get all data to end
        none_end_data = pool_data[window_start:None]
        assert len(none_end_data) == len(pool_data)  # Gets everything!
        assert len(none_end_data) != len(proper_window_data)  # Different result!

        # This demonstrates the mutation would produce incorrect features

    def test_exact_nonzero_liq_drawdown(self):
        """
        MUTATION HARDENING: exact liq_drawdown for non-degenerate data.
        liq_drawdown = (max - final) / max when max > 0.
        """
        timestamps = pd.date_range(start=CREATION_TIME, periods=5, freq="15s")
        pool_data = pd.DataFrame(
            {
                "liquidity_usd": [100, 300, 200, 250, 150],
                "transaction_count_24h": [10] * 5,
            },
            index=timestamps,
        )
        token_data = pd.DataFrame(
            {
                "holder_count": [10, 15, 12, 18, 20],
                "price": [1.0, 2.0, 1.5, 1.8, 1.2],
                "supply": [1_000_000_000] * 5,
            },
            index=timestamps,
        )
        features = _create_baseline_features(
            pool_data, token_data, CREATION_TIME, timedelta(minutes=2)
        )
        # max=300, final=150 → (300-150)/300 = 0.5
        assert features["liq_drawdown"] == pytest.approx(0.5)
        # Verify the formula direction: positive drawdown means final < max
        assert features["liq_drawdown"] > 0

    def test_exact_nonzero_liq_volatility_rel(self):
        """
        MUTATION HARDENING: exact liq_volatility_rel = std(ddof=1) / mean.
        """
        timestamps = pd.date_range(start=CREATION_TIME, periods=5, freq="15s")
        # liq = [100, 300, 200, 250, 150]; mean=200, std(ddof=1)=sqrt(25000/4)=sqrt(6250)
        pool_data = pd.DataFrame(
            {
                "liquidity_usd": [100, 300, 200, 250, 150],
                "transaction_count_24h": [10] * 5,
            },
            index=timestamps,
        )
        token_data = pd.DataFrame(
            {
                "holder_count": [10, 15, 12, 18, 20],
                "price": [1.0, 2.0, 1.5, 1.8, 1.2],
                "supply": [1_000_000_000] * 5,
            },
            index=timestamps,
        )
        features = _create_baseline_features(
            pool_data, token_data, CREATION_TIME, timedelta(minutes=2)
        )
        expected = np.sqrt(6250) / 200.0
        assert features["liq_volatility_rel"] == pytest.approx(expected, rel=1e-9)

    def test_exact_nonzero_price_volatility_rel(self):
        """
        MUTATION HARDENING: exact price_volatility_rel = std(ddof=1) / mean.
        """
        timestamps = pd.date_range(start=CREATION_TIME, periods=5, freq="15s")
        pool_data = pd.DataFrame(
            {"liquidity_usd": [1000] * 5, "transaction_count_24h": [10] * 5},
            index=timestamps,
        )
        # price = [1.0, 2.0, 1.5, 1.8, 1.2]; mean=1.5, std(ddof=1)=sqrt(0.17)
        token_data = pd.DataFrame(
            {
                "holder_count": [10, 15, 12, 18, 20],
                "price": [1.0, 2.0, 1.5, 1.8, 1.2],
                "supply": [1_000_000_000] * 5,
            },
            index=timestamps,
        )
        features = _create_baseline_features(
            pool_data, token_data, CREATION_TIME, timedelta(minutes=2)
        )
        expected = np.sqrt(0.17) / 1.5
        assert features["price_volatility_rel"] == pytest.approx(expected, rel=1e-9)

    def test_exact_nonzero_holder_growth_stability(self):
        """
        MUTATION HARDENING: holder_growth_stability = np.std(holders.diff().dropna()) / holders.mean().
        np.std uses ddof=0 by default.
        """
        timestamps = pd.date_range(start=CREATION_TIME, periods=5, freq="15s")
        pool_data = pd.DataFrame(
            {
                "liquidity_usd": np.linspace(10000, 11000, 5),
                "transaction_count_24h": [10] * 5,
            },
            index=timestamps,
        )
        # holders = [10, 15, 12, 18, 20]; diff = [5, -3, 6, 2]; mean_diff=2.5
        # np.std([5,-3,6,2], ddof=0) = sqrt(((2.5)^2+(5.5)^2+(3.5)^2+(0.5)^2)/4)
        #   = sqrt((6.25+30.25+12.25+0.25)/4) = sqrt(49/4) = 3.5
        # holders.mean() = (10+15+12+18+20)/5 = 15.0
        # holder_growth_stability = 3.5 / 15.0 = 7/30
        token_data = pd.DataFrame(
            {
                "holder_count": [10, 15, 12, 18, 20],
                "price": np.linspace(0.1, 0.14, 5),
                "supply": [1_000_000_000] * 5,
            },
            index=timestamps,
        )
        baseline = _create_baseline_features(
            pool_data, token_data, CREATION_TIME, timedelta(minutes=2)
        )
        adv = _create_advanced_features(
            pool_data, token_data, CREATION_TIME, baseline, timedelta(minutes=2)
        )
        assert adv["holder_growth_stability"] == pytest.approx(7.0 / 30.0, rel=1e-9)

    def test_exact_nonzero_r2_derived_adjusted_consistency(self):
        """
        MUTATION HARDENING: R²-derived outputs with partially noisy data (0 < R² < 1).
        adjusted_holders_consistency = R²_holders * holders_slope
        """
        timestamps = pd.date_range(start=CREATION_TIME, periods=6, freq="15s")
        # Holders with noise: trend is upward but not perfectly linear
        holders_vals = np.array([100, 115, 108, 130, 125, 140], dtype=float)
        pool_data = pd.DataFrame(
            {
                "liquidity_usd": np.linspace(10000, 11000, 6),
                "transaction_count_24h": [10] * 6,
            },
            index=timestamps,
        )
        token_data = pd.DataFrame(
            {
                "holder_count": holders_vals,
                "price": np.linspace(0.1, 0.15, 6),
                "supply": [1_000_000_000] * 6,
            },
            index=timestamps,
        )
        baseline = _create_baseline_features(
            pool_data, token_data, CREATION_TIME, timedelta(minutes=2)
        )
        adv = _create_advanced_features(
            pool_data, token_data, CREATION_TIME, baseline, timedelta(minutes=2)
        )
        # Verify the product structure: R² * slope, not just slope alone
        # With noisy data, 0 < R² < 1, so adjusted < slope (when slope > 0)
        assert baseline["holders_slope"] > 0
        assert adv["adjusted_holders_consistency"] > 0
        assert adv["adjusted_holders_consistency"] < baseline["holders_slope"]

        # Compute R² exactly to pin the value
        x = np.arange(len(holders_vals))
        slope, intercept = np.polyfit(x, holders_vals, 1)
        y_pred = slope * x + intercept
        ss_res = float(np.sum((holders_vals - y_pred) ** 2))
        ss_tot = float(np.sum((holders_vals - holders_vals.mean()) ** 2))
        r2 = 1.0 - (ss_res / ss_tot)
        expected = r2 * baseline["holders_slope"]
        assert adv["adjusted_holders_consistency"] == pytest.approx(expected, rel=1e-9)


# ============================================================================
# TESTS: Dense Frontier Partial-Window Behavior
# ============================================================================


class TestDenseFrontierPartialWindow:
    """Tests for _create_dense_frontier_features with fewer than 4 rows."""

    def test_single_row_left_pads_with_none(self):
        """
        GIVEN: Dense frame with 1 row
        WHEN: Creating dense frontier features
        THEN: Steps 00-02 are None (left-padded), step 03 holds the value
        """
        frame = pd.DataFrame(
            {
                "grid_ts": [datetime(2026, 4, 12, 12, 0, tzinfo=timezone.utc)],
                "price_state": [0.50],
                "liquidity_usd": [8000.0],
                "swap_count_15s": [3],
                "volume_15s_usd": [120.0],
                "unique_traders_15s": [2],
            }
        )
        features = _create_dense_frontier_features(frame)
        # Left-padded steps must be None
        assert features["price_state_step_00"] is None
        assert features["price_state_step_01"] is None
        assert features["price_state_step_02"] is None
        # The single row maps to step_03
        assert features["price_state_step_03"] == pytest.approx(0.50)
        assert features["liquidity_usd_locf_step_03"] == pytest.approx(8000.0)
        assert features["swap_count_15s_step_03"] == pytest.approx(3.0)
        assert features["volume_15s_usd_step_03"] == pytest.approx(120.0)
        assert features["unique_traders_15s_step_03"] == pytest.approx(2.0)

    def test_two_rows_left_pads_first_two_steps(self):
        """
        GIVEN: Dense frame with 2 rows
        WHEN: Creating dense frontier features
        THEN: Steps 00-01 are None, steps 02-03 hold the two rows in order
        """
        frame = pd.DataFrame(
            {
                "grid_ts": pd.date_range(
                    start=datetime(2026, 4, 12, 12, 0, tzinfo=timezone.utc),
                    periods=2,
                    freq="15s",
                ),
                "price_state": [0.10, 0.20],
                "liquidity_usd": [4000.0, 5000.0],
                "swap_count_15s": [1, 2],
                "volume_15s_usd": [50.0, 80.0],
                "unique_traders_15s": [1, 3],
            }
        )
        features = _create_dense_frontier_features(frame)
        assert features["liquidity_usd_locf_step_00"] is None
        assert features["liquidity_usd_locf_step_01"] is None
        assert features["liquidity_usd_locf_step_02"] == pytest.approx(4000.0)
        assert features["liquidity_usd_locf_step_03"] == pytest.approx(5000.0)
        assert features["price_state_step_00"] is None
        assert features["price_state_step_01"] is None
        assert features["price_state_step_02"] == pytest.approx(0.10)
        assert features["price_state_step_03"] == pytest.approx(0.20)

    def test_three_rows_left_pads_first_step(self):
        """
        GIVEN: Dense frame with 3 rows
        WHEN: Creating dense frontier features
        THEN: Step 00 is None, steps 01-03 hold values
        """
        frame = pd.DataFrame(
            {
                "grid_ts": pd.date_range(
                    start=datetime(2026, 4, 12, 12, 0, tzinfo=timezone.utc),
                    periods=3,
                    freq="15s",
                ),
                "price_state": [0.10, 0.20, 0.30],
                "liquidity_usd": [4000.0, 5000.0, 6000.0],
                "swap_count_15s": [1, 2, 3],
                "volume_15s_usd": [50.0, 80.0, 110.0],
                "unique_traders_15s": [1, 3, 5],
            }
        )
        features = _create_dense_frontier_features(frame)
        assert features["swap_count_15s_step_00"] is None
        assert features["swap_count_15s_step_01"] == pytest.approx(1.0)
        assert features["swap_count_15s_step_02"] == pytest.approx(2.0)
        assert features["swap_count_15s_step_03"] == pytest.approx(3.0)

    def test_excess_rows_uses_last_four(self):
        """
        GIVEN: Dense frame with more than 4 rows
        WHEN: Creating dense frontier features
        THEN: Only the last 4 rows are used (tail), no padding
        """
        frame = pd.DataFrame(
            {
                "grid_ts": pd.date_range(
                    start=datetime(2026, 4, 12, 12, 0, tzinfo=timezone.utc),
                    periods=6,
                    freq="15s",
                ),
                "price_state": [0.05, 0.10, 0.20, 0.30, 0.40, 0.50],
                "liquidity_usd": [1000, 2000, 3000, 4000, 5000, 6000],
                "swap_count_15s": [1, 2, 3, 4, 5, 6],
                "volume_15s_usd": [10, 20, 30, 40, 50, 60],
                "unique_traders_15s": [1, 1, 2, 2, 3, 3],
            }
        )
        features = _create_dense_frontier_features(frame)
        # Last 4 rows: indices 2-5 (values 0.20..0.50 for price_state)
        assert features["price_state_step_00"] == pytest.approx(0.20)
        assert features["price_state_step_01"] == pytest.approx(0.30)
        assert features["price_state_step_02"] == pytest.approx(0.40)
        assert features["price_state_step_03"] == pytest.approx(0.50)
        # No None padding
        assert all(
            features[f"liquidity_usd_locf_step_{i:02d}"] is not None for i in range(4)
        )

    def test_swap_activity_with_zero_priced_volume_fails_closed(self):
        """
        GIVEN: Dense row has swap activity but no priced USD volume
        WHEN: Creating dense frontier features
        THEN: Feature generation fails closed instead of emitting clean zero volume
        """
        frame = pd.DataFrame(
            {
                "grid_ts": [datetime(2026, 4, 12, 12, 0, tzinfo=timezone.utc)],
                "price_state": [0.50],
                "liquidity_usd": [8000.0],
                "swap_count_15s": [3],
                "has_swap": [True],
                "volume_15s_usd": [0.0],
                "unique_traders_15s": [2],
                "quality_flags": [{"priced_volume_available": False}],
            }
        )

        with pytest.raises(InsufficientDataError):
            _create_dense_frontier_features(frame)

    def test_unpriced_quality_flag_fails_closed_even_without_has_swap(self):
        """Quality flags win when activity fields are conservative or stale."""
        frame = pd.DataFrame(
            {
                "grid_ts": [datetime(2026, 4, 12, 12, 0, tzinfo=timezone.utc)],
                "price_state": [0.50],
                "liquidity_usd": [8000.0],
                "swap_count_15s": [0],
                "has_swap": [False],
                "volume_15s_usd": [0.0],
                "unique_traders_15s": [2],
                "quality_flags": [{"priced_volume_available": False}],
            }
        )

        with pytest.raises(InsufficientDataError):
            _create_dense_frontier_features(frame)

    def test_swap_count_without_has_swap_fails_closed_on_zero_volume(self):
        """Swap-count-only dense rows still fail closed when volume is unpriced."""
        frame = pd.DataFrame(
            {
                "grid_ts": [datetime(2026, 4, 12, 12, 0, tzinfo=timezone.utc)],
                "price_state": [0.50],
                "liquidity_usd": [8000.0],
                "swap_count_15s": [2],
                "volume_15s_usd": [0.0],
                "unique_traders_15s": [2],
            }
        )

        with pytest.raises(InsufficientDataError):
            _create_dense_frontier_features(frame)

    def test_no_swap_zero_volume_remains_valid(self):
        """No-swap windows may still carry zero volume features."""
        frame = pd.DataFrame(
            {
                "grid_ts": [datetime(2026, 4, 12, 12, 0, tzinfo=timezone.utc)],
                "price_state": [0.50],
                "liquidity_usd": [8000.0],
                "swap_count_15s": [0],
                "has_swap": [False],
                "volume_15s_usd": [0.0],
                "unique_traders_15s": [0],
                "quality_flags": [{"priced_volume_available": True}],
            }
        )

        features = _create_dense_frontier_features(frame)
        assert features["volume_15s_usd_step_03"] == pytest.approx(0.0)


# ============================================================================
# TESTS: entry_liquidity_usd on standard timeseries path
# ============================================================================


class TestEntryLiquidityStandardPath:
    """Tests for entry_liquidity_usd extraction from build_features_for_pool."""

    def test_entry_liquidity_usd_matches_last_window_liquidity(
        self,
        mock_db_handler: MagicMock,
        sample_timeseries_data: tuple[pd.DataFrame, pd.DataFrame],
    ):
        """
        MUTATION HARDENING: build_features_for_pool must return the correct
        ex-ante entry_liquidity_usd from _extract_entry_liquidity_feature.
        """
        pool_df, token_df = sample_timeseries_data
        mock_db_handler.query_to_df.side_effect = [pool_df, token_df]

        builder = FeatureBuilder(prediction_dal=mock_db_handler)
        features = builder.build_features_for_pool(
            pool_address="pool1",
            main_token_address="token1",
            creation_time=CREATION_TIME,
            t_predict_delta=timedelta(minutes=15),
        )

        # entry_liquidity_usd should be the last non-NaN liquidity_usd
        # within [creation_time, creation_time + 15min]
        assert "entry_liquidity_usd" in features
        assert features["entry_liquidity_usd"] is not None
        assert isinstance(features["entry_liquidity_usd"], float)

        # Verify exact value against _extract_entry_liquidity_feature directly
        pool_indexed = pool_df.set_index("timestamp")
        expected = _extract_entry_liquidity_feature(
            pool_indexed, CREATION_TIME, timedelta(minutes=15)
        )
        assert features["entry_liquidity_usd"] == pytest.approx(expected)

    def test_extract_entry_liquidity_exact_value(self):
        """
        MUTATION HARDENING: _extract_entry_liquidity_feature returns the last
        liquidity value in the feature window, not the first or mean.
        """
        timestamps = pd.date_range(start=CREATION_TIME, periods=5, freq="15s")
        pool_data = pd.DataFrame(
            {
                "liquidity_usd": [1000.0, 2000.0, 3000.0, 4000.0, 5000.0],
                "transaction_count_24h": [10] * 5,
            },
            index=timestamps,
        )
        result = _extract_entry_liquidity_feature(
            pool_data, CREATION_TIME, timedelta(minutes=2)
        )
        # Must be the LAST value (iloc[-1]), not first or mean
        assert result == pytest.approx(5000.0)
        assert result != 1000.0  # not first
        assert result != 3000.0  # not mean


# ============================================================================
# TESTS: Mixed FAISS Neighbor Sentinel Cases
# ============================================================================


class TestFAISSMixedSentinels:
    """Tests for FAISS neighbor filtering with mixed valid/-1 sentinel indices."""

    def test_mixed_valid_and_sentinel_neighbors(
        self,
        mock_db_handler: MagicMock,
        mock_faiss_index: MagicMock,
        sample_timeseries_data: tuple[pd.DataFrame, pd.DataFrame],
    ):
        """
        MUTATION HARDENING: FAISS returns a mix of valid indices and -1 sentinels.
        valid_neighbors = [idx for idx in indices[0] if idx != -1][:10]
        Must filter -1 BEFORE slicing to 10.
        """
        # 11 results: 5 valid, 6 sentinel → only 5 valid neighbors after filter
        mock_faiss_index.search.return_value = (
            None,
            np.array([[5, -1, 10, -1, 20, -1, -1, -1, -1, -1, -1]]),
        )
        mock_faiss_labels = np.zeros(100)
        mock_faiss_labels[[5, 20]] = 1  # 2 out of 3 valid neighbors are winners

        pool_df, token_df = sample_timeseries_data
        mock_db_handler.query_to_df.side_effect = [pool_df, token_df]

        builder = FeatureBuilder(
            prediction_dal=mock_db_handler,
            faiss_index=mock_faiss_index,
            faiss_labels=mock_faiss_labels,
        )
        features = builder.build_features_for_pool(
            "pool1",
            "token1",
            CREATION_TIME,
            timedelta(minutes=15),
            include_faiss_feature=True,
        )

        # valid_neighbors = [5, 10, 20]; labels = [1, 0, 1]; mean = 2/3
        assert features["winner_neighbor_ratio"] == pytest.approx(2.0 / 3.0)

    def test_sentinels_at_slice_boundary(
        self,
        mock_db_handler: MagicMock,
        mock_faiss_index: MagicMock,
        sample_timeseries_data: tuple[pd.DataFrame, pd.DataFrame],
    ):
        """
        MUTATION HARDENING: When exactly 10 valid indices appear before sentinels,
        the [:10] slice is fully saturated and the 11th valid index is excluded.
        """
        # 10 valid + 1 sentinel; the 11th index (99) is valid but would be
        # index 10 after filter, so it should be excluded by [:10]
        indices = np.array([[0, 1, 2, 3, 4, 5, 6, 7, 8, 9, -1]])
        mock_faiss_index.search.return_value = (None, indices)

        mock_faiss_labels = np.zeros(100)
        mock_faiss_labels[[0, 2, 4, 6, 8]] = 1  # 5 winners in positions 0-9

        pool_df, token_df = sample_timeseries_data
        mock_db_handler.query_to_df.side_effect = [pool_df, token_df]

        builder = FeatureBuilder(
            prediction_dal=mock_db_handler,
            faiss_index=mock_faiss_index,
            faiss_labels=mock_faiss_labels,
        )
        features = builder.build_features_for_pool(
            "pool1",
            "token1",
            CREATION_TIME,
            timedelta(minutes=15),
            include_faiss_feature=True,
        )

        # 10 valid neighbors: [0,1,2,3,4,5,6,7,8,9], 5 winners → ratio = 0.5
        assert features["winner_neighbor_ratio"] == pytest.approx(0.5)

    def test_all_eleven_valid_slices_to_ten(
        self,
        mock_db_handler: MagicMock,
        mock_faiss_index: MagicMock,
        sample_timeseries_data: tuple[pd.DataFrame, pd.DataFrame],
    ):
        """
        MUTATION HARDENING: All 11 results valid — the 11th must be excluded
        by the [:10] slice.
        """
        # All valid: the 11th (index 99) is a winner but should be excluded
        indices = np.array([[0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 99]])
        mock_faiss_index.search.return_value = (None, indices)

        mock_faiss_labels = np.zeros(100)
        # Only index 99 is a winner — excluded by [:10], so ratio = 0.0
        mock_faiss_labels[99] = 1

        pool_df, token_df = sample_timeseries_data
        mock_db_handler.query_to_df.side_effect = [pool_df, token_df]

        builder = FeatureBuilder(
            prediction_dal=mock_db_handler,
            faiss_index=mock_faiss_index,
            faiss_labels=mock_faiss_labels,
        )
        features = builder.build_features_for_pool(
            "pool1",
            "token1",
            CREATION_TIME,
            timedelta(minutes=15),
            include_faiss_feature=True,
        )

        # First 10: [0..9], all labels=0, so ratio=0.0
        assert features["winner_neighbor_ratio"] == pytest.approx(0.0)


# ============================================================================
# TESTS: Edge Cases and Boundary Conditions
# ============================================================================


class TestEdgeCasesAndBoundaries:
    """Tests for boundary conditions and edge cases."""

    def test_handles_nan_values_in_data(
        self, feature_builder: FeatureBuilder, mock_db_handler: MagicMock
    ):
        """
        GIVEN: Data containing NaN values
        WHEN: Building features
        THEN: Should handle NaN values gracefully
        """
        # GIVEN
        timestamps = pd.date_range(start=CREATION_TIME, periods=10, freq="15s")

        pool_df = pd.DataFrame(
            {
                "timestamp": timestamps,
                "liquidity_usd": [
                    10000,
                    np.nan,
                    10200,
                    10300,
                    np.nan,
                    10500,
                    10600,
                    10700,
                    np.nan,
                    10900,
                ],
                "transaction_count_24h": [10, 11, 12, np.nan, 14, 15, 16, 17, 18, 19],
            }
        )

        token_df = pd.DataFrame(
            {
                "timestamp": timestamps,
                "holder_count": [50, 51, np.nan, 53, 54, 55, np.nan, 57, 58, 59],
                "price": [
                    0.1,
                    0.101,
                    0.102,
                    np.nan,
                    0.104,
                    0.105,
                    0.106,
                    np.nan,
                    0.108,
                    0.109,
                ],
                "supply": [1000000000] * 10,
            }
        )

        mock_db_handler.query_to_df.side_effect = [pool_df, token_df]

        # WHEN
        features = feature_builder.build_features_for_pool(
            "pool1", "token1", CREATION_TIME, timedelta(minutes=15)
        )

        # THEN - Should succeed despite NaN values (dropna handles them)
        assert isinstance(features, dict)
        assert "feature_hash" in features
        # Values should be based on non-NaN data
        assert features["liq_initial"] == 10000.0
        assert not np.isnan(features["liq_mean"])

    def test_handles_negative_values(
        self, feature_builder: FeatureBuilder, mock_db_handler: MagicMock
    ):
        """
        GIVEN: Data with negative values (shouldn't happen but testing robustness)
        WHEN: Building features
        THEN: Should process without crashing
        """
        # GIVEN
        timestamps = pd.date_range(start=CREATION_TIME, periods=10, freq="15s")

        pool_df = pd.DataFrame(
            {
                "timestamp": timestamps,
                "liquidity_usd": [
                    -1000,
                    -500,
                    0,
                    500,
                    1000,
                    1500,
                    2000,
                    2500,
                    3000,
                    3500,
                ],
                "transaction_count_24h": [10] * 10,
            }
        )

        token_df = pd.DataFrame(
            {
                "timestamp": timestamps,
                "holder_count": [50] * 10,
                "price": [-0.1, -0.05, 0, 0.05, 0.1, 0.15, 0.2, 0.25, 0.3, 0.35],
                "supply": [1000000000] * 10,
            }
        )

        mock_db_handler.query_to_df.side_effect = [pool_df, token_df]

        # WHEN
        features = feature_builder.build_features_for_pool(
            "pool1", "token1", CREATION_TIME, timedelta(minutes=15)
        )

        # THEN
        assert isinstance(features, dict)
        assert features["liq_initial"] == -1000  # Preserves actual values
        assert "feature_hash" in features

    def test_handles_extremely_large_values(
        self, feature_builder: FeatureBuilder, mock_db_handler: MagicMock
    ):
        """
        GIVEN: Data with extremely large values
        WHEN: Building features
        THEN: Should handle without overflow
        """
        # GIVEN
        timestamps = pd.date_range(start=CREATION_TIME, periods=10, freq="15s")

        pool_df = pd.DataFrame(
            {
                "timestamp": timestamps,
                "liquidity_usd": [1e15] * 10,  # Quadrillion
                "transaction_count_24h": [1000000] * 10,
            }
        )

        token_df = pd.DataFrame(
            {
                "timestamp": timestamps,
                "holder_count": [1000000000] * 10,  # Billion holders
                "price": [1e10] * 10,  # Very high price
                "supply": [1e18] * 10,  # Quintillion supply
            }
        )

        mock_db_handler.query_to_df.side_effect = [pool_df, token_df]

        # WHEN
        features = feature_builder.build_features_for_pool(
            "pool1", "token1", CREATION_TIME, timedelta(minutes=15)
        )

        # THEN
        assert isinstance(features, dict)
        assert features["liq_initial"] == 1e15
        assert not np.isinf(features["liq_mean"])
        assert "feature_hash" in features

    def test_misaligned_timestamps(
        self, feature_builder: FeatureBuilder, mock_db_handler: MagicMock
    ):
        """
        GIVEN: Pool and token data with misaligned timestamps
        WHEN: Building features
        THEN: Should handle the mismatch appropriately
        """
        # GIVEN - Different timestamp ranges
        pool_timestamps = pd.date_range(start=CREATION_TIME, periods=10, freq="15s")
        token_timestamps = pd.date_range(
            start=CREATION_TIME + timedelta(seconds=7), periods=10, freq="15s"
        )

        pool_df = pd.DataFrame(
            {
                "timestamp": pool_timestamps,
                "liquidity_usd": np.linspace(10000, 15000, 10),
                "transaction_count_24h": [10] * 10,
            }
        )

        token_df = pd.DataFrame(
            {
                "timestamp": token_timestamps,  # Offset by 7 seconds
                "holder_count": np.linspace(50, 100, 10).astype(int),
                "price": np.linspace(0.1, 0.2, 10),
                "supply": [1000000000] * 10,
            }
        )

        mock_db_handler.query_to_df.side_effect = [pool_df, token_df]

        # WHEN
        features = feature_builder.build_features_for_pool(
            "pool1", "token1", CREATION_TIME, timedelta(minutes=15)
        )

        # THEN
        assert isinstance(features, dict)
        assert "feature_hash" in features
        # Features should still be calculated despite misalignment

    def test_time_window_boundaries_never_none(
        self,
        feature_builder: FeatureBuilder,
        mock_db_handler: MagicMock,
        sample_timeseries_data: tuple[pd.DataFrame, pd.DataFrame],
    ):
        """
        CRITICAL MUTATION TEST: Verify time windows are never None
        Kills mutations: feature_window_start = None, feature_window_end = None
        """
        # GIVEN
        pool_df, token_df = sample_timeseries_data

        # Patch the standalone functions to verify they receive valid windows
        with patch(
            "helios.prediction.feature_builder._create_baseline_features"
        ) as mock_baseline:
            with patch(
                "helios.prediction.feature_builder._create_advanced_features"
            ) as mock_advanced:
                mock_baseline.return_value = {"liq_initial": 10000}
                mock_advanced.return_value = {}
                mock_db_handler.query_to_df.side_effect = [pool_df, token_df]

                # WHEN
                feature_builder.build_features_for_pool(
                    "pool1", "token1", CREATION_TIME, timedelta(minutes=15)
                )

                # THEN - Verify the functions were called with non-None time values
                baseline_call_args = mock_baseline.call_args[0]
                assert baseline_call_args[2] is not None  # creation_time
                assert baseline_call_args[3] is not None  # t_predict_delta
                assert isinstance(baseline_call_args[2], datetime)
                assert isinstance(baseline_call_args[3], timedelta)

    def test_time_direction_in_data_fetching(
        self, feature_builder: FeatureBuilder, mock_db_handler: MagicMock
    ):
        """
        CRITICAL MUTATION TEST: Verify time calculations use correct direction
        Kills mutations: create_time - delta (wrong direction)
        """
        # GIVEN
        creation_time = CREATION_TIME
        delta = timedelta(minutes=15)

        # Mock to return empty dataframes to trigger InsufficientDataError
        mock_db_handler.query_to_df.side_effect = [
            pd.DataFrame(),  # Empty pool data
            pd.DataFrame(),  # Empty token data
        ]

        # WHEN
        with pytest.raises(InsufficientDataError):
            feature_builder._fetch_timeseries_data(
                "pool1", "token1", creation_time, delta
            )

        # THEN - Verify the query used correct time window
        call_args = mock_db_handler.query_to_df.call_args_list[0]
        start_time = call_args[1]["params"][1]  # Second parameter is start_time
        end_time = call_args[1]["params"][2]  # Third parameter is end_time

        # The query should fetch data with a buffer before and after
        assert start_time == creation_time - timedelta(minutes=1)  # 1 minute before
        assert end_time == creation_time + delta + timedelta(
            minutes=1
        )  # 16 minutes after

    def test_empty_data_logic_operators(self):
        """
        CRITICAL MUTATION TEST: Verify correct logic for empty data checks
        Kills mutations: empty AND empty vs empty OR empty
        """
        # GIVEN - One empty, one non-empty
        timestamps = pd.date_range(start=CREATION_TIME, periods=6, freq="15s")

        # Test case 1: Empty pool data with valid token data
        pool_data = pd.DataFrame()  # Empty - no columns
        token_data = pd.DataFrame(
            {
                "holder_count": [50, 51, 52, 53, 54, 55],
                "price": [0.1] * 6,
                "supply": [1000000000] * 6,
            },
            index=timestamps,
        )

        # Should raise error if EITHER is empty (OR logic)
        with pytest.raises((InsufficientDataError, KeyError, TypeError)):
            _create_baseline_features(
                pool_data, token_data, CREATION_TIME, timedelta(minutes=5)
            )

        # Test case 2: Valid pool data with empty token data
        pool_data = pd.DataFrame(
            {
                "liquidity_usd": [1000, 1100, 1200, 1300, 1400, 1500],
                "transaction_count_24h": [10] * 6,
            },
            index=timestamps,
        )
        token_data = pd.DataFrame()  # Empty

        # Should also raise error
        with pytest.raises((InsufficientDataError, KeyError, TypeError)):
            _create_baseline_features(
                pool_data, token_data, CREATION_TIME, timedelta(minutes=5)
            )


# ============================================================================
# TESTS: Integration and Complete Workflow
# ============================================================================


class TestIntegrationWorkflow:
    """Tests for complete workflow integration."""

    def test_full_workflow_with_all_features(
        self, mock_db_handler: MagicMock, mock_faiss_index: MagicMock
    ):
        """
        GIVEN: Complete setup with all components
        WHEN: Building features with FAISS at different time deltas
        THEN: Should produce different but valid features
        """
        # GIVEN
        timestamps = pd.date_range(start=CREATION_TIME, periods=150, freq="15s")

        # Create realistic data pattern
        np.random.seed(42)
        pool_df = pd.DataFrame(
            {
                "timestamp": timestamps,
                "liquidity_usd": 10000
                + 100 * np.sin(np.linspace(0, 4 * np.pi, 150))
                + 50 * np.random.randn(150),
                "transaction_count_24h": 10 + np.random.poisson(5, 150),
            }
        )

        token_df = pd.DataFrame(
            {
                "timestamp": timestamps,
                "holder_count": np.cumsum(np.random.poisson(2, 150)) + 50,
                "price": 0.1 * (1 + 0.01 * np.random.randn(150)).cumprod(),
                "supply": [1000000000] * 150,
            }
        )

        # Mock FAISS
        mock_faiss_index.search.return_value = (
            None,
            np.array([[0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10]]),
        )
        mock_faiss_labels = np.random.randint(0, 2, 100)

        builder = FeatureBuilder(
            prediction_dal=mock_db_handler,
            faiss_index=mock_faiss_index,
            faiss_labels=mock_faiss_labels,
        )

        # WHEN - Build features at T+15m and T+30m
        mock_db_handler.query_to_df.side_effect = [pool_df.copy(), token_df.copy()]
        features_15m = builder.build_features_for_pool(
            "pool1",
            "token1",
            CREATION_TIME,
            timedelta(minutes=15),
            include_faiss_feature=True,
        )

        mock_db_handler.query_to_df.side_effect = [pool_df.copy(), token_df.copy()]
        features_30m = builder.build_features_for_pool(
            "pool1",
            "token1",
            CREATION_TIME,
            timedelta(minutes=30),
            include_faiss_feature=False,  # No FAISS for T+30
        )

        # THEN
        # Both should have valid features
        assert len(features_15m) == 25  # 23 features + winner + hash + entry liquidity
        assert len(features_30m) == 24  # 22 features + hash + entry liquidity

        # Features should be different due to different time windows
        assert features_15m["feature_hash"] != features_30m["feature_hash"]
        assert features_15m["liq_final"] != features_30m["liq_final"]

        # T+15m should have FAISS feature
        assert "winner_neighbor_ratio" in features_15m
        assert "winner_neighbor_ratio" not in features_30m

        # Verify proper types
        for key, value in features_15m.items():
            if key != "feature_hash":
                assert isinstance(value, (int, float, np.number))

    def test_concurrent_feature_generation(self, mock_db_handler: MagicMock):
        """
        GIVEN: Multiple feature generation requests
        WHEN: Building features for different pools
        THEN: Should handle concurrent requests without interference
        """
        # GIVEN - Different data for different pools
        timestamps = pd.date_range(start=CREATION_TIME, periods=20, freq="15s")

        pool1_data = pd.DataFrame(
            {
                "timestamp": timestamps,
                "liquidity_usd": np.linspace(10000, 20000, 20),
                "transaction_count_24h": [10] * 20,
            }
        )

        pool2_data = pd.DataFrame(
            {
                "timestamp": timestamps,
                "liquidity_usd": np.linspace(5000, 15000, 20),
                "transaction_count_24h": [20] * 20,
            }
        )

        token_data = pd.DataFrame(
            {
                "timestamp": timestamps,
                "holder_count": [100] * 20,
                "price": [0.1] * 20,
                "supply": [1000000000] * 20,
            }
        )

        # Set up mock to return different data for different pools
        mock_db_handler.query_to_df.side_effect = [
            pool1_data,
            token_data,  # First call
            pool2_data,
            token_data,  # Second call
        ]

        builder = FeatureBuilder(prediction_dal=mock_db_handler)

        # WHEN
        features1 = builder.build_features_for_pool(
            "pool1", "token1", CREATION_TIME, timedelta(minutes=5)
        )
        features2 = builder.build_features_for_pool(
            "pool2", "token1", CREATION_TIME, timedelta(minutes=5)
        )

        # THEN
        assert features1["liq_initial"] == 10000
        assert features2["liq_initial"] == 5000
        assert features1["feature_hash"] != features2["feature_hash"]


# ============================================================================
# Additional HARDENING tests for polyfit try/except blocks in _create_baseline_features
# ============================================================================


class TestBaselinePolyfitHardening:
    """
    Extra coverage for the polyfit try/except guards:
      - success path: returned slopes are used
      - failure path: LinAlgError -> slope set to 0.0
    """

    def _windowed_inputs(self, sample_timeseries_data):
        """Helper: provide windowed, indexed inputs exactly like the main tests."""
        pool_df, token_df = sample_timeseries_data
        pool_df = pool_df.set_index("timestamp")
        token_df = token_df.set_index("timestamp")
        return pool_df, token_df

    def test_polyfit_success_values_are_used(self, sample_timeseries_data):
        """
        GIVEN: Enough points (> 1) in the window
        WHEN: np.polyfit returns known slopes
        THEN: liq_slope, holders_slope, price_slope match those values
        """
        from helios.prediction.feature_builder import _create_baseline_features

        pool_df, token_df = self._windowed_inputs(sample_timeseries_data)

        # Known slopes to assert against
        liq_slope = 0.123
        holders_slope = 0.456
        price_slope = 0.789

        # Each polyfit call returns [slope, intercept] for degree=1
        with patch(
            "helios.prediction.feature_builder.np.polyfit",
            side_effect=[
                np.array([liq_slope, 0.0]),  # liquidity slope
                np.array([holders_slope, 0.0]),  # holders slope
                np.array([price_slope, 0.0]),  # price slope
            ],
        ):
            features = _create_baseline_features(
                pool_data=pool_df,
                token_data=token_df,
                creation_time=CREATION_TIME,
                t_predict_delta=timedelta(minutes=15),
            )

        assert features["liq_slope"] == pytest.approx(liq_slope)
        assert features["holders_slope"] == pytest.approx(holders_slope)
        assert features["price_slope"] == pytest.approx(price_slope)

    @pytest.mark.parametrize(
        "raise_index,zero_field",
        [
            (0, "liq_slope"),
            (1, "holders_slope"),
            (2, "price_slope"),
        ],
    )
    def test_polyfit_linalgerror_zeroed(
        self, sample_timeseries_data, raise_index, zero_field
    ):
        """
        GIVEN: Enough points (> 1) in the window
        WHEN: np.polyfit raises LinAlgError for one of the three calls
        THEN: Only that slope is set to 0.0; the others use returned slopes
        """
        from helios.prediction.feature_builder import _create_baseline_features

        pool_df, token_df = self._windowed_inputs(sample_timeseries_data)

        # Deterministic non-zero slopes for the non-failing calls
        known = [0.011, 0.022, 0.033]  # [liq, holders, price]

        call_counter = {"i": 0}

        def polyfit_side_effect(x, y, deg):
            i = call_counter["i"]
            call_counter["i"] += 1
            if i == raise_index:
                raise np.linalg.LinAlgError("singular matrix")
            # Return [slope, intercept] for consistency
            return np.array([known[i], 0.0])

        with patch(
            "helios.prediction.feature_builder.np.polyfit",
            side_effect=polyfit_side_effect,
        ):
            features = _create_baseline_features(
                pool_data=pool_df,
                token_data=token_df,
                creation_time=CREATION_TIME,
                t_predict_delta=timedelta(minutes=15),
            )

        # The field corresponding to the raised LinAlgError must be zeroed
        assert features[zero_field] == 0.0

        # The others should carry the mocked slopes
        field_order = ["liq_slope", "holders_slope", "price_slope"]
        for idx, field in enumerate(field_order):
            if field == zero_field:
                continue
            assert features[field] == pytest.approx(known[idx])


# ============================================================================
# Downstream impact tests when a slope is zeroed (advanced features stay finite)
# ============================================================================


class TestAdvancedFeatureStabilityFromZeroedSlopes:
    """
    Ensures advanced features remain finite and within expected ranges when one of
    the baseline slopes is zeroed by the polyfit LinAlgError hardening.
    """

    def _windowed_inputs(self, sample_timeseries_data):
        pool_df, token_df = sample_timeseries_data
        return pool_df.set_index("timestamp"), token_df.set_index("timestamp")

    @pytest.mark.asyncio
    async def test_zeroed_holders_slope_downstream_stability(
        self, sample_timeseries_data
    ):
        """
        Force holders_slope to be zeroed (LinAlgError) while liq/price slopes are valid.
        THEN:
          - price_momentum_per_capita == 0 (not inf/NaN)
          - liq_vs_holder_divergence == (liq_slope / liq_initial) - 0
        """
        from helios.prediction.feature_builder import (
            _create_baseline_features,
            _create_advanced_features,
        )
        import math

        pool_df, token_df = self._windowed_inputs(sample_timeseries_data)

        # Controlled slopes for the 3 polyfit calls in order: [liq, holders, price]
        liq_slope = 0.25
        price_slope = 0.50

        call_i = {"i": 0}

        def polyfit_side_effect(x, y, deg):
            i = call_i["i"]
            call_i["i"] += 1
            if i == 0:  # liq
                return np.array([liq_slope, 0.0])
            if i == 1:  # holders -> raise to trigger hardening path (slope -> 0.0)
                raise np.linalg.LinAlgError("singular")
            if i == 2:  # price
                return np.array([price_slope, 0.0])
            return np.array([0.0, 0.0])

        with patch(
            "helios.prediction.feature_builder.np.polyfit",
            side_effect=polyfit_side_effect,
        ):
            baseline = _create_baseline_features(
                pool_data=pool_df,
                token_data=token_df,
                creation_time=CREATION_TIME,
                t_predict_delta=timedelta(minutes=15),
            )

        # Sanity: holders_slope must be zeroed; liq/price slopes are kept
        assert baseline["holders_slope"] == 0.0
        assert baseline["liq_slope"] == pytest.approx(liq_slope)
        assert baseline["price_slope"] == pytest.approx(price_slope)

        adv = _create_advanced_features(
            pool_data=pool_df,
            token_data=token_df,
            creation_time=CREATION_TIME,
            baseline_features=baseline,
            t_predict_delta=timedelta(minutes=15),
        )

        # price_momentum_per_capita guarded by |holders_slope| > 1e-9
        assert adv["price_momentum_per_capita"] == 0
        assert math.isfinite(adv["price_momentum_per_capita"])

        # liq_vs_holder_divergence = (liq_slope/liq_initial) - (holders_slope/holders_initial)
        liq_init = baseline["liq_initial"]
        expected_div = (liq_slope / liq_init) if liq_init > 0 else 0
        assert adv["liq_vs_holder_divergence"] == pytest.approx(
            expected_div, rel=1e-6, abs=1e-9
        )
        assert math.isfinite(adv["liq_vs_holder_divergence"])

    @pytest.mark.asyncio
    async def test_zeroed_liq_slope_downstream_stability(self, sample_timeseries_data):
        """
        Force liq_slope to be zeroed (LinAlgError) while holders/price slopes are valid.
        THEN:
          - price_momentum_per_capita == price_slope / holders_slope (finite)
          - liq_vs_holder_divergence == 0 - (holders_slope / holders_initial) (finite, negative)
        """
        from helios.prediction.feature_builder import (
            _create_baseline_features,
            _create_advanced_features,
        )
        import math

        pool_df, token_df = self._windowed_inputs(sample_timeseries_data)

        holders_slope = 0.40
        price_slope = 0.60

        call_i = {"i": 0}

        def polyfit_side_effect(x, y, deg):
            i = call_i["i"]
            call_i["i"] += 1
            if i == 0:  # liq -> raise to trigger hardening (slope -> 0.0)
                raise np.linalg.LinAlgError("singular")
            if i == 1:  # holders
                return np.array([holders_slope, 0.0])
            if i == 2:  # price
                return np.array([price_slope, 0.0])
            return np.array([0.0, 0.0])

        with patch(
            "helios.prediction.feature_builder.np.polyfit",
            side_effect=polyfit_side_effect,
        ):
            baseline = _create_baseline_features(
                pool_data=pool_df,
                token_data=token_df,
                creation_time=CREATION_TIME,
                t_predict_delta=timedelta(minutes=15),
            )

        # Sanity: liq_slope must be zeroed; holders/price slopes are kept
        assert baseline["liq_slope"] == 0.0
        assert baseline["holders_slope"] == pytest.approx(holders_slope)
        assert baseline["price_slope"] == pytest.approx(price_slope)

        adv = _create_advanced_features(
            pool_data=pool_df,
            token_data=token_df,
            creation_time=CREATION_TIME,
            baseline_features=baseline,
            t_predict_delta=timedelta(minutes=15),
        )

        # price_momentum_per_capita falls back to division by non-zero holders_slope
        expected_momentum = price_slope / holders_slope
        assert adv["price_momentum_per_capita"] == pytest.approx(
            expected_momentum, rel=1e-6, abs=1e-9
        )
        assert math.isfinite(adv["price_momentum_per_capita"])

        # liq_vs_holder_divergence = (0) - (holders_slope / holders_initial)
        holders_init = baseline["holders_initial"]
        expected_div = -(holders_slope / holders_init) if holders_init > 0 else 0
        assert adv["liq_vs_holder_divergence"] == pytest.approx(
            expected_div, rel=1e-6, abs=1e-9
        )
        assert math.isfinite(adv["liq_vs_holder_divergence"])


# ============================================================================
# ADDITIONAL MUTATION-KILLERS & EDGE-CASE COVERAGE
# ============================================================================


class TestAdditionalMutationKillers:
    """
    Adds precise value assertions for features that are easy to mutate without
    failing naive tests. Targets:
      - adjusted_{holders,liq}_consistency (internal R² x slope)
      - longest_liquidity_decline_streak
      - tx_velocity (mean of first differences)
      - price_choppiness (sum |Δ| / (max-min))
      - embedding ordering & normalization
      - near-zero guard in price_momentum_per_capita (abs(slope) > 1e-9)
      - monotonic time index from _fetch_timeseries_data
    """

    # ---- R²-based adjusted consistency: linear -> R²=1, constant -> R²=0 ----
    def test_adjusted_consistency_matches_slope_for_perfect_linear(self):
        """
        GIVEN: perfectly linear holders/liq/price series
        WHEN: creating baseline and advanced features
        THEN: adjusted_*_consistency == respective slope (since R² == 1)
        """
        from helios.prediction.feature_builder import (
            _create_baseline_features,
            _create_advanced_features,
        )

        timestamps = pd.date_range(start=CREATION_TIME, periods=10, freq="15s")

        pool_data = pd.DataFrame(
            {
                "liquidity_usd": np.linspace(10000, 10900, 10),  # linear
                "transaction_count_24h": [10] * 10,
            },
            index=timestamps,
        )

        token_data = pd.DataFrame(
            {
                "holder_count": np.linspace(50, 68, 10),  # linear
                "price": np.linspace(0.1, 0.19, 10),  # linear
                "supply": [1_000_000_000] * 10,
            },
            index=timestamps,
        )

        baseline = _create_baseline_features(
            pool_data, token_data, CREATION_TIME, timedelta(minutes=2)
        )
        adv = _create_advanced_features(
            pool_data, token_data, CREATION_TIME, baseline, timedelta(minutes=2)
        )

        assert adv["adjusted_holders_consistency"] == pytest.approx(
            baseline["holders_slope"], rel=1e-6, abs=1e-9
        )
        assert adv["adjusted_liq_consistency"] == pytest.approx(
            baseline["liq_slope"], rel=1e-6, abs=1e-9
        )

    def test_adjusted_consistency_zero_for_constant_series(self):
        """
        GIVEN: constant holders/liquidity series (R² -> 0 and slopes -> 0)
        WHEN: creating advanced features
        THEN: adjusted_*_consistency == 0
        """
        from helios.prediction.feature_builder import (
            _create_baseline_features,
            _create_advanced_features,
        )

        timestamps = pd.date_range(start=CREATION_TIME, periods=8, freq="15s")
        pool_data = pd.DataFrame(
            {
                "liquidity_usd": [10_000] * 8,  # constant
                "transaction_count_24h": [12] * 8,
            },
            index=timestamps,
        )
        token_data = pd.DataFrame(
            {
                "holder_count": [200] * 8,  # constant
                "price": np.linspace(
                    0.1, 0.17, 8
                ),  # doesn't matter for these assertions
                "supply": [1_000_000_000] * 8,
            },
            index=timestamps,
        )

        baseline = _create_baseline_features(
            pool_data, token_data, CREATION_TIME, timedelta(minutes=2)
        )
        adv = _create_advanced_features(
            pool_data, token_data, CREATION_TIME, baseline, timedelta(minutes=2)
        )

        assert baseline["holders_slope"] == pytest.approx(0.0, abs=1e-12)
        assert baseline["liq_slope"] == pytest.approx(0.0, abs=1e-12)
        assert adv["adjusted_holders_consistency"] == 0.0
        assert adv["adjusted_liq_consistency"] == 0.0

    # ------------------------ Liquidity decline streak logic -------------------
    def test_longest_liquidity_decline_streak(self):
        """
        GIVEN: liquidity path with two decline runs (lengths 3 and 3)
        WHEN: computing advanced features
        THEN: longest_liquidity_decline_streak == 3
        """
        from helios.prediction.feature_builder import (
            _create_baseline_features,
            _create_advanced_features,
        )

        timestamps = pd.date_range(start=CREATION_TIME, periods=10, freq="15s")
        liq = [100, 95, 90, 85, 88, 85, 82, 80, 83, 81]  # declines of 3, then 3
        pool_data = pd.DataFrame(
            {"liquidity_usd": liq, "transaction_count_24h": [10] * 10}, index=timestamps
        )
        token_data = pd.DataFrame(
            {
                "holder_count": [100] * 10,
                "price": [0.1] * 10,
                "supply": [1_000_000_000] * 10,
            },
            index=timestamps,
        )

        baseline = _create_baseline_features(
            pool_data, token_data, CREATION_TIME, timedelta(minutes=2)
        )
        adv = _create_advanced_features(
            pool_data, token_data, CREATION_TIME, baseline, timedelta(minutes=2)
        )
        assert adv["longest_liquidity_decline_streak"] == 3

    # -------------------------- Transaction velocity ---------------------------
    def test_tx_velocity_mean_first_difference(self):
        """
        GIVEN: transaction_count_24h increases by [2, 3, 6, 9] -> mean = 5
        WHEN: creating baseline features
        THEN: tx_velocity == 5
        """
        from helios.prediction.feature_builder import _create_baseline_features

        timestamps = pd.date_range(start=CREATION_TIME, periods=5, freq="15s")
        tx = [10, 12, 15, 21, 30]  # diffs = [2,3,6,9], mean = 5
        pool_data = pd.DataFrame(
            {
                "liquidity_usd": [10000, 10100, 10200, 10350, 10400],
                "transaction_count_24h": tx,
            },
            index=timestamps,
        )
        token_data = pd.DataFrame(
            {
                "holder_count": [50, 50, 51, 52, 52],
                "price": [0.10, 0.11, 0.11, 0.12, 0.12],
                "supply": [1_000_000_000] * 5,
            },
            index=timestamps,
        )

        features = _create_baseline_features(
            pool_data, token_data, CREATION_TIME, timedelta(minutes=2)
        )
        assert features["tx_velocity"] == pytest.approx(5.0, abs=1e-9)

    # ---------------------------- Price choppiness -----------------------------
    def test_price_choppiness_exact(self):
        """
        GIVEN: price zig-zag [1,2,1,2,1] -> total_abs_change = 4, range = 1
        WHEN: creating advanced features
        THEN: price_choppiness == 4
        """
        from helios.prediction.feature_builder import (
            _create_baseline_features,
            _create_advanced_features,
        )

        timestamps = pd.date_range(start=CREATION_TIME, periods=5, freq="15s")
        pool_data = pd.DataFrame(
            {
                "liquidity_usd": [10_000, 10_050, 10_000, 10_040, 10_020],
                "transaction_count_24h": [10, 10, 11, 11, 12],
            },
            index=timestamps,
        )
        token_data = pd.DataFrame(
            {
                "holder_count": [100, 101, 101, 102, 102],
                "price": [1, 2, 1, 2, 1],  # ∑|Δ| = 1+1+1+1 = 4; range = 1
                "supply": [1_000_000_000] * 5,
            },
            index=timestamps,
        )

        baseline = _create_baseline_features(
            pool_data, token_data, CREATION_TIME, timedelta(minutes=2)
        )
        adv = _create_advanced_features(
            pool_data, token_data, CREATION_TIME, baseline, timedelta(minutes=2)
        )
        assert adv["price_choppiness"] == pytest.approx(4.0, abs=1e-12)

    # ---------------------- Embedding ordering & normalization -----------------
    def test_embedding_ordering_and_expected_values(
        self, feature_builder: FeatureBuilder
    ):
        """
        GIVEN:
          - price: linearly increasing (maps to [0..1])
          - holders: linearly decreasing (maps to [1..0])
          - liq: constant (maps to all 0s)
        WHEN: generating the embedding (60 points per series)
        THEN:
          - first 60 entries ascend 0 -> 1
          - next 60 descend 1 -> 0
          - last 60 are ~0
        """
        # Build a small but strictly linear dataset; interpolation preserves linearity.
        timestamps = pd.date_range(start=CREATION_TIME, periods=6, freq="3min")
        pool_df = pd.DataFrame(
            {
                "liquidity_usd": [10_000] * 6,  # constant
                "transaction_count_24h": [10, 11, 12, 13, 14, 15],
            },
            index=timestamps,
        )
        token_df = pd.DataFrame(
            {
                "holder_count": np.linspace(160, 100, 6),  # decreasing
                "price": np.linspace(1.0, 7.0, 6),  # increasing
                "supply": [1_000_000_000] * 6,
            },
            index=timestamps,
        )

        emb = feature_builder._generate_embedding_for_pool(
            pool_data=pool_df,
            token_data=token_df,
            creation_time=CREATION_TIME,
            t_predict_delta=timedelta(minutes=15),
        )

        assert emb.shape == (180,)
        # Price slice
        price_slice = emb[:60]
        # Holders slice
        holders_slice = emb[60:120]
        # Liquidity slice
        liq_slice = emb[120:]

        # First and last values should reflect direction after MinMax scaling.
        assert price_slice[0] == pytest.approx(0.0, abs=1e-6)
        assert price_slice[-1] == pytest.approx(1.0, abs=1e-6)
        assert holders_slice[0] == pytest.approx(1.0, abs=1e-6)
        assert holders_slice[-1] == pytest.approx(0.0, abs=1e-6)
        # Constant series should map close to zeros (MinMax on constant -> zeros).
        assert np.allclose(liq_slice, 0.0, atol=1e-6)

    # --------------- Near-zero guard for price_momentum_per_capita ------------
    def test_price_momentum_per_capita_threshold_guard(self):
        """
        GIVEN: baseline with holders_slope set just below and just above 1e-9
        WHEN: computing advanced features
        THEN:
          - below threshold -> momentum == 0
          - above threshold -> momentum == price_slope / holders_slope
        """
        from helios.prediction.feature_builder import (
            _create_baseline_features,
            _create_advanced_features,
        )

        timestamps = pd.date_range(start=CREATION_TIME, periods=8, freq="15s")
        pool_data = pd.DataFrame(
            {
                "liquidity_usd": np.linspace(10_000, 10_350, 8),
                "transaction_count_24h": [10, 11, 12, 13, 14, 15, 16, 17],
            },
            index=timestamps,
        )
        token_data = pd.DataFrame(
            {
                "holder_count": np.linspace(
                    100, 100.0000001, 8
                ),  # ~flat but not constant
                "price": np.linspace(1.0, 1.08, 8),
                "supply": [1_000_000_000] * 8,
            },
            index=timestamps,
        )

        baseline = _create_baseline_features(
            pool_data, token_data, CREATION_TIME, timedelta(minutes=2)
        )

        # Case 1: just below threshold -> expect zeroed momentum
        b1 = dict(baseline)
        b1["holders_slope"] = 1e-10
        b1["price_slope"] = 0.2
        adv1 = _create_advanced_features(
            pool_data, token_data, CREATION_TIME, b1, timedelta(minutes=2)
        )
        assert adv1["price_momentum_per_capita"] == 0

        # Case 2: above threshold -> compute ratio
        b2 = dict(baseline)
        b2["holders_slope"] = 2e-9
        b2["price_slope"] = 0.2
        adv2 = _create_advanced_features(
            pool_data, token_data, CREATION_TIME, b2, timedelta(minutes=2)
        )
        expected = b2["price_slope"] / b2["holders_slope"]
        assert adv2["price_momentum_per_capita"] == pytest.approx(
            expected, rel=1e-6, abs=1e-12
        )

    # ---------------------- Monotonic index from data fetch --------------------
    def test_fetch_timeseries_data_index_is_monotonic(
        self,
        feature_builder: FeatureBuilder,
        mock_db_handler: MagicMock,
        sample_timeseries_data: tuple[pd.DataFrame, pd.DataFrame],
    ):
        """
        GIVEN: valid sample data
        WHEN: fetching with _fetch_timeseries_data
        THEN: indices are timezone-aware *and* strictly increasing (monotonic)
        """
        pool_df, token_df = sample_timeseries_data
        mock_db_handler.query_to_df.side_effect = [pool_df, token_df]

        pool_result, token_result = feature_builder._fetch_timeseries_data(
            pool_addr="poolX",
            token_addr="tokenX",
            create_time=CREATION_TIME,
            delta=timedelta(minutes=15),
        )

        assert pool_result.index.tz is not None
        assert token_result.index.tz is not None
        assert pool_result.index.is_monotonic_increasing
        assert token_result.index.is_monotonic_increasing


def test_embedding_with_unknown_series_logs_warning(
    feature_builder_with_faiss: FeatureBuilder,
    mock_db_handler: MagicMock,
    sample_timeseries_data: tuple[pd.DataFrame, pd.DataFrame],
    caplog,
):
    """
    GIVEN: embedding_params contains an unknown series name not in series_mapping
    WHEN: generating embedding for FAISS
    THEN: should log warning and continue without crashing

    This tests line 334-336 which assumes series_mapping contains all configured series.
    In production, config drift could introduce unknown series names.
    """
    pool_df, token_df = sample_timeseries_data
    pool_df = pool_df.set_index("timestamp")
    token_df = token_df.set_index("timestamp")

    # Configure with unknown series
    feature_builder_with_faiss.embedding_params = {
        "feature_order": ["price", "unknown_metric", "liquidity_usd"],
        "resample_points": 60,
        "normalization": "minmax",
    }

    with caplog.at_level(logging.WARNING):
        embedding = feature_builder_with_faiss._generate_embedding_for_pool(
            pool_df, token_df, CREATION_TIME, timedelta(minutes=15)
        )

    # Should log warning but still produce valid embedding
    assert "Unknown series 'unknown_metric'" in caplog.text
    assert embedding.shape == (120,)  # 2 valid series * 60 points


def test_embedding_with_alternative_normalization(
    feature_builder: FeatureBuilder,
    mock_db_handler: MagicMock,
    sample_timeseries_data: tuple[pd.DataFrame, pd.DataFrame],
):
    """
    GIVEN: embedding_params specifies normalization != 'minmax'
    WHEN: generating embedding
    THEN: should use raw values without normalization

    This tests line 346-347 which provides fallback for non-minmax normalization.
    Production could have models trained with different normalization.
    """
    pool_df, token_df = sample_timeseries_data
    pool_df = pool_df.set_index("timestamp")
    token_df = token_df.set_index("timestamp")

    # Configure with alternative normalization
    feature_builder.embedding_params = {
        "feature_order": ["price"],
        "resample_points": 60,
        "normalization": "zscore",  # Not 'minmax'
    }

    embedding = feature_builder._generate_embedding_for_pool(
        pool_df, token_df, CREATION_TIME, timedelta(minutes=15)
    )

    # Should return raw values, not normalized
    assert embedding.shape == (60,)
    # Check that values are NOT normalized to 0-1 range
    # The raw price values in our test data are in range ~0.1 to ~0.135
    # If normalized, they would be scaled to 0-1 range
    # So we check that the values match the raw data range
    assert embedding.min() > 0.05  # Raw values start around 0.1
    assert embedding.max() < 0.2  # Raw values end around 0.135


@patch("helios.prediction.feature_builder._create_baseline_features")
def test_unexpected_exception_preserves_context(
    mock_baseline: MagicMock,
    feature_builder: FeatureBuilder,
    mock_db_handler: MagicMock,
):
    """
    GIVEN: An unexpected runtime error occurs during feature generation
    WHEN: build_features_for_pool is called
    THEN: should wrap exception with context and log full traceback

    This tests lines 255-257 which catch all exceptions.
    Production could have threading issues, memory errors, etc.
    """
    # Setup data fetch to succeed
    mock_db_handler.query_to_df.return_value = pd.DataFrame(
        {
            "timestamp": pd.date_range(CREATION_TIME, periods=10, freq="15s"),
            "liquidity_usd": [1000] * 10,
            "transaction_count_24h": [10] * 10,
        }
    )

    # Simulate unexpected error (e.g., threading issue)
    mock_baseline.side_effect = RuntimeError("Connection pool exhausted")

    # Should wrap with context
    with pytest.raises(FeatureBuilderError) as exc_info:
        feature_builder.build_features_for_pool(
            "pool1", "token1", CREATION_TIME, timedelta(minutes=15)
        )

    assert "Unexpected error for pool1" in str(exc_info.value)
    assert isinstance(exc_info.value.__cause__, RuntimeError)


def test_faiss_index_dimension_mismatch(
    mock_db_handler: MagicMock,
    mock_faiss_index: MagicMock,
    sample_timeseries_data: tuple[pd.DataFrame, pd.DataFrame],
):
    """
    GIVEN: FAISS index trained on different embedding dimensions
    WHEN: searching with current embedding
    THEN: should raise FeatureBuilderError with proper context

    Tests FAISS integration which could fail if model versions drift.
    The error should be wrapped with context for debugging.
    """
    pool_df, token_df = sample_timeseries_data
    mock_db_handler.query_to_df.side_effect = [pool_df, token_df]

    # FAISS raises error for dimension mismatch
    mock_faiss_index.search.side_effect = RuntimeError(
        "Error: 'query vector dimension 180 != index dimension 120'"
    )

    builder = FeatureBuilder(
        prediction_dal=mock_db_handler,
        faiss_index=mock_faiss_index,
        faiss_labels=np.array([0, 1] * 50),
    )

    # Should wrap the error with context
    with pytest.raises(FeatureBuilderError) as exc_info:
        builder.build_features_for_pool(
            "pool1",
            "token1",
            CREATION_TIME,
            timedelta(minutes=15),
            include_faiss_feature=True,
        )

    # Check error was wrapped with context
    assert "Unexpected error for pool1" in str(exc_info.value)
    assert isinstance(exc_info.value.__cause__, RuntimeError)


def test_embedding_params_version_drift_logs_warning(
    feature_builder: FeatureBuilder,
    mock_db_handler: MagicMock,
    sample_timeseries_data: tuple[pd.DataFrame, pd.DataFrame],
    caplog,
):
    """
    GIVEN: Model training used different features than current config
    WHEN: Generating embedding with mismatched feature_order
    THEN: Should log warning but continue with available features

    This tests lines 334-336 where unknown series could appear from
    model version drift or config updates between training and inference.
    """
    pool_df, token_df = sample_timeseries_data
    pool_df = pool_df.set_index("timestamp")
    token_df = token_df.set_index("timestamp")

    # Simulate config from newer model version with additional features
    feature_builder.embedding_params = {
        "feature_order": ["price", "volume_24h", "holder_count", "market_cap"],
        "resample_points": 60,
        "normalization": "minmax",
    }

    with caplog.at_level(logging.WARNING):
        embedding = feature_builder._generate_embedding_for_pool(
            pool_df, token_df, CREATION_TIME, timedelta(minutes=15)
        )

    # Should warn about unknown features
    assert "Unknown series 'volume_24h'" in caplog.text
    assert "Unknown series 'market_cap'" in caplog.text
    # Should still produce valid embedding for known features
    assert embedding.shape == (120,)  # 2 known features * 60 points
    assert embedding.dtype == np.float32


def test_embedding_raw_values_for_legacy_model(
    feature_builder: FeatureBuilder,
    sample_timeseries_data: tuple[pd.DataFrame, pd.DataFrame],
):
    """
    GIVEN: Legacy model trained without normalization (raw values)
    WHEN: Generating embedding with normalization='none'
    THEN: Should return raw interpolated values without scaling

    This tests lines 346-347 which handle non-minmax normalization.
    Production could have legacy models before normalization was standardized.
    """
    pool_df, token_df = sample_timeseries_data
    pool_df = pool_df.set_index("timestamp")
    token_df = token_df.set_index("timestamp")

    # Legacy model config without normalization
    feature_builder.embedding_params = {
        "feature_order": ["price", "liquidity_usd"],
        "resample_points": 60,
        "normalization": "none",  # or "raw" or any non-minmax value
    }

    embedding = feature_builder._generate_embedding_for_pool(
        pool_df, token_df, CREATION_TIME, timedelta(minutes=15)
    )

    # Should contain raw price values (0.1-0.15 range from fixture)
    price_slice = embedding[:60]
    assert price_slice.min() > 0.05  # Raw values, not normalized to [0,1]
    assert price_slice.max() < 0.2

    # Liquidity values should be in thousands (10000-15000 from fixture)
    liq_slice = embedding[60:120]
    assert liq_slice.min() > 5000
    assert liq_slice.max() < 20000


def test_thread_pool_exhaustion_wrapped_properly(
    feature_builder: FeatureBuilder,
    mock_db_handler: MagicMock,
    sample_timeseries_data: tuple[pd.DataFrame, pd.DataFrame],
):
    """
    GIVEN: Thread pool exhausted causing RuntimeError in async context
    WHEN: Building features during high load
    THEN: Should wrap with context and preserve original exception

    This tests lines 255-257 catching unexpected exceptions.
    Production issue: asyncio.to_thread fails when thread pool exhausted.
    """
    pool_df, token_df = sample_timeseries_data
    mock_db_handler.query_to_df.side_effect = [pool_df, token_df]

    # Patch the internal methods to simulate thread pool exhaustion
    with patch.object(feature_builder, "_generate_faiss_feature") as mock_faiss:
        mock_faiss.side_effect = RuntimeError(
            "can't start new thread"  # Actual error from thread pool exhaustion
        )

        with pytest.raises(FeatureBuilderError) as exc_info:
            feature_builder.build_features_for_pool(
                "pool_xyz",
                "token_abc",
                CREATION_TIME,
                timedelta(minutes=15),
                include_faiss_feature=True,
            )

        assert "Unexpected error for pool_xyz" in str(exc_info.value)
        assert isinstance(exc_info.value.__cause__, RuntimeError)
        assert "can't start new thread" in str(exc_info.value.__cause__)


def test_empty_liquidity_series_handles_gracefully():
    """
    GIVEN: Pool with sparse liquidity data points but enough for other metrics
    WHEN: Calculating advanced features with mostly NaN liquidity
    THEN: Should handle drawdown calculations gracefully

    This tests lines 147-149 where empty/sparse liquidity data is handled.
    Can occur with new pools or data collection gaps.
    """
    timestamps = pd.date_range(start=CREATION_TIME, periods=12, freq="15s")

    # Pool with sparse liquidity data - exactly 6 valid points to pass validation (>= 5 required)
    pool_data = pd.DataFrame(
        {
            "liquidity_usd": [
                10000,
                10500,
                np.nan,
                np.nan,
                11000,
                np.nan,
                np.nan,
                10800,
                np.nan,
                11200,
                11300,
                11500,
            ],
            "transaction_count_24h": [10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21],
        },
        index=timestamps,
    )

    token_data = pd.DataFrame(
        {
            "holder_count": [
                100,
                101,
                102,
                103,
                104,
                105,
                106,
                107,
                108,
                109,
                110,
                111,
            ],
            "price": [
                0.1,
                0.11,
                0.12,
                0.13,
                0.14,
                0.15,
                0.16,
                0.17,
                0.18,
                0.19,
                0.20,
                0.21,
            ],
            "supply": [1e9] * 12,
        },
        index=timestamps,
    )

    baseline = _create_baseline_features(
        pool_data,
        token_data,
        CREATION_TIME,
        timedelta(seconds=165),  # 11 * 15s = 165s
    )

    adv = _create_advanced_features(
        pool_data, token_data, CREATION_TIME, baseline, timedelta(seconds=165)
    )

    # Should handle sparse liquidity without crashing
    assert "max_intra_window_liq_drawdown_pct" in adv
    assert "longest_liquidity_decline_streak" in adv
    assert not np.isnan(adv["max_intra_window_liq_drawdown_pct"])
    assert not np.isnan(adv["longest_liquidity_decline_streak"])


def test_r_squared_singular_matrix_returns_zero():
    """
    GIVEN: Time series with perfect multicollinearity
    WHEN: Calculating R² in calculate_r_squared
    THEN: Should catch LinAlgError and return 0

    This tests lines 134-135 handling singular matrix in polyfit.
    Can occur with manipulated/synthetic data or rounding errors.
    """
    # Create series that causes singular matrix
    # All y values are identical multiples of x position
    problematic_series = pd.Series(
        [1.0, 1.0, 1.0, 1.0, 1.0],  # Constant values
        index=pd.date_range(CREATION_TIME, periods=5, freq="15s"),
    )

    # Add tiny noise that gets lost in float precision
    problematic_series += np.array([1e-20, 2e-20, 3e-20, 4e-20, 5e-20])

    # Call the internal function directly
    from helios.prediction.feature_builder import _create_advanced_features

    # Mock the calculate_r_squared to verify it handles LinAlgError
    with patch("numpy.polyfit") as mock_polyfit:
        mock_polyfit.side_effect = np.linalg.LinAlgError("Singular matrix")

        # This should not crash
        timestamps = pd.date_range(CREATION_TIME, periods=5, freq="15s")
        pool_data = pd.DataFrame(
            {
                "liquidity_usd": problematic_series.values,
                "transaction_count_24h": [10] * 5,
            },
            index=timestamps,
        )

        token_data = pd.DataFrame(
            {"holder_count": [100] * 5, "price": [0.1] * 5, "supply": [1e9] * 5},
            index=timestamps,
        )

        baseline = {"liq_slope": 0, "holders_slope": 0}
        adv = _create_advanced_features(
            pool_data, token_data, CREATION_TIME, baseline, timedelta(minutes=1)
        )

        assert adv["adjusted_liq_consistency"] == 0


def test_zero_price_range_choppiness():
    """
    GIVEN: Token with zero price movement (stablecoin or frozen)
    WHEN: Calculating price choppiness
    THEN: Should return 0 without division by zero

    This tests line 175 handling zero price range.
    Can occur with stablecoins or frozen/paused tokens.
    """
    timestamps = pd.date_range(CREATION_TIME, periods=10, freq="15s")

    pool_data = pd.DataFrame(
        {"liquidity_usd": [10000] * 10, "transaction_count_24h": [10] * 10},
        index=timestamps,
    )

    # Exactly constant price (stablecoin scenario)
    token_data = pd.DataFrame(
        {
            "holder_count": [100] * 10,
            "price": [1.0000000] * 10,  # Exactly constant
            "supply": [1e9] * 10,
        },
        index=timestamps,
    )

    baseline = _create_baseline_features(
        pool_data, token_data, CREATION_TIME, timedelta(minutes=2)
    )

    adv = _create_advanced_features(
        pool_data, token_data, CREATION_TIME, baseline, timedelta(minutes=2)
    )

    assert adv["price_choppiness"] == 0
    assert not np.isnan(adv["price_choppiness"])
    assert not np.isinf(adv["price_choppiness"])


def test_memory_allocation_failure_preserves_context(
    feature_builder: FeatureBuilder, mock_db_handler: MagicMock
):
    """
    GIVEN: System under memory pressure causing MemoryError
    WHEN: Building features with large data
    THEN: Should wrap MemoryError with context

    Tests unexpected exception handling for resource exhaustion.
    Production issue during high memory usage periods.
    """
    # Return massive dataframes that would trigger memory issues
    huge_pool_df = pd.DataFrame(
        {
            "timestamp": pd.date_range(CREATION_TIME, periods=100000, freq="1s"),
            "liquidity_usd": [10000] * 100000,
            "transaction_count_24h": [10] * 100000,
        }
    )

    huge_token_df = pd.DataFrame(
        {
            "timestamp": pd.date_range(CREATION_TIME, periods=100000, freq="1s"),
            "holder_count": [100] * 100000,
            "price": [0.1] * 100000,
            "supply": [1e9] * 100000,
        }
    )

    mock_db_handler.query_to_df.side_effect = [huge_pool_df, huge_token_df]

    # Patch internal feature creation to simulate memory error
    with patch(
        "helios.prediction.feature_builder._create_baseline_features"
    ) as mock_baseline:
        mock_baseline.side_effect = MemoryError("Unable to allocate array")

        with pytest.raises(FeatureBuilderError) as exc_info:
            feature_builder.build_features_for_pool(
                "large_pool",
                "token1",
                CREATION_TIME,
                timedelta(hours=1),  # Large time window
            )

        assert "Unexpected error for large_pool" in str(exc_info.value)
        assert isinstance(exc_info.value.__cause__, MemoryError)


def test_build_features_info_logger_failure_still_succeeds(
    feature_builder: FeatureBuilder,
    mock_db_handler: MagicMock,
    sample_timeseries_data: tuple[pd.DataFrame, pd.DataFrame],
    mocker,
) -> None:
    """Info-log failures must not block successful feature generation."""
    pool_df, token_df = sample_timeseries_data
    mock_db_handler.query_to_df.side_effect = [pool_df, token_df]
    mocker.patch.object(
        feature_builder.logger, "info", side_effect=RuntimeError("log down")
    )

    features = feature_builder.build_features_for_pool(
        pool_address="test_pool",
        main_token_address="test_token",
        creation_time=CREATION_TIME,
        t_predict_delta=timedelta(minutes=15),
    )

    assert "feature_hash" in features
    assert features["liq_initial"] == pytest.approx(10000.0, abs=0.01)


def test_build_features_warning_log_failures_still_raise_wrapped_error(
    feature_builder: FeatureBuilder, mock_db_handler: MagicMock, mocker
) -> None:
    """Warning-log failures must not replace the wrapped insufficient-data error."""
    timestamps = pd.date_range(start=CREATION_TIME, periods=3, freq="15s")
    sparse_pool_df = pd.DataFrame(
        {
            "timestamp": timestamps,
            "liquidity_usd": [10000, 10100, 10200],
            "transaction_count_24h": [10, 11, 12],
        }
    )
    sparse_token_df = pd.DataFrame(
        {
            "timestamp": timestamps,
            "holder_count": [50, 51, 52],
            "price": [0.1, 0.101, 0.102],
            "supply": [1000000000] * 3,
        }
    )
    mock_db_handler.query_to_df.side_effect = [sparse_pool_df, sparse_token_df]
    mocker.patch.object(
        feature_builder.logger, "warning", side_effect=RuntimeError("log down")
    )
    mocker.patch.object(
        feature_builder_module.logger, "warning", side_effect=RuntimeError("log down")
    )

    with pytest.raises(FeatureBuilderError, match="Could not generate features"):
        feature_builder.build_features_for_pool(
            pool_address="test_pool",
            main_token_address="test_token",
            creation_time=CREATION_TIME,
            t_predict_delta=timedelta(minutes=15),
        )


def test_build_features_exception_logger_failure_still_raises_wrapped_error(
    feature_builder: FeatureBuilder, mock_db_handler: MagicMock, mocker
) -> None:
    """Exception-log failures must not replace the wrapped unexpected error."""
    mock_db_handler.query_to_df.side_effect = ValueError("boom")
    mocker.patch.object(
        feature_builder.logger, "exception", side_effect=RuntimeError("log down")
    )

    with pytest.raises(FeatureBuilderError, match="Unexpected error for test_pool"):
        feature_builder.build_features_for_pool(
            pool_address="test_pool",
            main_token_address="test_token",
            creation_time=CREATION_TIME,
            t_predict_delta=timedelta(minutes=15),
        )


def test_fetch_timeseries_data_rename_logger_failure_still_returns_indexed_frames(
    feature_builder: FeatureBuilder,
    mock_db_handler: MagicMock,
    sample_timeseries_data: tuple[pd.DataFrame, pd.DataFrame],
    mocker,
) -> None:
    """Rename-path warning failures must not block timestamp normalization."""
    pool_df, token_df = sample_timeseries_data
    pool_df = pool_df.rename(columns={"timestamp": "ts"})
    token_df = token_df.rename(columns={"timestamp": "created_at"})
    mock_db_handler.query_to_df.side_effect = [pool_df, token_df]
    mocker.patch.object(
        feature_builder.logger, "warning", side_effect=RuntimeError("log down")
    )

    pool_result, token_result = feature_builder._fetch_timeseries_data(
        pool_addr="test_pool",
        token_addr="test_token",
        create_time=CREATION_TIME,
        delta=timedelta(minutes=15),
    )

    assert isinstance(pool_result.index, pd.DatetimeIndex)
    assert isinstance(token_result.index, pd.DatetimeIndex)
    assert pool_result.index.tz is not None


def test_fetch_timeseries_data_holder_proxy_logger_failure_still_uses_proxy(
    feature_builder: FeatureBuilder,
    mock_db_handler: MagicMock,
    sample_timeseries_data: tuple[pd.DataFrame, pd.DataFrame],
    mocker,
) -> None:
    """Module warning failures must not block holder-proxy fallback."""
    pool_df, token_df = sample_timeseries_data
    pool_df = pool_df.assign(
        unique_traders_24h=np.linspace(100, 500, len(pool_df)).astype(int)
    )
    token_df = token_df.assign(holder_count=np.nan)
    mock_db_handler.query_to_df.side_effect = [pool_df, token_df]
    mocker.patch.object(
        feature_builder_module.logger, "warning", side_effect=RuntimeError("log down")
    )

    with patch("helios.config.AppConfig") as mock_app_config:
        cfg = MagicMock()
        cfg.USE_LEGACY_HOLDER_FEATURES = True
        mock_app_config.return_value = cfg

        pool_result, token_result = feature_builder._fetch_timeseries_data(
            pool_addr="test_pool",
            token_addr="test_token",
            create_time=CREATION_TIME,
            delta=timedelta(minutes=15),
        )

    assert token_result["holder_count"].notna().all()
    assert np.allclose(
        token_result["holder_count"].to_numpy(),
        pool_result["unique_traders_24h"].to_numpy(),
    )


def test_polyfit_debug_logger_failure_still_zeroes_slopes(
    sample_timeseries_data: tuple[pd.DataFrame, pd.DataFrame], mocker
) -> None:
    """Debug-log failures must not break the polyfit fallback-to-zero path."""
    pool_df, token_df = sample_timeseries_data
    pool_df = pool_df.set_index("timestamp")
    token_df = token_df.set_index("timestamp")
    mocker.patch.object(
        feature_builder_module.logger, "debug", side_effect=RuntimeError("log down")
    )
    mocker.patch(
        "helios.prediction.feature_builder.np.polyfit",
        side_effect=np.linalg.LinAlgError("singular"),
    )

    features = _create_baseline_features(
        pool_df, token_df, CREATION_TIME, timedelta(minutes=15)
    )

    assert features["liq_slope"] == 0.0
    assert features["holders_slope"] == 0.0
    assert features["price_slope"] == 0.0


def test_faiss_missing_components_logger_failure_still_returns_zero(
    mock_db_handler: MagicMock,
    sample_timeseries_data: tuple[pd.DataFrame, pd.DataFrame],
    mocker,
) -> None:
    """FAISS-warning logger failures must not block the zero-feature fallback."""
    pool_df, token_df = sample_timeseries_data
    mock_db_handler.query_to_df.side_effect = [pool_df, token_df]
    builder = FeatureBuilder(
        prediction_dal=mock_db_handler,
        faiss_index=None,
        faiss_labels=None,
    )
    mocker.patch.object(builder.logger, "warning", side_effect=RuntimeError("log down"))

    features = builder.build_features_for_pool(
        "pool1",
        "token1",
        CREATION_TIME,
        timedelta(minutes=15),
        include_faiss_feature=True,
    )

    assert features["winner_neighbor_ratio"] == 0.0
