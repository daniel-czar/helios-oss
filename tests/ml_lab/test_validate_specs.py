"""Tests for the ML lab spec validator."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import shutil
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
import yaml  # type: ignore[import-untyped]
from jsonschema import Draft202012Validator

from dev.ml_lab.lib.constants import SPEC_FAMILY_DIRS
from dev.ml_lab.lib.paths import spec_family_path
from dev.ml_lab.lib.specs.loaders import SpecLoaderError, load_all_specs
from dev.ml_lab.lib.specs.filtered_universes import (
    FilteredUniverseSpec,
    filtered_universe_cohort_fingerprint,
    filtered_universe_fingerprint,
)
from dev.ml_lab.lib.specs.replay_contracts import (
    REQUIRED_AUTO_TAGS,
    REQUIRED_REALIZABILITY_FIELDS,
    REQUIRED_REPLAY_METRIC_FIELDS,
    REQUIRED_REPLAY_SLICES,
    REQUIRED_WEAK_LABEL_SIDECARS,
    ReplayContractSpec,
    ThresholdReplayResultSetSpec,
)
from dev.ml_lab.lib.specs.research_families import ResearchFamilySplitProfileSpec
from dev.ml_lab.lib.specs.splits import SplitSpec
from dev.ml_lab.scripts.validate_specs import SpecValidationError, validate_spec_tree
from dev.ml_lab.lib.specs.validation import (
    _validate_replay_contracts,
    _validate_runtime_artifact_lineage,
)
from tests.ml_lab.bootstrap_test_helpers import (
    DENSE_GRID_SUMMARY_FEATURE_COLUMNS,
    DENSE_GRID_SUMMARY_HYBRID_FEATURE_COLUMNS,
    DENSE_GRID_SUMMARY_HYBRID_FEATURE_FRAME_ID,
    HYBRID_TRAJECTORY_FEATURE_COLUMNS,
    HYBRID_TRAJECTORY_FEATURE_FRAME_ID,
    TRAJECTORY_FEATURE_COLUMNS,
    build_bootstrap_fixture,
)


SPEC_ROOT = Path("dev/ml_lab/specs")
SPEC_SOURCE_ROOT = Path("dev/ml_lab/spec_sources")


def _synthetic_legacy_replay_payload() -> dict[str, Any]:
    """Return a private-data-free legacy contract for structural guard tests."""

    panel = {
        "definition": "synthetic score >= threshold",
        "denominator_rows": 10,
        "selected_rows": 5,
        "selected_rate": 0.5,
        "ge_2x_count": 2,
        "ge_2x_rate_of_all_rows": 0.4,
        "ge_2x_rate_of_non_null": 0.4,
        "median_r_realizable": 2.0,
        "capped_mean_r_realizable_cap_80": 2.5,
        "raw_mean_r_realizable_tail_sensitive": 2.5,
        "r_realizable_non_null_rows": 5,
        "r_realizable_null_rows": 0,
    }
    return {
        "schema_version": "v1",
        "status": "superseded",
        "superseded_by": "frontier_buy_xgb_promoted_replay_v1",
        "title": "Synthetic Legacy Replay Contract",
        "replay_contract_id": "synthetic_legacy_replay_v1",
        "notes": "Test-only contract containing no private lineage or empirical results.",
        "scope": "source_artifact_replay_only",
        "certification_scope": {
            "repo_declared_promoted_runtime_recipe": False,
            "render_or_production_runtime_certified": False,
            "note": "Synthetic structural validation only.",
        },
        "hard_boundaries": {
            "train_new_model": False,
            "deploy_or_promote_artifacts": False,
            "mutate_production_db": False,
            "mutate_render_services": False,
            "write_runtime_artifacts_or_registry_config": False,
            "change_live_runtime_gates": False,
        },
        "deployed_recipe": {
            "dataset_id": "helios_research_v1",
            "export_id": "export_seed_v1",
            "feature_frame_id": "behavior_trajectory_t15_v1",
            "label_view_id": "r_realizable_scam_v1",
            "model_id": "lgbm_buy_alt_v1",
            "split_id": "pool_split_seed42_v1",
            "source_run_id": "synthetic_source_run_v1",
            "source_model_artifact_id": "synthetic_model_artifact_v1",
            "source_prediction_artifact_id": "synthetic_prediction_artifact_v1",
            "decision_artifact_id": "synthetic_decision_artifact_v1",
            "runtime_model_artifact_name": "synthetic_runtime_model_v1",
            "runtime_conformal_artifact_name": "synthetic_conformal_companion_v1",
            "direct_exit_posture": "synthetic",
        },
        "runtime_artifacts": {
            "model": {
                "name": "synthetic_runtime_model_v1",
                "version": "v1.0",
                "path": "synthetic_runtime_model_v1.joblib",
                "source_artifact_id": "synthetic_model_artifact_v1",
            },
            "conformal": {
                "name": "synthetic_conformal_companion_v1",
                "version": "v1.0",
                "path": "synthetic_conformal_companion_v1.json",
                "source_artifact_id": "synthetic_prediction_artifact_v1",
                "companion_kind": "binary_threshold_conformal_v1",
                "positive_class_threshold": 0.6,
                "negative_class_threshold": 0.4,
            },
            "feature_order": {
                "name": "feature_order",
                "version": "v1.0",
                "path": "feature_order.json",
            },
        },
        "inputs": {
            "predictions": {
                "path": (
                    "synthetic/predictions/"
                    "synthetic_prediction_artifact_v1/predictions.parquet"
                ),
                "join_key": "pool_address",
                "score_column": "primary_value",
                "expected_rows": 10,
            },
            "labels": {
                "path": "synthetic/labels/labels.parquet",
                "join_key": "pool_address",
                "primary_outcome": "r_realizable",
                "weak_label_sidecars": sorted(REQUIRED_WEAK_LABEL_SIDECARS),
                "realizability_fields": sorted(REQUIRED_REALIZABILITY_FIELDS),
                "expected_min_liq_threshold_used": 5000.0,
            },
            "features": {
                "path": "synthetic/features/features.parquet",
                "join_key": "pool_address",
                "feature_frame_id": "behavior_trajectory_t15_v1",
                "entry_liquidity_source_column": "liquidity_usd_locf_step_03",
                "replay_alias": "entry_liquidity_usd",
                "expected_rows": 10,
            },
            "decision_artifact": {
                "path": "synthetic/decisions/decisions.parquet",
                "decision_artifact_id": "synthetic_decision_artifact_v1",
                "purpose": "Test-only structural lineage.",
            },
        },
        "thresholds": {
            "research_anchor": {
                "threshold_id": "research_anchor",
                "field": "primary_value",
                "comparator": ">=",
                "value": 0.5,
                "decision_artifact_id": "synthetic_decision_artifact_v1",
            },
            "runtime_singleton": {
                "threshold_id": "runtime_singleton",
                "field": "primary_value",
                "comparator": ">=",
                "value": 0.6,
            },
        },
        "live_buy_eligibility": {
            "eligibility_id": "live_buy_eligibility",
            "semantic": "Synthetic structural eligibility.",
            "conditions": [
                {"field": "primary_value", "comparator": ">=", "value": 0.6},
                {
                    "field": "entry_liquidity_usd",
                    "comparator": ">=",
                    "value": 5000.0,
                },
            ],
        },
        "population_disclosure": {
            "denominator": "Synthetic rows.",
            "selected_rows": "Synthetic threshold selection.",
            "null_label_rows_retained": True,
            "ge_2x_rates": "Synthetic rate.",
            "median_and_means": "Synthetic summaries.",
            "raw_mean_warning": "Synthetic raw mean is diagnostic only.",
        },
        "metric_contract": {
            "required_fields": sorted(REQUIRED_REPLAY_METRIC_FIELDS),
            "required_slices": sorted(REQUIRED_REPLAY_SLICES),
            "buy_side_r_realizable_capped_mean": 80.0,
            "raw_mean_tail_sensitive": True,
        },
        "historical_treatment_to_preserve": {
            "scam_flag": "Synthetic weak-label sidecar.",
            "auto_tags": sorted(REQUIRED_AUTO_TAGS),
            "realizability": "Synthetic realizability surface.",
            "min_liq_threshold_used": 5000.0,
            "reporting_cap": "Synthetic 80x reporting cap.",
            "label_cap": "No inferred label cap.",
            "sellside_cap_note": "Separate from buy-side metrics.",
        },
        "expected_results": {
            "research_anchor": dict(panel),
            "runtime_singleton": dict(panel),
            "live_buy_eligibility": dict(panel),
        },
        "join_contract": {
            "expected_joined_rows": 10,
            "expected_duplicate_pool_rows": 0,
            "expected_missing_entry_liquidity_rows": 0,
            "expected_missing_label_rows": 0,
            "expected_decision_selected_mismatches_at_research_threshold": 0,
            "expected_min_liq_threshold_used": 5000.0,
        },
    }


def test_xgb_replay_withheld_ids_preserve_canonical_paths() -> None:
    """Sanitized lineage IDs should still satisfy the validator's path contract."""

    contract_path = (
        SPEC_ROOT / "replay_contracts" / "frontier_buy_xgb_promoted_replay_v1.yaml"
    )
    payload = yaml.safe_load(contract_path.read_text(encoding="utf-8"))
    recipe = payload["deployed_recipe"]
    inputs = payload["inputs"]

    assert inputs["predictions"]["path"] == (
        "dev/ml_lab/artifacts/predictions/"
        f"{recipe['source_prediction_artifact_id']}/data/predictions.parquet"
    )
    assert inputs["labels"]["path"] == (
        f"dev/ml_lab/datasets/{recipe['dataset_id']}/labels/"
        f"{recipe['label_view_id']}/data/labels.parquet"
    )
    assert inputs["features"]["path"] == (
        f"dev/ml_lab/datasets/{recipe['dataset_id']}/features/"
        f"{recipe['feature_frame_id']}/data/features.parquet"
    )


def test_legacy_replay_schema_rejects_missing_weak_sidecar() -> None:
    """Legacy structural guards should remain covered without private artifacts."""

    payload = _synthetic_legacy_replay_payload()
    payload["inputs"]["labels"]["weak_label_sidecars"].remove("scam_source")

    with pytest.raises(ValueError, match="missing weak-label sidecars"):
        ReplayContractSpec.model_validate(payload)


def test_legacy_replay_schema_rejects_missing_required_slice() -> None:
    """Legacy metric contracts should retain their required audit slices."""

    payload = _synthetic_legacy_replay_payload()
    payload["metric_contract"]["required_slices"].remove("entry_liquidity_usd >= 5000")

    with pytest.raises(ValueError, match="missing required slices"):
        ReplayContractSpec.model_validate(payload)


