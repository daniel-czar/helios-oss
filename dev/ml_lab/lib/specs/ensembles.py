"""Ensemble policy models for the ML lab workspace."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, model_validator

from dev.ml_lab.lib.specs.base import SpecBaseModel


class WeightedScoreEnsemblePolicySpec(SpecBaseModel):
    """Combine compatible heads with a weighted score."""

    type: Literal["weighted_score"]
    weights: dict[str, float] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_weight_sum(self) -> "WeightedScoreEnsemblePolicySpec":
        """Require positive total weight."""

        if sum(self.weights.values()) <= 0:
            raise ValueError("weighted_score ensemble requires a positive total weight")
        return self


class RankAverageEnsemblePolicySpec(SpecBaseModel):
    """Average compatible input ranks."""

    type: Literal["rank_average"]


class VoteEnsemblePolicySpec(SpecBaseModel):
    """Combine binary-style heads by vote."""

    type: Literal["vote"]
    minimum_votes: int | None = Field(default=None, ge=1)


EnsemblePolicySpec = Annotated[
    WeightedScoreEnsemblePolicySpec
    | RankAverageEnsemblePolicySpec
    | VoteEnsemblePolicySpec,
    Field(discriminator="type"),
]
