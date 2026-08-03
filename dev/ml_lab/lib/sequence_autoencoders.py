"""Masked sequence autoencoder training for NN-A representation lanes."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Sequence

import numpy as np
from numpy.typing import NDArray
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field
import torch
from torch import nn
from torch.utils.data import DataLoader, Subset, TensorDataset

from dev.ml_lab.lib.artifacts import write_manifest
from dev.ml_lab.lib.bootstrap_common import (
    build_producer_manifest,
    ensure_path_absent,
    utc_now_iso,
    write_json_file,
    write_parquet_dataframe,
)
from dev.ml_lab.lib.manifests import (
    FeatureFrameManifest,
    ProducerCodeManifest,
    RunArtifactRef,
    RunManifest,
    UpstreamArtifactRef,
)
from dev.ml_lab.lib.paths import (
    ML_LAB_ROOT,
    REPO_ROOT,
    SCRIPTS_ROOT,
    feature_frame_data_path,
    feature_frame_manifest_path,
    feature_frame_path,
    repo_relative_path,
    repo_root_for_ml_lab_root,
    run_manifest_path,
)
from dev.ml_lab.lib.sequence_tensors import (
    SequenceTensorManifest,
    sequence_tensor_run_root,
)


class SequenceEncoderTrainingError(ValueError):
    """Raised when an NN-A encoder run cannot complete."""


class SequencePreprocessingState(BaseModel):
    """Feature scaling state fitted from observed training tensor values."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    feature_names: tuple[str, ...]
    feature_medians: tuple[float, ...]
    feature_scales: tuple[float, ...]
    observed_value_counts: tuple[int, ...]
    imputation_policy: Literal["scaled_missing_to_zero_with_observed_mask"] = (
        "scaled_missing_to_zero_with_observed_mask"
    )
    scaling_policy: Literal["observed_train_median_iqr"] = "observed_train_median_iqr"


class SequenceEncoderConfig(BaseModel):
    """Training and architecture configuration for one NN-A encoder run."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    model_family: Literal["masked_window_gru_autoencoder_v1"] = (
        "masked_window_gru_autoencoder_v1"
    )
    embedding_dim: int = Field(default=32, ge=2)
    hidden_dim: int = Field(default=64, ge=4)
    epochs: int = Field(default=20, ge=1)
    batch_size: int = Field(default=256, ge=1)
    learning_rate: float = Field(default=1e-3, gt=0)
    mask_probability: float = Field(default=0.25, gt=0, lt=1)
    validation_fraction: float = Field(default=0.2, ge=0, lt=0.9)
    seed: int = Field(default=42, ge=0)
    device: str = "cpu"


class SequenceTensorInputRef(BaseModel):
    """Manifest-backed reference to one consumed sequence tensor."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tensor_run_id: str
    dataset_id: str
    export_id: str
    representation_id: str
    artifact_fingerprint: str
    manifest_path: str
    tensor_shape: tuple[int, int, int]


class SequenceEmbeddingOutputRef(BaseModel):
    """Reference to one emitted NN-A embedding sidecar frame."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tensor_run_id: str
    dataset_id: str
    export_id: str
    row_count: int
    embedding_path: str
    summary_path: str
    feature_frame_id: str
    feature_frame_path: str
    feature_frame_manifest_path: str
    feature_frame_artifact_fingerprint: str
    payload_fingerprint: str


class SequenceEncoderManifest(BaseModel):
    """Manifest for one NN-A self-supervised encoder artifact."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["v1"] = "v1"
    artifact_kind: Literal["sequence_encoder"] = "sequence_encoder"
    artifact_fingerprint: str
    output_id: str
    train_tensor_ref: SequenceTensorInputRef
    score_tensor_refs: tuple[SequenceTensorInputRef, ...]
    embedding_outputs: tuple[SequenceEmbeddingOutputRef, ...]
    config: SequenceEncoderConfig
    preprocessing: SequencePreprocessingState
    train_history: tuple[dict[str, float], ...]
    final_metrics: dict[str, float]
    produced_at_utc: str
    model_path: str
    preprocessing_path: str
    history_path: str
    summary_path: str
    payload_file_fingerprints: dict[str, str]
    producer: ProducerCodeManifest
    producer_git_sha: str | None = None


@dataclass(frozen=True)
class SequenceTensorBundle:
    """In-memory strict T3 tensor artifact plus index metadata."""

    tensor_run_id: str
    manifest: SequenceTensorManifest
    manifest_path: Path
    X: NDArray[np.float32]
    feature_observed_mask: NDArray[np.bool_]
    window_observed_mask: NDArray[np.bool_]
    pool_index: pd.DataFrame
    feature_index_payload: dict[str, object]
    summary_payload: dict[str, object]


@dataclass(frozen=True)
class SequenceEncoderTrainingResult:
    """Paths and manifest returned by one NN-A training run."""

    manifest: SequenceEncoderManifest
    output_root: Path