def test_replay_contract_set_rejects_unknown_superseded_target() -> None:
    """Superseded contracts should resolve their successor in the loaded set."""

    loaded_specs = load_all_specs(SPEC_ROOT)
    payload = _synthetic_legacy_replay_payload()
    payload["superseded_by"] = "missing_successor"
    synthetic_contract = ReplayContractSpec.model_validate(payload)
    replay_contracts = {
        synthetic_contract.replay_contract_id: synthetic_contract,
        **loaded_specs.replay_contracts,
    }

    with pytest.raises(SpecValidationError, match="missing superseded_by contract"):
        _validate_replay_contracts(
            replace(loaded_specs, replay_contracts=replay_contracts)
        )


def test_replay_contract_set_requires_active_contract() -> None:
    """A replay set should fail closed when every contract is superseded."""

    loaded_specs = load_all_specs(SPEC_ROOT)
    active_contract = loaded_specs.replay_contracts[
        "frontier_buy_xgb_promoted_replay_v1"
    ]
    superseded_contract = active_contract.model_copy(
        update={
            "status": "superseded",
            "superseded_by": "synthetic_successor",
        }
    )

    with pytest.raises(SpecValidationError, match="at least one active contract"):
        _validate_replay_contracts(
            replace(
                loaded_specs,
                replay_contracts={
                    superseded_contract.replay_contract_id: superseded_contract
                },
            )
        )


def test_replay_contract_rejects_missing_model_reference() -> None:
    """Model-lineage validation should fail before withheld artifacts are read."""

    loaded_specs = load_all_specs(SPEC_ROOT)
    contract = loaded_specs.replay_contracts["frontier_buy_xgb_promoted_replay_v1"]
    missing_recipe = contract.deployed_recipe.model_copy(
        update={"model_id": "synthetic_missing_model"}
    )
    missing_model_contract = contract.model_copy(
        update={"deployed_recipe": missing_recipe}
    )

    with pytest.raises(SpecValidationError, match="references missing model"):
        _validate_replay_contracts(
            replace(
                loaded_specs,
                replay_contracts={
                    missing_model_contract.replay_contract_id: missing_model_contract
                },
            )
        )


def test_replay_runtime_rejects_source_lineage_drift_before_file_lookup() -> None:
    """Runtime lineage mismatches should fail before private file lookup."""

    loaded_specs = load_all_specs(SPEC_ROOT)
    contract = loaded_specs.replay_contracts["frontier_buy_xgb_promoted_replay_v1"]
    mismatched_model = contract.runtime_artifacts.model.model_copy(
        update={"source_artifact_id": "synthetic_wrong_source"}
    )
    mismatched_bundle = contract.runtime_artifacts.model_copy(
        update={"model": mismatched_model}
    )
    mismatched_contract = contract.model_copy(
        update={"runtime_artifacts": mismatched_bundle}
    )

    with pytest.raises(
        SpecValidationError,
        match="source_artifact_id does not match deployed recipe source model",
    ):
        _validate_runtime_artifact_lineage(mismatched_contract)


def test_replay_panel_rejects_internal_metric_drift() -> None:
    """Published replay panels should keep counts and rates internally aligned."""

    contract_path = (
        SPEC_ROOT / "replay_contracts" / "frontier_buy_xgb_promoted_replay_v1.yaml"
    )
    payload = yaml.safe_load(contract_path.read_text(encoding="utf-8"))
    payload["expected_results"]["canonical_policy"]["validation"]["selected_rate"] = 0.0

    with pytest.raises(ValueError, match="selected_rate must match"):
        ReplayContractSpec.model_validate(payload)


def _inject_relational_block(
    pipeline_path: Path,
    *,
    model_id: str,
    block: str,
) -> None:
    """Inject one relational-runtime YAML block after a model reference."""

    original_text = pipeline_path.read_text(encoding="utf-8")
    pipeline_path.write_text(
        original_text.replace(
            f"    model_id: {model_id}\n", f"    model_id: {model_id}\n{block}", 1
        ),
        encoding="utf-8",
    )


def _swap_trajectory_channel_blocks(feature_text: str) -> str:
    """Swap the first two trajectory channel blocks in a feature spec."""

    feature_lines = feature_text.splitlines(keepends=True)
    feature_columns_index = feature_lines.index("feature_columns:\n")
    preprocessing_index = feature_lines.index("preprocessing:\n")
    prefix_lines = feature_lines[: feature_columns_index + 1]
    feature_column_lines = feature_lines[
        feature_columns_index + 1 : preprocessing_index
    ]
    suffix_lines = feature_lines[preprocessing_index:]

    blocks: list[list[str]] = []
    current_block: list[str] = []
    for line in feature_column_lines:
        if line.startswith("  - name:"):
            if current_block:
                blocks.append(current_block)
            current_block = [line]
            continue
        current_block.append(line)
    if current_block:
        blocks.append(current_block)

    grouped_blocks: list[tuple[str, list[list[str]]]] = []
    for block in blocks:
        block_header = block[0]
        column_name = block_header.removeprefix("  - name: ").strip()
        channel_name = column_name.rsplit("_step_", 1)[0]
        if not grouped_blocks or grouped_blocks[-1][0] != channel_name:
            grouped_blocks.append((channel_name, []))
        grouped_blocks[-1][1].append(block)

    first_channel_name, first_blocks = grouped_blocks[0]
    second_channel_name, second_blocks = grouped_blocks[1]
    reordered_groups: list[tuple[str, list[list[str]]]] = [
        (second_channel_name, second_blocks),
        (first_channel_name, first_blocks),
        *grouped_blocks[2:],
    ]
    reordered_feature_lines = [
        line
        for _, channel_blocks in reordered_groups
        for block in channel_blocks
        for line in block
    ]
    return "".join(prefix_lines + reordered_feature_lines + suffix_lines)


def _append_feature_column_blocks(
    feature_text: str,
    *,
    blocks: tuple[tuple[str, str], ...],
) -> str:
    """Append one or more feature-column blocks before preprocessing."""

    appended_lines: list[str] = []
    for column_name, description in blocks:
        appended_lines.extend(
            [
                f"  - name: {column_name}\n",
                "    source: dense_grid_15s_v1\n",
                f"    description: {description}\n",
            ]
        )
    return feature_text.replace(
        "preprocessing:\n",
        "".join(appended_lines) + "preprocessing:\n",
        1,
    )


def _replace_feature_frame_id(feature_text: str, *, feature_frame_id: str) -> str:
    """Return the feature text with one replaced feature-frame identifier."""

    return feature_text.replace(
        "feature_frame_id: behavior_trajectory_t15_v1",
        f"feature_frame_id: {feature_frame_id}",
        1,
    )


def _load_yaml_payload(path: Path) -> dict[str, object]:
    """Return one mutable YAML payload from disk."""

    payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise TypeError(f"expected YAML mapping at {path}")
    return payload


def _write_yaml_payload(path: Path, payload: dict[str, object]) -> None:
    """Write one YAML payload back to disk."""

    path.write_text(
        yaml.safe_dump(payload, sort_keys=False),
        encoding="utf-8",
    )


def _sidecar_recipe_payload() -> dict[str, object]:
    """Return one valid sidecar-recipe YAML payload for validator tests."""

    return {
        "schema_version": "v1",
        "sidecar_recipe_id": "organic_quality_reference_v1",
        "title": "Organic Quality Reference V1",
        "recipe_kind": "supervised_transform",
        "implementation": {
            "module": "dev.ml_lab.lib.sidecars.organic_quality",
            "fit_function": "fit",
            "transform_function": "transform",
        },
        "cutoff_minutes": 15,
        "row_grain": "pool_address_split",
        "join_keys": ["pool_address", "split"],
        "input_columns": ["feature_a", "feature_b"],
        "forbidden_transform_columns": ["r_realizable", "organic_label"],
        "target_dependency": "fit_only",
        "fit_label_view_id": "labels_v1",
        "fit_label_fields": ["organic_label"],
        "output_columns": [{"name": "organic_quality_score", "kind": "score"}],
        "promotion_status_floor": "recipe_backed",
    }


def _hard_gate_rule_set_payload() -> dict[str, object]:
    """Return one valid hard-gate rule-set YAML payload for validator tests."""

    return {
        "schema_version": "v1",
        "title": "Fixture Hard Gate Rule Set",
        "rule_set_id": "fixture_hard_gate_rules_v1",
        "status": "promotion_candidate",
        "domain": "fresh_pumpswap",
        "action_semantics": "kill_if_any_rule_matches",
        "root_universe_ref": "fixture/full_denominator",
        "input_contract": {
            "required_columns": ["mono_ratio", "unique_swap_ratio"],
        },
        "output_contract": {
            "final_hit_column": "fixture_gate_kill",
            "first_reason_column": "fixture_gate_first_rule_id",
            "all_reasons_column": "fixture_gate_rule_ids",
            "per_rule_hit_column_prefix": "fixture_gate_rule_",
        },
        "rules": [
            {
                "rule_id": "mono_unique_hit",
                "title": "Mono Unique Hit",
                "status": "accepted",
                "family": "fixture",
                "required_columns": ["mono_ratio", "unique_swap_ratio"],
                "predicate": {
                    "all": [
                        {"field": "mono_ratio", "op": ">=", "value": 0.8333},
                        {"field": "unique_swap_ratio", "op": ">", "value": 0.9},
                    ]
                },
                "rationale": "Synthetic fixture for hard-gate stack validation.",
            }
        ],
    }


def _evaluate_numeric_filter(
    values: pd.Series,
    *,
    comparator: str,
    value: float,
) -> pd.Series:
    """Return the boolean mask for one numeric filter condition."""

    numeric_values = pd.to_numeric(values, errors="coerce")
    if comparator == ">=":
        return numeric_values.ge(value) & numeric_values.notna()
    if comparator == ">":
        return numeric_values.gt(value) & numeric_values.notna()
    if comparator == "<=":
        return numeric_values.le(value) & numeric_values.notna()
    if comparator == "<":
        return numeric_values.lt(value) & numeric_values.notna()
    if comparator == "==":
        return numeric_values.eq(value) & numeric_values.notna()
    return numeric_values.ne(value) & numeric_values.notna()


