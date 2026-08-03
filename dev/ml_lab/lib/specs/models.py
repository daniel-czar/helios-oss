"""Model spec models for the ML lab workspace."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from dev.ml_lab.lib.specs.base import IdentifiedSpec, SpecBaseModel
from dev.ml_lab.lib.types import JSONValue


class CalibrationWrapperSpec(SpecBaseModel):
    """Describe an optional calibration wrapper."""

    method: Literal["platt", "isotonic"]


class ConformalWrapperSpec(SpecBaseModel):
    """Describe an optional conformal wrapper."""

    method: Literal["split_conformal", "cv_plus"]


class ModelSpec(IdentifiedSpec):
    """Describe one model family and its parameters."""

    model_id: str
    family: Literal[
        "lightgbm",
        "xgboost",
        "logistic_regression",
        "random_forest",
        "isolation_forest",
        "one_class_svm",
        "dummy",
    ]
    params: dict[str, JSONValue] = Field(default_factory=dict)
    calibration: CalibrationWrapperSpec | None = None
    conformal: ConformalWrapperSpec | None = None

    @property
    def spec_id(self) -> str:
        """Return the model identifier."""

        return self.model_id
