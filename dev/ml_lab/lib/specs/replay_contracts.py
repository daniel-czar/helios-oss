"""Replay-contract spec models for the ML lab workspace."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from dev.ml_lab.lib.specs.base import IdentifiedSpec, SpecBaseModel

REQUIRED_REPLAY_METRIC_FIELDS = frozenset(
    {
        "denominator_rows",
        "selected_rows",
        "selected_rate",
        "ge_2x_count",
        "ge_2x_rate_of_all_rows",
        "ge_2x_rate_of_non_null",
        "median_r_realizable",
        "capped_mean_r_realizable_cap_80",
        "raw_mean_r_realizable_tail_sensitive",
        "scam_flag_distribution",
        "auto_tag_combination_distribution",
        "auto_tag_per_tag_distribution",
        "entry_liquidity_bucket_distribution",
        "r_matches_ath_distribution",
        "r_realizable_null_rows",
        "n_realizable_windows_zero_rows",
        "liq_at_r_realizable_bucket_distribution",
        "liq_at_r_realizable_summary",
        "liq_at_ath_raw_bucket_distribution",
        "liq_at_ath_raw_summary",
    }
)

REQUIRED_THRESHOLD_GATE_REPLAY_METRIC_FIELDS = frozenset(
    {
        "denominator_rows",
        "non_null_denominator_rows",
        "selected_rows",
        "selected_rows_non_null",
        "selected_rate",
        "selected_rate_of_non_null_rows",
        "primary_positive_rows_selected",
        "primary_positive_rate_of_selected_rows",
        "ge_2x_count",
        "ge_2x_rate_of_selected_rows",
        "median_r_realizable",
        "cap80_mean_r_realizable",
        "raw_mean_r_realizable",
    }
)

REQUIRED_REPLAY_SLICES = frozenset(
    {
        "entry_liquidity_usd < 5000",
        "entry_liquidity_usd >= 5000",
        "scam_flag == 0",
        "scam_flag == 1",
        "r_realizable <= 80",
        "r_realizable > 80",
        "r_matches_ath == true",
        "r_matches_ath == false",
        "r_matches_ath == false and r_realizable is non-null",
        "r_realizable is null",
        "n_realizable_windows == 0",
        "liq_at_r_realizable >= 20000",
        "liq_at_r_realizable < 20000",
    }
)

REQUIRED_AUTO_TAGS = frozenset(
    {
        "same_block_self_snipe",
        "wash_trading_or_sybil",
        "supply_outside_pool",
    }
)
REQUIRED_WEAK_LABEL_SIDECARS = frozenset({"scam_flag", "auto_tags", "scam_source"})
REQUIRED_REALIZABILITY_FIELDS = frozenset(
    {
        "liq_at_r_realizable",
        "liq_at_ath_raw",
        "min_liq_threshold_used",
        "n_realizable_windows",
        "n_total_windows",
        "r_matches_ath",
    }
)

REQUIRED_THRESHOLD_IDS = frozenset({"research_anchor", "runtime_singleton"})
REQUIRED_EXPECTED_RESULT_IDS = frozenset(
    {"research_anchor", "runtime_singleton", "live_buy_eligibility"}
)
REQUIRED_THRESHOLD_GATE_THRESHOLD_IDS = frozenset({"canonical_policy"})


class ReplayCertificationScopeSpec(SpecBaseModel):
    """Declare what this replay contract does and does not certify."""

    repo_declared_promoted_runtime_recipe: bool
    render_or_production_runtime_certified: bool
    note: str


class ReplayHardBoundariesSpec(SpecBaseModel):
    """Record prohibited side effects for a replay contract."""

    train_new_model: bool
    deploy_or_promote_artifacts: bool
    mutate_production_db: bool
    mutate_render_services: bool
    write_runtime_artifacts_or_registry_config: bool
    change_live_runtime_gates: bool


class DeployedReplayRecipeSpec(SpecBaseModel):
    """Identify the deployed recipe lineage being replayed."""

    dataset_id: str
    export_id: str
    feature_frame_id: str
    filtered_universe_id: str | None = None
    label_view_id: str
    model_id: str
    split_id: str
    source_run_id: str
    source_model_artifact_id: str
    source_prediction_artifact_id: str
    decision_artifact_id: str | None = None
    promoted_policy_name: str | None = None
    runtime_model_artifact_name: str
    runtime_conformal_artifact_name: str | None = None
    runtime_companion_artifact_name: str | None = None
    staged_only_companion_artifact_name: str | None = None
    direct_exit_posture: str


class RuntimeArtifactSpec(SpecBaseModel):
    """Describe one runtime artifact named by the replay contract."""

    name: str
    version: str
    path: str
    sha256: str | None = None
    source_artifact_id: str | None = None
    companion_kind: str | None = None
    policy_name: str | None = None
    status: str | None = None
    threshold: float | None = None
    no_faiss: bool | None = None
    positive_class_threshold: float | None = None
    negative_class_threshold: float | None = None


class RuntimeArtifactBundleSpec(SpecBaseModel):
    """Describe the runtime artifact bundle associated with the replay."""

    model: RuntimeArtifactSpec
    feature_order: RuntimeArtifactSpec
    conformal: RuntimeArtifactSpec | None = None
    companion: RuntimeArtifactSpec | None = None
    staged_only_alternate: RuntimeArtifactSpec | None = None


class PredictionReplayInputSpec(SpecBaseModel):
    """Describe the source prediction artifact input."""

    path: str
    join_key: str
    score_column: str
    expected_rows: int = Field(gt=0)
    prediction_roles: dict[str, str] = Field(default_factory=dict)


class LabelReplayInputSpec(SpecBaseModel):
    """Describe the replay label-view artifact input."""

    path: str
    join_key: str
    primary_outcome: str
    weak_label_sidecars: list[str] = Field(default_factory=list)
    realizability_fields: list[str] = Field(default_factory=list)
    expected_min_liq_threshold_used: float | None = None


class FeatureReplayInputSpec(SpecBaseModel):
    """Describe the replay feature-frame artifact input."""

    path: str
    join_key: str
    feature_frame_id: str
    entry_liquidity_source_column: str
    replay_alias: str
    expected_rows: int = Field(gt=0)


class DecisionReplayInputSpec(SpecBaseModel):
    """Describe the decision artifact used for lineage checks."""

    path: str
    decision_artifact_id: str
    purpose: str


class FilteredUniverseReplayInputSpec(SpecBaseModel):
    """Describe the official filtered-universe spec consumed by replay."""

    path: str
    expected_rows: int = Field(gt=0)
    semantic: str


class ReplayInputBundleSpec(SpecBaseModel):
    """Describe all artifact inputs consumed by source replay."""

    predictions: PredictionReplayInputSpec
    labels: LabelReplayInputSpec
    features: FeatureReplayInputSpec
    decision_artifact: DecisionReplayInputSpec | None = None
    filtered_universe_spec: FilteredUniverseReplayInputSpec | None = None


class ReplayConditionSpec(SpecBaseModel):
    """Describe one scalar replay condition."""

    field: str
    comparator: Literal[">=", ">", "<=", "<", "==", "!="]
    value: float


class ReplayThresholdSpec(ReplayConditionSpec):
    """Describe one named score threshold in the replay."""

    threshold_id: str
    semantic: str | None = None
    source: str | None = None
    decision_artifact_id: str | None = None


class ReplayEligibilitySpec(SpecBaseModel):
    """Describe a replay eligibility rule composed of scalar conditions."""

    eligibility_id: str
    conditions: list[ReplayConditionSpec] = Field(min_length=1)
    semantic: str


class PopulationDisclosureSpec(SpecBaseModel):
    """Describe denominator and null-label treatment for replay panels."""

    denominator: str
    selected_rows: str
    null_label_rows_retained: bool
    ge_2x_rates: str
    ge_4x_rates: str | None = None
    median_and_means: str
    raw_mean_warning: str | None = None


class ReplayMetricContractSpec(SpecBaseModel):
    """Declare required metrics and slices for replay panels."""

    required_fields: list[str] = Field(min_length=1)
    required_slices: list[str] = Field(default_factory=list)
    buy_side_r_realizable_capped_mean: float | None = None
    raw_mean_tail_sensitive: bool | None = None


class HistoricalTreatmentSpec(SpecBaseModel):
    """Preserve recovered historical label and reporting semantics."""

    scam_flag: str
    auto_tags: list[str] = Field(min_length=1)
    realizability: str
    min_liq_threshold_used: float
    reporting_cap: str
    label_cap: str
    sellside_cap_note: str


class ExpectedReplayPanelSpec(SpecBaseModel):
    """Record expected headline values for one replay panel."""

    definition: str
    denominator_rows: int = Field(gt=0)
    selected_rows: int = Field(ge=0)
    selected_rate: float = Field(ge=0.0, le=1.0)
    ge_2x_count: int = Field(ge=0)
    ge_2x_rate_of_all_rows: float = Field(ge=0.0, le=1.0)
    ge_2x_rate_of_non_null: float = Field(ge=0.0, le=1.0)
    median_r_realizable: float | None = None
    capped_mean_r_realizable_cap_80: float | None = None
    raw_mean_r_realizable_tail_sensitive: float | None = None
    r_realizable_non_null_rows: int = Field(ge=0)
    r_realizable_null_rows: int = Field(ge=0)

    @model_validator(mode="after")
    def validate_counts_and_rates(self) -> "ExpectedReplayPanelSpec":
        """Require panel counts and rounded rates to agree."""

        if self.selected_rows > self.denominator_rows:
            raise ValueError("selected_rows cannot exceed denominator_rows")
        if self.ge_2x_count > self.selected_rows:
            raise ValueError("ge_2x_count cannot exceed selected_rows")
        if (
            self.r_realizable_non_null_rows + self.r_realizable_null_rows
            != self.selected_rows
        ):
            raise ValueError(
                "r_realizable_non_null_rows plus r_realizable_null_rows must equal selected_rows"
            )

        selected_rate = round(self.selected_rows / self.denominator_rows, 6)
        if abs(self.selected_rate - selected_rate) > 1e-6:
            raise ValueError(
                "selected_rate must match selected_rows / denominator_rows"
            )

        ge_2x_rate_all = (
            round(self.ge_2x_count / self.selected_rows, 6)
            if self.selected_rows > 0
            else 0.0
        )
        if abs(self.ge_2x_rate_of_all_rows - ge_2x_rate_all) > 1e-6:
            raise ValueError(
                "ge_2x_rate_of_all_rows must match ge_2x_count / selected_rows"
            )

        if self.r_realizable_non_null_rows > 0:
            ge_2x_rate_non_null = round(
                self.ge_2x_count / self.r_realizable_non_null_rows, 6
            )
        else:
            ge_2x_rate_non_null = 0.0
        if abs(self.ge_2x_rate_of_non_null - ge_2x_rate_non_null) > 1e-6:
            raise ValueError(
                "ge_2x_rate_of_non_null must match ge_2x_count / non-null rows"
            )

        return self


class ThresholdReplayPanelSpec(SpecBaseModel):
    """Record one threshold-gate replay panel over a filtered-universe slice."""

    denominator_rows: int = Field(gt=0)
    non_null_denominator_rows: int = Field(ge=0)
    null_rows_excluded: int = Field(ge=0)
    selected_rows: int = Field(ge=0)
    selected_rows_non_null: int = Field(ge=0)
    selected_rate: float = Field(ge=0.0, le=1.0)
    selected_rate_of_non_null_rows: float = Field(ge=0.0, le=1.0)
    primary_positive_rows_selected: int = Field(ge=0)
    primary_positive_rate_of_selected_rows: float = Field(ge=0.0, le=1.0)
    ge_2x_count: int = Field(ge=0)
    ge_2x_rate_of_selected_rows: float = Field(ge=0.0, le=1.0)
    median_r_realizable: float | None = None
    cap80_mean_r_realizable: float | None = None
    raw_mean_r_realizable: float | None = None

    @model_validator(mode="after")
    def validate_counts_and_rates(self) -> "ThresholdReplayPanelSpec":
        """Require threshold-gate panels to be internally consistent."""

        if self.non_null_denominator_rows > self.denominator_rows:
            raise ValueError("non_null_denominator_rows cannot exceed denominator_rows")
        if self.null_rows_excluded != (
            self.denominator_rows - self.non_null_denominator_rows
        ):
            raise ValueError(
                "null_rows_excluded must match denominator_rows minus non_null_denominator_rows"
            )
        if self.selected_rows > self.denominator_rows:
            raise ValueError("selected_rows cannot exceed denominator_rows")
        if self.selected_rows_non_null > self.selected_rows:
            raise ValueError("selected_rows_non_null cannot exceed selected_rows")
        if self.primary_positive_rows_selected > self.selected_rows_non_null:
            raise ValueError(
                "primary_positive_rows_selected cannot exceed selected_rows_non_null"
            )
        if self.ge_2x_count > self.selected_rows_non_null:
            raise ValueError("ge_2x_count cannot exceed selected_rows_non_null")

        selected_rate = round(self.selected_rows / self.denominator_rows, 6)
        if abs(self.selected_rate - selected_rate) > 1e-6:
            raise ValueError(
                "selected_rate must match selected_rows / denominator_rows"
            )

        if self.non_null_denominator_rows > 0:
            selected_rate_non_null = round(
                self.selected_rows_non_null / self.non_null_denominator_rows,
                6,
            )
        else:
            selected_rate_non_null = 0.0
        if abs(self.selected_rate_of_non_null_rows - selected_rate_non_null) > 1e-6:
            raise ValueError(
                "selected_rate_of_non_null_rows must match selected_rows_non_null / non_null_denominator_rows"
            )

        if self.selected_rows_non_null > 0:
            primary_positive_rate = round(
                self.primary_positive_rows_selected / self.selected_rows_non_null,
                6,
            )
        else:
            primary_positive_rate = 0.0
        if (
            abs(self.primary_positive_rate_of_selected_rows - primary_positive_rate)
            > 1e-6
        ):
            raise ValueError(
                "primary_positive_rate_of_selected_rows must match primary_positive_rows_selected / selected_rows_non_null"
            )

        ge_2x_rate = (
            round(self.ge_2x_count / self.selected_rows, 6)
            if self.selected_rows > 0
            else 0.0
        )
        if abs(self.ge_2x_rate_of_selected_rows - ge_2x_rate) > 1e-6:
            raise ValueError(
                "ge_2x_rate_of_selected_rows must match ge_2x_count / selected_rows"
            )

        return self


class ThresholdReplayResultSetSpec(SpecBaseModel):
    """Record split-scoped threshold-gate replay panels."""

    scope: Literal["filtered_universe"]
    validation: ThresholdReplayPanelSpec
    test: ThresholdReplayPanelSpec
    all_filtered: ThresholdReplayPanelSpec


class ReplayJoinContractSpec(SpecBaseModel):
    """Declare expected source-artifact join checks."""

    expected_joined_rows: int = Field(gt=0)
    expected_duplicate_pool_rows: int = Field(ge=0)
    expected_missing_entry_liquidity_rows: int = Field(ge=0)
    expected_missing_label_rows: int = Field(ge=0)
    expected_decision_selected_mismatches_at_research_threshold: int = Field(ge=0)
    expected_min_liq_threshold_used: float


ReplayExpectedResultSpec = ExpectedReplayPanelSpec | ThresholdReplayResultSetSpec


class ReplayContractSpec(IdentifiedSpec):
    """Describe a checked-in source-artifact replay contract."""

    status: Literal["active", "superseded"] = "active"
    replay_contract_id: str
    superseded_by: str | None = None
    scope: Literal["source_artifact_replay_only"]
    certification_scope: ReplayCertificationScopeSpec
    hard_boundaries: ReplayHardBoundariesSpec
    deployed_recipe: DeployedReplayRecipeSpec
    runtime_artifacts: RuntimeArtifactBundleSpec
    inputs: ReplayInputBundleSpec
    thresholds: dict[str, ReplayThresholdSpec]
    live_buy_eligibility: ReplayEligibilitySpec | None = None
    population_disclosure: PopulationDisclosureSpec
    metric_contract: ReplayMetricContractSpec
    historical_treatment_to_preserve: HistoricalTreatmentSpec | None = None
    expected_results: dict[str, ReplayExpectedResultSpec]
    join_contract: ReplayJoinContractSpec | None = None

    @property
    def spec_id(self) -> str:
        """Return the replay contract identifier."""

        return self.replay_contract_id

    @property
    def is_legacy_frontier_replay(self) -> bool:
        """Return whether this contract uses the legacy conformal replay shape."""

        return (
            self.inputs.decision_artifact is not None
            or self.live_buy_eligibility is not None
            or self.runtime_artifacts.conformal is not None
        )

    @property
    def is_threshold_gate_replay(self) -> bool:
        """Return whether this contract uses the filtered-universe threshold shape."""

        return (
            self.inputs.filtered_universe_spec is not None
            or self.runtime_artifacts.companion is not None
        )

    @model_validator(mode="after")
    def validate_contract_surface(self) -> "ReplayContractSpec":
        """Require one supported replay-contract surface and its invariants."""

        if self.status == "superseded" and not self.superseded_by:
            raise ValueError(
                "superseded replay contracts must declare a superseded_by target"
            )
        if self.status == "active" and self.superseded_by is not None:
            raise ValueError("active replay contracts must not declare superseded_by")

        if self.is_legacy_frontier_replay and self.is_threshold_gate_replay:
            raise ValueError(
                "replay contract cannot mix legacy conformal and threshold-gate surfaces"
            )
        if not self.is_legacy_frontier_replay and not self.is_threshold_gate_replay:
            raise ValueError(
                "replay contract must declare either a legacy conformal or threshold-gate surface"
            )

        mismatched_threshold_ids = sorted(
            threshold_id
            for threshold_id, threshold in self.thresholds.items()
            if threshold.threshold_id != threshold_id
        )
        if mismatched_threshold_ids:
            raise ValueError(
                "replay contract threshold keys must match threshold_id values: "
                f"{mismatched_threshold_ids}"
            )

        if self.is_legacy_frontier_replay:
            return self._validate_legacy_frontier_surface()
        return self._validate_threshold_gate_surface()

    def _validate_legacy_frontier_surface(self) -> "ReplayContractSpec":
        """Require the legacy conformal replay contract surface."""

        if self.inputs.decision_artifact is None:
            raise ValueError("legacy replay contract requires decision_artifact input")
        if self.live_buy_eligibility is None:
            raise ValueError("legacy replay contract requires live_buy_eligibility")
        if self.historical_treatment_to_preserve is None:
            raise ValueError(
                "legacy replay contract requires historical_treatment_to_preserve"
            )
        if self.join_contract is None:
            raise ValueError("legacy replay contract requires join_contract")
        if self.runtime_artifacts.conformal is None:
            raise ValueError("legacy replay contract requires a conformal artifact")
        if self.deployed_recipe.decision_artifact_id is None:
            raise ValueError(
                "legacy replay contract requires deployed_recipe.decision_artifact_id"
            )
        if self.deployed_recipe.runtime_conformal_artifact_name is None:
            raise ValueError(
                "legacy replay contract requires deployed_recipe.runtime_conformal_artifact_name"
            )

        missing_thresholds = REQUIRED_THRESHOLD_IDS - set(self.thresholds)
        if missing_thresholds:
            raise ValueError(
                f"replay contract missing required thresholds: {sorted(missing_thresholds)}"
            )

        missing_results = REQUIRED_EXPECTED_RESULT_IDS - set(self.expected_results)
        if missing_results:
            raise ValueError(
                "replay contract missing required expected result panels: "
                f"{sorted(missing_results)}"
            )
        legacy_result_ids = (
            "research_anchor",
            "runtime_singleton",
            "live_buy_eligibility",
        )
        for result_id in legacy_result_ids:
            if not isinstance(
                self.expected_results[result_id], ExpectedReplayPanelSpec
            ):
                raise ValueError(
                    f"legacy replay contract expected result '{result_id}' must be a flat replay panel"
                )

        missing_metric_fields = REQUIRED_REPLAY_METRIC_FIELDS - set(
            self.metric_contract.required_fields
        )
        if missing_metric_fields:
            raise ValueError(
                "replay contract missing required metric fields: "
                f"{sorted(missing_metric_fields)}"
            )

        missing_slices = REQUIRED_REPLAY_SLICES - set(
            self.metric_contract.required_slices
        )
        if missing_slices:
            raise ValueError(
                f"replay contract missing required slices: {sorted(missing_slices)}"
            )

        historical_treatment = self.historical_treatment_to_preserve
        if historical_treatment is None:
            raise ValueError(
                "legacy replay contract requires historical_treatment_to_preserve"
            )
        missing_auto_tags = REQUIRED_AUTO_TAGS - set(historical_treatment.auto_tags)
        if missing_auto_tags:
            raise ValueError(
                "replay contract missing historical auto-tags: "
                f"{sorted(missing_auto_tags)}"
            )

        label_inputs = self.inputs.labels
        missing_weak_label_sidecars = REQUIRED_WEAK_LABEL_SIDECARS - set(
            label_inputs.weak_label_sidecars
        )
        if missing_weak_label_sidecars:
            raise ValueError(
                "replay contract missing weak-label sidecars: "
                f"{sorted(missing_weak_label_sidecars)}"
            )

        missing_realizability_fields = REQUIRED_REALIZABILITY_FIELDS - set(
            label_inputs.realizability_fields
        )
        if missing_realizability_fields:
            raise ValueError(
                "replay contract missing realizability fields: "
                f"{sorted(missing_realizability_fields)}"
            )

        if not self.population_disclosure.null_label_rows_retained:
            raise ValueError("replay contract must retain null-label rows")
        if self.population_disclosure.raw_mean_warning is None:
            raise ValueError(
                "legacy replay contract must declare a raw_mean_warning disclosure"
            )
        if self.metric_contract.raw_mean_tail_sensitive is not True:
            raise ValueError("replay contract must mark raw mean as tail-sensitive")
        if self.metric_contract.buy_side_r_realizable_capped_mean != 80.0:
            raise ValueError("replay contract buy-side capped mean must use 80x")
        if label_inputs.expected_min_liq_threshold_used != 5000.0:
            raise ValueError(
                "legacy replay contract label input min_liq threshold must be 5000.0"
            )
        if historical_treatment.min_liq_threshold_used != 5000.0:
            raise ValueError(
                "replay contract historical min_liq_threshold_used must be 5000.0"
            )

        return self

    def _validate_threshold_gate_surface(self) -> "ReplayContractSpec":
        """Require the filtered-universe threshold-gate replay contract surface."""

        if self.inputs.filtered_universe_spec is None:
            raise ValueError(
                "threshold-gate replay contract requires filtered_universe_spec input"
            )
        if self.runtime_artifacts.companion is None:
            raise ValueError(
                "threshold-gate replay contract requires a companion artifact"
            )
        if self.deployed_recipe.filtered_universe_id is None:
            raise ValueError(
                "threshold-gate replay contract requires deployed_recipe.filtered_universe_id"
            )
        if self.deployed_recipe.promoted_policy_name is None:
            raise ValueError(
                "threshold-gate replay contract requires deployed_recipe.promoted_policy_name"
            )
        if self.deployed_recipe.runtime_companion_artifact_name is None:
            raise ValueError(
                "threshold-gate replay contract requires deployed_recipe.runtime_companion_artifact_name"
            )
        if self.live_buy_eligibility is not None:
            raise ValueError(
                "threshold-gate replay contract must not declare live_buy_eligibility"
            )
        if self.join_contract is not None:
            raise ValueError(
                "threshold-gate replay contract must not declare join_contract"
            )
        if self.historical_treatment_to_preserve is not None:
            raise ValueError(
                "threshold-gate replay contract must not declare historical_treatment_to_preserve"
            )

        missing_thresholds = REQUIRED_THRESHOLD_GATE_THRESHOLD_IDS - set(
            self.thresholds
        )
        if missing_thresholds:
            raise ValueError(
                "threshold-gate replay contract missing required thresholds: "
                f"{sorted(missing_thresholds)}"
            )
        missing_metric_fields = REQUIRED_THRESHOLD_GATE_REPLAY_METRIC_FIELDS - set(
            self.metric_contract.required_fields
        )
        if missing_metric_fields:
            raise ValueError(
                "threshold-gate replay contract missing required metric fields: "
                f"{sorted(missing_metric_fields)}"
            )
        if self.population_disclosure.ge_4x_rates is None:
            raise ValueError(
                "threshold-gate replay contract must declare ge_4x_rates disclosure"
            )
        if not self.population_disclosure.null_label_rows_retained:
            raise ValueError("replay contract must retain null-label rows")
        if set(self.expected_results) != set(self.thresholds):
            raise ValueError(
                "threshold-gate replay contract expected_results keys must match threshold IDs"
            )
        for result_id, result in self.expected_results.items():
            if not isinstance(result, ThresholdReplayResultSetSpec):
                raise ValueError(
                    "threshold-gate replay contract expected result "
                    f"'{result_id}' must be a split-scoped threshold panel set"
                )
        if self.deployed_recipe.staged_only_companion_artifact_name is not None:
            if self.runtime_artifacts.staged_only_alternate is None:
                raise ValueError(
                    "threshold-gate replay contract requires staged_only_alternate when "
                    "staged_only_companion_artifact_name is declared"
                )
            if "staged_sharper_alternate" not in self.thresholds:
                raise ValueError(
                    "threshold-gate replay contract requires staged_sharper_alternate when "
                    "staged_only_companion_artifact_name is declared"
                )
            if "staged_sharper_alternate" not in self.expected_results:
                raise ValueError(
                    "threshold-gate replay contract requires staged_sharper_alternate expected_results when "
                    "staged_only_companion_artifact_name is declared"
                )
        if self.runtime_artifacts.conformal is not None:
            raise ValueError(
                "threshold-gate replay contract must not declare a conformal artifact"
            )

        return self