def _refresh_filtered_universe_payload(payload: dict[str, object]) -> dict[str, object]:
    """Recompute checked-in disclosure fields for one filtered-universe payload."""

    refreshed_payload = deepcopy(payload)
    source_lineage = refreshed_payload["source_lineage"]
    filter_payload = refreshed_payload["filter"]
    if not isinstance(source_lineage, dict) or not isinstance(filter_payload, dict):
        raise TypeError("filtered-universe payload is missing source_lineage or filter")

    dataset_id = str(source_lineage["dataset_id"])
    feature_frame_id = str(source_lineage["feature_frame_id"])
    split_id = str(source_lineage["split_id"])
    cohort_key = str(source_lineage["cohort_key"])
    filter_field = str(filter_payload["field"])
    comparator = str(filter_payload["comparator"])
    value = float(filter_payload["value"])

    features = pd.read_parquet(
        Path("dev/ml_lab/datasets")
        / dataset_id
        / "features"
        / feature_frame_id
        / "data"
        / "features.parquet",
        columns=[cohort_key, filter_field],
    )
    splits = pd.read_parquet(
        Path("dev/ml_lab/datasets")
        / dataset_id
        / "splits"
        / split_id
        / "data"
        / "assignments.parquet",
        columns=[cohort_key, "split"],
    )
    joined = features.merge(splits, on=cohort_key, how="inner", validate="one_to_one")
    filtered = joined.loc[
        _evaluate_numeric_filter(
            joined[filter_field],
            comparator=comparator,
            value=value,
        )
    ].copy()

    source_split_counts = {
        split_name: int(count)
        for split_name, count in joined["split"].value_counts().sort_index().items()
    }
    filtered_split_counts = {
        split_name: int(filtered["split"].eq(split_name).sum())
        for split_name in sorted(source_split_counts)
    }
    refreshed_payload["denominator_disclosure"] = {
        "total_source_rows": int(len(joined)),
        "total_filtered_rows": int(len(filtered)),
        "source_split_counts": source_split_counts,
        "filtered_split_counts": filtered_split_counts,
        "null_filtered_rows": int(joined[filter_field].isna().sum()),
    }

    cohort_fingerprint = filtered_universe_cohort_fingerprint(
        [str(value) for value in filtered[cohort_key].tolist()]
    )
    refreshed_payload["cohort_fingerprint"] = cohort_fingerprint
    refreshed_payload["filtered_universe_fingerprint"] = "placeholder"
    spec = FilteredUniverseSpec.model_validate(refreshed_payload)
    refreshed_payload["filtered_universe_fingerprint"] = filtered_universe_fingerprint(
        spec=spec,
        cohort_fingerprint=cohort_fingerprint,
    )
    return refreshed_payload


@pytest.mark.requires_private_ml_lab_data
def test_validate_seed_specs_successfully(tmp_path: Path) -> None:
    """The checked-in seed specs should validate and export schemas."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    loaded_specs = validate_spec_tree(copied_root)

    assert len(loaded_specs.datasets) == 8
    assert len(loaded_specs.labels) == 5
    assert len(loaded_specs.review_queues) == 3
    assert len(loaded_specs.splits) == 5
    assert len(loaded_specs.features) == 12
    assert len(loaded_specs.filtered_universes) == 3
    assert len(loaded_specs.tasks) == 13
    assert len(loaded_specs.pipelines) == 19
    assert len(loaded_specs.replay_contracts) == 1
    assert "fresh_pumpswap_pull_ad_v1" in loaded_specs.datasets
    assert "fresh_pumpswap_pull_e_v1" in loaded_specs.datasets
    assert "fresh_pumpswap_tn_label_matrix_v1" in loaded_specs.labels
    assert "r_realizable_scam_v3" in loaded_specs.labels
    assert "research_label_matrix_v1" in loaded_specs.labels
    assert "scam_gate_replay_priority_v3" in loaded_specs.review_queues
    assert "pool_split_seed42_fresh_pumpswap_tn_label_matrix_v1" in loaded_specs.splits
    assert "pool_split_seed42_scam_v3" in loaded_specs.splits
    assert "pool_split_seed42_research_label_matrix_v1" in loaded_specs.splits
    assert "trader_cohort_snapshot_t15_v1" in loaded_specs.features
    assert "behavior_trajectory_t15_v1" in loaded_specs.features
    assert "frontier_t15_scam_v2" in loaded_specs.features
    assert "behavior_trajectory_t15_scam_v2" in loaded_specs.features
    assert "frontier_t15_scam_v3" in loaded_specs.features
    assert "frontier_t2_research_buy_v1" in loaded_specs.features
    assert "frontier_t15_research_buy_v1" in loaded_specs.features
    assert "fresh_pumpswap_t2_research_buy_v1" in loaded_specs.features
    assert "fresh_pumpswap_t3_research_buy_v1" in loaded_specs.features
    assert "fresh_pumpswap_t5_research_buy_v1" in loaded_specs.features
    assert "behavior_trajectory_t15_scam_v3" in loaded_specs.features
    assert (
        "behavior_trajectory_t15_v1_entryliq_ge_5000_v1"
        in loaded_specs.filtered_universes
    )
    assert (
        "behavior_trajectory_t15_scam_v2_entryliq_ge_5000_v1"
        in loaded_specs.filtered_universes
    )
    assert (
        "behavior_trajectory_t15_scam_v3_entryliq_ge_5000_v1"
        in loaded_specs.filtered_universes
    )
    assert "scam_binary_faiss_single_stage_v1" in loaded_specs.pipelines
    assert "frontier_buy_binary_single_stage_v2" in loaded_specs.pipelines
    assert "two_stage_scam_screen_to_buy_v2" in loaded_specs.pipelines
    assert "frontier_buy_binary_single_stage_v3" in loaded_specs.pipelines
    assert "frontier_buy_binary_single_stage_t2_research_v1" in loaded_specs.pipelines
    assert "frontier_buy_binary_single_stage_t15_research_v1" in loaded_specs.pipelines
    assert (
        "fresh_pumpswap_buy_binary_single_stage_t2_research_v1"
        in loaded_specs.pipelines
    )
    assert (
        "fresh_pumpswap_buy_binary_single_stage_t3_research_v1"
        in loaded_specs.pipelines
    )
    assert (
        "fresh_pumpswap_buy_binary_single_stage_t5_research_v1"
        in loaded_specs.pipelines
    )
    assert "two_stage_scam_screen_to_buy_v3" in loaded_specs.pipelines
    assert "frontier_buy_xgb_promoted_replay_v1" in loaded_specs.replay_contracts
    assert (
        loaded_specs.replay_contracts["frontier_buy_xgb_promoted_replay_v1"].status
        == "active"
    )
    assert (
        tuple(
            column.name
            for column in loaded_specs.features[
                "behavior_trajectory_t15_v1"
            ].feature_columns
        )
        == TRAJECTORY_FEATURE_COLUMNS
    )
    assert (copied_root / "schemas" / "pipeline.schema.json").exists()
    assert (copied_root / "schemas" / "filtered_universe.schema.json").exists()
    assert (copied_root / "schemas" / "replay_contract.schema.json").exists()
    assert (copied_root / "schemas" / "target_recipe.schema.json").exists()
    assert (copied_root / "schemas" / "label_source.schema.json").exists()
    assert (copied_root / "schemas" / "research_family.schema.json").exists()
    assert (copied_root / "schemas" / "sidecar_recipe.schema.json").exists()
    assert (copied_root / "schemas" / "semantic_contract.schema.json").exists()
    assert (copied_root / "schemas" / "decision_stack_contract.schema.json").exists()
    assert (copied_root / "schemas" / "hard_gate_rule_set.schema.json").exists()
    assert set(loaded_specs.sidecar_recipes) == {
        "fresh_pumpswap_t3_notouch_family_sequence_v1",
        "proving_sidecar_recipe_v1",
    }
    assert set(loaded_specs.semantic_contracts) == {
        "fresh_pumpswap_t3_notouch_family_sequence_semantic_v1",
        "proving_sidecar_semantic_v1",
    }
    assert set(loaded_specs.decision_stacks) == {
        "fresh_pumpswap_t3_notouch_family_sequence_stack_v1",
        "proving_sidecar_stack_v1",
    }
    assert set(loaded_specs.hard_gate_rule_sets) == {
        "fresh_pumpswap_g0g1_base_gate_v1",
        "fresh_pumpswap_post_g0g1_accepted_gate_v1",
    }


def test_sidecar_spec_family_dirs_route_p1_recipe_specs() -> None:
    """P1 should reserve canonical sidecar directories and load recipes."""

    assert SPEC_FAMILY_DIRS["sidecar_recipes"] == "sidecar_recipes"
    assert SPEC_FAMILY_DIRS["semantic_contracts"] == "semantic_contracts"
    assert SPEC_FAMILY_DIRS["decision_stacks"] == "decision_stacks"
    assert SPEC_FAMILY_DIRS["hard_gate_rule_sets"] == "hard_gate_rule_sets"
    assert spec_family_path("sidecar_recipes", specs_root=SPEC_ROOT) == (
        SPEC_ROOT / "sidecar_recipes"
    )
    assert spec_family_path("semantic_contracts", specs_root=SPEC_ROOT) == (
        SPEC_ROOT / "semantic_contracts"
    )
    assert spec_family_path("decision_stacks", specs_root=SPEC_ROOT) == (
        SPEC_ROOT / "decision_stacks"
    )
    assert spec_family_path("hard_gate_rule_sets", specs_root=SPEC_ROOT) == (
        SPEC_ROOT / "hard_gate_rule_sets"
    )


@pytest.mark.requires_private_ml_lab_data
def test_decision_stack_can_reference_hard_gate_rule_set(tmp_path: Path) -> None:
    """Decision stacks should bind hard-gate stages to reusable rule sets."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)
    rule_set_dir = copied_root / "hard_gate_rule_sets"
    rule_set_dir.mkdir(exist_ok=True)
    _write_yaml_payload(
        rule_set_dir / "fixture_hard_gate_rules_v1.yaml",
        _hard_gate_rule_set_payload(),
    )

    stack_path = copied_root / "decision_stacks" / "proving_sidecar_stack_v1.yaml"
    stack_payload = _load_yaml_payload(stack_path)
    stack_payload["root_input_columns"] = [
        "proving_score",
        "proving_score_terminal_reason",
        "mono_ratio",
        "unique_swap_ratio",
    ]
    stack_payload["final_outputs"] = {
        "selected_route": "pass_to_quality",
        "terminal_routes": ["terminal_kill"],
        "required_reports": ["full_denominator_counts", "terminal_reason_counts"],
        "output_columns": ["fixture_gate_kill"],
    }
    stages = stack_payload["stages"]
    assert isinstance(stages, list)
    stage = stages[0]
    assert isinstance(stage, dict)
    stage.update(
        {
            "stage_kind": "hard_gate",
            "hard_gate_rule_set_refs": ["fixture_hard_gate_rules_v1"],
            "required_input_columns": ["mono_ratio", "unique_swap_ratio"],
            "emitted_columns": [
                "fixture_gate_kill",
                "fixture_gate_first_rule_id",
                "fixture_gate_rule_ids",
                "fixture_gate_rule_mono_unique_hit_hit",
            ],
            "terminal_reason_column": "fixture_gate_first_rule_id",
            "route_policy": {
                "pass_condition": {
                    "kind": "column_value",
                    "column": "fixture_gate_kill",
                    "operator": "==",
                    "value": False,
                },
                "fail_condition": {
                    "kind": "column_value",
                    "column": "fixture_gate_kill",
                    "operator": "==",
                    "value": True,
                },
                "pass_route": "pass_to_quality",
                "pass_route_outcome": "final_candidate_set",
                "fail_route": "terminal_kill",
                "default_route": "forbidden",
            },
        }
    )
    _write_yaml_payload(stack_path, stack_payload)

    loaded_specs = validate_spec_tree(copied_root)

    assert "fixture_hard_gate_rules_v1" in loaded_specs.hard_gate_rule_sets


