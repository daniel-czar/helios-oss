"""Tests for research-family rendering and generated-spec ownership."""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import pytest
import yaml  # type: ignore[import-untyped]

from dev.ml_lab.lib.bootstrap_common import load_research_family_source_file
from dev.ml_lab.lib.research_family_renderer import (
    ResearchFamilyRenderError,
    render_research_family,
)
from dev.ml_lab.lib.specs.research_families import ResearchFamilySpec
from dev.ml_lab.lib.specs.validation import validate_spec_tree

SPEC_ROOT = Path("dev/ml_lab/specs")
SOURCE_PATH = Path(
    "dev/ml_lab/spec_sources/research_families/frontier_buy_cutoff_proving_v1.yaml"
)


def _copy_specs_without_replay_contracts(tmp_path: Path) -> Path:
    """Return a temp spec tree without unrelated replay-contract noise."""

    copied_root = tmp_path / "specs"
    shutil.copytree(SPEC_ROOT, copied_root)
    shutil.rmtree(copied_root / "replay_contracts")
    return copied_root


def _remove_generated_family(specs_root: Path, family_id: str) -> None:
    """Remove one copied generated family so a test can start from no ownership."""

    for family in ("features", "pipelines", "splits", "tasks"):
        family_root = specs_root / family / "generated" / family_id
        if family_root.exists():
            shutil.rmtree(family_root)
    manifest_path = specs_root / "generated" / "research_families" / f"{family_id}.json"
    if manifest_path.exists():
        manifest_path.unlink()


def _load_yaml(path: Path) -> dict[str, object]:
    """Load one generated YAML mapping."""

    payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise TypeError(f"{path}: expected YAML mapping")
    return payload


def _digest_generated_outputs(
    paths: tuple[Path, ...],
    manifest_path: Path,
    *,
    specs_root: Path,
) -> str:
    """Return one stable digest for generated files and their manifest."""

    digest = hashlib.sha256()
    for path in sorted((*paths, manifest_path), key=lambda value: value.as_posix()):
        digest.update(path.relative_to(specs_root).as_posix().encode("utf-8"))
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _source_with_cutoffs(
    source: ResearchFamilySpec,
    cutoffs: list[int],
) -> ResearchFamilySpec:
    """Return a validated copy of a source with different cutoffs."""

    payload = source.model_dump(mode="json", exclude_none=True)
    payload["cutoff_minutes"] = cutoffs
    return ResearchFamilySpec.model_validate(payload)


