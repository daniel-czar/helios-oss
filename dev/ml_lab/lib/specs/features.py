"""Feature spec models for the ML lab workspace."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import Field, model_validator

from dev.ml_lab.lib.specs.base import IdentifiedSpec, SpecBaseModel

_CUTOFF_PATTERN = re.compile(r"^t(?P<minutes>\d+)$")
_TRAJECTORY_STEP_PATTERN = re.compile(
    r"^(?P<channel_name>.+)_step_(?P<step_index>\d{2})$"
)
_ARTIFACT_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]*$"
_CANONICAL_TRAJECTORY_CHANNEL_ORDER_BY_FEATURE_FRAME: dict[str, tuple[str, ...]] = {
    "behavior_trajectory_t15_v1": (
        "price_state",
        "liquidity_usd_locf",
        "swap_count_15s",
        "volume_15s_usd",
        "unique_traders_15s",
    ),
}


def _matched_canonical_trajectory_channel_order(
    *,
    feature_frame_id: str,
    observed_channel_order: tuple[str, ...],
) -> tuple[str, ...] | None:
    """Return the expected canonical channel order for one trajectory block."""

    expected_channel_order = _CANONICAL_TRAJECTORY_CHANNEL_ORDER_BY_FEATURE_FRAME.get(
        feature_frame_id
    )
    if expected_channel_order is not None:
        return expected_channel_order

    observed_channel_names = frozenset(observed_channel_order)
    for (
        candidate_channel_order
    ) in _CANONICAL_TRAJECTORY_CHANNEL_ORDER_BY_FEATURE_FRAME.values():
        if len(candidate_channel_order) != len(observed_channel_order):
            continue
        if frozenset(candidate_channel_order) == observed_channel_names:
            return candidate_channel_order
    return None


class FeatureColumnSpec(SpecBaseModel):
    """Describe one feature column."""

    name: str
    source: str
    description: str | None = None


class PreprocessingPolicySpec(SpecBaseModel):
    """Describe preprocessing rules attached to a feature frame."""

    normalize: bool = False
    imputation: Literal["none", "zero", "median"] = "none"
    fit_on_train_only: bool = True

    @model_validator(mode="after")
    def validate_learned_state_policy(self) -> "PreprocessingPolicySpec":
        """Require learned preprocessing to stay train-fit only."""

        if self.fit_on_train_only:
            return self
        if self.normalize or self.imputation == "median":
            raise ValueError("learned preprocessing requires fit_on_train_only=true")
        return self


class SidecarFrameInputSpec(SpecBaseModel):
    """Declare one packageable sidecar frame to join into a feature frame."""

    sidecar_frame_id: str
    sidecar_package_id: str = Field(min_length=1, pattern=_ARTIFACT_ID_PATTERN)
    dataset_id: str | None = None
    join_keys: tuple[str, ...] = ("pool_address", "split")
    required_output_columns: tuple[str, ...] = Field(default_factory=tuple)
    column_renames: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_sidecar_input_contract(self) -> "SidecarFrameInputSpec":
        """Require stable join keys, output selections, and rename targets."""

        duplicate_join_keys = _duplicates(self.join_keys)
        if duplicate_join_keys:
            raise ValueError(f"join_keys must be unique: {duplicate_join_keys}")
        duplicate_outputs = _duplicates(self.required_output_columns)
        if duplicate_outputs:
            raise ValueError(
                f"required_output_columns must be unique: {duplicate_outputs}"
            )
        duplicate_rename_targets = _duplicates(tuple(self.column_renames.values()))
        if duplicate_rename_targets:
            raise ValueError(
                f"column_renames targets must be unique: {duplicate_rename_targets}"
            )
        unknown_rename_sources = sorted(
            set(self.column_renames) - set(self.required_output_columns)
        )
        if self.required_output_columns and unknown_rename_sources:
            raise ValueError(
                "column_renames must reference required_output_columns: "
                f"{unknown_rename_sources}"
            )
        return self


class FeatureSpec(IdentifiedSpec):
    """Describe a reusable feature frame."""

    feature_frame_id: str
    dataset_id: str
    export_id: str
    representation_ids: list[str] = Field(default_factory=list)
    cutoff: str
    aggregation_windows: list[str] = Field(default_factory=list)
    feature_columns: list[FeatureColumnSpec] = Field(min_length=1)
    sidecar_frame_inputs: list[SidecarFrameInputSpec] = Field(default_factory=list)
    preprocessing: PreprocessingPolicySpec = Field(
        default_factory=PreprocessingPolicySpec
    )

    @property
    def spec_id(self) -> str:
        """Return the feature-frame identifier."""

        return self.feature_frame_id

    @property
    def cutoff_minutes(self) -> int:
        """Return the normalized cutoff in minutes."""

        match = _CUTOFF_PATTERN.fullmatch(self.cutoff)
        if match is None:
            raise ValueError(f"unsupported cutoff format: {self.cutoff}")
        return int(match.group("minutes"))

    @model_validator(mode="after")
    def validate_cutoff_contract(self) -> "FeatureSpec":
        """Require a stable feature-cutoff format."""

        _ = self.cutoff_minutes
        return self

    @model_validator(mode="after")
    def validate_trajectory_feature_contract(self) -> "FeatureSpec":
        """Fail closed when a trajectory family drifts from its declared flattening order."""

        trajectory_columns: list[tuple[int, str, int]] = []
        for feature_index, feature_column in enumerate(self.feature_columns):
            match = _TRAJECTORY_STEP_PATTERN.fullmatch(feature_column.name)
            if match is None:
                continue
            trajectory_columns.append(
                (
                    feature_index,
                    match.group("channel_name"),
                    int(match.group("step_index")),
                )
            )

        if not trajectory_columns:
            return self

        trajectory_feature_indexes = [
            feature_index for feature_index, _, _ in trajectory_columns
        ]
        expected_trajectory_indexes = list(range(len(trajectory_columns)))
        if trajectory_feature_indexes != expected_trajectory_indexes:
            raise ValueError(
                "trajectory feature columns must stay as one leading canonical block "
                "before appended non-trajectory columns"
            )

        grouped_steps: list[tuple[str, list[int]]] = []
        for _, channel_name, step_index in trajectory_columns:
            if not grouped_steps or grouped_steps[-1][0] != channel_name:
                grouped_steps.append((channel_name, []))
            grouped_steps[-1][1].append(step_index)

        seen_channels: set[str] = set()
        expected_steps: list[int] | None = None
        for channel_name, step_indexes in grouped_steps:
            if channel_name in seen_channels:
                raise ValueError(
                    "trajectory feature columns must stay grouped by channel"
                )
            seen_channels.add(channel_name)

            contiguous_steps = list(range(len(step_indexes)))
            if step_indexes != contiguous_steps:
                raise ValueError(
                    "trajectory feature columns must stay ordered as step_00..step_NN within each channel"
                )
            if expected_steps is None:
                expected_steps = contiguous_steps
                continue
            if step_indexes != expected_steps:
                raise ValueError(
                    "trajectory feature columns must declare the same contiguous step set for every channel"
                )

        expected_channel_order = _matched_canonical_trajectory_channel_order(
            feature_frame_id=self.feature_frame_id,
            observed_channel_order=tuple(
                channel_name for channel_name, _ in grouped_steps
            ),
        )
        if expected_channel_order is not None:
            observed_channel_order = tuple(
                channel_name for channel_name, _ in grouped_steps
            )
            if observed_channel_order != expected_channel_order:
                raise ValueError(
                    "trajectory feature columns must stay ordered in the canonical "
                    f"channel-major sequence for '{self.feature_frame_id}'"
                )

        return self


def _duplicates(values: tuple[str, ...]) -> list[str]:
    """Return duplicate strings in stable sorted order."""

    return sorted({value for value in values if values.count(value) > 1})