def test_decision_stack_rejects_missing_hard_gate_rule_set_ref(
    tmp_path: Path,
) -> None:
    """Decision-stack validation should reject unknown hard-gate rule-set refs."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)
    stack_path = copied_root / "decision_stacks" / "proving_sidecar_stack_v1.yaml"
    stack_payload = _load_yaml_payload(stack_path)
    stages = stack_payload["stages"]
    assert isinstance(stages, list)
    stage = stages[0]
    assert isinstance(stage, dict)
    stage["stage_kind"] = "hard_gate"
    stage["hard_gate_rule_set_refs"] = ["missing_hard_gate_rules_v1"]
    _write_yaml_payload(stack_path, stack_payload)

    with pytest.raises(SpecValidationError, match="missing hard-gate rule set"):
        validate_spec_tree(copied_root)


def test_seeded_split_specs_keep_backward_compatible_default_policy() -> None:
    """Existing seeded split YAML should validate without assignment_policy."""

    payload = {
        "schema_version": "v1",
        "title": "Fixture Pool Split",
        "split_id": "pool_split_seed42_v1",
        "dataset_id": "fixture_dataset_v1",
        "export_id": "export_fixture_v1",
        "group_key": "pool_address",
        "seed": 42,
        "partitions": [
            {"name": "train", "ratio": 0.5},
            {"name": "validation", "ratio": 0.25},
            {"name": "test", "ratio": 0.25},
        ],
        "stratify_fields": ["scam_flag"],
        "label_view_id": "r_realizable_scam_v1",
    }

    split = SplitSpec.model_validate(payload)

    assert split.assignment_policy == "seeded_hash_ratio"
    assert split.seed == 42


def test_seeded_split_specs_reject_temporal_config() -> None:
    """Seeded runtime validation should reject temporal config drift."""

    payload = {
        "schema_version": "v1",
        "title": "Fixture Pool Split",
        "split_id": "pool_split_seed42_v1",
        "dataset_id": "fixture_dataset_v1",
        "export_id": "export_fixture_v1",
        "group_key": "pool_address",
        "seed": 42,
        "partitions": [
            {"name": "train", "ratio": 0.5},
            {"name": "validation", "ratio": 0.25},
            {"name": "test", "ratio": 0.25},
        ],
        "temporal": _temporal_split_config_payload(),
    }

    with pytest.raises(ValueError, match="must not declare temporal"):
        SplitSpec.model_validate(payload)


def test_split_json_schema_preserves_seeded_and_temporal_conditionals() -> None:
    """Exported split schema should not be looser than runtime policy validation."""

    schema = SplitSpec.model_json_schema()
    conditionals = schema.get("allOf")

    assert isinstance(conditionals, list)
    assert any(
        conditional.get("then", {}).get("required") == ["seed"]
        for conditional in conditionals
        if isinstance(conditional, dict)
    )
    assert any(
        conditional.get("then", {}).get("required") == ["temporal"]
        for conditional in conditionals
        if isinstance(conditional, dict)
    )
    seeded_conditional = next(
        conditional
        for conditional in conditionals
        if isinstance(conditional, dict)
        and conditional.get("then", {}).get("required") == ["seed"]
    )
    seeded_partitions = seeded_conditional["then"]["properties"]["partitions"]
    assert seeded_partitions["items"]["required"] == ["ratio"]
    assert seeded_conditional["then"]["properties"]["seed"] == {"type": "integer"}
    assert seeded_conditional["then"]["properties"]["temporal"] == {"type": "null"}


def test_split_json_schema_rejects_cross_policy_fields() -> None:
    """Exported split schema should reject seeded/temporal policy drift."""

    validator = Draft202012Validator(SplitSpec.model_json_schema())
    seeded_with_temporal = {
        "schema_version": "v1",
        "title": "Fixture Pool Split",
        "split_id": "pool_split_seed42_v1",
        "dataset_id": "fixture_dataset_v1",
        "export_id": "export_fixture_v1",
        "group_key": "pool_address",
        "seed": 42,
        "partitions": [
            {"name": "train", "ratio": 0.5},
            {"name": "validation", "ratio": 0.25},
            {"name": "test", "ratio": 0.25},
        ],
        "temporal": _temporal_split_config_payload(),
    }
    chronological_with_seed = {
        "schema_version": "v1",
        "title": "Fixture Temporal Split",
        "split_id": "pool_split_temporal_v1",
        "dataset_id": "fixture_dataset_v1",
        "export_id": "export_fixture_v1",
        "group_key": "pool_address",
        "assignment_policy": "chronological_cut",
        "seed": 42,
        "partitions": [
            {"name": "train"},
            {"name": "validation"},
            {"name": "test"},
        ],
        "temporal": _temporal_split_config_payload(),
    }

    assert not validator.is_valid(seeded_with_temporal)
    assert not validator.is_valid(chronological_with_seed)


def test_research_family_split_profiles_still_require_seeded_ratios() -> None:
    """Optional split ratios for temporal specs must not weaken generated families."""

    payload = {
        "split_id": "pool_split_seed42_research_label_matrix_v1",
        "title": "Research Split",
        "seed": 42,
        "partitions": [
            {"name": "train", "ratio": 0.7},
            {"name": "validation"},
            {"name": "test", "ratio": 0.15},
        ],
        "label_view_id": "research_label_matrix_v1",
    }

    with pytest.raises(ValueError, match="Field required"):
        ResearchFamilySplitProfileSpec.model_validate(payload)


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        ("missing_temporal", "chronological_cut splits require temporal config"),
        ("seed", "chronological_cut splits must not declare seed"),
        ("label_view", "must not declare label_view_id"),
        ("stratify", "must not declare stratify_fields"),
        ("bad_timestamp_source", "Input should be 'pool_metadata'"),
        ("single_open_boundary", "at least 2"),
        ("non_positive_minimum_count", "greater than 0"),
    ],
)
def test_temporal_split_specs_fail_closed_for_v1_contract(
    mutation: str,
    message: str,
) -> None:
    """Temporal split specs should reject target-bearing or non-approved shapes."""

    payload: dict[str, object] = {
        "schema_version": "v1",
        "title": "Fixture Temporal Split",
        "split_id": "pool_split_temporal_v1",
        "dataset_id": "fixture_dataset_v1",
        "export_id": "export_fixture_v1",
        "group_key": "pool_address",
        "assignment_policy": "chronological_cut",
        "partitions": [
            {"name": "train"},
            {"name": "validation"},
            {"name": "test"},
        ],
        "temporal": {
            "timestamp_source": {
                "source_kind": "raw_table",
                "table_name": "pool_metadata",
                "column": "created_time",
                "join_key": "pool_address",
            },
            "boundary_policy": {
                "mode": "fixed_utc",
                "boundaries": [
                    {
                        "partition": "train",
                        "end_exclusive_utc": "2026-01-03T00:00:00Z",
                    },
                    {
                        "partition": "validation",
                        "end_exclusive_utc": "2026-01-05T00:00:00Z",
                    },
                    {"partition": "test", "end_exclusive_utc": None},
                ],
            },
            "null_timestamp_policy": "fail",
        },
    }
    if mutation == "missing_temporal":
        payload.pop("temporal")
    elif mutation == "seed":
        payload["seed"] = 42
    elif mutation == "label_view":
        payload["label_view_id"] = "labels_v1"
    elif mutation == "stratify":
        payload["stratify_fields"] = ["scam_flag"]
    elif mutation == "bad_timestamp_source":
        temporal = payload["temporal"]
        assert isinstance(temporal, dict)
        timestamp_source = temporal["timestamp_source"]
        assert isinstance(timestamp_source, dict)
        timestamp_source["table_name"] = "feature_frames"
    elif mutation == "single_open_boundary":
        temporal = payload["temporal"]
        assert isinstance(temporal, dict)
        boundary_policy = temporal["boundary_policy"]
        assert isinstance(boundary_policy, dict)
        boundary_policy["boundaries"] = [
            {"partition": "test", "end_exclusive_utc": None}
        ]
    elif mutation == "non_positive_minimum_count":
        temporal = payload["temporal"]
        assert isinstance(temporal, dict)
        boundary_policy = temporal["boundary_policy"]
        assert isinstance(boundary_policy, dict)
        boundary_policy["minimum_partition_counts"] = {"test": 0}

    with pytest.raises(ValueError, match=message):
        SplitSpec.model_validate(payload)


def _temporal_split_config_payload() -> dict[str, object]:
    """Return a canonical V1 temporal split config payload."""

    return {
        "timestamp_source": {
            "source_kind": "raw_table",
            "table_name": "pool_metadata",
            "column": "created_time",
            "join_key": "pool_address",
        },
        "boundary_policy": {
            "mode": "fixed_utc",
            "boundaries": [
                {
                    "partition": "train",
                    "end_exclusive_utc": "2026-01-03T00:00:00Z",
                },
                {
                    "partition": "validation",
                    "end_exclusive_utc": "2026-01-05T00:00:00Z",
                },
                {"partition": "test", "end_exclusive_utc": None},
            ],
        },
        "null_timestamp_policy": "fail",
    }


def test_validate_specs_loads_sidecar_recipes_when_present(tmp_path: Path) -> None:
    """The spec tree should accept an optional sidecar_recipes family."""

    spec_root = tmp_path / "specs"
    recipe_dir = spec_root / "sidecar_recipes"
    recipe_dir.mkdir(parents=True)
    _write_yaml_payload(
        recipe_dir / "organic_quality_reference_v1.yaml",
        _sidecar_recipe_payload(),
    )

    loaded_specs = validate_spec_tree(spec_root)

    assert "organic_quality_reference_v1" in loaded_specs.sidecar_recipes
    assert (spec_root / "schemas" / "sidecar_recipe.schema.json").exists()


def test_validate_specs_rejects_bad_sidecar_recipe_shape(tmp_path: Path) -> None:
    """Sidecar recipe validation should reject obvious bad P1 contracts."""

    spec_root = tmp_path / "specs"
    recipe_dir = spec_root / "sidecar_recipes"
    recipe_dir.mkdir(parents=True)
    payload = _sidecar_recipe_payload()
    payload["sidecar_recipe_id"] = "organic_quality_reference"
    _write_yaml_payload(recipe_dir / "organic_quality_reference.yaml", payload)

    with pytest.raises(SpecLoaderError, match="versioned"):
        validate_spec_tree(spec_root)


def test_validate_specs_rejects_generated_research_family_hash_drift(
    tmp_path: Path,
) -> None:
    """Generated research-family specs should stay aligned to ownership hashes."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    pipeline_path = (
        copied_root
        / "pipelines"
        / "generated"
        / "frontier_buy_cutoff_proving_v1"
        / "frontier_buy_binary_single_stage_t2_research_v1.yaml"
    )
    pipeline_text = pipeline_path.read_text(encoding="utf-8")
    pipeline_path.write_text(
        pipeline_text.replace("    ge: 0.5", "    ge: 0.9", 1),
        encoding="utf-8",
    )

    with pytest.raises(SpecValidationError, match="owned output hash drifted"):
        validate_spec_tree(copied_root)


