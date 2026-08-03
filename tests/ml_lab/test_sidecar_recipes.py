"""Tests for P2 sidecar recipe resolution."""

from __future__ import annotations

import pytest

from dev.ml_lab.lib.sidecars.recipes import (
    SidecarRecipeResolutionError,
    fit_mean_centered_score,
    resolve_recipe_functions,
    transform_mean_centered_score,
)
from dev.ml_lab.lib.specs.sidecar_recipes import SidecarRecipeSpec


def test_resolver_accepts_builtin_sidecar_recipe_module() -> None:
    """The resolver should load declared functions from the allowed namespace."""

    resolved = resolve_recipe_functions(_recipe_spec())

    assert resolved.fit is fit_mean_centered_score
    assert resolved.transform is transform_mean_centered_score


def test_resolver_rejects_modules_outside_sidecar_namespace() -> None:
    """Dynamic recipe imports should be constrained to the sidecar package."""

    recipe = _recipe_spec(module="os")

    with pytest.raises(SidecarRecipeResolutionError, match="dev.ml_lab.lib.sidecars"):
        resolve_recipe_functions(recipe)


def test_resolver_reports_missing_recipe_function() -> None:
    """Missing implementation functions should fail with a clear error."""

    recipe = _recipe_spec(transform_function="does_not_exist")

    with pytest.raises(SidecarRecipeResolutionError, match="function not found"):
        resolve_recipe_functions(recipe)


def test_recipe_rejects_forbidden_columns_as_transform_inputs() -> None:
    """Recipes must not certify forbidden target columns as ordinary inputs."""

    with pytest.raises(ValueError, match="forbidden transform columns"):
        _recipe_spec(input_columns=("feature_a", "target_signal"))


def test_recipe_rejects_forbidden_columns_as_join_keys() -> None:
    """Join keys are also delivered to transform functions and must be clean."""

    with pytest.raises(ValueError, match="join_keys must not include forbidden"):
        _recipe_spec(join_keys=("pool_address", "target_signal"))


@pytest.mark.parametrize(
    "column_name",
    [
        "target_signal",
        "label_source",
        "future_return",
        "posthoc_score",
        "r_realizable",
    ],
)
def test_recipe_rejects_target_like_transform_inputs(column_name: str) -> None:
    """Target-like naming should fail even when the column is not forbidden."""

    with pytest.raises(ValueError, match="target/label/research-derived"):
        _recipe_spec(
            input_columns=("feature_a", column_name),
            forbidden_transform_columns=("leakage_guard",),
        )


def test_recipe_rejects_target_like_join_keys() -> None:
    """Target-like join keys should not bypass target-blind input guards."""

    with pytest.raises(ValueError, match="join_keys look target/label"):
        _recipe_spec(
            join_keys=("pool_address", "r_realizable"),
            forbidden_transform_columns=("target_signal",),
        )


def _recipe_spec(
    *,
    module: str = "dev.ml_lab.lib.sidecars.recipes",
    fit_function: str = "fit_mean_centered_score",
    transform_function: str = "transform_mean_centered_score",
    join_keys: tuple[str, ...] = ("pool_address", "split"),
    input_columns: tuple[str, ...] = ("feature_a", "feature_b"),
    forbidden_transform_columns: tuple[str, ...] = (
        "target_signal",
        "r_realizable",
    ),
) -> SidecarRecipeSpec:
    """Return a minimal proving sidecar recipe spec."""

    return SidecarRecipeSpec.model_validate(
        {
            "schema_version": "v1",
            "sidecar_recipe_id": "proving_sidecar_v1",
            "title": "Proving Sidecar V1",
            "recipe_kind": "deterministic_transform",
            "implementation": {
                "module": module,
                "fit_function": fit_function,
                "transform_function": transform_function,
            },
            "cutoff_minutes": 15,
            "row_grain": "pool_address_split",
            "join_keys": list(join_keys),
            "input_columns": list(input_columns),
            "forbidden_transform_columns": list(forbidden_transform_columns),
            "target_dependency": "none",
            "output_columns": [{"name": "proving_score", "kind": "score"}],
            "promotion_status_floor": "recipe_backed",
        }
    )