class MaskedWindowGRUAutoencoder(nn.Module):
    """Small GRU encoder with a fixed-length latent reconstruction decoder."""

    def __init__(
        self,
        *,
        feature_count: int,
        window_count: int,
        hidden_dim: int,
        embedding_dim: int,
    ) -> None:
        """Create the masked-window autoencoder.

        Args:
            feature_count: Number of raw tensor features to reconstruct.
            window_count: Number of time windows in each sequence.
            hidden_dim: Hidden width for the GRU and decoder.
            embedding_dim: Latent embedding width.
        """

        super().__init__()
        self.feature_count = feature_count
        self.window_count = window_count
        self.hidden_dim = hidden_dim
        self.embedding_dim = embedding_dim
        self.encoder = nn.GRU(
            input_size=feature_count * 2,
            hidden_size=hidden_dim,
            batch_first=True,
        )
        self.to_embedding = nn.Linear(hidden_dim, embedding_dim)
        self.embedding_to_hidden = nn.Linear(embedding_dim, hidden_dim)
        self.position_embedding = nn.Parameter(torch.zeros(window_count, hidden_dim))
        self.decoder = nn.Sequential(
            nn.Linear(hidden_dim, hidden_dim),
            nn.GELU(),
            nn.Linear(hidden_dim, feature_count),
        )

    def encode(self, inputs: torch.Tensor) -> torch.Tensor:
        """Return latent embeddings for one batch of masked sequence inputs."""

        _, hidden = self.encoder(inputs)
        return self.to_embedding(hidden[-1])

    def forward(self, inputs: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
        """Return reconstructed values and latent embeddings."""

        embedding = self.encode(inputs)
        context = self.embedding_to_hidden(embedding).unsqueeze(1)
        repeated_context = context.expand(-1, self.window_count, -1)
        decoded = self.decoder(repeated_context + self.position_embedding.unsqueeze(0))
        return decoded, embedding


def sequence_encoder_run_root(
    output_id: str, *, ml_lab_root: Path = ML_LAB_ROOT
) -> Path:
    """Return the canonical run output directory for one NN-A encoder."""

    return ml_lab_root / "runs" / output_id / "sequence_encoder"


def _run_root(output_id: str, *, ml_lab_root: Path = ML_LAB_ROOT) -> Path:
    """Return the canonical run root for one NN-A encoder output."""

    return ml_lab_root / "runs" / output_id


def _repo_root_for_path_resolution(ml_lab_root: Path) -> Path:
    """Infer the repo root to resolve repo-relative manifest paths."""

    return repo_root_for_ml_lab_root(ml_lab_root)


def _resolve_manifest_payload_path(path_value: str, *, ml_lab_root: Path) -> Path:
    """Resolve an absolute or repo-relative path stored in a manifest."""

    path = Path(path_value)
    if path.is_absolute():
        return path
    return _repo_root_for_path_resolution(ml_lab_root) / path


def _read_json_object(path: Path) -> dict[str, object]:
    """Read one JSON object from disk."""

    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise SequenceEncoderTrainingError(f"{path}: expected JSON object")
    return payload


def _verified_payload_paths(
    manifest: SequenceTensorManifest,
    *,
    ml_lab_root: Path,
) -> dict[str, Path]:
    """Resolve and verify payload files declared by a sequence tensor manifest."""

    paths = {
        "tensor_npz": _resolve_manifest_payload_path(
            manifest.tensor_path,
            ml_lab_root=ml_lab_root,
        ),
        "pool_index_parquet": _resolve_manifest_payload_path(
            manifest.pool_index_path,
            ml_lab_root=ml_lab_root,
        ),
        "feature_index_json": _resolve_manifest_payload_path(
            manifest.feature_index_path,
            ml_lab_root=ml_lab_root,
        ),
        "summary_json": _resolve_manifest_payload_path(
            manifest.summary_path,
            ml_lab_root=ml_lab_root,
        ),
    }
    for key, path in paths.items():
        expected = manifest.payload_file_fingerprints.get(key)
        if expected is None:
            raise SequenceEncoderTrainingError(
                f"{manifest.output_id}: tensor manifest missing payload fingerprint for {key}"
            )
        actual = _file_sha256(path)
        if actual != expected:
            raise SequenceEncoderTrainingError(
                f"{manifest.output_id}: payload fingerprint mismatch for {key}"
            )
    return paths


def _feature_contract_signature(
    feature_index_payload: dict[str, object],
) -> tuple[tuple[str, tuple[str, ...], str], ...]:
    """Return the train/score feature contract excluding per-run source counts."""

    raw_features = feature_index_payload.get("features")
    if not isinstance(raw_features, list):
        raise SequenceEncoderTrainingError("feature_index.json missing features list")
    signature: list[tuple[str, tuple[str, ...], str]] = []
    for raw_feature in raw_features:
        if not isinstance(raw_feature, dict):
            raise SequenceEncoderTrainingError(
                "feature_index.json feature entries must be objects"
            )
        name = raw_feature.get("name")
        source_columns = raw_feature.get("source_columns")
        transform = raw_feature.get("transform", "identity")
        if not isinstance(name, str) or not isinstance(source_columns, list):
            raise SequenceEncoderTrainingError(
                "feature_index.json feature entry missing name/source_columns"
            )
        if not all(isinstance(column, str) for column in source_columns):
            raise SequenceEncoderTrainingError(
                "feature_index.json source_columns must be strings"
            )
        if not isinstance(transform, str):
            raise SequenceEncoderTrainingError(
                "feature_index.json transform must be a string"
            )
        signature.append((name, tuple(source_columns), transform))
    return tuple(signature)


def load_sequence_tensor_bundle(
    tensor_run_id: str,
    *,
    ml_lab_root: Path = ML_LAB_ROOT,
) -> SequenceTensorBundle:
    """Load one strict T3 sequence tensor run artifact.

    Args:
        tensor_run_id: Run ID under `dev/ml_lab/runs`.
        ml_lab_root: ML-lab root override for tests.

    Returns:
        SequenceTensorBundle: Tensor arrays, masks, and pool index metadata.

    Raises:
        FileNotFoundError: If required payload files are missing.
        SequenceEncoderTrainingError: If shapes are inconsistent.
    """

    manifest_path = (
        sequence_tensor_run_root(
            tensor_run_id,
            ml_lab_root=ml_lab_root,
        )
        / "manifest.json"
    )
    manifest = SequenceTensorManifest.model_validate(_read_json_object(manifest_path))
    payload_paths = _verified_payload_paths(manifest, ml_lab_root=ml_lab_root)
    tensor_path = payload_paths["tensor_npz"]
    pool_index_path = payload_paths["pool_index_parquet"]
    feature_index_payload = _read_json_object(payload_paths["feature_index_json"])
    summary_payload = _read_json_object(payload_paths["summary_json"])

    with np.load(tensor_path) as payload:
        X = payload["X"].astype(np.float32)
        feature_mask = payload["feature_observed_mask"].astype(np.bool_)
        window_mask = payload["window_observed_mask"].astype(np.bool_)
    pool_index = pd.read_parquet(pool_index_path)

    expected_shape = manifest.tensor_shape
    if tuple(X.shape) != expected_shape:
        raise SequenceEncoderTrainingError(
            f"{tensor_run_id}: tensor payload shape {tuple(X.shape)} does not match "
            f"manifest shape {expected_shape}"
        )
    if feature_mask.shape != X.shape:
        raise SequenceEncoderTrainingError(
            f"{tensor_run_id}: feature_observed_mask shape mismatch"
        )
    if window_mask.shape != X.shape[:2]:
        raise SequenceEncoderTrainingError(
            f"{tensor_run_id}: window_observed_mask shape mismatch"
        )
    if len(pool_index) != X.shape[0]:
        raise SequenceEncoderTrainingError(
            f"{tensor_run_id}: pool_index row count does not match tensor rows"
        )
    if "pool_address" not in pool_index.columns:
        raise SequenceEncoderTrainingError(
            f"{tensor_run_id}: pool_index missing pool_address"
        )

    return SequenceTensorBundle(
        tensor_run_id=tensor_run_id,
        manifest=manifest,
        manifest_path=manifest_path,
        X=X,
        feature_observed_mask=feature_mask,
        window_observed_mask=window_mask,
        pool_index=pool_index,
        feature_index_payload=feature_index_payload,
        summary_payload=summary_payload,
    )


def fit_sequence_preprocessing_state(
    bundle: SequenceTensorBundle,
) -> SequencePreprocessingState:
    """Fit robust scaling from observed values in the training tensor only."""

    observed = bundle.feature_observed_mask & np.isfinite(bundle.X)
    medians: list[float] = []
    scales: list[float] = []
    counts: list[int] = []
    for feature_index, feature_name in enumerate(bundle.manifest.feature_names):
        values = bundle.X[:, :, feature_index][observed[:, :, feature_index]]
        counts.append(int(values.size))
        if values.size == 0:
            medians.append(0.0)
            scales.append(1.0)
            continue
        median = float(np.median(values))
        q75 = float(np.percentile(values, 75))
        q25 = float(np.percentile(values, 25))
        scale = q75 - q25
        if not np.isfinite(scale) or abs(scale) < 1e-6:
            scale = 1.0
        medians.append(median)
        scales.append(float(scale))
    return SequencePreprocessingState(
        feature_names=tuple(bundle.manifest.feature_names),
        feature_medians=tuple(medians),
        feature_scales=tuple(scales),
        observed_value_counts=tuple(counts),
    )


def transform_sequence_tensor(
    bundle: SequenceTensorBundle,
    preprocessing: SequencePreprocessingState,
) -> tuple[NDArray[np.float32], NDArray[np.float32]]:
    """Scale one tensor and emit float observed masks for the encoder.

    Missing values become zero only after robust scaling and only where the
    observed mask is false, so the model can distinguish zero from unavailable.
    """

    if tuple(bundle.manifest.feature_names) != preprocessing.feature_names:
        raise SequenceEncoderTrainingError(
            f"{bundle.tensor_run_id}: feature order differs from fitted preprocessing"
        )
    values = bundle.X.astype(np.float32, copy=True)
    observed = bundle.feature_observed_mask & np.isfinite(values)
    medians = np.asarray(preprocessing.feature_medians, dtype=np.float32).reshape(
        1,
        1,
        -1,
    )
    scales = np.asarray(preprocessing.feature_scales, dtype=np.float32).reshape(
        1,
        1,
        -1,
    )
    scaled = (values - medians) / scales
    scaled[~observed] = 0.0
    scaled = np.nan_to_num(scaled, nan=0.0, posinf=0.0, neginf=0.0)
    return scaled.astype(np.float32), observed.astype(np.float32)


def _make_model_input(
    values: torch.Tensor,
    input_observed_mask: torch.Tensor,
) -> torch.Tensor:
    """Concatenate scaled values and observed masks for the encoder."""

    masked_values = values.masked_fill(~input_observed_mask.bool(), 0.0)
    return torch.cat((masked_values, input_observed_mask), dim=-1)


def _sample_artificial_mask(
    observed_mask: torch.Tensor,
    *,
    mask_probability: float,
) -> torch.Tensor:
    """Sample random reconstruction targets from observed entries."""

    random_mask = torch.rand_like(observed_mask) < mask_probability
    artificial_mask = random_mask & observed_mask.bool()
    if artificial_mask.any():
        return artificial_mask
    return observed_mask.bool()


def _masked_mse(
    predictions: torch.Tensor,
    targets: torch.Tensor,
    loss_mask: torch.Tensor,
) -> torch.Tensor:
    """Return MSE over a boolean mask, with a safe fallback for empty masks."""

    mask = loss_mask.bool()
    if not mask.any():
        return torch.mean((predictions - targets) ** 2)
    return torch.mean((predictions[mask] - targets[mask]) ** 2)


def _resolve_device(device: str) -> torch.device:
    """Resolve a requested torch device."""

    if device != "auto":
        return torch.device(device)
    if torch.backends.mps.is_available():
        return torch.device("mps")
    if torch.cuda.is_available():
        return torch.device("cuda")
    return torch.device("cpu")


def _split_indices(
    *,
    row_count: int,
    validation_fraction: float,
    seed: int,
) -> tuple[list[int], list[int]]:
    """Return deterministic train/validation row indices."""

    if row_count <= 0:
        raise SequenceEncoderTrainingError("cannot train on an empty tensor")
    if row_count == 1 or validation_fraction == 0:
        return list(range(row_count)), []
    rng = np.random.default_rng(seed)
    indices = rng.permutation(row_count).tolist()
    validation_count = int(round(row_count * validation_fraction))
    validation_count = max(1, min(validation_count, row_count - 1))
    return indices[validation_count:], indices[:validation_count]


def _run_epoch(
    *,
    model: MaskedWindowGRUAutoencoder,
    loader: DataLoader[tuple[torch.Tensor, torch.Tensor]],
    optimizer: torch.optim.Optimizer | None,
    config: SequenceEncoderConfig,
    device: torch.device,
) -> float:
    """Run one train or validation epoch and return mean masked loss."""

    model.train(optimizer is not None)
    losses: list[float] = []
    for values, observed_mask in loader:
        values = values.to(device)
        observed_mask = observed_mask.to(device)
        artificial_mask = _sample_artificial_mask(
            observed_mask,
            mask_probability=config.mask_probability,
        )
        input_observed_mask = observed_mask.masked_fill(artificial_mask, 0.0)
        model_input = _make_model_input(values, input_observed_mask)
        if optimizer is not None:
            optimizer.zero_grad(set_to_none=True)
        predictions, _ = model(model_input)
        loss = _masked_mse(predictions, values, artificial_mask)
        if optimizer is not None:
            loss.backward()
            optimizer.step()
        losses.append(float(loss.detach().cpu().item()))
    return float(np.mean(losses)) if losses else float("nan")


def _train_model(
    *,
    values: NDArray[np.float32],
    observed_mask: NDArray[np.float32],
    config: SequenceEncoderConfig,
) -> tuple[MaskedWindowGRUAutoencoder, list[dict[str, float]]]:
    """Train one masked-window sequence autoencoder."""

    torch.manual_seed(config.seed)
    np.random.seed(config.seed)
    device = _resolve_device(config.device)
    value_tensor = torch.from_numpy(values)
    observed_tensor = torch.from_numpy(observed_mask)
    dataset = TensorDataset(value_tensor, observed_tensor)
    train_indices, validation_indices = _split_indices(
        row_count=values.shape[0],
        validation_fraction=config.validation_fraction,
        seed=config.seed,
    )
    generator = torch.Generator()
    generator.manual_seed(config.seed)
    train_loader = DataLoader(
        Subset(dataset, train_indices),
        batch_size=config.batch_size,
        shuffle=True,
        generator=generator,
    )
    validation_loader = DataLoader(
        Subset(dataset, validation_indices),
        batch_size=config.batch_size,
        shuffle=False,
    )
    model = MaskedWindowGRUAutoencoder(
        feature_count=values.shape[2],
        window_count=values.shape[1],
        hidden_dim=config.hidden_dim,
        embedding_dim=config.embedding_dim,
    ).to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=config.learning_rate)
    history: list[dict[str, float]] = []
    for epoch in range(1, config.epochs + 1):
        train_loss = _run_epoch(
            model=model,
            loader=train_loader,
            optimizer=optimizer,
            config=config,
            device=device,
        )
        if validation_indices:
            with torch.no_grad():
                validation_loss = _run_epoch(
                    model=model,
                    loader=validation_loader,
                    optimizer=None,
                    config=config,
                    device=device,
                )
        else:
            validation_loss = float("nan")
        history.append(
            {
                "epoch": float(epoch),
                "train_masked_mse": train_loss,
                "validation_masked_mse": validation_loss,
            }
        )
    return model.cpu(), history


