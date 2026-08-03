"""Tiny supervised sequence policy models for NN-B/NN-C lanes."""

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
from dev.ml_lab.lib.sequence_autoencoders import (
    SequencePreprocessingState,
    SequenceTensorBundle,
    load_sequence_tensor_bundle,
    transform_sequence_tensor,
)


class SequencePolicyTrainingError(ValueError):
    """Raised when an NN-B policy model run cannot complete."""


HeadName = Literal["broad", "desirable"]
HEAD_NAMES: tuple[HeadName, ...] = ("broad", "desirable")


def _safe_softmax(inputs: torch.Tensor, *, dim: int) -> torch.Tensor:
    """Return softmax via basic ops to avoid the FAISS/Torch fused crash path."""

    shifted = inputs - inputs.amax(dim=dim, keepdim=True)
    exp_values = torch.exp(shifted)
    return exp_values / torch.clamp(exp_values.sum(dim=dim, keepdim=True), min=1e-12)


class SequencePolicyConfig(BaseModel):
    """Training and architecture configuration for one NN-B run."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    model_family: Literal[
        "tiny_tcn_policy_v1",
        "tiny_transformer_policy_v1",
    ] = "tiny_tcn_policy_v1"
    embedding_dim: int = Field(default=32, ge=2)
    channels: int = Field(default=32, ge=4)
    block_count: int = Field(default=3, ge=1, le=6)
    kernel_size: int = Field(default=3, ge=1)
    attention_heads: int = Field(default=2, ge=1, le=8)
    dropout: float = Field(default=0.2, ge=0, lt=1)
    epochs: int = Field(default=20, ge=1)
    batch_size: int = Field(default=256, ge=1)
    learning_rate: float = Field(default=1e-3, gt=0)
    validation_fraction: float = Field(default=0.0, ge=0, lt=0.9)
    seed: int = Field(default=42, ge=0)
    device: str = "cpu"


class SequencePolicyInputRef(BaseModel):
    """Manifest-backed reference to one consumed tensor or label surface."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    ref_id: str
    ref_kind: str
    path: str
    artifact_fingerprint: str | None = None
    row_count: int | None = Field(default=None, ge=0)


class SequencePolicyOutputRef(BaseModel):
    """Reference to one emitted sequence-policy score feature frame."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tensor_run_id: str
    dataset_id: str
    export_id: str
    row_count: int
    score_path: str
    summary_path: str
    feature_frame_id: str
    feature_frame_path: str
    feature_frame_manifest_path: str
    feature_frame_artifact_fingerprint: str
    payload_fingerprint: str


class SequencePolicyManifest(BaseModel):
    """Run-local manifest for one supervised temporal policy model."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["v1"] = "v1"
    artifact_kind: Literal["sequence_policy_model"] = "sequence_policy_model"
    artifact_fingerprint: str
    output_id: str
    score_prefix: str = "nn_b"
    train_tensor_refs: tuple[SequencePolicyInputRef, ...]
    score_tensor_refs: tuple[SequencePolicyInputRef, ...]
    train_label_surface_ref: SequencePolicyInputRef
    eval_label_surface_refs: tuple[SequencePolicyInputRef, ...]
    score_outputs: tuple[SequencePolicyOutputRef, ...]
    config: SequencePolicyConfig
    preprocessing: SequencePreprocessingState
    train_history: tuple[dict[str, float], ...]
    label_counts: dict[str, dict[str, int]]
    eval_metrics: dict[str, dict[str, float | int | None]]
    topk_tables: dict[str, list[dict[str, int | float | str]]]
    produced_at_utc: str
    model_path: str
    preprocessing_path: str
    history_path: str
    summary_path: str
    payload_file_fingerprints: dict[str, str]
    producer: ProducerCodeManifest
    producer_git_sha: str | None = None


@dataclass(frozen=True)
class TrainingArrays:
    """Prepared supervised sequence-policy training arrays."""

    values: NDArray[np.float32]
    observed_mask: NDArray[np.float32]
    labels: NDArray[np.float32]
    label_mask: NDArray[np.float32]
    pool_addresses: tuple[str, ...]


@dataclass(frozen=True)
class SequencePolicyTrainingResult:
    """Paths and manifest returned by one sequence-policy training run."""

    manifest: SequencePolicyManifest
    output_root: Path


class TemporalWindowProjection(nn.Module):
    """Shared temporal-window projection without native Conv1d kernels."""

    def __init__(
        self,
        *,
        channels_in: int,
        channels_out: int,
        kernel_size: int,
        dilation: int,
    ) -> None:
        """Create a temporal projection over fixed-width local windows."""

        super().__init__()
        self.kernel_size = kernel_size
        self.dilation = dilation
        self.projection = nn.Linear(channels_in * kernel_size, channels_out)

    def forward(self, inputs: torch.Tensor) -> torch.Tensor:
        """Apply a shared temporal-window projection to `[batch, time, channels]`."""

        time_steps = inputs.shape[1]
        total_padding = self.dilation * (self.kernel_size - 1)
        left_padding = total_padding // 2
        right_padding = total_padding - left_padding
        padded = torch.nn.functional.pad(inputs, (0, 0, left_padding, right_padding))
        windows = [
            padded[:, offset * self.dilation : offset * self.dilation + time_steps, :]
            for offset in range(self.kernel_size)
        ]
        return self.projection(torch.cat(windows, dim=-1))


class ResidualTCNBlock(nn.Module):
    """One small residual dilated temporal block without native normalization."""

    def __init__(
        self,
        *,
        channels: int,
        kernel_size: int,
        dilation: int,
        dropout: float,
    ) -> None:
        """Create a residual temporal block."""

        super().__init__()
        self.net = nn.Sequential(
            TemporalWindowProjection(
                channels_in=channels,
                channels_out=channels,
                kernel_size=kernel_size,
                dilation=dilation,
            ),
            nn.GELU(),
            nn.Dropout(dropout),
            nn.Linear(channels, channels),
            nn.GELU(),
        )

    def forward(self, inputs: torch.Tensor) -> torch.Tensor:
        """Return residual block activations."""

        output = self.net(inputs)
        return inputs + output


