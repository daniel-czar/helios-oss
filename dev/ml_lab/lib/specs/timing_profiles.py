"""Timing-profile source models for Fresh PumpSwap T+n readiness."""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import Field, field_validator, model_validator

from dev.ml_lab.lib.specs.base import IdentifiedSpec, SpecBaseModel

_TARGET_FIELD_RE = re.compile(r"^r_realizable_60s_at_(?P<minutes>\d+)min$")
_MINUTE_ONLY_ERROR = (
    "T+n v1 supports whole-minute positive integer offsets only; "
    "fractional or second-level offsets are out of scope"
)


def _minute_integer(value: Any) -> int:
    """Validate and return one whole-minute integer offset.

    Args:
        value: Raw YAML value for an offset or window size.

    Returns:
        int: The validated positive integer value.

    Raises:
        ValueError: If the value is not a positive integer minute/count value.
    """

    if isinstance(value, bool):
        raise ValueError(_MINUTE_ONLY_ERROR)
    if isinstance(value, int):
        if value <= 0:
            raise ValueError(_MINUTE_ONLY_ERROR)
        return value
    raise ValueError(_MINUTE_ONLY_ERROR)


class FreshPumpSwapBucketThresholdSpec(SpecBaseModel):
    """Bucket thresholds used by one Fresh PumpSwap timing profile."""

    original_labeled_winner_cutoff: float = Field(gt=0.0)
    near_winner: float = Field(gt=0.0)
    hard_loser: float = Field(gt=0.0)
    medium_loser: float = Field(gt=0.0)


class FreshPumpSwapLabelReusePolicySpec(SpecBaseModel):
    """Pool-address keyed trusted-label reuse policy."""

    key: Literal["pool_address"] = "pool_address"
    trusted_values: list[Literal["organic", "manipulated", "unclear"]] = Field(
        min_length=1,
        json_schema_extra={"uniqueItems": True},
    )
    source_fields: list[str] = Field(
        min_length=1,
        json_schema_extra={"uniqueItems": True},
    )

    @model_validator(mode="after")
    def validate_reuse_policy(self) -> "FreshPumpSwapLabelReusePolicySpec":
        """Require deterministic trusted-value and source-field declarations."""

        if len(self.trusted_values) != len(set(self.trusted_values)):
            raise ValueError("trusted_values must be unique")
        if len(self.source_fields) != len(set(self.source_fields)):
            raise ValueError("source_fields must be unique")
        return self


class FreshPumpSwapTimingProfileSpec(SpecBaseModel):
    """One whole-minute Fresh PumpSwap T+n profile."""

    timing_profile_id: str
    decision_offset_minutes: int
    feature_cutoff_minutes: int
    closed_window_size_seconds: int
    closed_window_count: int
    target_horizon_seconds: int = Field(gt=0)
    target_entry_base: Literal["decision_time_price"]
    target_field: str
    winner_floor: float = Field(gt=0.0)
    bucket_thresholds: FreshPumpSwapBucketThresholdSpec
    label_reuse_policy: FreshPumpSwapLabelReusePolicySpec

    @field_validator(
        "decision_offset_minutes",
        "feature_cutoff_minutes",
        "closed_window_count",
        mode="before",
    )
    @classmethod
    def validate_positive_integer(cls, value: Any) -> int:
        """Reject fractional and second-level timing declarations explicitly."""

        return _minute_integer(value)

    @field_validator("closed_window_size_seconds", mode="before")
    @classmethod
    def validate_window_size(cls, value: Any) -> int:
        """Validate a positive integer closed-window size."""

        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError("closed_window_size_seconds must be a positive integer")
        return value

    @model_validator(mode="after")
    def validate_profile_contract(self) -> "FreshPumpSwapTimingProfileSpec":
        """Require minute-only closed-window timing profile consistency."""

        if self.decision_offset_minutes != self.feature_cutoff_minutes:
            raise ValueError(
                "decision_offset_minutes must equal feature_cutoff_minutes for T+n v1"
            )
        total_seconds = self.decision_offset_minutes * 60
        if total_seconds % self.closed_window_size_seconds != 0:
            raise ValueError(_MINUTE_ONLY_ERROR)
        expected_count = total_seconds // self.closed_window_size_seconds
        if self.closed_window_count != expected_count:
            raise ValueError(
                "closed_window_count must equal "
                "decision_offset_minutes * 60 / closed_window_size_seconds"
            )

        match = _TARGET_FIELD_RE.fullmatch(self.target_field)
        if match is None:
            raise ValueError("target_field must use r_realizable_60s_at_<N>min")
        if int(match.group("minutes")) != self.decision_offset_minutes:
            raise ValueError("target_field minute suffix must match decision offset")
        return self


class FreshPumpSwapTimingProfileSourceSpec(IdentifiedSpec):
    """Source file containing Fresh PumpSwap timing profiles."""

    timing_profile_source_id: str
    profiles: list[FreshPumpSwapTimingProfileSpec] = Field(min_length=1)

    @property
    def spec_id(self) -> str:
        """Return the timing-profile source identifier."""

        return self.timing_profile_source_id

    @model_validator(mode="after")
    def validate_source_contract(self) -> "FreshPumpSwapTimingProfileSourceSpec":
        """Require unique profile IDs and offsets."""

        profile_ids = [profile.timing_profile_id for profile in self.profiles]
        if len(profile_ids) != len(set(profile_ids)):
            raise ValueError("timing_profile_id values must be unique")
        offsets = [profile.decision_offset_minutes for profile in self.profiles]
        if len(offsets) != len(set(offsets)):
            raise ValueError("decision_offset_minutes values must be unique")
        return self