def _encode_bundle(
    *,
    model: MaskedWindowGRUAutoencoder,
    bundle: SequenceTensorBundle,
    preprocessing: SequencePreprocessingState,
    batch_size: int,
) -> tuple[NDArray[np.float32], NDArray[np.float32], NDArray[np.float32]]:
    """Encode one tensor bundle and return embeddings plus reconstructions."""

    values, observed_mask = transform_sequence_tensor(bundle, preprocessing)
    dataset = TensorDataset(torch.from_numpy(values), torch.from_numpy(observed_mask))
    loader = DataLoader(dataset, batch_size=batch_size, shuffle=False)
    embeddings: list[NDArray[np.float32]] = []
    predictions: list[NDArray[np.float32]] = []
    model.eval()
    with torch.no_grad():
        for batch_values, batch_observed_mask in loader:
            model_input = _make_model_input(batch_values, batch_observed_mask)
            batch_predictions, batch_embeddings = model(model_input)
            embeddings.append(batch_embeddings.numpy().astype(np.float32))
            predictions.append(batch_predictions.numpy().astype(np.float32))
    return (
        np.concatenate(embeddings, axis=0),
        np.concatenate(predictions, axis=0),
        values,
    )


def _row_reconstruction_metrics(
    *,
    predictions: NDArray[np.float32],
    values: NDArray[np.float32],
    observed_mask: NDArray[np.bool_],
) -> tuple[NDArray[np.float32], NDArray[np.float32]]:
    """Return per-row reconstruction MSE and MAE over observed entries."""

    observed = observed_mask & np.isfinite(values)
    error = predictions - values
    squared = np.where(observed, error**2, 0.0)
    absolute = np.where(observed, np.abs(error), 0.0)
    denominator = observed.reshape(observed.shape[0], -1).sum(axis=1)
    denominator = np.maximum(denominator, 1)
    mse = squared.reshape(squared.shape[0], -1).sum(axis=1) / denominator
    mae = absolute.reshape(absolute.shape[0], -1).sum(axis=1) / denominator
    return mse.astype(np.float32), mae.astype(np.float32)