class TinyTCNPolicyModel(nn.Module):
    """Tiny TCN with broad and desirable binary heads."""

    def __init__(
        self,
        *,
        feature_count: int,
        channels: int,
        block_count: int,
        kernel_size: int,
        dropout: float,
        embedding_dim: int,
    ) -> None:
        """Create the supervised temporal motif detector."""

        super().__init__()
        self.feature_count = feature_count
        self.embedding_dim = embedding_dim
        self.input_projection = nn.Linear(feature_count * 2, channels)
        blocks: list[nn.Module] = []
        for block_index in range(block_count):
            blocks.append(
                ResidualTCNBlock(
                    channels=channels,
                    kernel_size=kernel_size,
                    dilation=2**block_index,
                    dropout=dropout,
                )
            )
        self.blocks = nn.Sequential(*blocks)
        self.to_embedding = nn.Sequential(
            nn.Linear(channels * 2, embedding_dim),
            nn.GELU(),
        )
        self.broad_head = nn.Linear(embedding_dim, 1)
        self.desirable_head = nn.Linear(embedding_dim, 1)

    def forward(
        self, values: torch.Tensor, observed_mask: torch.Tensor
    ) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor | None]:
        """Return logits `[broad, desirable]`, embeddings, and diagnostics."""

        model_input = torch.cat((values, observed_mask), dim=-1)
        activations = self.blocks(self.input_projection(model_input))
        mean_pool = activations.mean(dim=1)
        max_pool = activations.amax(dim=1)
        embedding = self.to_embedding(torch.cat((mean_pool, max_pool), dim=-1))
        logits = torch.cat(
            (
                self.broad_head(embedding),
                self.desirable_head(embedding),
            ),
            dim=1,
        )
        return logits, embedding, None


class TinySelfAttentionBlock(nn.Module):
    """One tiny attention block without LayerNorm or fused attention kernels."""

    def __init__(
        self,
        *,
        channels: int,
        attention_heads: int,
        dropout: float,
    ) -> None:
        """Create one residual self-attention block."""

        super().__init__()
        if channels % attention_heads != 0:
            raise SequencePolicyTrainingError(
                "channels must be divisible by attention_heads for transformer policy"
            )
        self.channels = channels
        self.attention_heads = attention_heads
        self.head_dim = channels // attention_heads
        self.qkv = nn.Linear(channels, channels * 3)
        self.attention_out = nn.Linear(channels, channels)
        self.dropout = nn.Dropout(dropout)
        self.feed_forward = nn.Sequential(
            nn.Linear(channels, channels * 2),
            nn.GELU(),
            nn.Dropout(dropout),
            nn.Linear(channels * 2, channels),
            nn.GELU(),
        )

    def forward(self, inputs: torch.Tensor) -> torch.Tensor:
        """Return residual attention activations for `[batch, time, channels]`."""

        batch_size, time_steps, _ = inputs.shape
        qkv = self.qkv(inputs).reshape(
            batch_size,
            time_steps,
            3,
            self.attention_heads,
            self.head_dim,
        )
        query = qkv[:, :, 0].transpose(1, 2)
        key = qkv[:, :, 1].transpose(1, 2)
        value = qkv[:, :, 2].transpose(1, 2)
        scores = (
            torch.matmul(query, key.transpose(-2, -1)) / float(self.head_dim) ** 0.5
        )
        attention = _safe_softmax(scores, dim=-1)
        context = torch.matmul(self.dropout(attention), value)
        context = context.transpose(1, 2).reshape(batch_size, time_steps, self.channels)
        attended = inputs + self.dropout(self.attention_out(context))
        return attended + self.feed_forward(attended)


class TinyTransformerPolicyModel(nn.Module):
    """Tiny time-series Transformer-style model with broad/desirable heads."""

    def __init__(
        self,
        *,
        feature_count: int,
        channels: int,
        block_count: int,
        attention_heads: int,
        dropout: float,
        embedding_dim: int,
        max_time_steps: int = 12,
    ) -> None:
        """Create the supervised cross-window attention detector."""

        super().__init__()
        self.feature_count = feature_count
        self.embedding_dim = embedding_dim
        self.max_time_steps = max_time_steps
        self.input_projection = nn.Linear(feature_count * 2, channels)
        self.position_embedding = nn.Parameter(torch.zeros(1, max_time_steps, channels))
        self.blocks = nn.ModuleList(
            [
                TinySelfAttentionBlock(
                    channels=channels,
                    attention_heads=attention_heads,
                    dropout=dropout,
                )
                for _ in range(block_count)
            ]
        )
        self.pool_logits = nn.Linear(channels, 1)
        self.to_embedding = nn.Sequential(
            nn.Linear(channels * 2, embedding_dim),
            nn.GELU(),
        )
        self.broad_head = nn.Linear(embedding_dim, 1)
        self.desirable_head = nn.Linear(embedding_dim, 1)

    def forward(
        self, values: torch.Tensor, observed_mask: torch.Tensor
    ) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor | None]:
        """Return logits, embeddings, and window-pooling attention weights."""

        model_input = torch.cat((values, observed_mask), dim=-1)
        time_steps = model_input.shape[1]
        if time_steps > self.max_time_steps:
            raise SequencePolicyTrainingError(
                f"transformer policy supports at most {self.max_time_steps} windows"
            )
        activations = self.input_projection(model_input)
        activations = activations + self.position_embedding[:, :time_steps, :]
        for block in self.blocks:
            activations = block(activations)
        pooling_logits = self.pool_logits(activations).squeeze(-1)
        pooling_weights = _safe_softmax(pooling_logits, dim=1)
        attention_pool = (activations * pooling_weights.unsqueeze(-1)).sum(dim=1)
        max_pool = activations.amax(dim=1)
        embedding = self.to_embedding(torch.cat((attention_pool, max_pool), dim=-1))
        logits = torch.cat(
            (
                self.broad_head(embedding),
                self.desirable_head(embedding),
            ),
            dim=1,
        )
        return logits, embedding, pooling_weights


def sequence_policy_run_root(
    output_id: str, *, ml_lab_root: Path = ML_LAB_ROOT
) -> Path:
    """Return the canonical run output directory for one sequence-policy run."""

    return ml_lab_root / "runs" / output_id / "sequence_policy_model"


def _run_root(output_id: str, *, ml_lab_root: Path = ML_LAB_ROOT) -> Path:
    """Return the canonical run root for one sequence-policy output."""

    return ml_lab_root / "runs" / output_id


