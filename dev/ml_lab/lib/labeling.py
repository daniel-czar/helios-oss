"""Run 3a label-view materialization for the ML lab workspace."""

from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import pandas as pd

from dev.ml_lab.lib.artifacts import write_manifest
from dev.ml_lab.lib.bootstrap_common import (
    CURATED_R_REALIZABLE_TABLE,
    RAW_AUTO_LABELS_TABLE,
    RAW_POOL_MEMBERSHIP_TABLE,
    RAW_POOL_METADATA_TABLE,
    build_producer_manifest,
    ensure_path_absent,
    load_label_spec_file,
    read_dataset_export_manifest,
    read_label_source_manifest,
    read_parquet,
    read_representation_manifest,
    read_target_matrix_manifest,
    utc_now_iso,
    write_parquet_dataframe,
)
from dev.ml_lab.lib.fingerprints import (
    SemanticFingerprintInput,
    normalize_semantic_payload,
    semantic_fingerprint,
)
from dev.ml_lab.lib.label_sources import label_source_data_fingerprint
from dev.ml_lab.lib.manifests import (
    LabelSourceManifest,
    LabelViewManifest,
    UpstreamArtifactRef,
)
from dev.ml_lab.lib.paths import (
    ML_LAB_ROOT,
    REPO_ROOT,
    SCRIPTS_ROOT,
    dataset_export_table_file_path,
    label_source_data_path,
    label_view_data_path,
    label_view_manifest_path,
    label_view_path,
    representation_pool_data_path,
    target_matrix_data_path,
)
from dev.ml_lab.lib.specs.labels import LabelSpec
from helios.scam_gate.predicates import (
    DEFAULT_SAME_SLOT_WHALE_USD,
    DEFAULT_SUPPLY_EVIDENCE_RATIO,
    DEFAULT_SUPPLY_HARD_BLOCK_RATIO,
    LABEL_BLACKLISTED_CREATOR,
    LABEL_SAME_SLOT_COORDINATED,
    LABEL_SAME_SLOT_WHALE,
    LABEL_SUPPLY_OUTSIDE_POOL,
    PREDICATE_VERSION,
    is_supply_outside_pool_applicable,
)

SCAM_TAGS = frozenset(
    {
        "same_block_self_snipe",
        "wash_trading_or_sybil",
        "supply_outside_pool",
    }
)
SCAM_GATE_REPLAY_FIELD_PREFIX = "scam_gate_replay_"
SCAM_GATE_REPLAY_SOURCE_V2 = "freeze_compatible_partial_replay_v1"
SCAM_GATE_REPLAY_SOURCE_V3 = "same_slot_single_tx_replay_v1"
SCAM_GATE_SUPPLY_HARD_BLOCK_RATIO = DEFAULT_SUPPLY_HARD_BLOCK_RATIO
SCAM_GATE_SUPPLY_EVIDENCE_RATIO = DEFAULT_SUPPLY_EVIDENCE_RATIO
SCAM_GATE_SAME_SLOT_WHALE_USD = DEFAULT_SAME_SLOT_WHALE_USD
SCAM_GATE_UNSUPPORTED_RULES = (
    LABEL_BLACKLISTED_CREATOR,
    LABEL_SAME_SLOT_COORDINATED,
)


class LabelMaterializationError(ValueError):
    """Raised when label-view materialization cannot complete cleanly."""


@dataclass(frozen=True)
class AutoLabelInfo:
    """Collapsed auto-label info for one pool."""

    auto_tags: str
    scam_flag: int
    scam_source: str
    reasons: dict[str, Any]
    same_slot_window_max_single_tx_usd: Decimal | None = None
    same_slot_window_source: str | None = None
    same_slot_window_missing_reason: str | None = None


@dataclass(frozen=True)
class PoolMetadataInfo:
    """Collapsed pool-metadata info for one pool."""

    program_id: str | None


def _declared_output_columns(label_spec: LabelSpec) -> tuple[str, ...]:
    """Return the label-view output columns in declared order."""

    return tuple(column.name for column in label_spec.output_columns)


def _label_spec_requests_scam_gate_replay_fields(label_spec: LabelSpec) -> bool:
    """Return whether the label spec declares the v2 replay sidecars."""

    return any(
        column_name.startswith(SCAM_GATE_REPLAY_FIELD_PREFIX)
        for column_name in _declared_output_columns(label_spec)
    )


def _label_spec_requires_v3_same_slot_sidecar(label_spec: LabelSpec) -> bool:
    """Return whether the label spec expects the v3 replay-sidecar contract."""

    return label_spec.label_view_id == "r_realizable_scam_v3"


def _validate_label_spec_runtime_contract(label_spec: LabelSpec) -> tuple[str, ...]:
    """Validate the runtime-enforceable parts of a label spec."""

    if label_spec.manual_override_sources:
        raise LabelMaterializationError(
            "manual_override_sources are not supported during Run 3a label materialization"
        )
    return _declared_output_columns(label_spec)


def _load_pool_membership(
    *,
    dataset_id: str,
    export_id: str,
    ml_lab_root: Path,
) -> list[str]:
    """Load the frozen membership oracle rows from the export."""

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
        raise LabelMaterializationError(
            "frozen membership table is missing 'pool_address'"
        )
    return [str(value) for value in frame["pool_address"].dropna().tolist()]