@pytest.mark.requires_private_ml_lab_data
def test_render_frontier_buy_family_emits_concrete_cutoff_siblings(
    tmp_path: Path,
) -> None:
    """The first proving family should render ordinary concrete YAML siblings."""

    specs_root = _copy_specs_without_replay_contracts(tmp_path)
    source = load_research_family_source_file(SOURCE_PATH)

    result = render_research_family(source, specs_root=specs_root)

    assert len(result.written_paths) == 9
    task_t2_path = (
        specs_root
        / "tasks"
        / "generated"
        / "frontier_buy_cutoff_proving_v1"
        / "buy_binary_t2_research_v1.yaml"
    )
    task_t15_path = (
        specs_root
        / "tasks"
        / "generated"
        / "frontier_buy_cutoff_proving_v1"
        / "buy_binary_t15_research_v1.yaml"
    )
    split_path = (
        specs_root
        / "splits"
        / "generated"
        / "frontier_buy_cutoff_proving_v1"
        / "pool_split_seed42_research_label_matrix_v1.yaml"
    )
    pipeline_t2_path = (
        specs_root
        / "pipelines"
        / "generated"
        / "frontier_buy_cutoff_proving_v1"
        / "frontier_buy_binary_single_stage_t2_research_v1.yaml"
    )
    kmeans_pipeline_t2_path = (
        specs_root
        / "pipelines"
        / "generated"
        / "frontier_buy_cutoff_proving_v1"
        / "frontier_buy_kmeans_single_stage_t2_research_v1.yaml"
    )

    task_t2 = _load_yaml(task_t2_path)
    assert task_t2["label_view_id"] == "research_label_matrix_v1"
    assert task_t2["target_field"] == "r_realizable_60s_at_2min"
    assert task_t2["target_definition"] == "r_realizable_60s_at_2min >= 2.0"
    assert task_t2["cutoff_minutes"] == 2

    task_t15 = _load_yaml(task_t15_path)
    assert task_t15["target_field"] == "r_realizable_60s_at_15min"
    assert task_t15["cutoff_minutes"] == 15

    split = _load_yaml(split_path)
    assert split["label_view_id"] == "research_label_matrix_v1"
    assert split["stratify_fields"] == []

    pipeline_t2 = _load_yaml(pipeline_t2_path)
    assert pipeline_t2["default_label_view_id"] == "research_label_matrix_v1"
    assert pipeline_t2["split_id"] == "pool_split_seed42_research_label_matrix_v1"

    kmeans_pipeline_t2 = _load_yaml(kmeans_pipeline_t2_path)
    assert kmeans_pipeline_t2["default_label_view_id"] == "research_label_matrix_v1"
    kmeans_stage = kmeans_pipeline_t2["nodes"][0]
    assert isinstance(kmeans_stage, dict)
    relational_features = kmeans_stage["relational_runtime_features"]
    assert isinstance(relational_features, list)
    kmeans_transform = relational_features[0]
    assert kmeans_transform["method"] == "kmeans_centroid_features"
    assert kmeans_transform["sidecar"]["label_field"] == "scam_blacklist_flag"
    assert kmeans_transform["sidecar"]["sink"] == "stage_evaluator_only"

    loaded_specs = validate_spec_tree(specs_root)
    assert "buy_binary_t2_research_v1" in loaded_specs.tasks
    assert "frontier_t2_research_buy_v1" in loaded_specs.features
    assert "pool_split_seed42_research_label_matrix_v1" in loaded_specs.splits
    assert "frontier_buy_binary_single_stage_t2_research_v1" in loaded_specs.pipelines
    assert "frontier_buy_kmeans_single_stage_t2_research_v1" in loaded_specs.pipelines


def test_research_family_render_is_deterministic(tmp_path: Path) -> None:
    """Rendering the same source twice should not drift generated output bytes."""

    specs_root = _copy_specs_without_replay_contracts(tmp_path)
    source = load_research_family_source_file(SOURCE_PATH)

    first_result = render_research_family(source, specs_root=specs_root)
    first_digest = _digest_generated_outputs(
        first_result.written_paths,
        first_result.ownership_manifest_path,
        specs_root=specs_root,
    )
    second_result = render_research_family(source, specs_root=specs_root)
    second_digest = _digest_generated_outputs(
        second_result.written_paths,
        second_result.ownership_manifest_path,
        specs_root=specs_root,
    )

    assert second_result.pruned_paths == ()
    assert second_digest == first_digest


def test_research_family_renderer_fails_or_prunes_stale_owned_outputs(
    tmp_path: Path,
) -> None:
    """Renderer ownership should catch stale previously owned concrete siblings."""

    specs_root = _copy_specs_without_replay_contracts(tmp_path)
    source = load_research_family_source_file(SOURCE_PATH)
    render_research_family(source, specs_root=specs_root)
    t15_task_path = (
        specs_root
        / "tasks"
        / "generated"
        / "frontier_buy_cutoff_proving_v1"
        / "buy_binary_t15_research_v1.yaml"
    )
    source_t2_only = _source_with_cutoffs(source, [2])

    with pytest.raises(ResearchFamilyRenderError, match="stale previously owned"):
        render_research_family(source_t2_only, specs_root=specs_root)

    result = render_research_family(
        source_t2_only,
        specs_root=specs_root,
        stale_policy="prune",
    )

    assert not t15_task_path.exists()
    assert len(result.pruned_paths) == 4
    manifest_payload = json.loads(
        result.ownership_manifest_path.read_text(encoding="utf-8")
    )
    output_paths = {
        output["path"]
        for output in manifest_payload["outputs"]
        if isinstance(output, dict)
    }
    assert (
        "tasks/generated/frontier_buy_cutoff_proving_v1/"
        "buy_binary_t15_research_v1.yaml" not in output_paths
    )