def _embedding_frame(
    *,
    bundle: SequenceTensorBundle,
    embeddings: NDArray[np.float32],
    predictions: NDArray[np.float32],
    values: NDArray[np.float32],
) -> pd.DataFrame:
    """Build a one-row-per-pool NN-A embedding sidecar frame."""

    reconstruction_mse, reconstruction_mae = _row_reconstruction_metrics(
        predictions=predictions,
        values=values,
        observed_mask=bundle.feature_observed_mask,
    )
    observed_fraction = bundle.feature_observed_mask.reshape(
        bundle.feature_observed_mask.shape[0],
        -1,
    ).mean(axis=1)
    frame = pd.DataFrame(
        {
            "pool_address": bundle.pool_index["pool_address"].astype(str).to_numpy(),
            "tensor_row": (
                bundle.pool_index["tensor_row"].to_numpy()
                if "tensor_row" in bundle.pool_index.columns
                else np.arange(len(bundle.pool_index))
            ),
            "nn_a_reconstruction_mse": reconstruction_mse,
            "nn_a_reconstruction_mae": reconstruction_mae,
            "nn_a_observed_fraction": observed_fraction.astype(np.float32),
            "nn_a_window_observed_count": bundle.window_observed_mask.sum(
                axis=1,
            ).astype(np.int64),
        }
    )
    for index in range(embeddings.shape[1]):
        frame[f"nn_a_embed_{index:02d}"] = embeddings[:, index]
    return frame