def _load_unique_pool_membership_frame(
    *,
    dataset_id: str,
    export_id: str,
    ml_lab_root: Path,
) -> pd.DataFrame:
    """Load the frozen membership as a strict one-row-per-pool frame."""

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
        raise LabelMaterializationError(
            "frozen membership table is missing 'pool_address'"
        )
    if frame["pool_address"].isna().any():
        raise LabelMaterializationError(
            "frozen membership table contains null pool_address rows"
        )
    result = pd.DataFrame({"pool_address": frame["pool_address"].astype(str)})
    _validate_unique_pool_addresses(result, context="frozen membership table")
    return result


def _validate_unique_pool_addresses(frame: pd.DataFrame, *, context: str) -> None:
    """Fail closed when a frame is not one-row-per-pool-address."""

    if "pool_address" not in frame.columns:
        raise LabelMaterializationError(f"{context} is missing 'pool_address'")
    if frame["pool_address"].isna().any():
        raise LabelMaterializationError(f"{context} contains null pool_address rows")
    pool_addresses = frame["pool_address"].astype(str)
    if pool_addresses.str.strip().eq("").any():
        raise LabelMaterializationError(f"{context} contains blank pool_address rows")
    if pool_addresses.duplicated(keep=False).any():
        duplicates = sorted(
            pool_addresses.loc[pool_addresses.duplicated(keep=False)]
            .dropna()
            .unique()
            .tolist()
        )
        raise LabelMaterializationError(
            f"{context} contains duplicate pool_address rows: {duplicates}"
        )


def _target_column_semantics_payload(
    label_spec: LabelSpec,
) -> dict[str, dict[str, object]]:
    """Return target semantics declared by the label spec for manifest lineage."""

    payload: dict[str, dict[str, object]] = {}
    for column in label_spec.output_columns:
        if column.target_semantics is None:
            continue
        payload[column.name] = column.target_semantics.model_dump(
            mode="json",
            exclude_none=True,
        )
    return payload


def _label_spec_uses_artifact_sources(label_spec: LabelSpec) -> bool:
    """Return whether a label view should be materialized from artifact joins."""

    return bool(label_spec.target_matrix_sources or label_spec.imported_label_sources)


def _load_target_matrix_source_frame(
    label_spec: LabelSpec,
    source_columns: list[str],
    target_matrix_id: str,
    *,
    dataset_id: str,
    export_id: str,
    membership: pd.DataFrame,
    ml_lab_root: Path,
) -> tuple[pd.DataFrame, UpstreamArtifactRef, str]:
    """Load and validate one target-matrix source for label materialization."""

    manifest = read_target_matrix_manifest(
        dataset_id,
        export_id,
        target_matrix_id,
        ml_lab_root=ml_lab_root,
    )
    if manifest.dataset_id != dataset_id or manifest.export_id != export_id:
        raise LabelMaterializationError(
            f"target matrix '{target_matrix_id}' does not match label view dataset/export"
        )
    missing_manifest_columns = sorted(
        set(source_columns) - set(manifest.output_columns)
    )
    if missing_manifest_columns:
        raise LabelMaterializationError(
            f"target matrix '{target_matrix_id}' manifest is missing columns: {missing_manifest_columns}"
        )
    output_columns_by_name = {
        column.name: column for column in label_spec.output_columns
    }
    recipe_cutoffs = set(manifest.recipe_parameters.get("cutoff_minutes", []))
    for column_name in source_columns:
        column_spec = output_columns_by_name[column_name]
        if column_spec.target_semantics is None:
            raise LabelMaterializationError(
                f"target-derived column '{column_name}' is missing target_semantics"
            )
        semantics = column_spec.target_semantics
        if semantics.source_target_matrix_id != manifest.target_matrix_id:
            raise LabelMaterializationError(
                f"target semantics for '{column_name}' do not match source target matrix '{manifest.target_matrix_id}'"
            )
        if semantics.target_recipe_id != manifest.target_recipe_id:
            raise LabelMaterializationError(
                f"target semantics for '{column_name}' target_recipe_id '{semantics.target_recipe_id}' "
                f"does not match target matrix recipe '{manifest.target_recipe_id}'"
            )
        if recipe_cutoffs and semantics.cutoff_minutes not in recipe_cutoffs:
            raise LabelMaterializationError(
                f"target semantics for '{column_name}' cutoff {semantics.cutoff_minutes}m "
                f"is not present in target matrix recipe cutoffs {sorted(recipe_cutoffs)}"
            )

    frame = read_parquet(
        target_matrix_data_path(
            dataset_id,
            export_id,
            target_matrix_id,
            ml_lab_root=ml_lab_root,
        )
    )
    _validate_unique_pool_addresses(
        frame,
        context=f"target matrix '{target_matrix_id}'",
    )
    missing_data_columns = sorted(set(source_columns) - set(frame.columns))
    if missing_data_columns:
        raise LabelMaterializationError(
            f"target matrix '{target_matrix_id}' data is missing columns: {missing_data_columns}"
        )
    membership_keys = set(membership["pool_address"].astype(str))
    target_keys = set(frame["pool_address"].astype(str))
    if target_keys != membership_keys:
        missing = sorted(membership_keys - target_keys)[:10]
        extra = sorted(target_keys - membership_keys)[:10]
        raise LabelMaterializationError(
            f"target matrix '{target_matrix_id}' pool_address set does not match frozen membership "
            f"(missing sample={missing}, extra sample={extra})"
        )
    return (
        frame.loc[:, ["pool_address", *source_columns]].copy(),
        UpstreamArtifactRef(
            artifact_kind=manifest.artifact_kind,
            artifact_id=manifest.target_matrix_id,
            artifact_fingerprint=manifest.artifact_fingerprint,
        ),
        manifest.artifact_fingerprint,
    )


