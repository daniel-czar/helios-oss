"""Target recipe source models for the ML lab workspace."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import Field, model_validator

from dev.ml_lab.lib.specs.base import IdentifiedSpec, SpecBaseModel

_VERSIONED_RECIPE_ID_RE = re.compile(r"^(?P<prefix>[a-z0-9_]+)_v(?P<version>\d+)$")
_REQUIRED_SOURCE_TABLES = (
    "pool_membership",
    "windows_15s_grid_source",
    "pool_timeseries",
    "pool_metadata",
)


class RRealizableCustomParameters(SpecBaseModel):
    """Parameter block for the validated r_realizable_custom recipe."""

    persistence_seconds: int = Field(gt=0)
    max_drop_pct: float = Field(ge=0.0, lt=1.0)
    min_liq_during_persistence_usd: float = Field(ge=0.0)
    min_liq_at_entry_usd: float | None = Field(default=None, ge=0.0)
    exit_at_inception_min: int = Field(gt=0)
    cutoff_minutes: list[int] = Field(
        min_length=1,
        json_schema_extra={"uniqueItems": True},
    )

    @model_validator(mode="after")
    def validate_cutoffs(self) -> "RRealizableCustomParameters":
        """Require unique positive cutoffs that stay below the exit horizon."""

        if len(self.cutoff_minutes) != len(set(self.cutoff_minutes)):
            raise ValueError("cutoff_minutes must be unique")
        invalid_cutoffs = sorted(
            cutoff
            for cutoff in self.cutoff_minutes
            if cutoff <= 0 or cutoff >= self.exit_at_inception_min
        )
        if invalid_cutoffs:
            raise ValueError(
                "cutoff_minutes must be positive and strictly below "
                f"exit_at_inception_min: {invalid_cutoffs}"
            )
        return self


class TargetRecipeSpec(IdentifiedSpec):
    """Describe one non-loaded target recipe source."""

    target_recipe_id: str
    target_input_source_kind: Literal["frozen_export_raw_tables_v1"]
    recipe_kind: Literal["r_realizable_custom"]
    required_source_tables: list[str] = Field(
        min_length=1,
        json_schema_extra={"uniqueItems": True},
    )
    source_algorithm_provenance: tuple[str, ...] = Field(
        min_length=1,
        json_schema_extra={"uniqueItems": True},
    )
    output_columns: list[str] = Field(
        min_length=1,
        json_schema_extra={"uniqueItems": True},
    )
    parameters: RRealizableCustomParameters

    @property
    def spec_id(self) -> str:
        """Return the target-recipe identifier."""

        return self.target_recipe_id

    @property
    def target_matrix_id(self) -> str:
        """Return the canonical target-matrix identifier for this recipe."""

        return self.target_recipe_id

    @property
    def recipe_id_prefix(self) -> str:
        """Return the recipe identifier without its version suffix."""

        match = _VERSIONED_RECIPE_ID_RE.match(self.target_recipe_id)
        if match is None:
            raise ValueError("target_recipe_id must end with a version suffix like _v1")
        return str(match.group("prefix"))

    @model_validator(mode="after")
    def validate_contract(self) -> "TargetRecipeSpec":
        """Require explicit naming and source-table contracts."""

        match = _VERSIONED_RECIPE_ID_RE.match(self.target_recipe_id)
        if match is None:
            raise ValueError("target_recipe_id must end with a version suffix like _v1")

        if set(self.required_source_tables) != set(_REQUIRED_SOURCE_TABLES):
            raise ValueError(
                "required_source_tables must match the v1 frozen-export contract: "
                f"{list(_REQUIRED_SOURCE_TABLES)}"
            )
        if len(self.required_source_tables) != len(set(self.required_source_tables)):
            raise ValueError("required_source_tables must be unique")
        if len(self.source_algorithm_provenance) != len(
            set(self.source_algorithm_provenance)
        ):
            raise ValueError("source_algorithm_provenance must be unique")

        prefix = str(match.group("prefix"))
        required_horizon_token = f"{self.parameters.persistence_seconds}s"
        if required_horizon_token not in prefix:
            raise ValueError(
                "target_recipe_id must keep the persistence horizon visible, "
                f"expected token '{required_horizon_token}'"
            )

        expected_output_columns = [
            f"{prefix}_at_{cutoff}min" for cutoff in self.parameters.cutoff_minutes
        ]
        if self.output_columns != expected_output_columns:
            raise ValueError(
                "output_columns must match the target_recipe_id prefix and cutoff_minutes"
            )
        if len(self.output_columns) != len(set(self.output_columns)):
            raise ValueError("output_columns must be unique")
        return self