def test_validate_specs_rejects_unowned_generated_research_family_yaml(
    tmp_path: Path,
) -> None:
    """Generated research-family directories should not accept extra YAML siblings."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    task_dir = copied_root / "tasks" / "generated" / "frontier_buy_cutoff_proving_v1"
    source_task_path = task_dir / "buy_binary_t2_research_v1.yaml"
    payload = _load_yaml_payload(source_task_path)
    payload["task_id"] = "buy_binary_t2_research_unowned_v1"
    payload["title"] = "Buy Binary Research Task T2 Unowned V1"
    _write_yaml_payload(task_dir / "buy_binary_t2_research_unowned_v1.yaml", payload)

    with pytest.raises(
        SpecValidationError,
        match="generated YAML exists outside its ownership manifest",
    ):
        validate_spec_tree(copied_root)


def test_validate_specs_rejects_research_family_source_fingerprint_drift(
    tmp_path: Path,
) -> None:
    """Generated ownership manifests should stay tied to their source spec."""

    copied_root = tmp_path / "specs"
    copied_source_root = tmp_path / "spec_sources"
    shutil.copytree(SPEC_ROOT, copied_root)
    shutil.copytree(SPEC_SOURCE_ROOT, copied_source_root)

    source_path = (
        copied_source_root / "research_families" / "frontier_buy_cutoff_proving_v1.yaml"
    )
    source_text = source_path.read_text(encoding="utf-8")
    source_path.write_text(
        source_text.replace(
            "title: Frontier Buy Cutoff Proving Family V1",
            "title: Frontier Buy Cutoff Proving Family Drifted",
            1,
        ),
        encoding="utf-8",
    )

    with pytest.raises(SpecValidationError, match="source_fingerprint drifted"):
        validate_spec_tree(copied_root)


def test_validate_specs_rejects_generated_yaml_missing_ownership_manifest(
    tmp_path: Path,
) -> None:
    """Generated research-family YAML should require a matching manifest."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)
    (
        copied_root
        / "generated"
        / "research_families"
        / "frontier_buy_cutoff_proving_v1.json"
    ).unlink()

    with pytest.raises(
        SpecValidationError,
        match="generated YAML exists without a research-family ownership manifest",
    ):
        validate_spec_tree(copied_root)


@pytest.mark.requires_private_ml_lab_data
def test_validate_specs_pins_official_filtered_universe_contract(
    tmp_path: Path,
) -> None:
    """The first official filtered universe should preserve the tradeable counts."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    loaded_specs = validate_spec_tree(copied_root)
    universe = loaded_specs.filtered_universes[
        "behavior_trajectory_t15_v1_entryliq_ge_5000_v1"
    ]

    assert universe.filter.field == "liquidity_usd_locf_step_03"
    assert universe.filter.value == pytest.approx(5000.0)
    assert universe.denominator_disclosure.total_source_rows == 2218
    assert universe.denominator_disclosure.total_filtered_rows == 1935
    assert universe.denominator_disclosure.source_split_counts == {
        "test": 332,
        "train": 1553,
        "validation": 333,
    }
    assert universe.denominator_disclosure.filtered_split_counts == {
        "test": 286,
        "train": 1345,
        "validation": 304,
    }
    assert universe.denominator_disclosure.null_filtered_rows == 1


@pytest.mark.requires_private_ml_lab_data
def test_validate_specs_pins_v2_filtered_universe_contract(tmp_path: Path) -> None:
    """The checked-in v2 official filtered universe should preserve its lineage counts."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    loaded_specs = validate_spec_tree(copied_root)
    universe = loaded_specs.filtered_universes[
        "behavior_trajectory_t15_scam_v2_entryliq_ge_5000_v1"
    ]

    assert universe.filter.field == "liquidity_usd_locf_step_03"
    assert universe.filter.value == pytest.approx(5000.0)
    assert universe.denominator_disclosure.total_source_rows == 2218
    assert universe.denominator_disclosure.total_filtered_rows == 1935
    assert universe.denominator_disclosure.source_split_counts == {
        "test": 332,
        "train": 1553,
        "validation": 333,
    }
    assert universe.denominator_disclosure.filtered_split_counts == {
        "test": 288,
        "train": 1346,
        "validation": 301,
    }
    assert universe.denominator_disclosure.null_filtered_rows == 1


@pytest.mark.requires_private_ml_lab_data
def test_validate_specs_pins_v3_filtered_universe_contract(tmp_path: Path) -> None:
    """The checked-in v3 official filtered universe should preserve its lineage counts."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    loaded_specs = validate_spec_tree(copied_root)
    universe = loaded_specs.filtered_universes[
        "behavior_trajectory_t15_scam_v3_entryliq_ge_5000_v1"
    ]

    assert universe.filter.field == "liquidity_usd_locf_step_03"
    assert universe.filter.value == pytest.approx(5000.0)
    assert universe.denominator_disclosure.total_source_rows == 2218
    assert universe.denominator_disclosure.total_filtered_rows == 1935
    assert universe.denominator_disclosure.source_split_counts == {
        "test": 332,
        "train": 1553,
        "validation": 333,
    }
    assert universe.denominator_disclosure.filtered_split_counts == {
        "test": 287,
        "train": 1347,
        "validation": 301,
    }
    assert universe.denominator_disclosure.null_filtered_rows == 1


@pytest.mark.requires_private_ml_lab_data
def test_validate_specs_pins_xgb_promoted_replay_threshold_panels(
    tmp_path: Path,
) -> None:
    """The active XGB replay contract should preserve the raw-threshold panel metrics."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    loaded_specs = validate_spec_tree(copied_root)
    contract = loaded_specs.replay_contracts["frontier_buy_xgb_promoted_replay_v1"]

    canonical = contract.expected_results["canonical_policy"]
    staged = contract.expected_results["staged_sharper_alternate"]
    assert isinstance(canonical, ThresholdReplayResultSetSpec)
    assert isinstance(staged, ThresholdReplayResultSetSpec)

    assert canonical.validation.selected_rows == 192
    assert canonical.test.selected_rows == 164
    assert canonical.all_filtered.selected_rows == 1171
    assert canonical.all_filtered.ge_2x_rate_of_selected_rows == pytest.approx(0.603757)

    assert staged.validation.selected_rows == 137
    assert staged.test.primary_positive_rows_selected == 32
    assert staged.all_filtered.raw_mean_r_realizable == pytest.approx(6.482997)


@pytest.mark.requires_private_ml_lab_data
def test_validate_specs_rejects_filtered_universe_disclosure_drift(
    tmp_path: Path,
) -> None:
    """Filtered universes should fail when disclosed counts drift from artifacts."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    universe_path = (
        copied_root
        / "filtered_universes"
        / "behavior_trajectory_t15_v1_entryliq_ge_5000_v1.yaml"
    )
    payload = _load_yaml_payload(universe_path)
    denominator = payload["denominator_disclosure"]
    if not isinstance(denominator, dict):
        raise TypeError("expected denominator_disclosure mapping")
    filtered_split_counts = denominator["filtered_split_counts"]
    if not isinstance(filtered_split_counts, dict):
        raise TypeError("expected filtered_split_counts mapping")
    filtered_split_counts["test"] = 285
    filtered_split_counts["validation"] = 305
    _write_yaml_payload(universe_path, payload)

    with pytest.raises(SpecValidationError, match="filtered_split_counts drifted"):
        validate_spec_tree(copied_root)


@pytest.mark.requires_private_ml_lab_data
def test_validate_specs_rejects_filtered_universe_fingerprint_drift(
    tmp_path: Path,
) -> None:
    """Filtered universes should fail when the cohort fingerprint drifts."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    universe_path = (
        copied_root
        / "filtered_universes"
        / "behavior_trajectory_t15_v1_entryliq_ge_5000_v1.yaml"
    )
    payload = _load_yaml_payload(universe_path)
    payload["cohort_fingerprint"] = "wrongfingerprint"
    _write_yaml_payload(universe_path, payload)

    with pytest.raises(SpecValidationError, match="cohort_fingerprint drifted"):
        validate_spec_tree(copied_root)


@pytest.mark.requires_private_ml_lab_data
def test_validate_specs_accepts_parameterized_filtered_universe_sibling(
    tmp_path: Path,
) -> None:
    """A new threshold sibling should be addable as data-only spec work."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    universe_dir = copied_root / "filtered_universes"
    universe_path = universe_dir / "behavior_trajectory_t15_v1_entryliq_ge_5000_v1.yaml"
    payload = _load_yaml_payload(universe_path)
    payload["title"] = (
        "Behavior Trajectory T15 Entry Liquidity GE 2500 Filtered Universe"
    )
    payload["notes"] = (
        "Immutable official filtered-universe sibling for the tradeable frontier "
        "cohort at cutoff-aligned entry liquidity >= 2500."
    )
    payload["filtered_universe_id"] = "behavior_trajectory_t15_v1_entryliq_ge_2500_v1"
    filter_payload = payload["filter"]
    if not isinstance(filter_payload, dict):
        raise TypeError("expected filter mapping")
    filter_payload["value"] = 2500.0

    refreshed_payload = _refresh_filtered_universe_payload(payload)
    _write_yaml_payload(
        universe_dir / "behavior_trajectory_t15_v1_entryliq_ge_2500_v1.yaml",
        refreshed_payload,
    )

    loaded_specs = validate_spec_tree(copied_root)

    assert len(loaded_specs.filtered_universes) == 4
    assert (
        "behavior_trajectory_t15_v1_entryliq_ge_2500_v1"
        in loaded_specs.filtered_universes
    )


@pytest.mark.requires_private_ml_lab_data
def test_validate_specs_rejects_xgb_replay_companion_threshold_drift(
    tmp_path: Path,
) -> None:
    """The XGB replay contract should reject companion thresholds that drift."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    contract_path = (
        copied_root / "replay_contracts" / "frontier_buy_xgb_promoted_replay_v1.yaml"
    )
    contract_text = contract_path.read_text(encoding="utf-8")
    contract_path.write_text(
        contract_text.replace("    threshold: 0.4", "    threshold: 0.41", 1),
        encoding="utf-8",
    )

    with pytest.raises(
        SpecValidationError,
        match="canonical policy threshold does not match the companion artifact",
    ):
        validate_spec_tree(copied_root)