def _file_sha256(path: Path) -> str:
    """Return the SHA256 fingerprint for one written artifact file."""

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _fingerprint_payload(payload: dict[str, object]) -> str:
    """Return a stable SHA256 fingerprint for one JSON-like payload."""

    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _write_encoder_manifest(path: Path, manifest: SequenceEncoderManifest) -> None:
    """Write one NN-A custom manifest as deterministic JSON."""

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            manifest.model_dump(mode="json", exclude_none=True),
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )


def _tensor_ref(
    bundle: SequenceTensorBundle, *, ml_lab_root: Path
) -> SequenceTensorInputRef:
    """Build a manifest ref for a consumed sequence tensor."""

    return SequenceTensorInputRef(
        tensor_run_id=bundle.tensor_run_id,
        dataset_id=bundle.manifest.dataset_id,
        export_id=bundle.manifest.export_id,
        representation_id=bundle.manifest.representation_id,
        artifact_fingerprint=bundle.manifest.artifact_fingerprint,
        manifest_path=repo_relative_path(
            bundle.manifest_path,
            repo_root=_repo_root_for_path_resolution(ml_lab_root),
        ),
        tensor_shape=bundle.manifest.tensor_shape,
    )


def _require_compatible_score_tensor(
    *,
    train_bundle: SequenceTensorBundle,
    score_bundle: SequenceTensorBundle,
) -> None:
    """Fail closed when a score tensor does not share the train tensor contract."""

    if score_bundle.manifest.feature_names != train_bundle.manifest.feature_names:
        raise SequenceEncoderTrainingError(
            f"{score_bundle.tensor_run_id}: feature order differs from train tensor"
        )
    if score_bundle.X.shape[1:] != train_bundle.X.shape[1:]:
        raise SequenceEncoderTrainingError(
            f"{score_bundle.tensor_run_id}: tensor shape {score_bundle.X.shape[1:]} "
            f"differs from train tensor shape {train_bundle.X.shape[1:]}"
        )
    if score_bundle.manifest.cutoff_minutes != train_bundle.manifest.cutoff_minutes:
        raise SequenceEncoderTrainingError(
            f"{score_bundle.tensor_run_id}: cutoff_minutes differs from train tensor"
        )
    if score_bundle.manifest.expected_windows != train_bundle.manifest.expected_windows:
        raise SequenceEncoderTrainingError(
            f"{score_bundle.tensor_run_id}: expected_windows differs from train tensor"
        )
    if (
        score_bundle.manifest.allow_incomplete_windows
        != train_bundle.manifest.allow_incomplete_windows
    ):
        raise SequenceEncoderTrainingError(
            f"{score_bundle.tensor_run_id}: allow_incomplete_windows differs from train tensor"
        )
    if (
        score_bundle.manifest.representation_id
        != train_bundle.manifest.representation_id
    ):
        raise SequenceEncoderTrainingError(
            f"{score_bundle.tensor_run_id}: representation_id differs from train tensor"
        )
    if _feature_contract_signature(
        score_bundle.feature_index_payload
    ) != _feature_contract_signature(train_bundle.feature_index_payload):
        raise SequenceEncoderTrainingError(
            f"{score_bundle.tensor_run_id}: feature source/transform contract differs from train tensor"
        )
    train_build_parameters = train_bundle.summary_payload.get(
        "representation_build_parameters",
    )
    score_build_parameters = score_bundle.summary_payload.get(
        "representation_build_parameters",
    )
    train_cadence = (
        train_build_parameters.get("cadence_seconds")
        if isinstance(train_build_parameters, dict)
        else None
    )
    score_cadence = (
        score_build_parameters.get("cadence_seconds")
        if isinstance(score_build_parameters, dict)
        else None
    )
    if train_cadence != score_cadence:
        raise SequenceEncoderTrainingError(
            f"{score_bundle.tensor_run_id}: representation cadence differs from train tensor"
        )