def _load_imported_label_source_frame(
    label_source_id: str,
    columns: list[str],
    *,
    dataset_id: str,
    export_id: str,
    ml_lab_root: Path,
) -> tuple[pd.DataFrame, UpstreamArtifactRef, LabelSourceManifest]:
    """Load and validate one imported label-source artifact."""

    manifest = read_label_source_manifest(
        dataset_id,
        export_id,
        label_source_id,
        ml_lab_root=ml_lab_root,
    )
    if manifest.dataset_id != dataset_id or manifest.export_id != export_id:
        raise LabelMaterializationError(
            f"label source '{label_source_id}' does not match label view dataset/export"
        )
    missing_manifest_columns = sorted(set(columns) - set(manifest.output_columns))
    if missing_manifest_columns:
        raise LabelMaterializationError(
            f"label source '{label_source_id}' manifest is missing columns: {missing_manifest_columns}"
        )
    frame = read_parquet(
        label_source_data_path(
            dataset_id,
            export_id,
            label_source_id,
            ml_lab_root=ml_lab_root,
        )
    )
    _validate_unique_pool_addresses(
        frame,
        context=f"label source '{label_source_id}'",
    )
    if int(len(frame)) != manifest.row_count:
        raise LabelMaterializationError(
            f"label source '{label_source_id}' row_count drifted from manifest "
            f"({len(frame)} != {manifest.row_count})"
        )
    data_fingerprint = label_source_data_fingerprint(frame)
    if data_fingerprint != manifest.data_fingerprint:
        raise LabelMaterializationError(
            f"label source '{label_source_id}' data_fingerprint drifted from manifest"
        )
    missing_data_columns = sorted(set(columns) - set(frame.columns))
    if missing_data_columns:
        raise LabelMaterializationError(
            f"label source '{label_source_id}' data is missing columns: {missing_data_columns}"
        )
    return (
        frame.loc[:, ["pool_address", *columns]].copy(),
        UpstreamArtifactRef(
            artifact_kind=manifest.artifact_kind,
            artifact_id=manifest.label_source_id,
            artifact_fingerprint=manifest.artifact_fingerprint,
        ),
        manifest,
    )


def _parse_auto_tags(value: Any) -> list[str]:
    """Parse one exported auto-tag payload into a sorted list."""

    if value is None:
        return []
    if isinstance(value, float) and pd.isna(value):
        return []
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return []
        if stripped.startswith("["):
            parsed = json.loads(stripped)
            if isinstance(parsed, list):
                return sorted(str(tag) for tag in parsed)
        return sorted(tag for tag in stripped.split(",") if tag)
    if isinstance(value, list):
        return sorted(str(tag) for tag in value)
    return []


def _parse_json_object(value: Any) -> dict[str, Any]:
    """Parse one JSON-like mapping payload from the frozen export."""

    if value is None:
        return {}
    if isinstance(value, float) and pd.isna(value):
        return {}
    if isinstance(value, dict):
        return {str(key): nested_value for key, nested_value in value.items()}
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return {}
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError:
            return {}
        if isinstance(parsed, dict):
            return {str(key): nested_value for key, nested_value in parsed.items()}
    return {}


def _parse_decimal(value: Any) -> Decimal | None:
    """Parse one numeric or numeric-like value into a Decimal."""

    if value is None:
        return None
    if isinstance(value, float) and pd.isna(value):
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        try:
            return Decimal(stripped)
        except InvalidOperation:
            return None
    return None


def _parse_optional_text(value: Any) -> str | None:
    """Parse one optional text payload, normalizing null-like values away."""

    if value is None:
        return None
    if isinstance(value, float) and pd.isna(value):
        return None
    text = str(value).strip()
    if not text or text.lower() == "nan":
        return None
    return text


def _serialize_auto_tags(tags: list[str]) -> str:
    """Serialize weak v1 auto-tags without changing their historical semantics."""

    return ",".join(tags)


def _collapsed_replay_tags(tags: list[str]) -> str:
    """Collapse replay tag collections into a stable deduplicated string form."""

    return ",".join(sorted(set(tags)))


def _load_auto_label_map(
    *,
    dataset_id: str,
    export_id: str,
    ml_lab_root: Path,
    include_reasons: bool,
) -> dict[str, AutoLabelInfo]:
    """Load the frozen auto-label reference rows keyed by pool address."""

    frame = read_parquet(
        dataset_export_table_file_path(
            dataset_id,
            export_id,
            "raw",
            RAW_AUTO_LABELS_TABLE,
            ml_lab_root=ml_lab_root,
        )
    )
    label_map: dict[str, AutoLabelInfo] = {}
    for row in frame.to_dict(orient="records"):
        pool_address = row.get("pool_address")
        if pool_address is None:
            continue
        tags = _parse_auto_tags(row.get("auto_tags_json") or row.get("auto_tags"))
        tag_text = _serialize_auto_tags(tags)
        label_map[str(pool_address)] = AutoLabelInfo(
            auto_tags=tag_text,
            scam_flag=1 if any(tag in SCAM_TAGS for tag in tags) else 0,
            scam_source="auto",
            reasons=(
                _parse_json_object(row.get("reasons_json")) if include_reasons else {}
            ),
            same_slot_window_max_single_tx_usd=_parse_decimal(
                row.get("same_slot_window_max_single_tx_usd")
            ),
            same_slot_window_source=_parse_optional_text(
                row.get("same_slot_window_source")
            ),
            same_slot_window_missing_reason=_parse_optional_text(
                row.get("same_slot_window_missing_reason")
            ),
        )
    return label_map


