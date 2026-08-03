# helios/prediction/model_loader.py
"""Secure model loader with SHA-256 checksum validation.

Loads ML models from filesystem with integrity verification against registry.
"""

import importlib
import logging
import os
import hashlib
import joblib
import numpy as np
import pandas as pd
import json
from pathlib import Path
from typing import Any, Dict

from helios.database.prediction import PredictionDataAccess
from helios.database.exceptions import QueryError
from helios.utils.native_runtime import (
    guard_lightgbm_deserialization_after_faiss,
)

# --- Custom Exceptions ---


class ModelLoaderError(Exception):
    """Base exception for the ModelLoader module."""

    pass


class ModelNotFoundError(ModelLoaderError):
    """Raised when a requested model artifact is not found in the registry or on disk."""

    pass


class ModelIntegrityError(ModelLoaderError):
    """Raised when an artifact's checksum or file path does not match the trusted registry."""

    pass


# --- ModelLoader Class ---


class ModelLoader:
    """
    Provides a secure, versioned, and reliable mechanism for loading all
    serialized project artifacts—including ML models and FAISS data—into the
    live prediction environment.

    Adheres to ADR-39: Artifact Integrity Verification and Registry.
    """

    def __init__(self, prediction_dal: PredictionDataAccess, model_directory: str):
        """
        Initializes the ModelLoader.

        Args:
            prediction_dal (PredictionDataAccess): Data access layer for artifact registry queries.
            model_directory (str): The root directory where model artifacts are stored.
        """
        self.prediction_dal = prediction_dal
        self.model_directory = Path(model_directory)
        self._cache: Dict[str, Any] = {}
        self._faiss_module: Any | None = None
        self._faiss_import_attempted = False
        self.logger = logging.getLogger(__name__)

    def _log_best_effort(
        self, method_name: str, message: object, *args: object, **kwargs: object
    ) -> None:
        """Keep logging failures from changing artifact-loading control flow."""
        log_method = getattr(self.logger, method_name)
        try:
            log_method(message, *args, **kwargs)
        except Exception:
            pass

    def _get_faiss_module(self) -> Any | None:
        """Import FAISS only when a FAISS artifact is actually requested."""
        if not self._faiss_import_attempted:
            self._faiss_import_attempted = True
            try:
                self._faiss_module = importlib.import_module("faiss")
            except (ImportError, OSError):
                self._faiss_module = None
        return self._faiss_module

    def get_artifact(self, artifact_name: str, artifact_version: str) -> Any:
        """
        Main public method. Retrieves a verified and deserialized artifact.

        First checks an in-memory cache. If not found, it loads the artifact
        from disk, verifies its integrity against the database registry,
        caches it, and then returns it.

        Args:
            artifact_name (str): The logical name of the artifact (e.g., "faiss_index").
            artifact_version (str): The version of the artifact (e.g., "v1").

        Returns:
            Any: The deserialized, ready-to-use artifact object.
        """
        cache_key = f"{artifact_name}_{artifact_version}"
        if cache_key in self._cache:
            self._log_best_effort("debug", f"Returning cached artifact: {cache_key}")
            return self._cache[cache_key]

        self._log_best_effort("info", f"Loading and verifying artifact: {cache_key}...")
        artifact = self._load_and_verify_artifact(artifact_name, artifact_version)
        self._cache[cache_key] = artifact
        self._log_best_effort(
            "info", f"Successfully loaded and cached artifact: {cache_key}"
        )
        return artifact

    def _load_and_verify_artifact(self, name: str, version: str) -> Any:
        """
        Private helper that handles verification and calls the correct
        deserialization function based on file extension.
        """
        registry_record = self._get_registry_record(name, version)
        trusted_path_str = registry_record["file_path"]
        trusted_checksum = registry_record["file_checksum_sha256"]

        # Construct artifact path safely and validate it resides under model_directory
        candidate_path = Path(trusted_path_str)
        if candidate_path.is_absolute():
            # Treat as not found to avoid leaking path info and match tests
            raise ModelNotFoundError(
                f"Refusing absolute artifact path from registry: {trusted_path_str}"
            )
        model_root = self.model_directory.resolve()
        artifact_path = (self.model_directory / candidate_path).resolve()
        try:
            # Python 3.9+: use is_relative_to if available; else fallback
            is_inside = artifact_path.is_relative_to(model_root)
        except AttributeError:
            is_inside = (
                str(artifact_path).startswith(str(model_root) + os.sep)
                or artifact_path == model_root
            )
        if not is_inside:
            # Treat traversal as not found (safe default)
            raise ModelNotFoundError(
                f"Artifact path escapes model directory: {artifact_path} not under {model_root}"
            )
        if not artifact_path.exists():
            raise ModelNotFoundError(
                f"Artifact file not found at path specified in registry: {artifact_path}"
            )

        on_disk_checksum = self._calculate_sha256(artifact_path)
        if on_disk_checksum != trusted_checksum:
            raise ModelIntegrityError(
                f"Checksum mismatch for artifact '{name}' v'{version}'. "
                f"Expected {trusted_checksum}, but got {on_disk_checksum}."
            )

        self._log_best_effort(
            "debug", f"Deserializing artifact from {artifact_path}..."
        )
        try:
            # Load based on file extension (restrict to known safe types)
            file_ext = artifact_path.suffix.lower()

            if file_ext == ".joblib":
                # See helios.utils.native_runtime for the FAISS/LightGBM
                # libomp history and why deserialization needs its own guard.
                guard_lightgbm_deserialization_after_faiss()
                return joblib.load(artifact_path)
            elif file_ext == ".npy":
                return np.load(artifact_path)
            elif file_ext == ".parquet":
                return pd.read_parquet(artifact_path)
            elif file_ext == ".bin":
                # FAISS index file
                faiss_module = self._get_faiss_module()
                if faiss_module is None:
                    raise ModelLoaderError(
                        "FAISS runtime support is not installed, but a .bin artifact was requested"
                    )
                return faiss_module.read_index(str(artifact_path))
            elif file_ext == ".json":
                with open(artifact_path, "r", encoding="utf-8") as f:
                    payload = json.load(f)
                if self._is_xgboost_classifier_json(payload):
                    return self._load_xgboost_classifier_model(artifact_path)
                return payload
            elif file_ext == ".csv":
                return pd.read_csv(artifact_path)
            else:
                raise ModelLoaderError(f"Unsupported file format: {file_ext}")
        except Exception as e:
            # Log full traceback to aid debugging while preserving module-level error type
            self._log_best_effort(
                "exception", f"Failed to deserialize artifact {artifact_path}"
            )
            raise ModelLoaderError(
                f"Failed to deserialize artifact {artifact_path}"
            ) from e

    def _get_registry_record(self, name: str, version: str) -> Dict[str, Any]:
        """Queries the database for the trusted artifact record."""
        query = "SELECT file_path, file_checksum_sha256 FROM model_registry WHERE artifact_name = %s AND artifact_version = %s;"
        try:
            result = self.prediction_dal._execute_query(
                query, params=(name, version), fetch="one"
            )
            if result is None:
                raise ModelNotFoundError(
                    f"Artifact '{name}' with version '{version}' not found in model_registry."
                )
            return dict(result)
        except QueryError as e:
            self._log_best_effort(
                "error",
                f"Database query failed for artifact '{name}' v'{version}': {e}",
            )
            raise ModelLoaderError(
                "Could not retrieve artifact record from database."
            ) from e

    @staticmethod
    def _calculate_sha256(file_path: Path) -> str:
        """Calculates the SHA-256 checksum of a file."""
        sha256_hash = hashlib.sha256()
        with open(file_path, "rb") as f:
            for byte_block in iter(lambda: f.read(4096), b""):
                sha256_hash.update(byte_block)
        return sha256_hash.hexdigest()

    @staticmethod
    def _is_xgboost_classifier_json(payload: object) -> bool:
        """Return whether one parsed JSON payload looks like an XGBoost model."""

        if not isinstance(payload, dict):
            return False
        learner = payload.get("learner")
        version = payload.get("version")
        return isinstance(learner, dict) and isinstance(version, list)

    @staticmethod
    def _load_xgboost_classifier_model(artifact_path: Path) -> Any:
        """Load an XGBoost JSON artifact via the sklearn-compatible API."""

        try:
            import xgboost as xgb
        except Exception as exc:
            raise ModelLoaderError(
                "XGBoost runtime support is not installed, but an XGBoost JSON artifact was requested"
            ) from exc

        model = xgb.XGBClassifier()
        model.load_model(str(artifact_path))
        return model