def _feature_frame_id(*, output_id: str, tensor_run_id: str) -> str:
    """Return a canonical feature-frame ID for one NN-A embedding output."""

    return f"{output_id}__{tensor_run_id}_feature_frame"


def _embedding_feature_columns(frame: pd.DataFrame) -> tuple[str, ...]:
    """Return NN-A feature columns excluding join and row metadata."""

    return tuple(
        column
        for column in frame.columns
        if column.startswith("nn_a_embed_") or column.startswith("nn_a_reconstruction_")
    ) + ("nn_a_observed_fraction", "nn_a_window_observed_count")


def _write_embedding_feature_frame(
    *,
    output_id: str,
    frame: pd.DataFrame,
    score_bundle: SequenceTensorBundle,
    producer: ProducerCodeManifest,
    producer_git_sha: str | None,
    ml_lab_root: Path,
    embedding_payload_fingerprint: str,
) -> tuple[str, Path, Path, str]:
    """Write a canonical feature-frame artifact for one embedding output."""

    feature_frame_id = _feature_frame_id(
        output_id=output_id,
        tensor_run_id=score_bundle.tensor_run_id,
    )
    frame_root = feature_frame_path(
        score_bundle.manifest.dataset_id,
        feature_frame_id,
        ml_lab_root=ml_lab_root,
    )
    ensure_path_absent(frame_root)
    feature_columns = _embedding_feature_columns(frame)
    feature_frame = frame.copy()
    if "split" not in feature_frame.columns:
        insert_at = 1 if "pool_address" in feature_frame.columns else 0
        feature_frame.insert(insert_at, "split", "score")
    feature_frame.insert(0, "feature_frame_id", feature_frame_id)
    feature_frame.insert(1, "dataset_id", score_bundle.manifest.dataset_id)
    feature_frame.insert(2, "export_id", score_bundle.manifest.export_id)
    feature_frame.insert(3, "split_id", "nn_a_unsplit_score")
    data_path = feature_frame_data_path(
        score_bundle.manifest.dataset_id,
        feature_frame_id,
        ml_lab_root=ml_lab_root,
    )
    write_parquet_dataframe(feature_frame, data_path)
    feature_artifact_fingerprint = _fingerprint_payload(
        {
            "feature_frame_id": feature_frame_id,
            "dataset_id": score_bundle.manifest.dataset_id,
            "export_id": score_bundle.manifest.export_id,
            "feature_columns": feature_columns,
            "row_count": len(feature_frame),
            "embedding_payload_fingerprint": embedding_payload_fingerprint,
            "sequence_tensor_fingerprint": score_bundle.manifest.artifact_fingerprint,
            "producer_code_fingerprint": producer.producer_code_fingerprint,
            "data_file_sha256": _file_sha256(data_path),
        }
    )
    manifest = FeatureFrameManifest(
        artifact_fingerprint=feature_artifact_fingerprint,
        producer=producer,
        producer_git_sha=producer_git_sha,
        dataset_id=score_bundle.manifest.dataset_id,
        export_id=score_bundle.manifest.export_id,
        upstream_artifacts=(
            UpstreamArtifactRef(
                artifact_kind="derived_representation",
                artifact_id=(
                    f"{score_bundle.manifest.dataset_id}:"
                    f"{score_bundle.manifest.export_id}:"
                    f"{score_bundle.tensor_run_id}:sequence_tensor"
                ),
                artifact_fingerprint=score_bundle.manifest.artifact_fingerprint,
            ),
        ),
        feature_frame_id=feature_frame_id,
        split_id="nn_a_unsplit_score",
        source_representation_ids=(score_bundle.manifest.representation_id,),
        feature_columns=feature_columns,
        source_column_descriptors=(
            f"nn_a_sequence_encoder_output:{output_id}:{score_bundle.tensor_run_id}",
        ),
        cutoff_minutes=score_bundle.manifest.cutoff_minutes,
        preprocessing_contract={
            "embedding_payload_fingerprint": embedding_payload_fingerprint,
            "mask_policy": "scaled_missing_to_zero_with_observed_mask",
            "source": "nn_a_masked_window_gru_autoencoder_v1",
        },
        columns_with_missing=None,
        fit_on_train_only=True,
        row_count=int(len(feature_frame)),
        column_count=len(feature_columns),
        produced_at_utc=utc_now_iso(),
    )
    manifest_path = feature_frame_manifest_path(
        score_bundle.manifest.dataset_id,
        feature_frame_id,
        ml_lab_root=ml_lab_root,
    )
    write_manifest(manifest, manifest_path)
    return feature_frame_id, data_path, manifest_path, feature_artifact_fingerprint