def _load_pool_metadata_map(
    *,
    dataset_id: str,
    export_id: str,
    ml_lab_root: Path,
) -> dict[str, PoolMetadataInfo]:
    """Load the frozen pool-metadata rows keyed by pool address."""

    frame = read_parquet(
        dataset_export_table_file_path(
            dataset_id,
            export_id,
            "raw",
            RAW_POOL_METADATA_TABLE,
            ml_lab_root=ml_lab_root,
        )
    )
    metadata_map: dict[str, PoolMetadataInfo] = {}
    for row in frame.to_dict(orient="records"):
        pool_address = row.get("pool_address")
        if pool_address is None:
            continue
        program_id_value = row.get("program_id")
        metadata_map[str(pool_address)] = PoolMetadataInfo(
            program_id=(
                str(program_id_value)
                if program_id_value is not None and not pd.isna(program_id_value)
                else None
            )
        )
    return metadata_map


def _load_min_liquidity_threshold(
    *,
    dataset_id: str,
    export_id: str,
    ml_lab_root: Path,
) -> float:
    """Load the canonical realizability threshold from the frozen export."""

    frame = read_parquet(
        dataset_export_table_file_path(
            dataset_id,
            export_id,
            "curated",
            CURATED_R_REALIZABLE_TABLE,
            ml_lab_root=ml_lab_root,
        )
    )
    if "min_liq_threshold_used" not in frame.columns:
        raise LabelMaterializationError(
            "frozen r_realizable reference is missing 'min_liq_threshold_used'"
        )
    values = (
        pd.to_numeric(frame["min_liq_threshold_used"], errors="coerce")
        .dropna()
        .unique()
    )
    if len(values) != 1:
        raise LabelMaterializationError(
            "expected exactly one frozen min_liq_threshold_used value in the export"
        )
    return float(values[0])


def _scam_gate_replay_fields(
    *,
    auto_label_info: AutoLabelInfo,
    pool_metadata_info: PoolMetadataInfo,
    require_v3_same_slot_sidecar: bool,
) -> dict[str, Any]:
    """Return the deterministic Workstream E replay sidecars for one pool."""

    block_tags: list[str] = []
    evidence_tags: list[str] = []
    missing_rules = list(SCAM_GATE_UNSUPPORTED_RULES)
    data_gaps: list[str] = []
    reasons = auto_label_info.reasons

    same_slot_reason = reasons.get("same_block_self_snipe")
    same_slot_payload: dict[str, Any] = (
        same_slot_reason if isinstance(same_slot_reason, dict) else {}
    )
    replay_source = SCAM_GATE_REPLAY_SOURCE_V2
    if require_v3_same_slot_sidecar:
        replay_source = SCAM_GATE_REPLAY_SOURCE_V3
        same_slot_single_tx_max = auto_label_info.same_slot_window_max_single_tx_usd
        if same_slot_single_tx_max is not None:
            if same_slot_single_tx_max >= SCAM_GATE_SAME_SLOT_WHALE_USD:
                block_tags.append(LABEL_SAME_SLOT_WHALE)
        else:
            data_gaps.append(LABEL_SAME_SLOT_WHALE)
    else:
        top_wallet_buy_usd = _parse_decimal(same_slot_payload.get("top_wallet_buy_usd"))
        if top_wallet_buy_usd is not None:
            if top_wallet_buy_usd >= SCAM_GATE_SAME_SLOT_WHALE_USD:
                block_tags.append(LABEL_SAME_SLOT_WHALE)
        else:
            total_buy_usd = _parse_decimal(
                same_slot_payload.get("buy_usd_total")
                or same_slot_payload.get("total_buy_usd")
            )
            if total_buy_usd is None or total_buy_usd >= SCAM_GATE_SAME_SLOT_WHALE_USD:
                data_gaps.append(LABEL_SAME_SLOT_WHALE)

    if pool_metadata_info.program_id is None:
        data_gaps.append(LABEL_SUPPLY_OUTSIDE_POOL)
    elif is_supply_outside_pool_applicable(pool_metadata_info.program_id):
        supply_reason = reasons.get("supply_outside_pool")
        supply_payload: dict[str, Any] = (
            supply_reason if isinstance(supply_reason, dict) else {}
        )
        supply_ratio = _parse_decimal(supply_payload.get("ratio"))
        if supply_ratio is None:
            data_gaps.append(LABEL_SUPPLY_OUTSIDE_POOL)
        elif supply_ratio < SCAM_GATE_SUPPLY_HARD_BLOCK_RATIO:
            block_tags.append(LABEL_SUPPLY_OUTSIDE_POOL)
        elif supply_ratio < SCAM_GATE_SUPPLY_EVIDENCE_RATIO:
            evidence_tags.append(LABEL_SUPPLY_OUTSIDE_POOL)

    return {
        "scam_gate_replay_flag": 1 if block_tags else 0,
        "scam_gate_replay_block_tags": _collapsed_replay_tags(block_tags),
        "scam_gate_replay_evidence_tags": _collapsed_replay_tags(evidence_tags),
        "scam_gate_replay_missing_rules": _collapsed_replay_tags(missing_rules),
        "scam_gate_replay_data_gaps": _collapsed_replay_tags(data_gaps),
        "scam_gate_replay_source": replay_source,
        "scam_gate_replay_predicate_version": PREDICATE_VERSION,
    }


