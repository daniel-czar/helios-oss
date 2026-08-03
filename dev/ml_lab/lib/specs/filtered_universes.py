"""Filtered-universe spec models for the ML lab workspace."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from pydantic import Field, model_validator

from dev.ml_lab.lib.fingerprints import sha256_hex, stable_json_dumps
from dev.ml_lab.lib.specs.base import IdentifiedSpec, SpecBaseModel


class FilteredUniverseSourceLineageSpec(SpecBaseModel):
    """Identify the immutable upstream lineage for one filtered universe."""

    dataset_id: str
    export_id: str
    feature_frame_id: str
    feature_frame_artifact_fingerprint: str
    split_id: str
    split_artifact_fingerprint: str
    cohort_key: str


class FilteredUniverseFilterSpec(SpecBaseModel):
    """Describe the explicit control-plane filter applied to the source lineage."""

    field: str
    comparator: Literal[">=", ">", "<=", "<", "==", "!="]
    value: float
    null_policy: Literal["exclude"]
    source_lineage_id: str


class FilteredUniverseDenominatorDisclosureSpec(SpecBaseModel):
    """Disclose denominator counts before and after filtering."""

    total_source_rows: int = Field(gt=0)
    total_filtered_rows: int = Field(ge=0)
    source_split_counts: dict[str, int] = Field(min_length=1)
    filtered_split_counts: dict[str, int] = Field(min_length=1)
    null_filtered_rows: int = Field(ge=0)

    @model_validator(mode="after")
    def validate_counts(self) -> "FilteredUniverseDenominatorDisclosureSpec":
        """Require split counts and totals to stay internally consistent."""

        source_splits = set(self.source_split_counts)
        filtered_splits = set(self.filtered_split_counts)
        if source_splits != filtered_splits:
            raise ValueError(
                "source_split_counts and filtered_split_counts must disclose the same split keys"
            )
        if sum(self.source_split_counts.values()) != self.total_source_rows:
            raise ValueError("source_split_counts must sum to total_source_rows")
        if sum(self.filtered_split_counts.values()) != self.total_filtered_rows:
            raise ValueError("filtered_split_counts must sum to total_filtered_rows")
        if self.total_filtered_rows > self.total_source_rows:
            raise ValueError("total_filtered_rows cannot exceed total_source_rows")
        for split_name, filtered_count in self.filtered_split_counts.items():
            source_count = self.source_split_counts[split_name]
            if filtered_count > source_count:
                raise ValueError(
                    f"filtered split count cannot exceed source split count for '{split_name}'"
                )
        if self.null_filtered_rows > self.total_source_rows - self.total_filtered_rows:
            raise ValueError(
                "null_filtered_rows cannot exceed rows excluded from the source denominator"
            )
        return self


def _ordered_member_keys(member_keys: Sequence[str]) -> tuple[str, ...]:
    """Return one stable ordered cohort-key sequence."""

    ordered_member_keys = tuple(sorted(member_keys))
    if len(ordered_member_keys) != len(set(ordered_member_keys)):
        raise ValueError("filtered-universe cohort keys must be unique")
    return ordered_member_keys


def filtered_universe_cohort_fingerprint(member_keys: Sequence[str]) -> str:
    """Return the cohort fingerprint for one filtered universe membership set."""

    return sha256_hex(
        stable_json_dumps({"member_keys": list(_ordered_member_keys(member_keys))})
    )


class FilteredUniverseSpec(IdentifiedSpec):
    """Describe one immutable official filtered universe."""

    filtered_universe_id: str
    lineage_kind: Literal["immutable_filtered_sibling"]
    universe_scope: Literal["official_experiment"]
    source_lineage: FilteredUniverseSourceLineageSpec
    filter: FilteredUniverseFilterSpec
    preserve_all_row_diagnostics: bool
    denominator_disclosure: FilteredUniverseDenominatorDisclosureSpec
    cohort_fingerprint: str
    filtered_universe_fingerprint: str

    @property
    def spec_id(self) -> str:
        """Return the filtered-universe identifier."""

        return self.filtered_universe_id

    @model_validator(mode="after")
    def validate_contract(self) -> "FilteredUniverseSpec":
        """Require the official filtered-universe control-plane guarantees."""

        if not self.preserve_all_row_diagnostics:
            raise ValueError(
                "official filtered universes must preserve all-row diagnostics"
            )
        if self.filter.source_lineage_id != self.source_lineage.feature_frame_id:
            raise ValueError(
                "filter.source_lineage_id must match source_lineage.feature_frame_id"
            )
        if self.filtered_universe_id == self.source_lineage.feature_frame_id:
            raise ValueError(
                "filtered_universe_id must be an immutable sibling, not the source lineage id"
            )
        return self


def filtered_universe_identity_payload(
    *,
    spec: FilteredUniverseSpec,
    cohort_fingerprint: str,
) -> dict[str, object]:
    """Return the stable identity payload for one filtered universe."""

    return {
        "cohort_fingerprint": cohort_fingerprint,
        "denominator_disclosure": spec.denominator_disclosure.model_dump(mode="json"),
        "filter": spec.filter.model_dump(mode="json"),
        "filtered_universe_id": spec.filtered_universe_id,
        "lineage_kind": spec.lineage_kind,
        "preserve_all_row_diagnostics": spec.preserve_all_row_diagnostics,
        "source_lineage": spec.source_lineage.model_dump(mode="json"),
        "universe_scope": spec.universe_scope,
    }


def filtered_universe_fingerprint(
    *,
    spec: FilteredUniverseSpec,
    cohort_fingerprint: str,
) -> str:
    """Return the stable filtered-universe fingerprint."""

    return sha256_hex(
        stable_json_dumps(
            filtered_universe_identity_payload(
                spec=spec,
                cohort_fingerprint=cohort_fingerprint,
            )
        )
    )
