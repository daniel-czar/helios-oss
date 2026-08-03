"""File-native registry refresh logic for ML lab manifests."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from pydantic import Field

from dev.ml_lab.lib.artifacts import (
    canonical_manifest_path,
    is_artifact_manifest,
    read_manifest,
)
from dev.ml_lab.lib.benchmarks import (
    NamedBenchmarkRegistry,
    merge_named_benchmark_registries,
    read_named_benchmark_registry,
    write_named_benchmark_registry,
)
from dev.ml_lab.lib.manifests import (
    ArtifactManifest,
    DecisionArtifactManifest,
    DerivedRepresentationManifest,
    EnsembleArtifactManifest,
    ManifestBaseModel,
    ModelArtifactManifest,
    PredictionArtifactManifest,
    RunManifest,
    SweepSummaryManifest,
)
from dev.ml_lab.lib.paths import (
    MANIFEST_FILE_NAME,
    ML_LAB_ROOT,
    artifacts_registry_path,
    named_benchmarks_path,
    repo_relative_path,
    repo_root_for_ml_lab_root,
    runs_registry_path,
)


class RegistryRefreshError(ValueError):
    """Raised when registry refresh cannot complete cleanly."""


class ArtifactRegistryEntry(ManifestBaseModel):
    """One JSONL entry for the artifact registry."""

    artifact_kind: str
    artifact_id: str
    artifact_fingerprint: str
    manifest_path: str
    dataset_id: str | None = None
    export_id: str | None = None
    representation_id: str | None = None
    source_run_id: str | None = None
    stage_id: str | None = None
    run_id: str | None = None
    sweep_id: str | None = None
    benchmark_name: str | None = None


class RunRegistryEntry(ManifestBaseModel):
    """One JSONL entry for the run registry."""

    run_id: str
    artifact_fingerprint: str
    manifest_path: str
    dataset_id: str
    export_id: str
    pipeline_id: str | None = None
    sweep_id: str | None = None
    split_id: str | None = None
    benchmark_names: tuple[str, ...] = Field(default_factory=tuple)


@dataclass(frozen=True)
class RegistryRefreshResult:
    """Summary of one registry refresh run."""

    artifact_entries: tuple[ArtifactRegistryEntry, ...]
    run_entries: tuple[RunRegistryEntry, ...]
    benchmark_registry: NamedBenchmarkRegistry
    artifacts_registry_path: Path
    runs_registry_path: Path
    named_benchmarks_path: Path


def _scan_paths(ml_lab_root: Path, pattern: str) -> list[Path]:
    """Return stable canonical scan results for one glob pattern."""

    return sorted(path for path in ml_lab_root.glob(pattern) if path.is_file())


def _artifact_manifest_paths(ml_lab_root: Path) -> list[Path]:
    """Return canonical artifact-manifest paths in stable order."""

    patterns = (
        "datasets/*/exports/*/manifest.json",
        "datasets/*/exports/*/representations/*/manifest.json",
        "datasets/*/exports/*/target_matrices/*/manifest.json",
        "datasets/*/labels/*/manifest.json",
        "datasets/*/review_queues/*/manifest.json",
        "datasets/*/splits/*/manifest.json",
        "datasets/*/features/*/manifest.json",
        "datasets/*/sidecars/*/manifest.json",
        "datasets/*/exports/*/train_eligibility/manifest.json",
        "artifacts/models/*/manifest.json",
        "artifacts/predictions/*/manifest.json",
        "artifacts/decisions/*/manifest.json",
        "artifacts/ensembles/*/manifest.json",
        "artifacts/sidecar_states/*/manifest.json",
        "artifacts/sidecar_packages/*/manifest.json",
        "runs/*/sweep_summary_manifest.json",
    )
    discovered_paths: list[Path] = []
    for pattern in patterns:
        discovered_paths.extend(_scan_paths(ml_lab_root, pattern))
    return sorted(discovered_paths)


def _run_manifest_paths(ml_lab_root: Path) -> list[Path]:
    """Return canonical run-manifest paths in stable order."""

    return _scan_paths(ml_lab_root, f"runs/*/{MANIFEST_FILE_NAME}")


def _validate_manifest_path(
    path: Path,
    manifest: ArtifactManifest | RunManifest,
    *,
    ml_lab_root: Path,
) -> None:
    """Ensure a manifest lives at its canonical path."""

    expected_path = canonical_manifest_path(manifest, ml_lab_root=ml_lab_root)
    if path != expected_path:
        raise RegistryRefreshError(
            f"{path} does not match canonical manifest path {expected_path}"
        )


def _load_artifact_manifests(ml_lab_root: Path) -> list[tuple[Path, ArtifactManifest]]:
    """Load all canonical artifact manifests."""

    loaded_manifests: list[tuple[Path, ArtifactManifest]] = []
    for path in _artifact_manifest_paths(ml_lab_root):
        manifest = read_manifest(path)
        if not is_artifact_manifest(manifest):
            raise RegistryRefreshError(f"{path} is not an artifact manifest")
        _validate_manifest_path(path, manifest, ml_lab_root=ml_lab_root)
        loaded_manifests.append((path, manifest))
    return loaded_manifests


def _load_run_manifests(ml_lab_root: Path) -> list[tuple[Path, RunManifest]]:
    """Load all canonical run manifests."""

    loaded_manifests: list[tuple[Path, RunManifest]] = []
    for path in _run_manifest_paths(ml_lab_root):
        manifest = read_manifest(path)
        if not isinstance(manifest, RunManifest):
            raise RegistryRefreshError(f"{path} is not a run manifest")
        _validate_manifest_path(path, manifest, ml_lab_root=ml_lab_root)
        loaded_manifests.append((path, manifest))
    return loaded_manifests


def _artifact_registry_entry(
    path: Path,
    manifest: ArtifactManifest,
    *,
    repo_root: Path,
) -> ArtifactRegistryEntry:
    """Convert one artifact manifest into a JSONL registry entry."""

    entry = ArtifactRegistryEntry(
        artifact_kind=manifest.artifact_kind,
        artifact_id=manifest.artifact_id,
        artifact_fingerprint=manifest.artifact_fingerprint,
        manifest_path=repo_relative_path(path, repo_root=repo_root),
    )

    if hasattr(manifest, "dataset_id"):
        entry = entry.model_copy(update={"dataset_id": getattr(manifest, "dataset_id")})
    if hasattr(manifest, "export_id"):
        entry = entry.model_copy(update={"export_id": getattr(manifest, "export_id")})
    if isinstance(manifest, DerivedRepresentationManifest):
        entry = entry.model_copy(
            update={"representation_id": manifest.representation_id}
        )
    if isinstance(
        manifest,
        (
            ModelArtifactManifest,
            PredictionArtifactManifest,
            DecisionArtifactManifest,
            EnsembleArtifactManifest,
        ),
    ):
        entry = entry.model_copy(
            update={
                "source_run_id": manifest.source_run_id,
                "stage_id": manifest.stage_id,
            }
        )
    if isinstance(manifest, SweepSummaryManifest):
        entry = entry.model_copy(
            update={
                "benchmark_name": manifest.benchmark_name,
                "run_id": manifest.run_id,
                "sweep_id": manifest.sweep_id,
            }
        )
    return entry


def _run_registry_entry(
    path: Path,
    manifest: RunManifest,
    *,
    repo_root: Path,
) -> RunRegistryEntry:
    """Convert one run manifest into a JSONL registry entry."""

    return RunRegistryEntry(
        run_id=manifest.run_id,
        artifact_fingerprint=manifest.artifact_fingerprint,
        manifest_path=repo_relative_path(path, repo_root=repo_root),
        dataset_id=manifest.dataset_id,
        export_id=manifest.export_id,
        pipeline_id=manifest.pipeline_id,
        sweep_id=manifest.sweep_id,
        split_id=manifest.split_id,
        benchmark_names=manifest.benchmark_names,
    )


def _write_jsonl(entries: list[ManifestBaseModel], path: Path) -> None:
    """Write one registry JSONL file deterministically."""

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(
            json.dumps(entry.model_dump(mode="json", exclude_none=True), sort_keys=True)
            + "\n"
            for entry in entries
        ),
        encoding="utf-8",
    )


def refresh_registry(*, ml_lab_root: Path = ML_LAB_ROOT) -> RegistryRefreshResult:
    """Refresh all file-native registry surfaces from canonical manifests."""

    artifact_manifests = _load_artifact_manifests(ml_lab_root)
    run_manifests = _load_run_manifests(ml_lab_root)
    repo_root = repo_root_for_ml_lab_root(ml_lab_root)

    artifact_entries = sorted(
        [
            _artifact_registry_entry(path, manifest, repo_root=repo_root)
            for path, manifest in artifact_manifests
        ],
        key=lambda entry: (
            entry.artifact_kind,
            entry.dataset_id or "",
            entry.export_id or "",
            entry.artifact_id,
        ),
    )
    run_entries = sorted(
        [
            _run_registry_entry(path, manifest, repo_root=repo_root)
            for path, manifest in run_manifests
        ],
        key=lambda entry: entry.run_id,
    )
    artifact_registry_file = artifacts_registry_path(ml_lab_root=ml_lab_root)
    run_registry_file = runs_registry_path(ml_lab_root=ml_lab_root)
    benchmark_registry_file = named_benchmarks_path(ml_lab_root=ml_lab_root)
    existing_benchmark_registry = (
        read_named_benchmark_registry(benchmark_registry_file)
        if benchmark_registry_file.exists()
        else NamedBenchmarkRegistry()
    )
    benchmark_registry = merge_named_benchmark_registries(
        existing_registry=existing_benchmark_registry,
        run_records=run_manifests,
        ml_lab_root=ml_lab_root,
    )

    _write_jsonl(artifact_entries, artifact_registry_file)
    _write_jsonl(run_entries, run_registry_file)
    write_named_benchmark_registry(benchmark_registry, ml_lab_root=ml_lab_root)

    return RegistryRefreshResult(
        artifact_entries=tuple(artifact_entries),
        run_entries=tuple(run_entries),
        benchmark_registry=benchmark_registry,
        artifacts_registry_path=artifact_registry_file,
        runs_registry_path=run_registry_file,
        named_benchmarks_path=benchmark_registry_file,
    )
