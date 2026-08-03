"""Sweep spec models for the ML lab workspace."""

from __future__ import annotations

from pydantic import Field

from dev.ml_lab.lib.specs.base import IdentifiedSpec, SpecBaseModel
from dev.ml_lab.lib.types import JSONValue


class SweepVariantSpec(SpecBaseModel):
    """Describe one named sweep variant."""

    id: str
    overrides: dict[str, JSONValue] = Field(min_length=1)


class SweepSpec(IdentifiedSpec):
    """Describe a validation-grade sweep definition."""

    sweep_id: str
    base_pipeline: str
    variants: list[SweepVariantSpec] = Field(min_length=1)
    comparison_baseline: str | None = None

    @property
    def spec_id(self) -> str:
        """Return the sweep identifier."""

        return self.sweep_id
