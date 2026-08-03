"""Dataset spec models for the ML lab workspace."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from dev.ml_lab.lib.specs.base import IdentifiedSpec, SpecBaseModel


class FreezePolicySpec(SpecBaseModel):
    """Describe the dataset freeze boundary contract."""

    live_data_boundary: Literal["freeze_only"] = "freeze_only"
    immutable_exports: bool = True
    offline_after_freeze: bool = True


class LocalBackfillSourceBundleSpec(SpecBaseModel):
    """Describe the explicit local backfill inputs used by Run 3a freeze."""

    kind: Literal["local_backfill_visual_charts"] = "local_backfill_visual_charts"
    visual_charts_pools_root: str
    auto_labels_merged_path: str
    same_slot_replay_reference_path: str
    r_realizable_reference_path: str
    scam_flags_reference_path: str
    training_labels_reference_path: str


class ProdDbDense15sSourceBundleSpec(SpecBaseModel):
    """Describe a read-only production DB dense 15s source bundle."""

    kind: Literal["prod_db_dense_15s_v1"] = "prod_db_dense_15s_v1"
    closed_window_source: Literal["volume_windows_15s"] = "volume_windows_15s"
    state_source: Literal["pool_timeseries"] = "pool_timeseries"
    state_join_policy: Literal["asof_lte_window_end"] = "asof_lte_window_end"


DatasetSourceBundleSpec = LocalBackfillSourceBundleSpec | ProdDbDense15sSourceBundleSpec


class DatasetSpec(IdentifiedSpec):
    """Describe a frozen dataset contract."""

    dataset_id: str
    membership_oracle_path: str
    source_bundle: DatasetSourceBundleSpec
    horizon: str
    required_source_tables: list[str] = Field(min_length=1)
    export_ids: list[str] = Field(min_length=1)
    default_export_id: str
    representation_ids: list[str] = Field(default_factory=list)
    default_representation_id: str | None = None
    freeze_policy: FreezePolicySpec = Field(default_factory=FreezePolicySpec)

    @property
    def spec_id(self) -> str:
        """Return the dataset identifier."""

        return self.dataset_id

    @model_validator(mode="after")
    def validate_defaults(self) -> "DatasetSpec":
        """Ensure default export and representation IDs resolve."""

        if self.default_export_id not in self.export_ids:
            raise ValueError("default_export_id must be present in export_ids")
        if self.default_representation_id is not None and (
            self.default_representation_id not in self.representation_ids
        ):
            raise ValueError(
                "default_representation_id must be present in representation_ids"
            )
        return self