def _empty_label_row(
    pool_address: str,
    *,
    export_id: str,
    representation_id: str,
    label_spec: LabelSpec,
    min_liq_threshold_used: float,
    auto_label_info: AutoLabelInfo,
    pool_metadata_info: PoolMetadataInfo,
) -> dict[str, Any]:
    """Return the empty/baseline-missing label row for one pool."""

    row = {
        "pool_address": pool_address,
        "source_export_id": export_id,
        "source_representation_id": representation_id,
        "label_spec_id": label_spec.label_view_id,
        "r_realizable": None,
        "r_realizable_ts": None,
        "ath_raw": None,
        "ath_raw_ts": None,
        "liq_at_r_realizable": None,
        "liq_at_ath_raw": None,
        "min_liq_threshold_used": min_liq_threshold_used,
        "n_realizable_windows": 0,
        "n_total_windows": 0,
        "baseline_missing": True,
        "r_matches_ath": False,
        "scam_flag": auto_label_info.scam_flag,
        "auto_tags": auto_label_info.auto_tags,
        "scam_source": auto_label_info.scam_source,
    }
    if _label_spec_requests_scam_gate_replay_fields(label_spec):
        row.update(
            _scam_gate_replay_fields(
                auto_label_info=auto_label_info,
                pool_metadata_info=pool_metadata_info,
                require_v3_same_slot_sidecar=_label_spec_requires_v3_same_slot_sidecar(
                    label_spec
                ),
            )
        )
    return row


def _compute_label_row(
    pool_address: str,
    representation_frame: pd.DataFrame,
    *,
    export_id: str,
    representation_id: str,
    label_spec: LabelSpec,
    min_liq_threshold_used: float,
    auto_label_info: AutoLabelInfo,
    pool_metadata_info: PoolMetadataInfo,
) -> dict[str, Any]:
    """Compute one label-view row from the dense-grid representation."""

    if representation_frame.empty:
        return _empty_label_row(
            pool_address,
            export_id=export_id,
            representation_id=representation_id,
            label_spec=label_spec,
            min_liq_threshold_used=min_liq_threshold_used,
            auto_label_info=auto_label_info,
            pool_metadata_info=pool_metadata_info,
        )

    working = representation_frame.copy()
    working["multiple"] = pd.to_numeric(working["multiple"], errors="coerce")
    working["liquidity_usd_locf"] = pd.to_numeric(
        working["liquidity_usd_locf"],
        errors="coerce",
    )
    if "window_end" in working.columns:
        working["window_end"] = working["window_end"].astype(str)
    post_baseline = working.loc[working["multiple"].notna()].copy()
    if post_baseline.empty:
        return _empty_label_row(
            pool_address,
            export_id=export_id,
            representation_id=representation_id,
            label_spec=label_spec,
            min_liq_threshold_used=min_liq_threshold_used,
            auto_label_info=auto_label_info,
            pool_metadata_info=pool_metadata_info,
        )

    post_baseline = post_baseline.sort_values(
        ["multiple", "window_end"],
        ascending=[False, True],
    ).reset_index(drop=True)
    ath_row = post_baseline.iloc[0]
    ath_raw = float(ath_row["multiple"])
    ath_raw_ts = ath_row["window_end"]
    liq_at_ath_raw = (
        float(ath_row["liquidity_usd_locf"])
        if pd.notna(ath_row["liquidity_usd_locf"])
        else None
    )

    realizable = post_baseline.loc[
        post_baseline["liquidity_usd_locf"].notna()
        & (post_baseline["liquidity_usd_locf"] >= min_liq_threshold_used)
    ].copy()
    if realizable.empty:
        return {
            **_empty_label_row(
                pool_address,
                export_id=export_id,
                representation_id=representation_id,
                label_spec=label_spec,
                min_liq_threshold_used=min_liq_threshold_used,
                auto_label_info=auto_label_info,
                pool_metadata_info=pool_metadata_info,
            ),
            "ath_raw": ath_raw,
            "ath_raw_ts": ath_raw_ts,
            "liq_at_ath_raw": liq_at_ath_raw,
            "n_total_windows": int(len(post_baseline)),
            "baseline_missing": False,
        }

    realizable = realizable.sort_values(
        ["multiple", "window_end"],
        ascending=[False, True],
    ).reset_index(drop=True)
    realizable_row = realizable.iloc[0]
    r_realizable = float(realizable_row["multiple"])
    r_realizable_ts = realizable_row["window_end"]
    liq_at_r_realizable = (
        float(realizable_row["liquidity_usd_locf"])
        if pd.notna(realizable_row["liquidity_usd_locf"])
        else None
    )

    row = {
        "pool_address": pool_address,
        "source_export_id": export_id,
        "source_representation_id": representation_id,
        "label_spec_id": label_spec.label_view_id,
        "r_realizable": r_realizable,
        "r_realizable_ts": r_realizable_ts,
        "ath_raw": ath_raw,
        "ath_raw_ts": ath_raw_ts,
        "liq_at_r_realizable": liq_at_r_realizable,
        "liq_at_ath_raw": liq_at_ath_raw,
        "min_liq_threshold_used": min_liq_threshold_used,
        "n_realizable_windows": int(len(realizable)),
        "n_total_windows": int(len(post_baseline)),
        "baseline_missing": False,
        "r_matches_ath": bool(
            r_realizable == ath_raw and r_realizable_ts == ath_raw_ts
        ),
        "scam_flag": auto_label_info.scam_flag,
        "auto_tags": auto_label_info.auto_tags,
        "scam_source": auto_label_info.scam_source,
    }
    if _label_spec_requests_scam_gate_replay_fields(label_spec):
        row.update(
            _scam_gate_replay_fields(
                auto_label_info=auto_label_info,
                pool_metadata_info=pool_metadata_info,
                require_v3_same_slot_sidecar=_label_spec_requires_v3_same_slot_sidecar(
                    label_spec
                ),
            )
        )
    return row