def _model_prefix(config: SequencePolicyConfig) -> str:
    """Return the feature prefix for one model family."""

    if config.model_family == "tiny_transformer_policy_v1":
        return "nn_c"
    return "nn_b"


def _build_policy_model(
    *,
    feature_count: int,
    time_steps: int,
    config: SequencePolicyConfig,
) -> nn.Module:
    """Build the configured supervised temporal policy model."""

    if config.model_family == "tiny_transformer_policy_v1":
        return TinyTransformerPolicyModel(
            feature_count=feature_count,
            channels=config.channels,
            block_count=config.block_count,
            attention_heads=config.attention_heads,
            dropout=config.dropout,
            embedding_dim=config.embedding_dim,
            max_time_steps=time_steps,
        )
    return TinyTCNPolicyModel(
        feature_count=feature_count,
        channels=config.channels,
        block_count=config.block_count,
        kernel_size=config.kernel_size,
        dropout=config.dropout,
        embedding_dim=config.embedding_dim,
    )


def _repo_root_for_path_resolution(ml_lab_root: Path) -> Path:
    """Infer the repo root to resolve repo-relative paths."""

    return repo_root_for_ml_lab_root(ml_lab_root)


def _file_sha256(path: Path) -> str:
    """Return the SHA256 fingerprint for one file."""

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _fingerprint_payload(payload: dict[str, object]) -> str:
    """Return a stable SHA256 fingerprint for one JSON-like payload."""

    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _read_table(path: Path) -> pd.DataFrame:
    """Read a parquet or CSV table."""

    if path.suffix == ".parquet":
        return pd.read_parquet(path)
    if path.suffix == ".csv":
        return pd.read_csv(path)
    raise SequencePolicyTrainingError(f"unsupported table type: {path}")


def _write_policy_manifest(path: Path, manifest: SequencePolicyManifest) -> None:
    """Write one run-local NN-B manifest as deterministic JSON."""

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


def _tensor_input_ref(
    bundle: SequenceTensorBundle,
    *,
    ml_lab_root: Path,
) -> SequencePolicyInputRef:
    """Build an input ref for a consumed sequence tensor."""

    return SequencePolicyInputRef(
        ref_id=bundle.tensor_run_id,
        ref_kind="sequence_tensor",
        path=repo_relative_path(
            bundle.manifest_path,
            repo_root=_repo_root_for_path_resolution(ml_lab_root),
        ),
        artifact_fingerprint=bundle.manifest.artifact_fingerprint,
        row_count=bundle.X.shape[0],
    )


def _table_input_ref(path: Path, *, ref_kind: str) -> SequencePolicyInputRef:
    """Build an input ref for a label/evaluation table."""

    frame = _read_table(path)
    return SequencePolicyInputRef(
        ref_id=path.stem,
        ref_kind=ref_kind,
        path=path.as_posix(),
        artifact_fingerprint=_file_sha256(path),
        row_count=len(frame),
    )


def _require_compatible_tensor_contract(
    *,
    reference_bundle: SequenceTensorBundle,
    candidate_bundle: SequenceTensorBundle,
) -> None:
    """Fail closed when tensors cannot share one supervised policy model."""

    if (
        candidate_bundle.manifest.feature_names
        != reference_bundle.manifest.feature_names
    ):
        raise SequencePolicyTrainingError(
            f"{candidate_bundle.tensor_run_id}: feature order differs from reference tensor"
        )
    if candidate_bundle.X.shape[1:] != reference_bundle.X.shape[1:]:
        raise SequencePolicyTrainingError(
            f"{candidate_bundle.tensor_run_id}: tensor shape {candidate_bundle.X.shape[1:]} "
            f"differs from reference tensor shape {reference_bundle.X.shape[1:]}"
        )
    if (
        candidate_bundle.manifest.cutoff_minutes
        != reference_bundle.manifest.cutoff_minutes
    ):
        raise SequencePolicyTrainingError(
            f"{candidate_bundle.tensor_run_id}: cutoff_minutes differs from reference tensor"
        )
    if (
        candidate_bundle.manifest.expected_windows
        != reference_bundle.manifest.expected_windows
    ):
        raise SequencePolicyTrainingError(
            f"{candidate_bundle.tensor_run_id}: expected_windows differs from reference tensor"
        )
    if (
        candidate_bundle.manifest.allow_incomplete_windows
        != reference_bundle.manifest.allow_incomplete_windows
    ):
        raise SequencePolicyTrainingError(
            f"{candidate_bundle.tensor_run_id}: allow_incomplete_windows differs from reference tensor"
        )
    if (
        candidate_bundle.manifest.representation_id
        != reference_bundle.manifest.representation_id
    ):
        raise SequencePolicyTrainingError(
            f"{candidate_bundle.tensor_run_id}: representation_id differs from reference tensor"
        )


def _label_surface_by_pool(path: Path) -> pd.DataFrame:
    """Load a pool-grained training or evaluation label surface."""

    frame = _read_table(path)
    if "pool_address" not in frame.columns:
        raise SequencePolicyTrainingError(f"{path}: missing pool_address column")
    duplicated = frame["pool_address"].astype(str).duplicated()
    if bool(duplicated.any()):
        duplicate_count = int(duplicated.sum())
        raise SequencePolicyTrainingError(
            f"{path}: duplicate pool_address rows are not supported ({duplicate_count})"
        )
    return frame.assign(pool_address=frame["pool_address"].astype(str)).set_index(
        "pool_address",
        drop=False,
    )


def _train_label_row(row: pd.Series) -> tuple[list[float], list[float]]:
    """Return `[broad, desirable]` labels and masks from one train label row."""

    labels = [0.0, 0.0]
    masks = [0.0, 0.0]
    if bool(row.get("vanilla_t3_train", False)):
        labels[0] = float(row["vanilla_t3_target"])
        masks[0] = 1.0
    if bool(row.get("primary_binary_train", False)):
        labels[1] = float(row["primary_binary_target"])
        masks[1] = 1.0
    return labels, masks


def _realizable_t3_column(frame: pd.DataFrame) -> str | None:
    """Return the best available T3 realized-return column for broad eval."""

    for column in (
        "r_realizable_60s_at_3min",
        "target_r_realizable_60s_at_3min",
        "r3",
    ):
        if column in frame.columns:
            return column
    return None