@pytest.mark.requires_private_ml_lab_data
def test_validate_specs_rejects_xgb_replay_runtime_model_source_drift(
    tmp_path: Path,
) -> None:
    """The XGB runtime model artifact should stay tied to its source model."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    contract_path = (
        copied_root / "replay_contracts" / "frontier_buy_xgb_promoted_replay_v1.yaml"
    )
    contract_text = contract_path.read_text(encoding="utf-8")
    contract_path.write_text(
        contract_text.replace(
            "    source_artifact_id: withheld_buy_stage_model_v1",
            "    source_artifact_id: buy_stage_model_wrong_lineage",
            1,
        ),
        encoding="utf-8",
    )

    with pytest.raises(
        SpecValidationError,
        match="source_artifact_id does not match deployed recipe source model",
    ):
        validate_spec_tree(copied_root)


@pytest.mark.requires_private_ml_lab_data
def test_validate_specs_rejects_xgb_replay_companion_source_drift(
    tmp_path: Path,
) -> None:
    """The XGB companion artifact should stay tied to its source predictions."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    contract_path = (
        copied_root / "replay_contracts" / "frontier_buy_xgb_promoted_replay_v1.yaml"
    )
    contract_text = contract_path.read_text(encoding="utf-8")
    contract_path.write_text(
        contract_text.replace(
            "    source_artifact_id: withheld_buy_stage_prediction_v1",
            "    source_artifact_id: buy_stage_prediction_wrong_lineage",
            1,
        ),
        encoding="utf-8",
    )

    with pytest.raises(
        SpecValidationError,
        match="source_artifact_id does not match deployed recipe source prediction",
    ):
        validate_spec_tree(copied_root)


@pytest.mark.requires_private_ml_lab_data
def test_validate_specs_rejects_xgb_replay_staged_threshold_drift(
    tmp_path: Path,
) -> None:
    """The staged-only XGB sibling should stay aligned to its declared threshold."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    contract_path = (
        copied_root / "replay_contracts" / "frontier_buy_xgb_promoted_replay_v1.yaml"
    )
    contract_text = contract_path.read_text(encoding="utf-8")
    contract_path.write_text(
        contract_text.replace("    threshold: 0.5", "    threshold: 0.51", 1),
        encoding="utf-8",
    )

    with pytest.raises(
        SpecValidationError,
        match="staged-only companion threshold does not match the staged threshold",
    ):
        validate_spec_tree(copied_root)


@pytest.mark.requires_private_ml_lab_data
def test_validate_specs_rejects_xgb_replay_staged_file_policy_drift(
    tmp_path: Path,
) -> None:
    """The staged-only XGB sibling should stay bound to the staged JSON payload."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    contract_path = (
        copied_root / "replay_contracts" / "frontier_buy_xgb_promoted_replay_v1.yaml"
    )
    contract_text = contract_path.read_text(encoding="utf-8")
    contract_path.write_text(
        contract_text.replace(
            "    policy_name: xgb_raw_default_050",
            "    policy_name: xgb_raw_balanced_040",
            1,
        ),
        encoding="utf-8",
    )

    with pytest.raises(
        SpecValidationError,
        match="staged-only runtime artifact .* field 'policy_name'",
    ):
        validate_spec_tree(copied_root)


def test_validate_specs_rejects_unknown_head_ref(tmp_path: Path) -> None:
    """Validation should fail fast on a bad head reference."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    target_file = (
        copied_root / "pipelines" / "reference" / "two_stage_scam_screen_to_buy_v1.yaml"
    )
    original_text = target_file.read_text(encoding="utf-8")
    target_file.write_text(
        original_text.replace(
            "head_id: scam_binary\n      field: primary_value",
            "head_id: scam_binary_missing\n      field: primary_value",
        ),
        encoding="utf-8",
    )

    with pytest.raises(SpecValidationError, match="missing head"):
        validate_spec_tree(copied_root)


def test_validate_specs_rejects_pipeline_cycle(tmp_path: Path) -> None:
    """Validation should fail fast when a pipeline contains a cycle."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    target_file = (
        copied_root
        / "pipelines"
        / "reference"
        / "frontier_buy_binary_single_stage_v1.yaml"
    )
    original_text = target_file.read_text(encoding="utf-8")
    target_file.write_text(
        original_text.replace(
            "kind: prediction_stage\n    feature_frame_id: frontier_t15_v1",
            "kind: prediction_stage\n    depends_on:\n      - end_to_end_eval\n    feature_frame_id: frontier_t15_v1",
        ),
        encoding="utf-8",
    )

    with pytest.raises(SpecValidationError, match="contains a cycle"):
        validate_spec_tree(copied_root)


def test_validate_specs_rejects_pipeline_split_from_different_export(
    tmp_path: Path,
) -> None:
    """Pipelines should reject split contracts from a different export lineage."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    dataset_file = copied_root / "datasets" / "helios_research_v1.yaml"
    dataset_text = dataset_file.read_text(encoding="utf-8")
    dataset_file.write_text(
        dataset_text.replace(
            "export_ids:\n  - export_seed_v1\n",
            "export_ids:\n  - export_seed_v1\n  - export_alt_v1\n",
        ),
        encoding="utf-8",
    )

    split_file = copied_root / "splits" / "pool_split_seed42_v1.yaml"
    split_text = split_file.read_text(encoding="utf-8")
    copied_root.joinpath("splits", "pool_split_alt_export_v1.yaml").write_text(
        split_text.replace(
            "split_id: pool_split_seed42_v1", "split_id: pool_split_alt_export_v1"
        ).replace(
            "export_id: export_seed_v1",
            "export_id: export_alt_v1",
        ),
        encoding="utf-8",
    )

    pipeline_file = (
        copied_root
        / "pipelines"
        / "reference"
        / "frontier_buy_binary_single_stage_v1.yaml"
    )
    pipeline_text = pipeline_file.read_text(encoding="utf-8")
    pipeline_file.write_text(
        pipeline_text.replace(
            "split_id: pool_split_seed42_v1",
            "split_id: pool_split_alt_export_v1",
        ),
        encoding="utf-8",
    )

    with pytest.raises(SpecValidationError, match="different export"):
        validate_spec_tree(copied_root)


def test_validate_specs_rejects_missing_task_label_fields(tmp_path: Path) -> None:
    """Tasks should only reference label fields exposed by their label view."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    task_file = copied_root / "tasks" / "buy_binary.yaml"
    original_text = task_file.read_text(encoding="utf-8")
    task_file.write_text(
        original_text.replace(
            "label_fields:\n  - r_realizable",
            "label_fields:\n  - r_realizable\n  - missing_field",
        ),
        encoding="utf-8",
    )

    with pytest.raises(SpecValidationError, match="missing label fields"):
        validate_spec_tree(copied_root)


def test_validate_specs_rejects_task_target_cutoff_semantic_mismatch(
    tmp_path: Path,
) -> None:
    """Tasks should not consume target fields with mismatched cutoff semantics."""

    fixture = build_bootstrap_fixture(tmp_path)
    label_path = fixture.ml_lab_root / "specs" / "labels" / "research_labels.yaml"
    label_path.write_text(
        "\n".join(
            [
                "schema_version: v1",
                "title: Fixture Research Labels",
                "label_view_id: research_label_matrix_v1",
                f"dataset_id: {fixture.dataset_id}",
                f"export_id: {fixture.export_id}",
                "source_columns:",
                "  - r_realizable_60s_at_15min",
                "target_matrix_sources:",
                "  - target_matrix_id: r_realizable_60s_v1",
                "    columns:",
                "      - r_realizable_60s_at_15min",
                "output_columns:",
                "  - name: pool_address",
                "    kind: string",
                "  - name: r_realizable_60s_at_15min",
                "    kind: numeric",
                "    target_semantics:",
                "      target_recipe_id: r_realizable_60s_v1",
                "      source_target_matrix_id: r_realizable_60s_v1",
                "      cutoff_minutes: 15",
                "primary_outcome_field: r_realizable_60s_at_15min",
                "",
            ]
        ),
        encoding="utf-8",
    )
    task_path = fixture.ml_lab_root / "specs" / "tasks" / "buy_binary_t2_bad.yaml"
    task_path.write_text(
        "\n".join(
            [
                "schema_version: v1",
                "title: Bad T2 Research Task",
                "task_id: buy_binary_t2_bad",
                "framing: discriminator",
                "supervision_mode: supervised",
                "label_role: target",
                "target_kind: binary",
                "label_view_id: research_label_matrix_v1",
                "label_fields:",
                "  - r_realizable_60s_at_15min",
                "target_field: r_realizable_60s_at_15min",
                "target_definition: r_realizable_60s_at_15min >= 2.0",
                "cutoff_minutes: 2",
                "default_output_kind: binary_score",
                "primary_metric: average_precision",
                "evaluation_metrics:",
                "  - average_precision",
                "",
            ]
        ),
        encoding="utf-8",
    )

    with pytest.raises(SpecValidationError, match="does not match target_field"):
        validate_spec_tree(fixture.ml_lab_root / "specs")


def test_validate_specs_rejects_undeclared_feature_sources(tmp_path: Path) -> None:
    """Feature columns should resolve to declared representation sources when present."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    feature_file = copied_root / "features" / "frontier_t15_v1.yaml"
    original_text = feature_file.read_text(encoding="utf-8")
    feature_file.write_text(
        original_text.replace(
            "source: dense_grid_15s_v1",
            "source: unknown_representation_v1",
            1,
        ),
        encoding="utf-8",
    )

    with pytest.raises(SpecValidationError, match="undeclared feature sources"):
        validate_spec_tree(copied_root)


def test_validate_specs_rejects_non_grouped_behavior_trajectory_columns(
    tmp_path: Path,
) -> None:
    """Trajectory feature specs should fail closed when channel-major ordering drifts."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    feature_file = copied_root / "features" / "behavior_trajectory_t15_v1.yaml"
    original_text = feature_file.read_text(encoding="utf-8")
    shuffled_text = original_text.replace(
        "  - name: price_state_step_01\n",
        "  - name: __trajectory_tmp_step__\n",
        1,
    )
    shuffled_text = shuffled_text.replace(
        "  - name: liquidity_usd_locf_step_00\n",
        "  - name: price_state_step_01\n",
        1,
    )
    shuffled_text = shuffled_text.replace(
        "  - name: __trajectory_tmp_step__\n",
        "  - name: liquidity_usd_locf_step_00\n",
        1,
    )
    feature_file.write_text(shuffled_text, encoding="utf-8")

    with pytest.raises(
        SpecLoaderError, match="trajectory feature columns must stay grouped by channel"
    ):
        validate_spec_tree(copied_root)


def test_validate_specs_rejects_reordered_behavior_trajectory_channel_blocks(
    tmp_path: Path,
) -> None:
    """Trajectory feature specs should fail closed on whole-channel block reorder."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    feature_file = copied_root / "features" / "behavior_trajectory_t15_v1.yaml"
    feature_file.write_text(
        _swap_trajectory_channel_blocks(feature_file.read_text(encoding="utf-8")),
        encoding="utf-8",
    )

    with pytest.raises(
        SpecLoaderError,
        match="canonical channel-major sequence",
    ):
        validate_spec_tree(copied_root)


@pytest.mark.requires_private_ml_lab_data
def test_validate_specs_accepts_hybrid_behavior_trajectory_columns_appended_after_canonical_block(
    tmp_path: Path,
) -> None:
    """Hybrid trajectory frames should validate when supported columns append after the canonical block."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    source_text = (
        copied_root / "features" / "behavior_trajectory_t15_v1.yaml"
    ).read_text(encoding="utf-8")
    hybrid_text = _replace_feature_frame_id(
        source_text,
        feature_frame_id=HYBRID_TRAJECTORY_FEATURE_FRAME_ID,
    )
    hybrid_text = _append_feature_column_blocks(
        hybrid_text,
        blocks=(
            (
                "liquidity_usd_locf",
                "Cutoff-aligned liquidity snapshot appended after the trajectory block",
            ),
            (
                "volume_60s",
                "Trailing 60-second volume window appended after the trajectory block",
            ),
        ),
    )
    copied_root.joinpath(
        "features", f"{HYBRID_TRAJECTORY_FEATURE_FRAME_ID}.yaml"
    ).write_text(hybrid_text, encoding="utf-8")

    loaded_specs = validate_spec_tree(copied_root)

    hybrid_feature = loaded_specs.features[HYBRID_TRAJECTORY_FEATURE_FRAME_ID]
    assert tuple(column.name for column in hybrid_feature.feature_columns) == (
        HYBRID_TRAJECTORY_FEATURE_COLUMNS
    )