def _materialize_artifact_label_view(
    label_spec: LabelSpec,
    *,
    dataset_id: str,
    export_id: str,
    ml_lab_root: Path,
    repo_root: Path,
) -> LabelViewManifest:
    """Materialize a research label view from target matrices and imported sources."""

    declared_output_columns = _validate_label_spec_runtime_contract(label_spec)
    export_manifest = read_dataset_export_manifest(
        dataset_id,
        export_id,
        ml_lab_root=ml_lab_root,
    )

    label_root = label_view_path(
        dataset_id,
        label_spec.label_view_id,
        ml_lab_root=ml_lab_root,
    )
    ensure_path_absent(label_root)
    label_root.mkdir(parents=True, exist_ok=False)

    membership = _load_unique_pool_membership_frame(
        dataset_id=dataset_id,
        export_id=export_id,
        ml_lab_root=ml_lab_root,
    )
    label_frame = membership.copy()
    label_frame["source_export_id"] = export_id
    label_frame["label_spec_id"] = label_spec.label_view_id

    upstream_artifacts: list[UpstreamArtifactRef] = [
        UpstreamArtifactRef(
            artifact_kind=export_manifest.artifact_kind,
            artifact_id=export_manifest.export_id,
            artifact_fingerprint=export_manifest.artifact_fingerprint,
        )
    ]
    upstream_fingerprints: dict[str, str] = {
        "dataset_export": export_manifest.artifact_fingerprint,
    }
    merge_semantics: list[dict[str, object]] = []

    for source_ref in label_spec.target_matrix_sources:
        source_frame, upstream_ref, fingerprint = _load_target_matrix_source_frame(
            label_spec,
            source_ref.columns,
            source_ref.target_matrix_id,
            dataset_id=dataset_id,
            export_id=export_id,
            membership=membership,
            ml_lab_root=ml_lab_root,
        )
        label_frame = label_frame.merge(
            source_frame,
            on="pool_address",
            how="left",
            validate="one_to_one",
        )
        upstream_artifacts.append(upstream_ref)
        upstream_fingerprints[f"target_matrix:{source_ref.target_matrix_id}"] = (
            fingerprint
        )
        merge_semantics.append(
            {
                "source_kind": "target_matrix",
                "source_id": source_ref.target_matrix_id,
                "columns": list(source_ref.columns),
                "merge_semantics": source_ref.merge_semantics,
            }
        )

    for source_ref in label_spec.imported_label_sources:
        source_frame, upstream_ref, source_manifest = _load_imported_label_source_frame(
            source_ref.label_source_id,
            source_ref.columns,
            dataset_id=dataset_id,
            export_id=export_id,
            ml_lab_root=ml_lab_root,
        )
        if (
            source_manifest.unmatched_row_count > 0
            and source_ref.unmatched_row_policy == "fail"
        ):
            raise LabelMaterializationError(
                f"label source '{source_ref.label_source_id}' has "
                f"{source_manifest.unmatched_row_count} unmatched rows; declare "
                "unmatched_row_policy='ignore_with_provenance' to consume it explicitly"
            )
        label_frame = label_frame.merge(
            source_frame,
            on="pool_address",
            how="left",
            validate="one_to_one",
        )
        for column_name, fill_value in source_ref.fill_values.items():
            label_frame[column_name] = label_frame[column_name].fillna(fill_value)
            if isinstance(fill_value, int) and label_frame[column_name].notna().all():
                label_frame[column_name] = label_frame[column_name].astype("int64")
        upstream_artifacts.append(upstream_ref)
        upstream_fingerprints[f"label_source:{source_ref.label_source_id}"] = (
            source_manifest.artifact_fingerprint
        )
        merge_semantics.append(
            {
                "source_kind": "label_source",
                "source_id": source_ref.label_source_id,
                "columns": list(source_ref.columns),
                "fill_values": dict(source_ref.fill_values),
                "merge_semantics": source_ref.merge_semantics,
                "row_count": source_manifest.row_count,
                "matched_row_count": (
                    source_manifest.row_count - source_manifest.unmatched_row_count
                ),
                "unmatched_row_count": source_manifest.unmatched_row_count,
                "unmatched_row_policy": source_ref.unmatched_row_policy,
            }
        )

    _validate_unique_pool_addresses(
        label_frame,
        context=f"label view '{label_spec.label_view_id}'",
    )
    actual_columns = tuple(str(column) for column in label_frame.columns)
    missing_source_columns = sorted(
        set(label_spec.source_columns) - set(actual_columns)
    )
    if missing_source_columns:
        raise LabelMaterializationError(
            "materialized label view is missing required source_columns: "
            + ", ".join(missing_source_columns)
        )
    missing_output_columns = sorted(set(declared_output_columns) - set(actual_columns))
    unexpected_output_columns = sorted(
        set(actual_columns) - set(declared_output_columns)
    )
    if missing_output_columns or unexpected_output_columns:
        details: list[str] = []
        if missing_output_columns:
            details.append(f"missing columns {missing_output_columns}")
        if unexpected_output_columns:
            details.append(f"unexpected columns {unexpected_output_columns}")
        raise LabelMaterializationError(
            "materialized label view does not match declared output_columns: "
            + "; ".join(details)
        )

    label_frame = label_frame.loc[:, list(declared_output_columns)]
    write_parquet_dataframe(
        label_frame,
        label_view_data_path(
            dataset_id,
            label_spec.label_view_id,
            ml_lab_root=ml_lab_root,
        ),
    )

    producer, producer_git_sha = build_producer_manifest(
        entrypoint_path=SCRIPTS_ROOT / "materialize_label_view.py",
        producer_module_paths=(
            Path(__file__),
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "bootstrap_common.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "paths.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "manifests.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "artifacts.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "fingerprints.py",
            REPO_ROOT / "dev" / "ml_lab" / "lib" / "specs" / "labels.py",
        ),
        repo_root=repo_root,
    )
    artifact_fingerprint = semantic_fingerprint(
        SemanticFingerprintInput(
            normalized_spec_payload=normalize_semantic_payload(
                label_spec.model_dump(mode="json", exclude_none=True)
            ),
            upstream_artifact_fingerprints=upstream_fingerprints,
            execution_parameters={
                "export_id": export_id,
                "source_mode": "target_matrix_and_imported_label_sources_v1",
                "merge_semantics": merge_semantics,
            },
            producer_code_fingerprint=producer.producer_code_fingerprint,
        )
    )
    manifest = LabelViewManifest(
        dataset_id=dataset_id,
        export_id=export_id,
        label_view_id=label_spec.label_view_id,
        output_columns=declared_output_columns,
        primary_outcome_field=label_spec.primary_outcome_field,
        weak_label_fields=tuple(label_spec.weak_label_fields),
        target_column_semantics=_target_column_semantics_payload(label_spec),
        label_source_merge_semantics=tuple(merge_semantics),
        upstream_artifacts=tuple(upstream_artifacts),
        row_count=int(len(label_frame)),
        produced_at_utc=utc_now_iso(),
        artifact_fingerprint=artifact_fingerprint,
        producer=producer,
        producer_git_sha=producer_git_sha,
    )
    write_manifest(
        manifest,
        label_view_manifest_path(
            dataset_id,
            label_spec.label_view_id,
            ml_lab_root=ml_lab_root,
        ),
    )
    return manifest