def _eval_label_columns(
    frame: pd.DataFrame,
    *,
    prefix: str,
) -> tuple[pd.DataFrame, dict[str, int]]:
    """Return pool-address eval labels for heads available in one surface."""

    output = frame[["pool_address"]].copy()
    counts: dict[str, int] = {}
    if {"vanilla_t3_target", "vanilla_t3_train"}.issubset(frame.columns):
        broad_mask = frame["vanilla_t3_train"].fillna(False).astype(bool)
        output[f"{prefix}_broad_eval_known"] = broad_mask
        output[f"{prefix}_broad_target"] = frame["vanilla_t3_target"]
        counts["broad"] = int(broad_mask.sum())
    else:
        broad_return_column = _realizable_t3_column(frame)
        if broad_return_column is None or "label_state" not in frame.columns:
            broad_return_column = None
        if broad_return_column is not None:
            known = frame["label_state"].notna() & frame[broad_return_column].notna()
            output[f"{prefix}_broad_eval_known"] = known
            output[f"{prefix}_broad_target"] = (
                (frame["label_state"] == "organic")
                & (frame[broad_return_column] >= 2.0)
            ).astype(int)
            counts["broad"] = int(known.sum())

    if {"primary_binary_eval_known", "primary_binary_target"}.issubset(frame.columns):
        desirable_mask = frame["primary_binary_eval_known"].fillna(False).astype(bool)
        output[f"{prefix}_desirable_eval_known"] = desirable_mask
        output[f"{prefix}_desirable_target"] = frame["primary_binary_target"]
        counts["desirable"] = int(desirable_mask.sum())
    elif {"primary_binary_train", "primary_binary_target"}.issubset(frame.columns):
        desirable_mask = frame["primary_binary_train"].fillna(False).astype(bool)
        output[f"{prefix}_desirable_eval_known"] = desirable_mask
        output[f"{prefix}_desirable_target"] = frame["primary_binary_target"]
        counts["desirable"] = int(desirable_mask.sum())
    return output, counts


def fit_policy_preprocessing_state(
    *,
    bundles: Sequence[SequenceTensorBundle],
    label_surface: pd.DataFrame,
) -> SequencePreprocessingState:
    """Fit robust scaling from label-eligible training rows only."""

    if not bundles:
        raise SequencePolicyTrainingError("at least one train tensor is required")
    feature_names = bundles[0].manifest.feature_names
    values_by_feature: list[list[float]] = [[] for _ in feature_names]
    for bundle in bundles:
        _require_compatible_tensor_contract(
            reference_bundle=bundles[0],
            candidate_bundle=bundle,
        )
        pool_addresses = bundle.pool_index["pool_address"].astype(str).tolist()
        for row_index, pool_address in enumerate(pool_addresses):
            if pool_address not in label_surface.index:
                continue
            _, masks = _train_label_row(label_surface.loc[pool_address])
            if not any(mask > 0 for mask in masks):
                continue
            observed = bundle.feature_observed_mask[row_index] & np.isfinite(
                bundle.X[row_index]
            )
            for feature_index in range(len(feature_names)):
                feature_values = bundle.X[row_index, :, feature_index][
                    observed[:, feature_index]
                ]
                values_by_feature[feature_index].extend(
                    float(value) for value in feature_values.tolist()
                )
    medians: list[float] = []
    scales: list[float] = []
    counts: list[int] = []
    for values in values_by_feature:
        array = np.asarray(values, dtype=np.float32)
        counts.append(int(array.size))
        if array.size == 0:
            medians.append(0.0)
            scales.append(1.0)
            continue
        median = float(np.median(array))
        q75 = float(np.percentile(array, 75))
        q25 = float(np.percentile(array, 25))
        scale = q75 - q25
        if not np.isfinite(scale) or abs(scale) < 1e-6:
            scale = 1.0
        medians.append(median)
        scales.append(float(scale))
    return SequencePreprocessingState(
        feature_names=tuple(feature_names),
        feature_medians=tuple(medians),
        feature_scales=tuple(scales),
        observed_value_counts=tuple(counts),
    )


def _build_training_arrays(
    *,
    bundles: Sequence[SequenceTensorBundle],
    label_surface: pd.DataFrame,
    preprocessing: SequencePreprocessingState,
) -> TrainingArrays:
    """Build supervised train arrays from labeled pool rows."""

    values_parts: list[NDArray[np.float32]] = []
    mask_parts: list[NDArray[np.float32]] = []
    label_rows: list[list[float]] = []
    label_mask_rows: list[list[float]] = []
    pool_addresses_out: list[str] = []
    for bundle in bundles:
        values, observed_mask = transform_sequence_tensor(bundle, preprocessing)
        pool_addresses = bundle.pool_index["pool_address"].astype(str).tolist()
        for row_index, pool_address in enumerate(pool_addresses):
            if pool_address not in label_surface.index:
                continue
            labels, masks = _train_label_row(label_surface.loc[pool_address])
            if not any(mask > 0 for mask in masks):
                continue
            values_parts.append(values[row_index : row_index + 1])
            mask_parts.append(observed_mask[row_index : row_index + 1])
            label_rows.append(labels)
            label_mask_rows.append(masks)
            pool_addresses_out.append(pool_address)
    if not values_parts:
        raise SequencePolicyTrainingError(
            "no label-eligible training rows matched tensors"
        )
    labels_array = np.asarray(label_rows, dtype=np.float32)
    label_mask_array = np.asarray(label_mask_rows, dtype=np.float32)
    for head_index, head_name in enumerate(HEAD_NAMES):
        head_labels = labels_array[label_mask_array[:, head_index] > 0, head_index]
        if head_labels.size == 0:
            raise SequencePolicyTrainingError(
                f"no training labels for {head_name} head"
            )
        if len(set(head_labels.astype(int).tolist())) < 2:
            raise SequencePolicyTrainingError(
                f"{head_name} head requires both positive and negative labels"
            )
    return TrainingArrays(
        values=np.concatenate(values_parts, axis=0).astype(np.float32),
        observed_mask=np.concatenate(mask_parts, axis=0).astype(np.float32),
        labels=labels_array,
        label_mask=label_mask_array,
        pool_addresses=tuple(pool_addresses_out),
    )