@pytest.mark.requires_private_ml_lab_data
def test_validate_specs_accepts_dense_grid_summary_hybrid_columns_appended_after_canonical_block(
    tmp_path: Path,
) -> None:
    """Dense-grid summary hybrids should validate when appended after the canonical trajectory block."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    source_text = (
        copied_root / "features" / "behavior_trajectory_t15_v1.yaml"
    ).read_text(encoding="utf-8")
    hybrid_text = _replace_feature_frame_id(
        source_text,
        feature_frame_id=DENSE_GRID_SUMMARY_HYBRID_FEATURE_FRAME_ID,
    )
    hybrid_text = _append_feature_column_blocks(
        hybrid_text,
        blocks=tuple(
            (
                column_name,
                "Dense-grid summary feature appended after the canonical trajectory block",
            )
            for column_name in DENSE_GRID_SUMMARY_FEATURE_COLUMNS
        ),
    )
    copied_root.joinpath(
        "features", f"{DENSE_GRID_SUMMARY_HYBRID_FEATURE_FRAME_ID}.yaml"
    ).write_text(hybrid_text, encoding="utf-8")

    loaded_specs = validate_spec_tree(copied_root)

    summary_hybrid_feature = loaded_specs.features[
        DENSE_GRID_SUMMARY_HYBRID_FEATURE_FRAME_ID
    ]
    assert tuple(column.name for column in summary_hybrid_feature.feature_columns) == (
        DENSE_GRID_SUMMARY_HYBRID_FEATURE_COLUMNS
    )


def test_validate_specs_rejects_hybrid_behavior_trajectory_columns_when_non_trajectory_breaks_leading_block(
    tmp_path: Path,
) -> None:
    """Hybrid trajectory frames should fail closed when an extra column interrupts the leading block."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    source_text = (
        copied_root / "features" / "behavior_trajectory_t15_v1.yaml"
    ).read_text(encoding="utf-8")
    hybrid_text = _replace_feature_frame_id(
        source_text,
        feature_frame_id=HYBRID_TRAJECTORY_FEATURE_FRAME_ID,
    )
    interrupted_text = hybrid_text.replace(
        "  - name: price_state_step_02\n",
        "  - name: liquidity_usd_locf\n"
        "    source: dense_grid_15s_v1\n"
        "    description: Cutoff-aligned liquidity snapshot inserted too early\n"
        "  - name: price_state_step_02\n",
        1,
    )
    copied_root.joinpath(
        "features", f"{HYBRID_TRAJECTORY_FEATURE_FRAME_ID}.yaml"
    ).write_text(interrupted_text, encoding="utf-8")

    with pytest.raises(
        SpecLoaderError,
        match="trajectory feature columns must stay as one leading canonical block",
    ):
        validate_spec_tree(copied_root)


def test_validate_specs_rejects_reordered_hybrid_behavior_trajectory_channel_blocks(
    tmp_path: Path,
) -> None:
    """Hybrid trajectory frames should retain the canonical channel-major trajectory order."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    source_text = (
        copied_root / "features" / "behavior_trajectory_t15_v1.yaml"
    ).read_text(encoding="utf-8")
    hybrid_text = _replace_feature_frame_id(
        source_text,
        feature_frame_id=HYBRID_TRAJECTORY_FEATURE_FRAME_ID,
    )
    hybrid_text = _append_feature_column_blocks(
        hybrid_text,
        blocks=(
            (
                "liquidity_usd_locf",
                "Cutoff-aligned liquidity snapshot appended after the trajectory block",
            ),
        ),
    )
    copied_root.joinpath(
        "features", f"{HYBRID_TRAJECTORY_FEATURE_FRAME_ID}.yaml"
    ).write_text(
        _swap_trajectory_channel_blocks(hybrid_text),
        encoding="utf-8",
    )

    with pytest.raises(SpecLoaderError, match="canonical channel-major sequence"):
        validate_spec_tree(copied_root)


def test_validate_specs_rejects_cutoff_mismatches_between_task_and_feature(
    tmp_path: Path,
) -> None:
    """Pipeline validation should reject mismatched cutoff-sensitive task/feature pairings."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    feature_file = copied_root / "features" / "frontier_t15_v1.yaml"
    original_text = feature_file.read_text(encoding="utf-8")
    feature_file.write_text(
        original_text.replace("cutoff: t15", "cutoff: t30"),
        encoding="utf-8",
    )

    with pytest.raises(SpecValidationError, match="pairs feature frame"):
        validate_spec_tree(copied_root)


def test_validate_specs_rejects_dataset_without_explicit_source_bundle(
    tmp_path: Path,
) -> None:
    """Dataset specs should declare the full Run 3a source bundle explicitly."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    dataset_file = copied_root / "datasets" / "helios_research_v1.yaml"
    original_text = dataset_file.read_text(encoding="utf-8")
    dataset_file.write_text(
        original_text.replace(
            "source_bundle:\n  kind: local_backfill_visual_charts\n  visual_charts_pools_root: dev/data/example_dataset/visual_charts_full/pools\n  auto_labels_merged_path: dev/data/example_dataset/visual_charts_full/auto_labels_merged.json\n  same_slot_replay_reference_path: dev/data/example_dataset/same_slot_replay_reference.csv\n  r_realizable_reference_path: dev/data/example_dataset/pool_list_r_realizable.csv\n  scam_flags_reference_path: dev/data/example_dataset/pool_list_scam_flags.csv\n  training_labels_reference_path: dev/data/example_dataset/pool_list_training_labels.csv\n",
            "",
            1,
        ),
        encoding="utf-8",
    )

    with pytest.raises(SpecLoaderError, match="source_bundle"):
        validate_spec_tree(copied_root)


def test_validate_specs_rejects_unknown_schema_version(tmp_path: Path) -> None:
    """Specs should reject schema versions outside the v1 contract."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    task_file = copied_root / "tasks" / "buy_binary.yaml"
    original_text = task_file.read_text(encoding="utf-8")
    task_file.write_text(
        original_text.replace("schema_version: v1", "schema_version: v999", 1),
        encoding="utf-8",
    )

    with pytest.raises(SpecLoaderError, match="schema_version"):
        validate_spec_tree(copied_root)


@pytest.mark.requires_private_ml_lab_data
def test_validate_specs_accepts_valid_relational_runtime_declaration(
    tmp_path: Path,
) -> None:
    """Prediction stages should accept valid shared relational declarations."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    pipeline_path = (
        copied_root
        / "pipelines"
        / "reference"
        / "frontier_buy_binary_single_stage_v1.yaml"
    )
    _inject_relational_block(
        pipeline_path,
        model_id="lgbm_buy_v1",
        block=(
            "    relational_runtime_features:\n"
            "      - transform_id: trader_kmeans_v1\n"
            "        method: kmeans_centroid_features\n"
            "        input_columns:\n"
            "          - pool_age_seconds\n"
            "          - liquidity_usd\n"
            "          - volume_15s\n"
            "        params:\n"
            "          n_clusters: 2\n"
            "          random_state: 42\n"
            "        output_columns:\n"
            "          - name: kmeans_nearest_distance\n"
            "            kind: nearest_centroid_distance\n"
            "          - name: kmeans_cluster_id\n"
            "            kind: cluster_label\n"
            "            output_mode: audit_only\n"
        ),
    )

    validate_spec_tree(copied_root)


def test_validate_specs_rejects_relational_missing_input_column(tmp_path: Path) -> None:
    """Relational declarations should fail closed on unknown input columns."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    pipeline_path = (
        copied_root
        / "pipelines"
        / "reference"
        / "frontier_buy_binary_single_stage_v1.yaml"
    )
    _inject_relational_block(
        pipeline_path,
        model_id="lgbm_buy_v1",
        block=(
            "    relational_runtime_features:\n"
            "      - transform_id: trader_kmeans_v1\n"
            "        method: kmeans_centroid_features\n"
            "        input_columns:\n"
            "          - missing_feature\n"
            "        params:\n"
            "          n_clusters: 2\n"
            "          random_state: 42\n"
            "        output_columns:\n"
            "          - name: kmeans_nearest_distance\n"
            "            kind: nearest_centroid_distance\n"
        ),
    )

    with pytest.raises(SpecValidationError, match="missing input_columns"):
        validate_spec_tree(copied_root)


def test_validate_specs_rejects_relational_output_collision(tmp_path: Path) -> None:
    """Relational declarations should reject collisions with base feature columns."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    pipeline_path = (
        copied_root
        / "pipelines"
        / "reference"
        / "frontier_buy_binary_single_stage_v1.yaml"
    )
    _inject_relational_block(
        pipeline_path,
        model_id="lgbm_buy_v1",
        block=(
            "    relational_runtime_features:\n"
            "      - transform_id: trader_kmeans_v1\n"
            "        method: kmeans_centroid_features\n"
            "        input_columns:\n"
            "          - pool_age_seconds\n"
            "          - liquidity_usd\n"
            "        params:\n"
            "          n_clusters: 2\n"
            "          random_state: 42\n"
            "        output_columns:\n"
            "          - name: liquidity_usd\n"
            "            kind: nearest_centroid_distance\n"
        ),
    )

    with pytest.raises(
        SpecValidationError, match="collides with feature-frame columns"
    ):
        validate_spec_tree(copied_root)


def test_validate_specs_rejects_relational_cross_transform_dependency(
    tmp_path: Path,
) -> None:
    """Run 1 should reject sibling-transform chaining through relational outputs."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    pipeline_path = (
        copied_root
        / "pipelines"
        / "reference"
        / "frontier_buy_binary_single_stage_v1.yaml"
    )
    _inject_relational_block(
        pipeline_path,
        model_id="lgbm_buy_v1",
        block=(
            "    relational_runtime_features:\n"
            "      - transform_id: trader_kmeans_v1\n"
            "        method: kmeans_centroid_features\n"
            "        input_columns:\n"
            "          - pool_age_seconds\n"
            "          - liquidity_usd\n"
            "        params:\n"
            "          n_clusters: 2\n"
            "          random_state: 42\n"
            "        output_columns:\n"
            "          - name: kmeans_nearest_distance\n"
            "            kind: nearest_centroid_distance\n"
            "      - transform_id: trader_kmeans_margin_v1\n"
            "        method: kmeans_centroid_features\n"
            "        input_columns:\n"
            "          - kmeans_nearest_distance\n"
            "        params:\n"
            "          n_clusters: 2\n"
            "          random_state: 42\n"
            "        output_columns:\n"
            "          - name: kmeans_margin\n"
            "            kind: centroid_margin\n"
        ),
    )

    with pytest.raises(
        SpecValidationError, match="cannot depend on sibling relational outputs"
    ):
        validate_spec_tree(copied_root)


