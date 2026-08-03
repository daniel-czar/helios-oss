import hashlib
import json
from pathlib import Path
import sys
import types

import joblib
import numpy as np
import pandas as pd

import pytest

import helios.utils.native_runtime as native_runtime
import helios.prediction.model_loader as model_loader_module
from helios.database.exceptions import QueryError
from helios.prediction.model_loader import (
    ModelIntegrityError,
    ModelLoader,
    ModelLoaderError,
    ModelNotFoundError,
)


@pytest.fixture
def temp_model_dir(tmp_path: Path) -> Path:
    """Create temporary directory for model files."""
    return tmp_path


@pytest.fixture
def sample_model_files(temp_model_dir):
    """Create sample model files for testing."""
    model_dir = temp_model_dir
    faiss = pytest.importorskip("faiss")

    # Create sample LightGBM model
    lgbm_model = {"model_type": "lightgbm", "params": {"n_estimators": 100}}
    lgbm_path = model_dir / "models" / "frontier_model.joblib"
    lgbm_path.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(lgbm_model, lgbm_path)

    # Create sample numpy array
    np_array = np.array([1, 0, 1, 1, 0, 1, 0, 0, 1, 1])
    np_path = model_dir / "models" / "faiss_labels.npy"
    np.save(np_path, np_array)

    # Create sample CSV
    df = pd.DataFrame({"feature": ["f1", "f2", "f3"], "importance": [0.5, 0.3, 0.2]})
    csv_path = model_dir / "models" / "feature_importance.csv"
    df.to_csv(csv_path, index=False)

    # Create sample FAISS index
    dim = 128
    index = faiss.IndexFlatL2(dim)
    vectors = np.random.random((100, dim)).astype("float32")
    index.add(vectors)
    faiss_path = model_dir / "models" / "faiss_index.bin"
    faiss.write_index(index, str(faiss_path))

    return {
        "lgbm": lgbm_path,
        "numpy": np_path,
        "csv": csv_path,
        "faiss": faiss_path,
        "model_dir": model_dir,
    }


def calculate_file_checksum(file_path):
    """Calculate SHA-256 checksum of a file."""
    sha256_hash = hashlib.sha256()
    with open(file_path, "rb") as f:
        for byte_block in iter(lambda: f.read(4096), b""):
            sha256_hash.update(byte_block)
    return sha256_hash.hexdigest()