def _split_indices(
    *,
    row_count: int,
    validation_fraction: float,
    seed: int,
) -> tuple[list[int], list[int]]:
    """Return deterministic train/validation row indices."""

    if row_count <= 0:
        raise SequencePolicyTrainingError("cannot train on an empty tensor")
    if row_count == 1 or validation_fraction == 0:
        return list(range(row_count)), []
    rng = np.random.default_rng(seed)
    indices = rng.permutation(row_count).tolist()
    validation_count = int(round(row_count * validation_fraction))
    validation_count = max(1, min(validation_count, row_count - 1))
    return indices[validation_count:], indices[:validation_count]


def _resolve_device(device: str) -> torch.device:
    """Resolve a requested torch device."""

    if device != "auto":
        return torch.device(device)
    if torch.backends.mps.is_available():
        return torch.device("mps")
    if torch.cuda.is_available():
        return torch.device("cuda")
    return torch.device("cpu")


def _pos_weight(
    labels: NDArray[np.float32], label_mask: NDArray[np.float32]
) -> torch.Tensor:
    """Return per-head positive class weights for BCE."""

    weights: list[float] = []
    for head_index in range(len(HEAD_NAMES)):
        mask = label_mask[:, head_index] > 0
        head_labels = labels[mask, head_index]
        positives = float(head_labels.sum())
        negatives = float(len(head_labels) - positives)
        weights.append(negatives / max(positives, 1.0))
    return torch.tensor(weights, dtype=torch.float32)


def _masked_weighted_bce(
    *,
    logits: torch.Tensor,
    labels: torch.Tensor,
    label_mask: torch.Tensor,
    pos_weight: torch.Tensor,
) -> torch.Tensor:
    """Return masked weighted BCE over available supervised heads."""

    # Avoid torch's fused BCE helper: in this repo's FAISS-first macOS test
    # environment it can hit the same native libomp crash family as Conv1d.
    pos_weight_on_device = pos_weight.to(logits.device)
    softplus_logits = torch.log1p(torch.exp(-torch.abs(logits))) + torch.clamp(
        logits,
        min=0,
    )
    softplus_negative_logits = torch.log1p(torch.exp(-torch.abs(logits))) + torch.clamp(
        -logits, min=0
    )
    loss = ((1.0 - labels) * softplus_logits) + (
        labels * pos_weight_on_device * softplus_negative_logits
    )
    masked = loss * label_mask
    denominator = torch.clamp(label_mask.sum(), min=1.0)
    return masked.sum() / denominator


def _run_epoch(
    *,
    model: nn.Module,
    loader: DataLoader[tuple[torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor]],
    optimizer: torch.optim.Optimizer | None,
    pos_weight: torch.Tensor,
    device: torch.device,
) -> float:
    """Run one supervised train or validation epoch."""

    model.train(optimizer is not None)
    losses: list[float] = []
    for values, observed_mask, labels, label_mask in loader:
        values = values.to(device)
        observed_mask = observed_mask.to(device)
        labels = labels.to(device)
        label_mask = label_mask.to(device)
        if optimizer is not None:
            optimizer.zero_grad(set_to_none=True)
        logits, _, _ = model(values, observed_mask)
        loss = _masked_weighted_bce(
            logits=logits,
            labels=labels,
            label_mask=label_mask,
            pos_weight=pos_weight,
        )
        if optimizer is not None:
            loss.backward()
            optimizer.step()
        losses.append(float(loss.detach().cpu().item()))
    return float(np.mean(losses)) if losses else float("nan")


def _train_model(
    *,
    arrays: TrainingArrays,
    config: SequencePolicyConfig,
) -> tuple[nn.Module, list[dict[str, float]]]:
    """Train one tiny supervised sequence policy model."""

    torch.manual_seed(config.seed)
    np.random.seed(config.seed)
    device = _resolve_device(config.device)
    dataset = TensorDataset(
        torch.from_numpy(arrays.values),
        torch.from_numpy(arrays.observed_mask),
        torch.from_numpy(arrays.labels),
        torch.from_numpy(arrays.label_mask),
    )
    train_indices, validation_indices = _split_indices(
        row_count=arrays.values.shape[0],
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
    model = _build_policy_model(
        feature_count=arrays.values.shape[2],
        time_steps=arrays.values.shape[1],
        config=config,
    ).to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=config.learning_rate)
    pos_weight = _pos_weight(arrays.labels, arrays.label_mask)
    history: list[dict[str, float]] = []
    for epoch in range(1, config.epochs + 1):
        train_loss = _run_epoch(
            model=model,
            loader=train_loader,
            optimizer=optimizer,
            pos_weight=pos_weight,
            device=device,
        )
        if validation_indices:
            with torch.no_grad():
                validation_loss = _run_epoch(
                    model=model,
                    loader=validation_loader,
                    optimizer=None,
                    pos_weight=pos_weight,
                    device=device,
                )
        else:
            validation_loss = float("nan")
        history.append(
            {
                "epoch": float(epoch),
                "train_bce": train_loss,
                "validation_bce": validation_loss,
            }
        )
    return model.cpu(), history


def _score_bundle(
    *,
    model: nn.Module,
    bundle: SequenceTensorBundle,
    preprocessing: SequencePreprocessingState,
    batch_size: int,
    prefix: str,
) -> pd.DataFrame:
    """Score one sequence tensor bundle with a trained policy model."""

    values, observed_mask = transform_sequence_tensor(bundle, preprocessing)
    dataset = TensorDataset(torch.from_numpy(values), torch.from_numpy(observed_mask))
    loader = DataLoader(dataset, batch_size=batch_size, shuffle=False)
    score_parts: list[NDArray[np.float32]] = []
    embedding_parts: list[NDArray[np.float32]] = []
    diagnostic_parts: list[NDArray[np.float32]] = []
    model.eval()
    with torch.no_grad():
        for batch_values, batch_observed_mask in loader:
            logits, embedding, diagnostics = model(batch_values, batch_observed_mask)
            score_parts.append(torch.sigmoid(logits).numpy().astype(np.float32))
            embedding_parts.append(embedding.numpy().astype(np.float32))
            if diagnostics is not None:
                diagnostic_parts.append(diagnostics.numpy().astype(np.float32))
    scores = np.concatenate(score_parts, axis=0)
    embeddings = np.concatenate(embedding_parts, axis=0)
    diagnostics_array = (
        np.concatenate(diagnostic_parts, axis=0) if diagnostic_parts else None
    )
    frame = pd.DataFrame(
        {
            "pool_address": bundle.pool_index["pool_address"].astype(str).to_numpy(),
            "tensor_row": (
                bundle.pool_index["tensor_row"].to_numpy()
                if "tensor_row" in bundle.pool_index.columns
                else np.arange(len(bundle.pool_index))
            ),
            f"{prefix}_broad_score": scores[:, 0],
            f"{prefix}_desirable_score": scores[:, 1],
            f"{prefix}_observed_fraction": bundle.feature_observed_mask.reshape(
                bundle.feature_observed_mask.shape[0],
                -1,
            )
            .mean(axis=1)
            .astype(np.float32),
        }
    )
    for index in range(embeddings.shape[1]):
        frame[f"{prefix}_embed_{index:02d}"] = embeddings[:, index]
    if diagnostics_array is not None:
        for index in range(diagnostics_array.shape[1]):
            frame[f"{prefix}_pool_attn_{index:02d}"] = diagnostics_array[:, index]
    return frame