def materialize_label_view(
    label_spec: LabelSpec,
    *,
    dataset_id: str,
    export_id: str,
    representation_id: str,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> LabelViewManifest:
    """Materialize one export-scoped Run 3a label view."""

    if dataset_id != label_spec.dataset_id:
        raise LabelMaterializationError(
            f"dataset override '{dataset_id}' does not match label spec '{label_spec.dataset_id}'"
        )
    if export_id != label_spec.export_id:
        raise LabelMaterializationError(
            f"export override '{export_id}' does not match label spec '{label_spec.export_id}'"
        )
    if _label_spec_uses_artifact_sources(label_spec):
        return _materialize_artifact_label_view(
            label_spec,
            dataset_id=dataset_id,
            export_id=export_id,
            ml_lab_root=ml_lab_root,
            repo_root=repo_root,
        )
    declared_output_columns = _validate_label_spec_runtime_contract(label_spec)
    include_replay_fields = _label_spec_requests_scam_gate_replay_fields(label_spec)

    export_manifest = read_dataset_export_manifest(
        dataset_id,
        export_id,
        ml_lab_root=ml_lab_root,
    )
    representation_manifest = read_representation_manifest(
        dataset_id,
        export_id,
        representation_id,
        ml_lab_root=ml_lab_root,
    )

    label_root = label_view_path(
        dataset_id, label_spec.label_view_id, ml_lab_root=ml_lab_root
    )
    ensure_path_absent(label_root)
    label_root.mkdir(parents=True, exist_ok=False)

    pool_addresses = _load_pool_membership(
        dataset_id=dataset_id,
        export_id=export_id,
        ml_lab_root=ml_lab_root,
    )
    auto_label_map = _load_auto_label_map(
        dataset_id=dataset_id,
        export_id=export_id,
        ml_lab_root=ml_lab_root,
        include_reasons=include_replay_fields,
    )
    pool_metadata_map: dict[str, PoolMetadataInfo] = {}
    if include_replay_fields:
        pool_metadata_map = _load_pool_metadata_map(
            dataset_id=dataset_id,
            export_id=export_id,
            ml_lab_root=ml_lab_root,
        )
    min_liq_threshold_used = _load_min_liquidity_threshold(
        dataset_id=dataset_id,
        export_id=export_id,
        ml_lab_root=ml_lab_root,
    )

    rows: list[dict[str, Any]] = []
    for pool_address in pool_addresses:
        representation_path = representation_pool_data_path(
            dataset_id,
            export_id,
            representation_id,
            pool_address,
            ml_lab_root=ml_lab_root,
        )
        representation_frame = (
            read_parquet(representation_path)
            if representation_path.exists()
            else pd.DataFrame()
        )
        auto_label_info = auto_label_map.get(
            pool_address,
            AutoLabelInfo(auto_tags="", scam_flag=0, scam_source="auto", reasons={}),
        )
        pool_metadata_info = pool_metadata_map.get(
            pool_address,
            PoolMetadataInfo(program_id=None),
        )
        rows.append(
            _compute_label_row(
                pool_address,
                representation_frame,
                export_id=export_id,
                representation_id=representation_id,
                label_spec=label_spec,
                min_liq_threshold_used=min_liq_threshold_used,
                auto_label_info=auto_label_info,
                pool_metadata_info=pool_metadata_info,
            )
        )

    label_frame = (
        pd.DataFrame(rows).sort_values(["pool_address"]).reset_index(drop=True)
    )
    actual_columns = tuple(str(column) for column in label_frame.columns)
    missing_source_columns = sorted(
        set(label_spec.source_columns) - set(actual_columns)
    )
    if missing_source_columns:
        raise LabelMaterializationError(
            "materialized label view is missing required source_columns: "
            + ", ".join(missing_source_columns)
        )
    missing_output_columns = sorted(set(declared_output_columns) - set(actual_columns))
    unexpected_output_columns = sorted(
        set(actual_columns) - set(declared_output_columns)
    )
    if missing_output_columns or unexpected_output_columns:
        details: list[str] = []
        if missing_output_columns:
            details.append(f"missing columns {missing_output_columns}")
        if unexpected_output_columns:
            details.append(f"unexpected columns {unexpected_output_columns}")
        raise LabelMaterializationError(
            "materialized label view does not match declared output_columns: "
            + "; ".join(details)
        )
    label_frame = label_frame.loc[:, list(declared_output_columns)]
    write_parquet_dataframe(
        label_frame,
        label_view_data_path(
            dataset_id,
            label_spec.label_view_id,
            ml_lab_root=ml_lab_root,
        ),
    )

    producer_module_paths = [
        Path(__file__),
        REPO_ROOT / "dev" / "ml_lab" / "lib" / "bootstrap_common.py",
        REPO_ROOT / "dev" / "ml_lab" / "lib" / "paths.py",
        REPO_ROOT / "dev" / "ml_lab" / "lib" / "manifests.py",
        REPO_ROOT / "dev" / "ml_lab" / "lib" / "artifacts.py",
        REPO_ROOT / "dev" / "ml_lab" / "lib" / "fingerprints.py",
    ]
    if include_replay_fields:
        producer_module_paths.append(
            REPO_ROOT / "helios" / "scam_gate" / "predicates.py"
        )

    producer, producer_git_sha = build_producer_manifest(
        entrypoint_path=SCRIPTS_ROOT / "materialize_label_view.py",
        producer_module_paths=tuple(producer_module_paths),
        repo_root=repo_root,
    )
    upstream_artifacts = (
        UpstreamArtifactRef(
            artifact_kind=export_manifest.artifact_kind,
            artifact_id=export_manifest.export_id,
            artifact_fingerprint=export_manifest.artifact_fingerprint,
        ),
        UpstreamArtifactRef(
            artifact_kind=representation_manifest.artifact_kind,
            artifact_id=representation_manifest.representation_id,
            artifact_fingerprint=representation_manifest.artifact_fingerprint,
        ),
    )
    execution_parameters: dict[str, str | float] = {
        "export_id": export_id,
        "representation_id": representation_id,
        "min_liq_threshold_used": min_liq_threshold_used,
    }
    if include_replay_fields:
        execution_parameters.update(
            {
                "predicate_version": PREDICATE_VERSION,
                "scam_gate_replay_source": (
                    SCAM_GATE_REPLAY_SOURCE_V3
                    if _label_spec_requires_v3_same_slot_sidecar(label_spec)
                    else SCAM_GATE_REPLAY_SOURCE_V2
                ),
                "same_slot_whale_usd": str(SCAM_GATE_SAME_SLOT_WHALE_USD),
                "supply_hard_block_ratio": str(SCAM_GATE_SUPPLY_HARD_BLOCK_RATIO),
                "supply_evidence_ratio": str(SCAM_GATE_SUPPLY_EVIDENCE_RATIO),
            }
        )

    artifact_fingerprint = semantic_fingerprint(
        SemanticFingerprintInput(
            normalized_spec_payload=normalize_semantic_payload(
                label_spec.model_dump(mode="json", exclude_none=True)
            ),
            upstream_artifact_fingerprints={
                "dataset_export": export_manifest.artifact_fingerprint,
                "derived_representation": representation_manifest.artifact_fingerprint,
            },
            execution_parameters=execution_parameters,
            producer_code_fingerprint=producer.producer_code_fingerprint,
        )
    )

    manifest = LabelViewManifest(
        dataset_id=dataset_id,
        export_id=export_id,
        label_view_id=label_spec.label_view_id,
        output_columns=declared_output_columns,
        primary_outcome_field=label_spec.primary_outcome_field,
        weak_label_fields=tuple(label_spec.weak_label_fields),
        upstream_artifacts=upstream_artifacts,
        row_count=int(len(label_frame)),
        produced_at_utc=utc_now_iso(),
        artifact_fingerprint=artifact_fingerprint,
        producer=producer,
        producer_git_sha=producer_git_sha,
    )
    write_manifest(
        manifest,
        label_view_manifest_path(
            dataset_id,
            label_spec.label_view_id,
            ml_lab_root=ml_lab_root,
        ),
    )
    return manifest


def materialize_label_view_from_spec_file(
    label_spec_path: Path,
    *,
    dataset_id: str,
    export_id: str,
    representation_id: str,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path = REPO_ROOT,
) -> LabelViewManifest:
    """Load a label spec from disk and materialize its label view."""

    label_spec = load_label_spec_file(label_spec_path)
    return materialize_label_view(
        label_spec,
        dataset_id=dataset_id,
        export_id=export_id,
        representation_id=representation_id,
        ml_lab_root=ml_lab_root,
        repo_root=repo_root,
    )