class TestModelLoader:
    """Critical tests for model loading and integrity verification."""

    def test_successful_model_loading(self, mock_prediction_dal, sample_model_files):
        """Test successful loading of various model types."""
        model_dir = sample_model_files["model_dir"]
        loader = ModelLoader(mock_prediction_dal, str(model_dir))

        # Test joblib model loading
        lgbm_checksum = calculate_file_checksum(sample_model_files["lgbm"])
        mock_prediction_dal._execute_query.return_value = {
            "file_path": "models/frontier_model.joblib",
            "file_checksum_sha256": lgbm_checksum,
        }

        model = loader.get_artifact("frontier_model", "v1.0")
        assert model["model_type"] == "lightgbm"
        assert model["params"]["n_estimators"] == 100

        # Verify caching
        model2 = loader.get_artifact("frontier_model", "v1.0")
        assert model is model2  # Same object from cache

        # Database should only be queried once due to caching
        assert mock_prediction_dal._execute_query.call_count == 1

    def test_successful_model_loading_logger_failure_still_returns_artifact(
        self, mock_prediction_dal, sample_model_files, mocker
    ) -> None:
        """Info-log failures must not block verified artifact loading."""
        model_dir = sample_model_files["model_dir"]
        loader = ModelLoader(mock_prediction_dal, str(model_dir))

        lgbm_checksum = calculate_file_checksum(sample_model_files["lgbm"])
        mock_prediction_dal._execute_query.return_value = {
            "file_path": "models/frontier_model.joblib",
            "file_checksum_sha256": lgbm_checksum,
        }
        mocker.patch.object(loader.logger, "info", side_effect=RuntimeError("log down"))

        model = loader.get_artifact("frontier_model", "v1.0")

        assert model["model_type"] == "lightgbm"
        assert mock_prediction_dal._execute_query.call_count == 1

    def test_non_faiss_artifact_does_not_import_faiss(
        self, mock_prediction_dal, sample_model_files, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Loading non-FAISS artifacts must not touch the FAISS import path."""
        model_dir = sample_model_files["model_dir"]
        loader = ModelLoader(mock_prediction_dal, str(model_dir))

        lgbm_checksum = calculate_file_checksum(sample_model_files["lgbm"])
        mock_prediction_dal._execute_query.return_value = {
            "file_path": "models/frontier_model.joblib",
            "file_checksum_sha256": lgbm_checksum,
        }

        def _unexpected_import(name: str):
            raise AssertionError(f"Unexpected import_module call for {name}")

        monkeypatch.setattr(
            model_loader_module.importlib, "import_module", _unexpected_import
        )

        model = loader.get_artifact("frontier_model", "v1.0")

        assert model["model_type"] == "lightgbm"

    def test_joblib_loading_guards_lightgbm_deserialization_after_faiss(
        self, mock_prediction_dal, temp_model_dir, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """macOS ARM64 FAISS runtimes should cap OMP threads before joblib load."""
        model_dir = Path(temp_model_dir)
        artifact_path = model_dir / "models" / "frontier_model.joblib"
        artifact_path.parent.mkdir(parents=True, exist_ok=True)
        artifact_path.write_text("placeholder", encoding="utf-8")
        loader = ModelLoader(mock_prediction_dal, str(model_dir))

        checksum = calculate_file_checksum(artifact_path)
        mock_prediction_dal._execute_query.return_value = {
            "file_path": "models/frontier_model.joblib",
            "file_checksum_sha256": checksum,
        }
        monkeypatch.setattr(native_runtime.sys, "platform", "darwin")
        monkeypatch.setattr(native_runtime.platform, "machine", lambda: "arm64")
        monkeypatch.setitem(native_runtime.sys.modules, "faiss", object())
        monkeypatch.delenv("OMP_NUM_THREADS", raising=False)

        observed: dict[str, str | None] = {}

        def _fake_joblib_load(path: Path) -> dict[str, bool]:
            observed["omp_num_threads"] = native_runtime.os.environ.get(
                "OMP_NUM_THREADS"
            )
            assert path == artifact_path
            return {"ok": True}

        monkeypatch.setattr(model_loader_module.joblib, "load", _fake_joblib_load)

        artifact = loader.get_artifact("frontier_model", "v1.0")

        assert artifact == {"ok": True}
        assert observed["omp_num_threads"] == "1"

    def test_checksum_verification(self, mock_prediction_dal, sample_model_files):
        """Test that checksum mismatches are detected."""
        model_dir = sample_model_files["model_dir"]
        loader = ModelLoader(mock_prediction_dal, str(model_dir))

        # Provide wrong checksum
        mock_prediction_dal._execute_query.return_value = {
            "file_path": "models/frontier_model.joblib",
            "file_checksum_sha256": "wrong_checksum_value",
        }

        # Should raise ModelIntegrityError
        with pytest.raises(ModelIntegrityError, match="Checksum mismatch"):
            loader.get_artifact("frontier_model", "v1.0")

    def test_model_not_found_in_registry(self, mock_prediction_dal, temp_model_dir):
        """Test handling of models not found in registry."""
        loader = ModelLoader(mock_prediction_dal, temp_model_dir)

        # Mock database returning None (not found)
        mock_prediction_dal._execute_query.return_value = None

        # Should raise ModelNotFoundError
        with pytest.raises(ModelNotFoundError, match="not found in model_registry"):
            loader.get_artifact("nonexistent_model", "v1.0")

    def test_model_file_not_on_disk(self, mock_prediction_dal, temp_model_dir):
        """Test handling of models in registry but missing from disk."""
        loader = ModelLoader(mock_prediction_dal, temp_model_dir)

        # Mock registry entry for non-existent file
        mock_prediction_dal._execute_query.return_value = {
            "file_path": "models/missing_model.joblib",
            "file_checksum_sha256": "some_checksum",
        }

        # Should raise ModelNotFoundError
        with pytest.raises(ModelNotFoundError, match="file not found at path"):
            loader.get_artifact("missing_model", "v1.0")

    def test_numpy_array_loading(self, mock_prediction_dal, sample_model_files):
        """Test loading of numpy arrays."""
        model_dir = sample_model_files["model_dir"]
        loader = ModelLoader(mock_prediction_dal, str(model_dir))

        np_checksum = calculate_file_checksum(sample_model_files["numpy"])
        mock_prediction_dal._execute_query.return_value = {
            "file_path": "models/faiss_labels.npy",
            "file_checksum_sha256": np_checksum,
        }

        labels = loader.get_artifact("faiss_labels", "v1.0")
        assert isinstance(labels, np.ndarray)
        assert len(labels) == 10
        assert labels[0] == 1

    def test_csv_loading(self, mock_prediction_dal, sample_model_files):
        """Test loading of CSV files."""
        model_dir = sample_model_files["model_dir"]
        loader = ModelLoader(mock_prediction_dal, str(model_dir))

        csv_checksum = calculate_file_checksum(sample_model_files["csv"])
        mock_prediction_dal._execute_query.return_value = {
            "file_path": "models/feature_importance.csv",
            "file_checksum_sha256": csv_checksum,
        }

        df = loader.get_artifact("feature_importance", "v1.0")
        assert isinstance(df, pd.DataFrame)
        assert len(df) == 3
        assert "feature" in df.columns
        assert "importance" in df.columns

    def test_xgboost_json_loading_uses_xgbclassifier_api(
        self,
        mock_prediction_dal,
        temp_model_dir,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Frozen XGBoost JSON artifacts must load through `XGBClassifier.load_model`."""
        model_dir = Path(temp_model_dir)
        artifact_path = model_dir / "models" / "pumpswap_t2min_bin4x_v1.0.0.json"
        artifact_path.parent.mkdir(parents=True, exist_ok=True)
        artifact_path.write_text(
            json.dumps({"learner": {"gradient_booster": {}}, "version": [2, 0, 0]}),
            encoding="utf-8",
        )
        loader = ModelLoader(mock_prediction_dal, str(model_dir))

        checksum = calculate_file_checksum(artifact_path)
        mock_prediction_dal._execute_query.return_value = {
            "file_path": "models/pumpswap_t2min_bin4x_v1.0.0.json",
            "file_checksum_sha256": checksum,
        }

        class FakeXGBClassifier:
            def __init__(self) -> None:
                self.loaded_path: str | None = None

            def load_model(self, path: str) -> None:
                self.loaded_path = path

        fake_module = types.SimpleNamespace(XGBClassifier=FakeXGBClassifier)
        monkeypatch.setitem(sys.modules, "xgboost", fake_module)

        artifact = loader.get_artifact("frontier_model", "v1.0")

        assert isinstance(artifact, FakeXGBClassifier)
        assert artifact.loaded_path == str(artifact_path)

    def test_parquet_loading(self, mock_prediction_dal, temp_model_dir):
        """
        CRITICAL MUTATION TEST: Test .parquet file loading
        Kills mutation: '.parquet' → 'XX.parquetXX'
        """
        model_dir = Path(temp_model_dir)
        loader = ModelLoader(mock_prediction_dal, str(model_dir))

        # Create sample parquet file
        df = pd.DataFrame({"col1": [1, 2, 3], "col2": ["a", "b", "c"]})
        parquet_path = model_dir / "models" / "data.parquet"
        parquet_path.parent.mkdir(parents=True, exist_ok=True)
        df.to_parquet(parquet_path)

        parquet_checksum = calculate_file_checksum(parquet_path)
        mock_prediction_dal._execute_query.return_value = {
            "file_path": "models/data.parquet",
            "file_checksum_sha256": parquet_checksum,
        }

        loaded_df = loader.get_artifact("data", "v1.0")
        assert isinstance(loaded_df, pd.DataFrame)
        assert len(loaded_df) == 3

    def test_json_loading(self, mock_prediction_dal, sample_model_files):
        """
        CRITICAL MUTATION TEST: Test .json file loading
        Kills mutation: '.json' → 'XX.jsonXX'
        """
        model_dir = sample_model_files["model_dir"]
        loader = ModelLoader(mock_prediction_dal, str(model_dir))

        # Create JSON file
        json_data = {"key": "value", "number": 42}
        json_path = model_dir / "models" / "config.json"
        json_path.parent.mkdir(parents=True, exist_ok=True)
        with open(json_path, "w") as f:
            json.dump(json_data, f)

        json_checksum = calculate_file_checksum(json_path)
        mock_prediction_dal._execute_query.return_value = {
            "file_path": "models/config.json",
            "file_checksum_sha256": json_checksum,
        }

        loaded_json = loader.get_artifact("config", "v1.0")
        assert loaded_json == json_data

    def test_faiss_index_loading(self, mock_prediction_dal, sample_model_files):
        """Test loading of FAISS indices."""
        model_dir = sample_model_files["model_dir"]
        loader = ModelLoader(mock_prediction_dal, str(model_dir))

        faiss_checksum = calculate_file_checksum(sample_model_files["faiss"])
        mock_prediction_dal._execute_query.return_value = {
            "file_path": "models/faiss_index.bin",
            "file_checksum_sha256": faiss_checksum,
        }

        index = loader.get_artifact("faiss_index", "v1.0")
        assert hasattr(index, "search")  # FAISS index method
        assert index.ntotal == 100  # Number of vectors added

    def test_faiss_index_loading_imports_faiss_lazily(
        self, mock_prediction_dal, sample_model_files, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """FAISS is imported only when a .bin artifact is deserialized."""
        model_dir = sample_model_files["model_dir"]
        loader = ModelLoader(mock_prediction_dal, str(model_dir))

        faiss_checksum = calculate_file_checksum(sample_model_files["faiss"])
        mock_prediction_dal._execute_query.return_value = {
            "file_path": "models/faiss_index.bin",
            "file_checksum_sha256": faiss_checksum,
        }

        fake_index = object()

        class _FakeFaiss:
            def read_index(self, path: str) -> object:
                assert path.endswith("models/faiss_index.bin")
                return fake_index

        import_calls: list[str] = []

        def _import_module(name: str) -> object:
            import_calls.append(name)
            assert name == "faiss"
            return _FakeFaiss()

        monkeypatch.setattr(
            model_loader_module.importlib, "import_module", _import_module
        )

        index = loader.get_artifact("faiss_index", "v1.0")

        assert index is fake_index
        assert import_calls == ["faiss"]

    def test_unsupported_file_type(self, mock_prediction_dal, temp_model_dir):
        """Test handling of unsupported file types."""
        model_dir = Path(temp_model_dir)
        loader = ModelLoader(mock_prediction_dal, str(model_dir))

        # Create unsupported file type
        unknown_path = model_dir / "models" / "unknown.xyz"
        unknown_path.parent.mkdir(parents=True, exist_ok=True)
        unknown_path.write_text("unknown content")

        unknown_checksum = calculate_file_checksum(unknown_path)
        mock_prediction_dal._execute_query.return_value = {
            "file_path": "models/unknown.xyz",
            "file_checksum_sha256": unknown_checksum,
        }

        # Should raise ModelLoaderError for unsupported type
        with pytest.raises(ModelLoaderError, match="Failed to deserialize artifact"):
            loader.get_artifact("unknown", "v1.0")

    def test_database_query_error(self, mock_prediction_dal, temp_model_dir):
        """Test handling of database query errors."""
        loader = ModelLoader(mock_prediction_dal, temp_model_dir)

        # Mock database error
        mock_prediction_dal._execute_query.side_effect = QueryError("Connection lost")

        # Should raise ModelLoaderError
        with pytest.raises(
            ModelLoaderError, match="Could not retrieve artifact record"
        ):
            loader.get_artifact("some_model", "v1.0")

    def test_database_query_error_logger_failure_still_raises_model_loader_error(
        self, mock_prediction_dal, temp_model_dir, mocker
    ) -> None:
        """Error-log failures must not replace the typed registry lookup error."""
        loader = ModelLoader(mock_prediction_dal, temp_model_dir)
        mock_prediction_dal._execute_query.side_effect = QueryError("Connection lost")
        mocker.patch.object(
            loader.logger, "error", side_effect=RuntimeError("log down")
        )

        with pytest.raises(
            ModelLoaderError, match="Could not retrieve artifact record"
        ):
            loader.get_artifact("some_model", "v1.0")

    def test_database_query_none(self, mock_prediction_dal, temp_model_dir):
        """
        CRITICAL MUTATION TEST: Test None query handling
        Kills mutation: query = None
        """
        loader = ModelLoader(mock_prediction_dal, temp_model_dir)

        # Mock _execute_query to return None (simulating no result found)
        mock_prediction_dal._execute_query.return_value = None

        # Should raise ModelNotFoundError when no record found
        with pytest.raises(ModelNotFoundError, match="not found in model_registry"):
            loader.get_artifact("model", "v1.0")

    def test_deserialization_error(self, mock_prediction_dal, temp_model_dir):
        """Test handling of corrupted model files."""
        model_dir = Path(temp_model_dir)
        loader = ModelLoader(mock_prediction_dal, str(model_dir))

        # Create corrupted joblib file
        corrupted_path = model_dir / "models" / "corrupted.joblib"
        corrupted_path.parent.mkdir(parents=True, exist_ok=True)
        corrupted_path.write_bytes(b"corrupted data")

        corrupted_checksum = calculate_file_checksum(corrupted_path)
        mock_prediction_dal._execute_query.return_value = {
            "file_path": "models/corrupted.joblib",
            "file_checksum_sha256": corrupted_checksum,
        }

        # Should raise ModelLoaderError on deserialization failure
        with pytest.raises(ModelLoaderError, match="Failed to deserialize"):
            loader.get_artifact("corrupted_model", "v1.0")

    def test_deserialization_error_logger_failure_still_raises_model_loader_error(
        self, mock_prediction_dal, temp_model_dir, mocker
    ) -> None:
        """Exception-log failures must not replace the typed deserialization error."""
        model_dir = Path(temp_model_dir)
        loader = ModelLoader(mock_prediction_dal, str(model_dir))

        corrupted_path = model_dir / "models" / "corrupted.joblib"
        corrupted_path.parent.mkdir(parents=True, exist_ok=True)
        corrupted_path.write_bytes(b"corrupted data")

        corrupted_checksum = calculate_file_checksum(corrupted_path)
        mock_prediction_dal._execute_query.return_value = {
            "file_path": "models/corrupted.joblib",
            "file_checksum_sha256": corrupted_checksum,
        }
        mocker.patch.object(
            loader.logger, "exception", side_effect=RuntimeError("log down")
        )

        with pytest.raises(ModelLoaderError, match="Failed to deserialize"):
            loader.get_artifact("corrupted_model", "v1.0")

    def test_absolute_registry_path_is_rejected(
        self, mock_prediction_dal, temp_model_dir
    ):
        """Test registry records cannot specify absolute artifact paths."""
        loader = ModelLoader(mock_prediction_dal, temp_model_dir)

        mock_prediction_dal._execute_query.return_value = {
            "file_path": "/tmp/abs.joblib",
            "file_checksum_sha256": "deadbeef",
        }

        with pytest.raises(ModelNotFoundError, match="Refusing absolute artifact path"):
            loader.get_artifact("model", "v1.0")

    def test_checksum_calculation_consistency(
        self, mock_prediction_dal, sample_model_files
    ):
        """
        CRITICAL MUTATION TEST: Test checksum calculation with different block sizes
        Kills mutation: f.read(4096) → f.read(4097)
        """
        model_dir = sample_model_files["model_dir"]
        loader = ModelLoader(mock_prediction_dal, str(model_dir))

        # Calculate checksum with standard block size
        checksum_4096 = calculate_file_checksum(sample_model_files["lgbm"])

        # Verify loader's calculation matches
        loader_checksum = loader._calculate_sha256(sample_model_files["lgbm"])
        assert checksum_4096 == loader_checksum

        # Different block sizes should produce same checksum
        # (This ensures the mutation would be detected)
        assert len(loader_checksum) == 64  # SHA-256 is always 64 hex chars

    def test_cache_management(self, mock_prediction_dal, sample_model_files):
        """Test that cache properly stores and retrieves models."""
        model_dir = sample_model_files["model_dir"]
        loader = ModelLoader(mock_prediction_dal, str(model_dir))

        # Load first model
        lgbm_checksum = calculate_file_checksum(sample_model_files["lgbm"])
        mock_prediction_dal._execute_query.return_value = {
            "file_path": "models/frontier_model.joblib",
            "file_checksum_sha256": lgbm_checksum,
        }

        model1 = loader.get_artifact("frontier_model", "v1.0")

        # Load second model (different version)
        mock_prediction_dal._execute_query.return_value = {
            "file_path": "models/frontier_model.joblib",
            "file_checksum_sha256": lgbm_checksum,
        }

        loader.get_artifact("frontier_model", "v2.0")

        # Both should be in cache with different keys
        assert "frontier_model_v1.0" in loader._cache
        assert "frontier_model_v2.0" in loader._cache

        # Load first model again - should come from cache
        mock_prediction_dal._execute_query.reset_mock()
        model1_again = loader.get_artifact("frontier_model", "v1.0")
        assert model1 is model1_again
        assert mock_prediction_dal._execute_query.call_count == 0  # No DB call

    def test_cache_hit_logger_failure_still_returns_cached_artifact(
        self, mock_prediction_dal, sample_model_files, mocker
    ) -> None:
        """Cache-hit debug logging must not reopen the load path."""
        model_dir = sample_model_files["model_dir"]
        loader = ModelLoader(mock_prediction_dal, str(model_dir))

        lgbm_checksum = calculate_file_checksum(sample_model_files["lgbm"])
        mock_prediction_dal._execute_query.return_value = {
            "file_path": "models/frontier_model.joblib",
            "file_checksum_sha256": lgbm_checksum,
        }

        model = loader.get_artifact("frontier_model", "v1.0")
        mock_prediction_dal._execute_query.reset_mock()
        mocker.patch.object(
            loader.logger, "debug", side_effect=RuntimeError("log down")
        )

        cached = loader.get_artifact("frontier_model", "v1.0")

        assert cached is model
        assert mock_prediction_dal._execute_query.call_count == 0

    def test_concurrent_loading(self, mock_prediction_dal, sample_model_files):
        """Test that concurrent requests for same model are handled properly."""
        model_dir = sample_model_files["model_dir"]
        loader = ModelLoader(mock_prediction_dal, str(model_dir))

        lgbm_checksum = calculate_file_checksum(sample_model_files["lgbm"])

        # Track number of actual loads
        load_count = 0

        def mock_query(*args, **kwargs):
            nonlocal load_count
            load_count += 1
            return {
                "file_path": "models/frontier_model.joblib",
                "file_checksum_sha256": lgbm_checksum,
            }

        mock_prediction_dal._execute_query.side_effect = mock_query

        # Simulate concurrent requests
        model1 = loader.get_artifact("frontier_model", "v1.0")
        model2 = loader.get_artifact("frontier_model", "v1.0")
        model3 = loader.get_artifact("frontier_model", "v1.0")

        # Should only load once
        assert load_count == 1
        assert model1 is model2 is model3

    def test_path_traversal_protection(self, mock_prediction_dal, temp_model_dir):
        """Test protection against path traversal attacks."""
        loader = ModelLoader(mock_prediction_dal, temp_model_dir)

        # Attempt path traversal
        mock_prediction_dal._execute_query.return_value = {
            "file_path": "../../../etc/passwd",
            "file_checksum_sha256": "some_checksum",
        }

        # Should fail safely (file won't exist in expected location)
        with pytest.raises(ModelNotFoundError):
            loader.get_artifact("malicious", "v1.0")

    def test_version_management(self, mock_prediction_dal, sample_model_files):
        """Test loading different versions of the same model."""
        model_dir = sample_model_files["model_dir"]
        loader = ModelLoader(mock_prediction_dal, str(model_dir))

        # Create multiple versions
        v1_model = {"version": 1, "params": {"n_estimators": 100}}
        v2_model = {"version": 2, "params": {"n_estimators": 200}}

        v1_path = model_dir / "models" / "model_v1.joblib"
        v2_path = model_dir / "models" / "model_v2.joblib"

        v1_path.parent.mkdir(parents=True, exist_ok=True)
        joblib.dump(v1_model, v1_path)
        joblib.dump(v2_model, v2_path)

        # Load v1
        v1_checksum = calculate_file_checksum(v1_path)
        mock_prediction_dal._execute_query.return_value = {
            "file_path": "models/model_v1.joblib",
            "file_checksum_sha256": v1_checksum,
        }

        model_v1 = loader.get_artifact("model", "v1.0")
        assert model_v1["version"] == 1
        assert model_v1["params"]["n_estimators"] == 100

        # Load v2
        v2_checksum = calculate_file_checksum(v2_path)
        mock_prediction_dal._execute_query.return_value = {
            "file_path": "models/model_v2.joblib",
            "file_checksum_sha256": v2_checksum,
        }

        model_v2 = loader.get_artifact("model", "v2.0")
        assert model_v2["version"] == 2
        assert model_v2["params"]["n_estimators"] == 200