def _label_counts(arrays: TrainingArrays) -> dict[str, dict[str, int]]:
    """Return per-head label counts."""

    counts: dict[str, dict[str, int]] = {}
    for head_index, head_name in enumerate(HEAD_NAMES):
        mask = arrays.label_mask[:, head_index] > 0
        labels = arrays.labels[mask, head_index]
        positive_count = int(labels.sum())
        counts[head_name] = {
            "rows": int(mask.sum()),
            "positive": positive_count,
            "negative": int(mask.sum()) - positive_count,
        }
    return counts


def _roc_auc(labels: NDArray[np.float64], scores: NDArray[np.float64]) -> float:
    """Return ROC AUC using rank statistics."""

    positives = labels == 1
    positive_count = int(positives.sum())
    negative_count = int((~positives).sum())
    if positive_count == 0 or negative_count == 0:
        return float("nan")
    order = np.argsort(scores, kind="mergesort")
    ranks = np.empty_like(order, dtype=np.float64)
    ranks[order] = np.arange(1, len(scores) + 1, dtype=np.float64)
    positive_rank_sum = float(ranks[positives].sum())
    return (positive_rank_sum - positive_count * (positive_count + 1) / 2) / (
        positive_count * negative_count
    )


def _average_precision(
    labels: NDArray[np.float64], scores: NDArray[np.float64]
) -> float:
    """Return binary average precision."""

    positive_count = int(labels.sum())
    if positive_count == 0:
        return float("nan")
    order = np.argsort(-scores, kind="mergesort")
    sorted_labels = labels[order]
    cumulative_positive = np.cumsum(sorted_labels)
    precision = cumulative_positive / (np.arange(len(labels)) + 1)
    return float((precision * sorted_labels).sum() / positive_count)


def _finite_metric(value: float) -> float | None:
    """Return a JSON-safe finite metric value."""

    if np.isfinite(value):
        return float(value)
    return None


def _evaluate_scores(
    *,
    scored_frames: Sequence[pd.DataFrame],
    eval_label_paths: Sequence[Path],
    prefix: str,
) -> tuple[
    dict[str, dict[str, float | int | None]],
    dict[str, list[dict[str, int | float | str]]],
]:
    """Evaluate scored frames against optional label surfaces."""

    if not eval_label_paths:
        return {}, {}
    scores = pd.concat(scored_frames, ignore_index=True)
    metrics: dict[str, dict[str, float | int | None]] = {}
    topk_tables: dict[str, list[dict[str, int | float | str]]] = {}
    for label_path in eval_label_paths:
        eval_frame = _read_table(label_path)
        if "pool_address" not in eval_frame.columns:
            raise SequencePolicyTrainingError(f"{label_path}: missing pool_address")
        eval_labels, _ = _eval_label_columns(
            eval_frame.assign(pool_address=eval_frame["pool_address"].astype(str)),
            prefix=prefix,
        )
        joined = scores.merge(eval_labels, on="pool_address", how="inner")
        label_key = label_path.stem
        for head_name in HEAD_NAMES:
            known_col = f"{prefix}_{head_name}_eval_known"
            target_col = f"{prefix}_{head_name}_target"
            score_col = f"{prefix}_{head_name}_score"
            if known_col not in joined.columns or target_col not in joined.columns:
                continue
            known = joined[known_col].fillna(False).astype(bool)
            known_joined = joined.loc[known].copy()
            if known_joined.empty:
                continue
            labels = known_joined[target_col].astype(float).to_numpy(dtype=np.float64)
            score_values = (
                known_joined[score_col].astype(float).to_numpy(dtype=np.float64)
            )
            metric_key = f"{label_key}:{head_name}"
            metrics[metric_key] = {
                "known_rows": int(len(known_joined)),
                "positive_rows": int(labels.sum()),
                "negative_rows": int(len(labels) - labels.sum()),
                "roc_auc": _finite_metric(_roc_auc(labels, score_values)),
                "average_precision": _finite_metric(
                    _average_precision(labels, score_values)
                ),
            }
            topk_rows: list[dict[str, int | float | str]] = []
            sorted_frame = joined.sort_values(
                score_col,
                ascending=False,
                kind="mergesort",
            )
            for top_k in (10, 20, 50, 100):
                selected = sorted_frame.head(top_k)
                selected_known = selected[known_col].fillna(False).astype(bool)
                known_selected = selected.loc[selected_known]
                positives = (
                    int(known_selected[target_col].astype(float).sum())
                    if not known_selected.empty
                    else 0
                )
                topk_rows.append(
                    {
                        "head": head_name,
                        "top_k": top_k,
                        "selected_rows": int(len(selected)),
                        "known_rows": int(len(known_selected)),
                        "positive_rows": positives,
                        "negative_rows": int(len(known_selected) - positives),
                        "unknown_rows": int(len(selected) - len(known_selected)),
                    }
                )
            topk_tables[metric_key] = topk_rows
    return metrics, topk_tables


def _feature_frame_id(*, output_id: str, tensor_run_id: str) -> str:
    """Return a canonical feature-frame ID for one policy score output."""

    return f"{output_id}__{tensor_run_id}_feature_frame"