def test_research_family_renderer_rejects_manifest_path_escape(
    tmp_path: Path,
) -> None:
    """Corrupt ownership manifests must not be able to redirect pruning."""

    specs_root = _copy_specs_without_replay_contracts(tmp_path)
    source = load_research_family_source_file(SOURCE_PATH)
    result = render_research_family(source, specs_root=specs_root)
    payload = json.loads(result.ownership_manifest_path.read_text(encoding="utf-8"))
    first_output = payload["outputs"][0]
    assert isinstance(first_output, dict)
    first_output["path"] = "../outside.yaml"
    result.ownership_manifest_path.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    with pytest.raises(ResearchFamilyRenderError, match="relative to the specs root"):
        render_research_family(source, specs_root=specs_root, stale_policy="prune")


def test_research_family_renderer_rejects_existing_unowned_expected_path(
    tmp_path: Path,
) -> None:
    """A previous manifest must not silently adopt newly expected files."""

    specs_root = _copy_specs_without_replay_contracts(tmp_path)
    source = load_research_family_source_file(SOURCE_PATH)
    _remove_generated_family(specs_root, source.family_id)
    render_research_family(_source_with_cutoffs(source, [2]), specs_root=specs_root)
    unowned_t15_task_path = (
        specs_root
        / "tasks"
        / "generated"
        / "frontier_buy_cutoff_proving_v1"
        / "buy_binary_t15_research_v1.yaml"
    )
    unowned_t15_task_path.write_text(
        "schema_version: v1\n"
        "title: Unowned T15 Task\n"
        "task_id: buy_binary_t15_research_v1\n",
        encoding="utf-8",
    )

    with pytest.raises(ResearchFamilyRenderError, match="unowned YAML files"):
        render_research_family(source, specs_root=specs_root)


def test_research_family_renderer_rejects_owned_hash_drift_before_prune(
    tmp_path: Path,
) -> None:
    """Prune should only delete files whose content still matches ownership."""

    specs_root = _copy_specs_without_replay_contracts(tmp_path)
    source = load_research_family_source_file(SOURCE_PATH)
    render_research_family(source, specs_root=specs_root)
    t15_task_path = (
        specs_root
        / "tasks"
        / "generated"
        / "frontier_buy_cutoff_proving_v1"
        / "buy_binary_t15_research_v1.yaml"
    )
    t15_task_path.write_text(
        t15_task_path.read_text(encoding="utf-8") + "# local edit\n",
        encoding="utf-8",
    )

    with pytest.raises(ResearchFamilyRenderError, match="hash drifted"):
        render_research_family(
            _source_with_cutoffs(source, [2]),
            specs_root=specs_root,
            stale_policy="prune",
        )


def test_research_family_renderer_rejects_symlinked_owned_path(
    tmp_path: Path,
) -> None:
    """Generated writes should not follow symlinked owned outputs."""

    specs_root = _copy_specs_without_replay_contracts(tmp_path)
    source = load_research_family_source_file(SOURCE_PATH)
    render_research_family(source, specs_root=specs_root)
    t2_task_path = (
        specs_root
        / "tasks"
        / "generated"
        / "frontier_buy_cutoff_proving_v1"
        / "buy_binary_t2_research_v1.yaml"
    )
    outside_path = tmp_path / "outside.yaml"
    outside_path.write_text("outside\n", encoding="utf-8")
    t2_task_path.unlink()
    t2_task_path.symlink_to(outside_path)

    with pytest.raises(ResearchFamilyRenderError, match="symlinks"):
        render_research_family(source, specs_root=specs_root)
