"""Named benchmark pointer contracts for the ML lab registry."""

from __future__ import annotations

from pathlib import Path

import yaml  # type: ignore[import-untyped]
from pydantic import Field, model_validator

from dev.ml_lab.lib.manifests import ManifestBaseModel, RunManifest
from dev.ml_lab.lib.paths import (
    ML_LAB_ROOT,
    named_benchmarks_path,
    repo_relative_path,
    repo_root_for_ml_lab_root,
)


class NamedBenchmarkPointer(ManifestBaseModel):
    """Thin stable pointer from a benchmark name to one run."""

    benchmark_name: str
    run_id: str
    run_artifact_fingerprint: str
    run_manifest_path: str
    pipeline_id: str | None = None


class NamedBenchmarkRegistry(ManifestBaseModel):
    """File-native benchmark pointer registry."""

    benchmarks: dict[str, NamedBenchmarkPointer] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_keys(self) -> "NamedBenchmarkRegistry":
        """Require mapping keys to match pointer names."""

        for benchmark_name, pointer in self.benchmarks.items():
            if benchmark_name != pointer.benchmark_name:
                raise ValueError("benchmark key must match pointer.benchmark_name")
        return self


def _pointer_from_run_record(
    benchmark_name: str,
    *,
    path: Path,
    run_manifest: RunManifest,
    ml_lab_root: Path,
) -> NamedBenchmarkPointer:
    """Build one normalized benchmark pointer from a canonical run record."""

    repo_root = repo_root_for_ml_lab_root(ml_lab_root)
    return NamedBenchmarkPointer(
        benchmark_name=benchmark_name,
        run_id=run_manifest.run_id,
        run_artifact_fingerprint=run_manifest.artifact_fingerprint,
        run_manifest_path=repo_relative_path(path, repo_root=repo_root),
        pipeline_id=run_manifest.pipeline_id,
    )


def benchmark_registry_from_runs(
    run_records: list[tuple[Path, RunManifest]],
    *,
    ml_lab_root: Path = ML_LAB_ROOT,
    existing_registry: NamedBenchmarkRegistry | None = None,
) -> NamedBenchmarkRegistry:
    """Build a benchmark registry from run manifests."""

    run_record_by_id = {
        run_manifest.run_id: (path, run_manifest) for path, run_manifest in run_records
    }
    benchmarks: dict[str, NamedBenchmarkPointer] = {}
    if existing_registry is not None:
        for benchmark_name, pointer in existing_registry.benchmarks.items():
            run_record = run_record_by_id.get(pointer.run_id)
            if run_record is None:
                continue
            path, run_manifest = run_record
            if pointer.run_artifact_fingerprint != run_manifest.artifact_fingerprint:
                continue
            benchmarks[benchmark_name] = _pointer_from_run_record(
                benchmark_name,
                path=path,
                run_manifest=run_manifest,
                ml_lab_root=ml_lab_root,
            )
    for path, run_manifest in sorted(run_records, key=lambda item: item[1].run_id):
        for benchmark_name in run_manifest.benchmark_names:
            pointer = _pointer_from_run_record(
                benchmark_name,
                path=path,
                run_manifest=run_manifest,
                ml_lab_root=ml_lab_root,
            )
            existing = benchmarks.get(benchmark_name)
            if existing is not None and existing.run_id != pointer.run_id:
                raise ValueError(
                    f"benchmark '{benchmark_name}' points to multiple runs: "
                    f"'{existing.run_id}' and '{pointer.run_id}'"
                )
            benchmarks[benchmark_name] = pointer
    return NamedBenchmarkRegistry(
        benchmarks={name: benchmarks[name] for name in sorted(benchmarks)}
    )


def merge_named_benchmark_registries(
    *,
    existing_registry: NamedBenchmarkRegistry,
    run_records: list[tuple[Path, RunManifest]],
    ml_lab_root: Path = ML_LAB_ROOT,
) -> NamedBenchmarkRegistry:
    """Merge durable benchmark pointers with manifest-declared benchmark names."""

    run_records_by_id = {
        manifest.run_id: (path, manifest) for path, manifest in run_records
    }
    merged: dict[str, NamedBenchmarkPointer] = {}

    for benchmark_name, pointer in sorted(existing_registry.benchmarks.items()):
        run_record = run_records_by_id.get(pointer.run_id)
        if run_record is None:
            continue
        path, run_manifest = run_record
        merged[benchmark_name] = _pointer_from_run_record(
            benchmark_name,
            path=path,
            run_manifest=run_manifest,
            ml_lab_root=ml_lab_root,
        )

    for benchmark_name, pointer in benchmark_registry_from_runs(
        run_records,
        ml_lab_root=ml_lab_root,
    ).benchmarks.items():
        merged[benchmark_name] = pointer

    return NamedBenchmarkRegistry(
        benchmarks={name: merged[name] for name in sorted(merged)}
    )


def read_named_benchmark_registry(path: Path) -> NamedBenchmarkRegistry:
    """Read the named benchmark registry from disk."""

    with path.open("r", encoding="utf-8") as handle:
        payload = yaml.safe_load(handle) or {}
    if not isinstance(payload, dict):
        raise ValueError(f"{path}: expected a YAML mapping")
    return NamedBenchmarkRegistry.model_validate(payload)


def write_named_benchmark_registry(
    registry: NamedBenchmarkRegistry,
    *,
    ml_lab_root: Path = ML_LAB_ROOT,
) -> Path:
    """Write the named benchmark registry deterministically."""

    path = named_benchmarks_path(ml_lab_root=ml_lab_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(
            registry.model_dump(mode="json", exclude_none=True),
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    return path