def _score_feature_columns(frame: pd.DataFrame, *, prefix: str) -> tuple[str, ...]:
    """Return policy feature columns excluding join and row metadata."""

    observed_column = f"{prefix}_observed_fraction"
    return tuple(
        column
        for column in frame.columns
        if column.startswith(f"{prefix}_") and column != observed_column
    ) + (observed_column,)


def _write_score_feature_frame(
    *,
    output_id: str,
    frame: pd.DataFrame,
    score_bundle: SequenceTensorBundle,
    producer: ProducerCodeManifest,
    producer_git_sha: str | None,
    ml_lab_root: Path,
    score_payload_fingerprint: str,
    config: SequencePolicyConfig,
) -> tuple[str, Path, Path, str]:
    """Write one canonical policy feature frame."""

    prefix = _model_prefix(config)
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
    feature_columns = _score_feature_columns(frame, prefix=prefix)
    feature_frame = frame.copy()
    if "split" not in feature_frame.columns:
        feature_frame.insert(1, "split", "score")
    feature_frame.insert(0, "feature_frame_id", feature_frame_id)
    feature_frame.insert(1, "dataset_id", score_bundle.manifest.dataset_id)
    feature_frame.insert(2, "export_id", score_bundle.manifest.export_id)
    feature_frame.insert(3, "split_id", f"{prefix}_unsplit_score")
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
            "score_payload_fingerprint": score_payload_fingerprint,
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
        split_id=f"{prefix}_unsplit_score",
        source_representation_ids=(score_bundle.manifest.representation_id,),
        feature_columns=feature_columns,
        source_column_descriptors=(
            f"{prefix}_{config.model_family}_output:"
            f"{output_id}:{score_bundle.tensor_run_id}",
        ),
        cutoff_minutes=score_bundle.manifest.cutoff_minutes,
        preprocessing_contract={
            "score_payload_fingerprint": score_payload_fingerprint,
            "mask_policy": "scaled_missing_to_zero_with_observed_mask",
            "source": config.model_family,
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


def train_sequence_policy_model(
    *,
    train_tensor_run_ids: Sequence[str],
    score_tensor_run_ids: Sequence[str],
    label_surface_path: Path,
    output_id: str,
    eval_label_surface_paths: Sequence[Path] = (),
    config: SequencePolicyConfig = SequencePolicyConfig(),
    ml_lab_root: Path = ML_LAB_ROOT,
) -> SequencePolicyTrainingResult:
    """Train a supervised sequence policy model and export scores/embeddings.

    Args:
        train_tensor_run_ids: Sequence tensor run IDs allowed for fitting.
        score_tensor_run_ids: Sequence tensor run IDs to score after fitting.
        label_surface_path: Pool-grained supervised target surface.
        output_id: Run output ID under `dev/ml_lab/runs`.
        eval_label_surface_paths: Optional pool-grained evaluation label surfaces.
        config: Model and training configuration.
        ml_lab_root: ML-lab root override for tests.

    Returns:
        SequencePolicyTrainingResult: Written manifest and output root.
    """

    if not train_tensor_run_ids:
        raise SequencePolicyTrainingError(
            "at least one train tensor run id is required"
        )
    if not score_tensor_run_ids:
        raise SequencePolicyTrainingError(
            "at least one score tensor run id is required"
        )
    prefix = _model_prefix(config)
    run_root = _run_root(output_id, ml_lab_root=ml_lab_root)
    output_root = sequence_policy_run_root(output_id, ml_lab_root=ml_lab_root)
    ensure_path_absent(run_root)

    train_bundles = tuple(
        load_sequence_tensor_bundle(run_id, ml_lab_root=ml_lab_root)
        for run_id in train_tensor_run_ids
    )
    score_bundles = tuple(
        load_sequence_tensor_bundle(run_id, ml_lab_root=ml_lab_root)
        for run_id in score_tensor_run_ids
    )
    reference_bundle = train_bundles[0]
    for bundle in (*train_bundles, *score_bundles):
        _require_compatible_tensor_contract(
            reference_bundle=reference_bundle,
            candidate_bundle=bundle,
        )
    label_surface = _label_surface_by_pool(label_surface_path)
    preprocessing = fit_policy_preprocessing_state(
        bundles=train_bundles,
        label_surface=label_surface,
    )
    arrays = _build_training_arrays(
        bundles=train_bundles,
        label_surface=label_surface,
        preprocessing=preprocessing,
    )
    model, history = _train_model(arrays=arrays, config=config)

    output_root.mkdir(parents=True, exist_ok=True)
    scores_root = output_root / "scores"
    scores_root.mkdir(parents=True, exist_ok=True)
    producer, producer_git_sha = build_producer_manifest(
        entrypoint_path=SCRIPTS_ROOT / "train_sequence_policy_model.py",
        producer_module_paths=(
            Path(__file__),
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "sequence_autoencoders.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "sequence_tensors.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "bootstrap_common.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "paths.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "artifacts.py",
        ),
        repo_root=REPO_ROOT,
    )

    score_outputs: list[SequencePolicyOutputRef] = []
    scored_frames: list[pd.DataFrame] = []
    score_summary_payload: dict[str, object] = {}
    score_payload_paths: dict[str, Path] = {}
    feature_frame_artifact_refs: list[RunArtifactRef] = []
    for score_bundle in score_bundles:
        frame = _score_bundle(
            model=model,
            bundle=score_bundle,
            preprocessing=preprocessing,
            batch_size=config.batch_size,
            prefix=prefix,
        )
        score_path = scores_root / f"{score_bundle.tensor_run_id}.parquet"
        write_parquet_dataframe(frame, score_path)
        summary_path = scores_root / f"{score_bundle.tensor_run_id}_summary.json"
        summary_payload: dict[str, object] = {
            "tensor_run_id": score_bundle.tensor_run_id,
            "dataset_id": score_bundle.manifest.dataset_id,
            "export_id": score_bundle.manifest.export_id,
            "row_count": len(frame),
            "embedding_dim": config.embedding_dim,
            "model_family": config.model_family,
            "score_prefix": prefix,
            "mean_broad_score": float(frame[f"{prefix}_broad_score"].mean()),
            "mean_desirable_score": float(frame[f"{prefix}_desirable_score"].mean()),
        }
        write_json_file(summary_path, summary_payload)
        score_payload_fingerprint = _fingerprint_payload(
            {
                "summary": summary_payload,
                "score_file_sha256": _file_sha256(score_path),
            }
        )
        (
            feature_frame_id,
            feature_frame_payload_path,
            feature_frame_manifest_path_value,
            feature_frame_artifact_fingerprint,
        ) = _write_score_feature_frame(
            output_id=output_id,
            frame=frame,
            score_bundle=score_bundle,
            producer=producer,
            producer_git_sha=producer_git_sha,
            ml_lab_root=ml_lab_root,
            score_payload_fingerprint=score_payload_fingerprint,
            config=config,
        )
        score_outputs.append(
            SequencePolicyOutputRef(
                tensor_run_id=score_bundle.tensor_run_id,
                dataset_id=score_bundle.manifest.dataset_id,
                export_id=score_bundle.manifest.export_id,
                row_count=len(frame),
                score_path=repo_relative_path(
                    score_path,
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
                payload_fingerprint=score_payload_fingerprint,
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
        scored_frames.append(frame)
        score_summary_payload[score_bundle.tensor_run_id] = summary_payload
        score_payload_paths[f"score_{score_bundle.tensor_run_id}_parquet"] = score_path
        score_payload_paths[f"score_{score_bundle.tensor_run_id}_summary_json"] = (
            summary_path
        )

    eval_metrics, topk_tables = _evaluate_scores(
        scored_frames=scored_frames,
        eval_label_paths=eval_label_surface_paths,
        prefix=prefix,
    )
    preprocessing_path = output_root / "preprocessing.json"
    write_json_file(preprocessing_path, preprocessing.model_dump(mode="json"))
    history_path = output_root / "history.json"
    write_json_file(history_path, {"history": history})
    label_counts = _label_counts(arrays)
    summary_path = output_root / "summary.json"
    final_metrics: dict[str, float | None] = (
        {key: _finite_metric(value) for key, value in history[-1].items()}
        if history
        else {}
    )
    summary_payload = {
        "output_id": output_id,
        "train_tensor_run_ids": list(train_tensor_run_ids),
        "score_tensor_run_ids": list(score_tensor_run_ids),
        "label_surface_path": label_surface_path.as_posix(),
        "eval_label_surface_paths": [
            path.as_posix() for path in eval_label_surface_paths
        ],
        "config": config.model_dump(mode="json"),
        "score_prefix": prefix,
        "train_tensor_rows": int(sum(bundle.X.shape[0] for bundle in train_bundles)),
        "training_rows": int(arrays.values.shape[0]),
        "label_counts": label_counts,
        "final_metrics": final_metrics,
        "eval_metrics": eval_metrics,
        "topk_tables": topk_tables,
        "score_outputs": score_summary_payload,
        "mask_policy": preprocessing.imputation_policy,
    }
    write_json_file(summary_path, summary_payload)
    model_path = output_root / "model.pt"
    torch.save(
        {
            "state_dict": model.state_dict(),
            "model_config": {
                "model_family": config.model_family,
                "feature_count": arrays.values.shape[2],
                "time_steps": arrays.values.shape[1],
                "channels": config.channels,
                "block_count": config.block_count,
                "kernel_size": config.kernel_size,
                "attention_heads": config.attention_heads,
                "dropout": config.dropout,
                "embedding_dim": config.embedding_dim,
            },
            "training_config": config.model_dump(mode="json"),
            "preprocessing": preprocessing.model_dump(mode="json"),
            "label_counts": label_counts,
        },
        model_path,
    )
    payload_file_fingerprints = {
        "model_pt": _file_sha256(model_path),
        "preprocessing_json": _file_sha256(preprocessing_path),
        "history_json": _file_sha256(history_path),
        "summary_json": _file_sha256(summary_path),
        **{
            key: _file_sha256(path) for key, path in sorted(score_payload_paths.items())
        },
    }
    artifact_fingerprint = _fingerprint_payload(
        {
            "summary": summary_payload,
            "train_tensor_fingerprints": [
                bundle.manifest.artifact_fingerprint for bundle in train_bundles
            ],
            "score_tensor_fingerprints": [
                bundle.manifest.artifact_fingerprint for bundle in score_bundles
            ],
            "label_surface_sha256": _file_sha256(label_surface_path),
            "eval_label_surface_sha256s": [
                _file_sha256(path) for path in eval_label_surface_paths
            ],
            "payload_file_fingerprints": payload_file_fingerprints,
            "producer_code_fingerprint": producer.producer_code_fingerprint,
        }
    )
    manifest = SequencePolicyManifest(
        artifact_fingerprint=artifact_fingerprint,
        output_id=output_id,
        score_prefix=prefix,
        train_tensor_refs=tuple(
            _tensor_input_ref(bundle, ml_lab_root=ml_lab_root)
            for bundle in train_bundles
        ),
        score_tensor_refs=tuple(
            _tensor_input_ref(bundle, ml_lab_root=ml_lab_root)
            for bundle in score_bundles
        ),
        train_label_surface_ref=_table_input_ref(
            label_surface_path,
            ref_kind="train_label_surface",
        ),
        eval_label_surface_refs=tuple(
            _table_input_ref(path, ref_kind="eval_label_surface")
            for path in eval_label_surface_paths
        ),
        score_outputs=tuple(score_outputs),
        config=config,
        preprocessing=preprocessing,
        train_history=tuple(history),
        label_counts=label_counts,
        eval_metrics=eval_metrics,
        topk_tables=topk_tables,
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
    _write_policy_manifest(output_root / "manifest.json", manifest)
    unique_consumed_bundles = {
        bundle.tensor_run_id: bundle for bundle in (*train_bundles, *score_bundles)
    }
    consumed_artifacts = tuple(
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
        for bundle in unique_consumed_bundles.values()
    )
    run_manifest = RunManifest(
        artifact_fingerprint=artifact_fingerprint,
        producer=producer,
        producer_git_sha=producer_git_sha,
        run_id=output_id,
        dataset_id=reference_bundle.manifest.dataset_id,
        export_id=reference_bundle.manifest.export_id,
        pipeline_id="sequence_policy_model_training_v1",
        source_spec_paths=tuple(),
        consumed_artifacts=consumed_artifacts,
        produced_artifacts=(
            RunArtifactRef(
                artifact_kind="derived_representation",
                artifact_id=f"{output_id}:sequence_policy_model",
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
    return SequencePolicyTrainingResult(manifest=manifest, output_root=output_root)