def test_validate_specs_rejects_faiss_without_self_exclusion(tmp_path: Path) -> None:
    """FAISS declarations should require an explicit self-exclusion policy."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    pipeline_path = (
        copied_root
        / "pipelines"
        / "reference"
        / "frontier_buy_binary_single_stage_v1.yaml"
    )
    _inject_relational_block(
        pipeline_path,
        model_id="lgbm_buy_v1",
        block=(
            "    relational_runtime_features:\n"
            "      - transform_id: trader_neighbors_v1\n"
            "        method: faiss_neighbor_features\n"
            "        input_columns:\n"
            "          - pool_age_seconds\n"
            "          - liquidity_usd\n"
            "        params:\n"
            "          k: 2\n"
            "        output_columns:\n"
            "          - name: mean_neighbor_distance\n"
            "            kind: mean_neighbor_distance\n"
        ),
    )

    with pytest.raises(SpecLoaderError, match="self_exclusion"):
        validate_spec_tree(copied_root)


def test_validate_specs_rejects_faiss_with_invalid_k(tmp_path: Path) -> None:
    """FAISS declarations should reject invalid neighbor counts."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    pipeline_path = (
        copied_root
        / "pipelines"
        / "reference"
        / "frontier_buy_binary_single_stage_v1.yaml"
    )
    _inject_relational_block(
        pipeline_path,
        model_id="lgbm_buy_v1",
        block=(
            "    relational_runtime_features:\n"
            "      - transform_id: trader_neighbors_v1\n"
            "        method: faiss_neighbor_features\n"
            "        input_columns:\n"
            "          - pool_age_seconds\n"
            "          - liquidity_usd\n"
            "        params:\n"
            "          k: 0\n"
            "          self_exclusion: true\n"
            "        output_columns:\n"
            "          - name: mean_neighbor_distance\n"
            "            kind: mean_neighbor_distance\n"
        ),
    )

    with pytest.raises(SpecLoaderError, match="params.k"):
        validate_spec_tree(copied_root)


def test_validate_specs_rejects_kmeans_with_neighbor_style_outputs(
    tmp_path: Path,
) -> None:
    """K-means declarations should reject FAISS-style output kinds."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    pipeline_path = (
        copied_root
        / "pipelines"
        / "reference"
        / "frontier_buy_binary_single_stage_v1.yaml"
    )
    _inject_relational_block(
        pipeline_path,
        model_id="lgbm_buy_v1",
        block=(
            "    relational_runtime_features:\n"
            "      - transform_id: trader_kmeans_v1\n"
            "        method: kmeans_centroid_features\n"
            "        input_columns:\n"
            "          - pool_age_seconds\n"
            "          - liquidity_usd\n"
            "        params:\n"
            "          n_clusters: 2\n"
            "          random_state: 42\n"
            "        output_columns:\n"
            "          - name: mean_neighbor_distance\n"
            "            kind: mean_neighbor_distance\n"
        ),
    )

    with pytest.raises(
        SpecLoaderError,
        match="kmeans_centroid_features cannot declare output kinds.*mean_neighbor_distance",
    ):
        validate_spec_tree(copied_root)


def test_validate_specs_rejects_kmeans_categorical_string_sidecar_overlay(
    tmp_path: Path,
) -> None:
    """K-means cohort reports should not imply categorical string overlays."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    pipeline_path = (
        copied_root
        / "pipelines"
        / "reference"
        / "frontier_buy_binary_single_stage_v1.yaml"
    )
    _inject_relational_block(
        pipeline_path,
        model_id="lgbm_buy_v1",
        block=(
            "    relational_runtime_features:\n"
            "      - transform_id: trader_kmeans_v1\n"
            "        method: kmeans_centroid_features\n"
            "        input_columns:\n"
            "          - pool_age_seconds\n"
            "          - liquidity_usd\n"
            "        params:\n"
            "          n_clusters: 2\n"
            "          random_state: 42\n"
            "        output_columns:\n"
            "          - name: kmeans_nearest_distance\n"
            "            kind: nearest_centroid_distance\n"
            "          - name: kmeans_cluster_id\n"
            "            kind: cluster_label\n"
            "            output_mode: audit_only\n"
            "        sidecar:\n"
            "          kind: cohort_report\n"
            "          label_field: auto_tags\n"
            "          sink: stage_evaluator_only\n"
        ),
    )

    with pytest.raises(
        SpecValidationError,
        match="K-means cohort_report only supports binary/flag label overlays",
    ):
        validate_spec_tree(copied_root)


def test_validate_specs_rejects_faiss_with_centroid_style_outputs(
    tmp_path: Path,
) -> None:
    """FAISS declarations should reject centroid/cluster-style output kinds."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    pipeline_path = (
        copied_root
        / "pipelines"
        / "reference"
        / "frontier_buy_binary_single_stage_v1.yaml"
    )
    _inject_relational_block(
        pipeline_path,
        model_id="lgbm_buy_v1",
        block=(
            "    relational_runtime_features:\n"
            "      - transform_id: trader_neighbors_v1\n"
            "        method: faiss_neighbor_features\n"
            "        input_columns:\n"
            "          - pool_age_seconds\n"
            "          - liquidity_usd\n"
            "        params:\n"
            "          k: 2\n"
            "          self_exclusion: true\n"
            "        output_columns:\n"
            "          - name: kmeans_nearest_distance\n"
            "            kind: nearest_centroid_distance\n"
        ),
    )

    with pytest.raises(
        SpecLoaderError,
        match="faiss_neighbor_features cannot declare output kinds.*nearest_centroid_distance",
    ):
        validate_spec_tree(copied_root)


def test_validate_specs_rejects_unsupervised_neighbor_label_ratio(
    tmp_path: Path,
) -> None:
    """Unsupervised stages should not declare label-conditioned FAISS outputs."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    pipeline_path = (
        copied_root / "pipelines" / "reference" / "scam_anomaly_sidecar_v1.yaml"
    )
    _inject_relational_block(
        pipeline_path,
        model_id="isolation_forest_scam_screen_v1",
        block=(
            "    relational_runtime_features:\n"
            "      - transform_id: trader_neighbors_v1\n"
            "        method: faiss_neighbor_features\n"
            "        input_columns:\n"
            "          - pool_age_seconds\n"
            "          - liquidity_usd\n"
            "        params:\n"
            "          k: 2\n"
            "          self_exclusion: true\n"
            "        output_columns:\n"
            "          - name: scam_neighbor_ratio\n"
            "            kind: neighbor_label_ratio\n"
            "            label_field: scam_flag\n"
        ),
    )

    with pytest.raises(SpecValidationError, match="unsupervised stage"):
        validate_spec_tree(copied_root)


@pytest.mark.requires_private_ml_lab_data
def test_validate_specs_accepts_faiss_target_task_id_on_binary_stage(
    tmp_path: Path,
) -> None:
    """Supervised binary stages may reference the stage task as a FAISS label source."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    pipeline_path = (
        copied_root
        / "pipelines"
        / "reference"
        / "frontier_buy_binary_single_stage_v1.yaml"
    )
    _inject_relational_block(
        pipeline_path,
        model_id="lgbm_buy_v1",
        block=(
            "    relational_runtime_features:\n"
            "      - transform_id: trader_neighbors_v1\n"
            "        method: faiss_neighbor_features\n"
            "        input_columns:\n"
            "          - pool_age_seconds\n"
            "          - liquidity_usd\n"
            "        params:\n"
            "          k: 2\n"
            "          self_exclusion: true\n"
            "        output_columns:\n"
            "          - name: winner_neighbor_ratio\n"
            "            kind: neighbor_label_ratio\n"
            "            target_task_id: buy_binary\n"
            "        sidecar:\n"
            "          kind: retrieval_rows\n"
            "          target_task_id: buy_binary\n"
            "          sink: run_local\n"
        ),
    )

    loaded_specs = validate_spec_tree(copied_root)

    assert "frontier_buy_binary_single_stage_v1" in loaded_specs.pipelines


def test_validate_specs_rejects_faiss_target_task_id_missing_stage_task(
    tmp_path: Path,
) -> None:
    """FAISS target-task sources should fail closed when the stage task is absent."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    pipeline_path = (
        copied_root
        / "pipelines"
        / "reference"
        / "frontier_buy_binary_single_stage_v1.yaml"
    )
    _inject_relational_block(
        pipeline_path,
        model_id="lgbm_buy_v1",
        block=(
            "    relational_runtime_features:\n"
            "      - transform_id: trader_neighbors_v1\n"
            "        method: faiss_neighbor_features\n"
            "        input_columns:\n"
            "          - pool_age_seconds\n"
            "          - liquidity_usd\n"
            "        params:\n"
            "          k: 2\n"
            "          self_exclusion: true\n"
            "        output_columns:\n"
            "          - name: winner_neighbor_ratio\n"
            "            kind: neighbor_label_ratio\n"
            "            target_task_id: missing_task\n"
        ),
    )

    with pytest.raises(SpecValidationError, match="missing stage task"):
        validate_spec_tree(copied_root)


def test_validate_specs_rejects_non_binary_faiss_target_task_id(
    tmp_path: Path,
) -> None:
    """FAISS target-task sources should reject non-binary stage tasks."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)

    pipeline_path = (
        copied_root
        / "pipelines"
        / "reference"
        / "frontier_buy_binary_single_stage_v1.yaml"
    )
    original_text = pipeline_path.read_text(encoding="utf-8")
    pipeline_path.write_text(
        original_text.replace(
            "      - head_id: buy_binary\n        task_id: buy_binary\n        output_kind: binary_score",
            "      - head_id: buy_binary\n        task_id: exit_multiple_bucket\n        output_kind: multiclass_distribution",
        ),
        encoding="utf-8",
    )
    _inject_relational_block(
        pipeline_path,
        model_id="lgbm_buy_v1",
        block=(
            "    relational_runtime_features:\n"
            "      - transform_id: trader_neighbors_v1\n"
            "        method: faiss_neighbor_features\n"
            "        input_columns:\n"
            "          - pool_age_seconds\n"
            "          - liquidity_usd\n"
            "        params:\n"
            "          k: 2\n"
            "          self_exclusion: true\n"
            "        output_columns:\n"
            "          - name: winner_neighbor_ratio\n"
            "            kind: neighbor_label_ratio\n"
            "            target_task_id: exit_multiple_bucket\n"
        ),
    )

    with pytest.raises(SpecValidationError, match="requires a binary task target"):
        validate_spec_tree(copied_root)
