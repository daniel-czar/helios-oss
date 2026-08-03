"""External label-source import helpers for the ML lab workspace."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pandas as pd

from dev.ml_lab.lib.artifacts import write_manifest
from dev.ml_lab.lib.bootstrap_common import (
    RAW_POOL_MEMBERSHIP_TABLE,
    build_producer_manifest,
    ensure_path_absent,
    load_label_source_spec_file,
    read_dataset_export_manifest,
    read_parquet,
    utc_now_iso,
    write_parquet_dataframe,
)
from dev.ml_lab.lib.fingerprints import (
    SemanticFingerprintInput,
    normalize_semantic_payload,
    semantic_fingerprint,
)
from dev.ml_lab.lib.manifests import LabelSourceManifest, UpstreamArtifactRef
from dev.ml_lab.lib.paths import (
    ML_LAB_ROOT,
    REPO_ROOT,
    SCRIPTS_ROOT,
    dataset_export_table_file_path,
    label_source_data_path,
    label_source_manifest_path,
    label_source_path,
)
from dev.ml_lab.lib.specs.label_sources import LabelSourceSpec


class LabelSourceImportError(ValueError):
    """Raised when an external label-source import cannot complete cleanly."""


def resolve_raw_source_path(source_path: str, *, repo_root: Path = REPO_ROOT) -> Path:
    """Resolve one raw source path exactly once at the explicit import seam."""

    path = Path(source_path).expanduser()
    if path.is_absolute():
        return path
    return repo_root / path


def file_sha256(path: Path) -> str:
    """Return the SHA-256 hash for one raw source file."""

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _json_safe_value(value: Any) -> object:
    """Return one dataframe value as a deterministic JSON-compatible scalar."""

    if value is None:
        return None
    if pd.isna(value):
        return None
    if hasattr(value, "item"):
        value = value.item()
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def label_source_data_fingerprint(frame: pd.DataFrame) -> str:
    """Return a stable fingerprint for a normalized label-source dataframe."""

    if "pool_address" not in frame.columns:
        raise LabelSourceImportError("label-source data is missing 'pool_address'")
    ordered = frame.sort_values(["pool_address"], kind="mergesort").reset_index(
        drop=True
    )
    records = [
        {
            str(column_name): _json_safe_value(row[column_name])
            for column_name in ordered.columns
        }
        for row in ordered.to_dict(orient="records")
    ]
    payload = json.dumps(records, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _load_frozen_membership(
    *,
    dataset_id: str,
    export_id: str,
    ml_lab_root: Path,
) -> set[str]:
    """Load and validate the frozen export membership keys."""

    frame = read_parquet(
        dataset_export_table_file_path(
            dataset_id,
            export_id,
            "raw",
            RAW_POOL_MEMBERSHIP_TABLE,
            ml_lab_root=ml_lab_root,
        )
    )
    if "pool_address" not in frame.columns:
        raise LabelSourceImportError(
            "frozen membership table is missing 'pool_address'"
        )
    if frame["pool_address"].isna().any():
        raise LabelSourceImportError(
            "frozen membership table contains null pool_address rows"
        )
    keys = frame["pool_address"].astype(str)
    if keys.duplicated(keep=False).any():
        duplicates = sorted(keys.loc[keys.duplicated(keep=False)].unique().tolist())
        raise LabelSourceImportError(
            f"frozen membership table contains duplicate pool_address rows: {duplicates}"
        )
    return set(keys.tolist())


def _validate_join_keys(frame: pd.DataFrame, *, context: str) -> None:
    """Fail closed on null, blank, or duplicate pool-address join keys."""

    if "pool_address" not in frame.columns:
        raise LabelSourceImportError(f"{context} is missing 'pool_address'")
    if frame["pool_address"].isna().any():
        raise LabelSourceImportError(f"{context} contains null pool_address rows")
    keys = frame["pool_address"].astype(str).str.strip()
    if keys.eq("").any():
        raise LabelSourceImportError(f"{context} contains blank pool_address rows")
    if keys.duplicated(keep=False).any():
        duplicates = sorted(keys.loc[keys.duplicated(keep=False)].unique().tolist())
        raise LabelSourceImportError(
            f"{context} contains duplicate pool_address rows: {duplicates}"
        )
    frame["pool_address"] = keys


def _membership_txt_frame(spec: LabelSourceSpec, source_path: Path) -> pd.DataFrame:
    """Normalize a membership TXT list into canonical label-source rows."""

    assert spec.membership_output_column is not None
    rows: list[dict[str, Any]] = []
    for raw_line in source_path.read_text(encoding="utf-8").splitlines():
        pool_address = raw_line.strip()
        if not pool_address or pool_address.startswith("#"):
            continue
        rows.append(
            {
                "pool_address": pool_address,
                spec.membership_output_column.name: 1,
            }
        )
    frame = pd.DataFrame(rows, columns=["pool_address", *spec.output_column_names])
    _validate_join_keys(frame, context=f"label source '{spec.label_source_id}'")
    return frame


def _csv_mapping_frame(spec: LabelSourceSpec, source_path: Path) -> pd.DataFrame:
    """Normalize a CSV column-mapping source into canonical label-source rows."""

    raw_frame = pd.read_csv(source_path)
    required_columns = {spec.csv_join_key_column} | {
        mapping.source_column for mapping in spec.column_mapping
    }
    missing_columns = sorted(required_columns - set(raw_frame.columns))
    if missing_columns:
        raise LabelSourceImportError(
            f"label source '{spec.label_source_id}' is missing required CSV columns: {missing_columns}"
        )

    data: dict[str, Any] = {
        "pool_address": raw_frame[spec.csv_join_key_column],
    }
    for mapping in spec.column_mapping:
        data[mapping.output_column] = raw_frame[mapping.source_column]
    frame = pd.DataFrame(data, columns=["pool_address", *spec.output_column_names])
    _validate_join_keys(frame, context=f"label source '{spec.label_source_id}'")
    return frame


def _normalized_frame(spec: LabelSourceSpec, source_path: Path) -> pd.DataFrame:
    """Return the normalized canonical payload for one external source spec."""

    if spec.source_kind == "membership_txt":
        return _membership_txt_frame(spec, source_path)
    if spec.source_kind == "csv_column_mapping":
        return _csv_mapping_frame(spec, source_path)
    raise AssertionError(f"unhandled label source kind: {spec.source_kind!r}")


def _column_mapping_payload(spec: LabelSourceSpec) -> dict[str, str]:
    """Return normalized output-to-source column mapping metadata."""

    if spec.source_kind == "membership_txt":
        assert spec.membership_output_column is not None
        return {spec.membership_output_column.name: "<membership_present>"}
    return {
        mapping.output_column: mapping.source_column for mapping in spec.column_mapping
    }


def import_label_source(
    spec: LabelSourceSpec,
    *,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> LabelSourceManifest:
    """Import one raw external source into a canonical export-scoped artifact."""

    export_manifest = read_dataset_export_manifest(
        spec.dataset_id,
        spec.export_id,
        ml_lab_root=ml_lab_root,
    )
    source_path = resolve_raw_source_path(spec.source_path, repo_root=repo_root)
    if not source_path.exists():
        raise LabelSourceImportError(f"raw label-source file not found: {source_path}")

    normalized = _normalized_frame(spec, source_path)
    membership = _load_frozen_membership(
        dataset_id=spec.dataset_id,
        export_id=spec.export_id,
        ml_lab_root=ml_lab_root,
    )
    unmatched_row_count = int(
        (~normalized["pool_address"].astype(str).isin(membership)).sum()
    )
    data_fingerprint = label_source_data_fingerprint(normalized)

    artifact_root = label_source_path(
        spec.dataset_id,
        spec.export_id,
        spec.label_source_id,
        ml_lab_root=ml_lab_root,
    )
    ensure_path_absent(artifact_root)
    artifact_root.mkdir(parents=True, exist_ok=False)

    write_parquet_dataframe(
        normalized,
        label_source_data_path(
            spec.dataset_id,
            spec.export_id,
            spec.label_source_id,
            ml_lab_root=ml_lab_root,
        ),
    )

    producer, producer_git_sha = build_producer_manifest(
        entrypoint_path=SCRIPTS_ROOT / "import_label_source.py",
        producer_module_paths=(
            Path(__file__),
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "bootstrap_common.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "paths.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "manifests.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "artifacts.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "fingerprints.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "specs" / "label_sources.py",
        ),
        repo_root=repo_root,
    )
    content_hash = file_sha256(source_path)
    artifact_fingerprint = semantic_fingerprint(
        SemanticFingerprintInput(
            normalized_spec_payload=normalize_semantic_payload(
                spec.normalized_payload()
            ),
            upstream_artifact_fingerprints={
                "dataset_export": export_manifest.artifact_fingerprint,
            },
            execution_parameters={
                "content_hash": content_hash,
                "data_fingerprint": data_fingerprint,
                "row_count": int(len(normalized)),
                "unmatched_row_count": unmatched_row_count,
            },
            producer_code_fingerprint=producer.producer_code_fingerprint,
        )
    )
    upstream_artifacts = (
        UpstreamArtifactRef(
            artifact_kind=export_manifest.artifact_kind,
            artifact_id=export_manifest.export_id,
            artifact_fingerprint=export_manifest.artifact_fingerprint,
        ),
    )
    manifest = LabelSourceManifest(
        dataset_id=spec.dataset_id,
        export_id=spec.export_id,
        label_source_id=spec.label_source_id,
        source_kind=spec.source_kind,
        original_path=spec.source_path,
        content_hash=content_hash,
        data_fingerprint=data_fingerprint,
        join_key=spec.join_key,
        output_columns=spec.output_column_names,
        column_mapping=_column_mapping_payload(spec),
        dedupe_policy=spec.dedupe_policy,
        parser_version=spec.parser_version,
        upstream_artifacts=upstream_artifacts,
        row_count=int(len(normalized)),
        unmatched_row_count=unmatched_row_count,
        produced_at_utc=utc_now_iso(),
        artifact_fingerprint=artifact_fingerprint,
        producer=producer,
        producer_git_sha=producer_git_sha,
    )
    write_manifest(
        manifest,
        label_source_manifest_path(
            spec.dataset_id,
            spec.export_id,
            spec.label_source_id,
            ml_lab_root=ml_lab_root,
        ),
    )
    return manifest


def import_label_source_from_spec_file(
    label_source_spec_path: Path,
    *,
    export_id: str | None = None,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> LabelSourceManifest:
    """Load one label-source spec from disk and import its canonical artifact."""

    spec = load_label_source_spec_file(label_source_spec_path)
    if export_id is not None:
        spec = spec.model_copy(update={"export_id": export_id})
    return import_label_source(
        spec,
        ml_lab_root=ml_lab_root,
        repo_root=repo_root,
    )