def train_sequence_encoder(
    *,
    train_tensor_run_id: str,
    output_id: str,
    score_tensor_run_ids: Sequence[str] = (),
    config: SequenceEncoderConfig = SequenceEncoderConfig(),
    ml_lab_root: Path = ML_LAB_ROOT,
) -> SequenceEncoderTrainingResult:
    """Train NN-A and export frozen embeddings for selected tensor artifacts.

    Args:
        train_tensor_run_id: Sequence tensor run used to fit preprocessing and model.
        output_id: Run output ID under `dev/ml_lab/runs`.
        score_tensor_run_ids: Optional tensor runs to encode. The train tensor is
            encoded when this sequence is empty.
        config: Model and training configuration.
        ml_lab_root: ML-lab root override for tests.

    Returns:
        SequenceEncoderTrainingResult: Written manifest and output root.

    Raises:
        FileExistsError: If the output path already exists.
        SequenceEncoderTrainingError: If tensor contracts are incompatible.
    """

    run_root = _run_root(output_id, ml_lab_root=ml_lab_root)
    output_root = sequence_encoder_run_root(output_id, ml_lab_root=ml_lab_root)
    ensure_path_absent(run_root)

    train_bundle = load_sequence_tensor_bundle(
        train_tensor_run_id,
        ml_lab_root=ml_lab_root,
    )
    score_run_ids = tuple(score_tensor_run_ids) or (train_tensor_run_id,)
    score_bundles = tuple(
        load_sequence_tensor_bundle(run_id, ml_lab_root=ml_lab_root)
        for run_id in score_run_ids
    )
    for score_bundle in score_bundles:
        _require_compatible_score_tensor(
            train_bundle=train_bundle,
            score_bundle=score_bundle,
        )

    preprocessing = fit_sequence_preprocessing_state(train_bundle)
    train_values, train_observed_mask = transform_sequence_tensor(
        train_bundle,
        preprocessing,
    )
    model, history = _train_model(
        values=train_values,
        observed_mask=train_observed_mask,
        config=config,
    )

    output_root.mkdir(parents=True, exist_ok=True)
    embeddings_root = output_root / "embeddings"
    embeddings_root.mkdir(parents=True, exist_ok=True)
    producer, producer_git_sha = build_producer_manifest(
        entrypoint_path=SCRIPTS_ROOT / "train_sequence_encoder.py",
        producer_module_paths=(
            Path(__file__),
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "sequence_tensors.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "bootstrap_common.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "paths.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "artifacts.py",
        ),
        repo_root=REPO_ROOT,
    )

    embedding_outputs: list[SequenceEmbeddingOutputRef] = []
    embedding_summary_payload: dict[str, object] = {}
    embedding_payload_paths: dict[str, Path] = {}
    feature_frame_artifact_refs: list[RunArtifactRef] = []
    for score_bundle in score_bundles:
        embeddings, predictions, transformed_values = _encode_bundle(
            model=model,
            bundle=score_bundle,
            preprocessing=preprocessing,
            batch_size=config.batch_size,
        )
        frame = _embedding_frame(
            bundle=score_bundle,
            embeddings=embeddings,
            predictions=predictions,
            values=transformed_values,
        )
        embedding_path = embeddings_root / f"{score_bundle.tensor_run_id}.parquet"
        write_parquet_dataframe(frame, embedding_path)
        summary_path = embeddings_root / f"{score_bundle.tensor_run_id}_summary.json"
        summary_payload: dict[str, object] = {
            "tensor_run_id": score_bundle.tensor_run_id,
            "dataset_id": score_bundle.manifest.dataset_id,
            "export_id": score_bundle.manifest.export_id,
            "row_count": len(frame),
            "embedding_dim": config.embedding_dim,
            "mean_reconstruction_mse": float(frame["nn_a_reconstruction_mse"].mean()),
            "median_reconstruction_mse": float(
                frame["nn_a_reconstruction_mse"].median()
            ),
            "mean_observed_fraction": float(frame["nn_a_observed_fraction"].mean()),
        }
        write_json_file(summary_path, summary_payload)
        embedding_fingerprint = _fingerprint_payload(
            {
                "summary": summary_payload,
                "embedding_file_sha256": _file_sha256(embedding_path),
            }
        )
        (
            feature_frame_id,
            feature_frame_payload_path,
            feature_frame_manifest_path_value,
            feature_frame_artifact_fingerprint,
        ) = _write_embedding_feature_frame(
            output_id=output_id,
            frame=frame,
            score_bundle=score_bundle,
            producer=producer,
            producer_git_sha=producer_git_sha,
            ml_lab_root=ml_lab_root,
            embedding_payload_fingerprint=embedding_fingerprint,
        )
        embedding_outputs.append(
            SequenceEmbeddingOutputRef(
                tensor_run_id=score_bundle.tensor_run_id,
                dataset_id=score_bundle.manifest.dataset_id,
                export_id=score_bundle.manifest.export_id,
                row_count=len(frame),
                embedding_path=repo_relative_path(
                    embedding_path,
                    repo_root=_repo_root_for_path_resolution(ml_lab_root),
                ),
                summary_path=repo_relative_path(
                    summary_path,
                    repo_root=_repo_root_for_path_resolution(ml_lab_root),
                ),
                feature_frame_id=feature_frame_id,
                feature_frame_path=repo_relative_path(
                    feature_frame_payload_path,
                    repo_root=_repo_root_for_path_resolution(ml_lab_root),
                ),
                feature_frame_manifest_path=repo_relative_path(
                    feature_frame_manifest_path_value,
                    repo_root=_repo_root_for_path_resolution(ml_lab_root),
                ),
                feature_frame_artifact_fingerprint=feature_frame_artifact_fingerprint,
                payload_fingerprint=embedding_fingerprint,
            )
        )
        feature_frame_artifact_refs.append(
            RunArtifactRef(
                artifact_kind="feature_frame",
                artifact_id=feature_frame_id,
                artifact_fingerprint=feature_frame_artifact_fingerprint,
                canonical_path=repo_relative_path(
                    feature_frame_manifest_path_value,
                    repo_root=_repo_root_for_path_resolution(ml_lab_root),
                ),
                materialization_status="built",
            )
        )
        embedding_summary_payload[score_bundle.tensor_run_id] = summary_payload
        embedding_payload_paths[f"embedding_{score_bundle.tensor_run_id}_parquet"] = (
            embedding_path
        )
        embedding_payload_paths[
            f"embedding_{score_bundle.tensor_run_id}_summary_json"
        ] = summary_path

    preprocessing_path = output_root / "preprocessing.json"
    write_json_file(preprocessing_path, preprocessing.model_dump(mode="json"))
    history_path = output_root / "history.json"
    write_json_file(history_path, {"history": history})
    summary_path = output_root / "summary.json"
    final_metrics: dict[str, float] = dict(history[-1]) if history else {}
    summary_payload = {
        "output_id": output_id,
        "train_tensor_run_id": train_tensor_run_id,
        "score_tensor_run_ids": list(score_run_ids),
        "config": config.model_dump(mode="json"),
        "train_tensor_shape": list(train_bundle.X.shape),
        "final_metrics": final_metrics,
        "embedding_outputs": embedding_summary_payload,
        "mask_policy": preprocessing.imputation_policy,
    }
    write_json_file(summary_path, summary_payload)

    model_path = output_root / "model.pt"
    torch.save(
        {
            "state_dict": model.state_dict(),
            "model_config": {
                "feature_count": train_bundle.X.shape[2],
                "window_count": train_bundle.X.shape[1],
                "hidden_dim": config.hidden_dim,
                "embedding_dim": config.embedding_dim,
            },
            "training_config": config.model_dump(mode="json"),
            "preprocessing": preprocessing.model_dump(mode="json"),
        },
        model_path,
    )
    payload_file_fingerprints = {
        "model_pt": _file_sha256(model_path),
        "preprocessing_json": _file_sha256(preprocessing_path),
        "history_json": _file_sha256(history_path),
        "summary_json": _file_sha256(summary_path),
        **{
            key: _file_sha256(path)
            for key, path in sorted(embedding_payload_paths.items())
        },
    }
    artifact_fingerprint = _fingerprint_payload(
        {
            "summary": summary_payload,
            "train_tensor_fingerprint": train_bundle.manifest.artifact_fingerprint,
            "score_tensor_fingerprints": [
                bundle.manifest.artifact_fingerprint for bundle in score_bundles
            ],
            "payload_file_fingerprints": payload_file_fingerprints,
            "producer_code_fingerprint": producer.producer_code_fingerprint,
        }
    )
    manifest = SequenceEncoderManifest(
        artifact_fingerprint=artifact_fingerprint,
        output_id=output_id,
        train_tensor_ref=_tensor_ref(train_bundle, ml_lab_root=ml_lab_root),
        score_tensor_refs=tuple(
            _tensor_ref(bundle, ml_lab_root=ml_lab_root) for bundle in score_bundles
        ),
        embedding_outputs=tuple(embedding_outputs),
        config=config,
        preprocessing=preprocessing,
        train_history=tuple(history),
        final_metrics=final_metrics,
        produced_at_utc=utc_now_iso(),
        model_path=repo_relative_path(
            model_path,
            repo_root=_repo_root_for_path_resolution(ml_lab_root),
        ),
        preprocessing_path=repo_relative_path(
            preprocessing_path,
            repo_root=_repo_root_for_path_resolution(ml_lab_root),
        ),
        history_path=repo_relative_path(
            history_path,
            repo_root=_repo_root_for_path_resolution(ml_lab_root),
        ),
        summary_path=repo_relative_path(
            summary_path,
            repo_root=_repo_root_for_path_resolution(ml_lab_root),
        ),
        payload_file_fingerprints=payload_file_fingerprints,
        producer=producer,
        producer_git_sha=producer_git_sha,
    )
    _write_encoder_manifest(output_root / "manifest.json", manifest)
    run_manifest = RunManifest(
        artifact_fingerprint=artifact_fingerprint,
        producer=producer,
        producer_git_sha=producer_git_sha,
        run_id=output_id,
        dataset_id=train_bundle.manifest.dataset_id,
        export_id=train_bundle.manifest.export_id,
        pipeline_id="sequence_encoder_training_v1",
        source_spec_paths=tuple(),
        consumed_artifacts=(
            RunArtifactRef(
                artifact_kind="derived_representation",
                artifact_id=(
                    f"{train_bundle.manifest.dataset_id}:"
                    f"{train_bundle.manifest.export_id}:"
                    f"{train_bundle.tensor_run_id}:sequence_tensor"
                ),
                artifact_fingerprint=train_bundle.manifest.artifact_fingerprint,
                canonical_path=repo_relative_path(
                    train_bundle.manifest_path,
                    repo_root=_repo_root_for_path_resolution(ml_lab_root),
                ),
                materialization_status="reused",
            ),
            *(
                RunArtifactRef(
                    artifact_kind="derived_representation",
                    artifact_id=(
                        f"{bundle.manifest.dataset_id}:"
                        f"{bundle.manifest.export_id}:"
                        f"{bundle.tensor_run_id}:sequence_tensor"
                    ),
                    artifact_fingerprint=bundle.manifest.artifact_fingerprint,
                    canonical_path=repo_relative_path(
                        bundle.manifest_path,
                        repo_root=_repo_root_for_path_resolution(ml_lab_root),
                    ),
                    materialization_status="reused",
                )
                for bundle in score_bundles
                if bundle.tensor_run_id != train_bundle.tensor_run_id
            ),
        ),
        produced_artifacts=(
            RunArtifactRef(
                artifact_kind="derived_representation",
                artifact_id=f"{output_id}:sequence_encoder",
                artifact_fingerprint=artifact_fingerprint,
                canonical_path=repo_relative_path(
                    output_root / "manifest.json",
                    repo_root=_repo_root_for_path_resolution(ml_lab_root),
                ),
                materialization_status="built",
            ),
            *feature_frame_artifact_refs,
        ),
        started_at_utc=None,
        completed_at_utc=manifest.produced_at_utc,
    )
    write_manifest(
        run_manifest,
        run_manifest_path(output_id, ml_lab_root=ml_lab_root),
    )
    return SequenceEncoderTrainingResult(manifest=manifest, output_root=output_root)
