"""Typed sidecar recipe protocol for official ML lab materialization."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, TypeAlias

import pandas as pd

from dev.ml_lab.lib.specs.common import SidecarCorpusRef
from dev.ml_lab.lib.specs.sidecar_recipes import SidecarRecipeSpec
from dev.ml_lab.lib.types import (
    SidecarFrameId,
    SidecarMaterializationMode,
    SidecarStateId,
    SidecarStateRole,
)

JSONScalar: TypeAlias = str | int | float | bool | None
JSONSerializable: TypeAlias = (
    JSONScalar | list["JSONSerializable"] | dict[str, "JSONSerializable"]
)
SidecarStatePayload: TypeAlias = dict[str, JSONSerializable]


@dataclass(frozen=True)
class FittedSidecarState:
    """Return value from one recipe fit function."""

    payload: SidecarStatePayload


@dataclass(frozen=True)
class SidecarFitContext:
    """Context passed to a sidecar recipe fit function."""

    sidecar_state_id: SidecarStateId
    materialization_mode: SidecarMaterializationMode
    fit_corpus_ref: SidecarCorpusRef
    state_role: SidecarStateRole
    knowledge_cutoff: str
    state_generation: str
    refit_from_state_id: SidecarStateId | None
    loaded_feature_sources: tuple[str, ...]
    loaded_label_sources: tuple[str, ...]


@dataclass(frozen=True)
class SidecarScoreContext:
    """Context passed to a sidecar recipe transform function."""

    sidecar_frame_id: SidecarFrameId
    materialization_mode: SidecarMaterializationMode
    score_corpus_ref: SidecarCorpusRef
    state_role: SidecarStateRole
    loaded_feature_sources: tuple[str, ...]
    forbidden_transform_columns: tuple[str, ...]


class SidecarFitFunction(Protocol):
    """Callable contract for fitting one sidecar recipe state."""

    def __call__(
        self,
        fit_frame: pd.DataFrame,
        fit_labels_if_allowed: pd.DataFrame | None,
        recipe_spec: SidecarRecipeSpec,
        fit_context: SidecarFitContext,
    ) -> FittedSidecarState:
        """Fit one immutable sidecar state."""
        ...


class SidecarTransformFunction(Protocol):
    """Callable contract for transforming one target-blind scoring frame."""

    def __call__(
        self,
        fitted_state: FittedSidecarState,
        scoring_frame_without_targets: pd.DataFrame,
        recipe_spec: SidecarRecipeSpec,
        score_context: SidecarScoreContext,
    ) -> pd.DataFrame:
        """Transform one target-blind scoring frame into sidecar outputs."""
        ...


@dataclass(frozen=True)
class ResolvedSidecarRecipe:
    """Resolved callable entrypoints for one sidecar recipe."""

    fit: SidecarFitFunction
    transform: SidecarTransformFunction
    module_path: str
