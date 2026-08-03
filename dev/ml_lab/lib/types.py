"""Shared type aliases for the Helios ML lab control plane."""

from __future__ import annotations

from typing import Literal, NewType, TypeAlias

DatasetId = NewType("DatasetId", str)
ExportId = NewType("ExportId", str)
RepresentationId = NewType("RepresentationId", str)
LabelViewId = NewType("LabelViewId", str)
ReviewQueueId = NewType("ReviewQueueId", str)
SplitId = NewType("SplitId", str)
FeatureFrameId = NewType("FeatureFrameId", str)
FilteredUniverseId = NewType("FilteredUniverseId", str)
TaskId = NewType("TaskId", str)
TaskBundleId = NewType("TaskBundleId", str)
ModelId = NewType("ModelId", str)
PipelineId = NewType("PipelineId", str)
ReplayContractId = NewType("ReplayContractId", str)
SweepId = NewType("SweepId", str)
StageId = NewType("StageId", str)
HeadId = NewType("HeadId", str)
ModelArtifactId = NewType("ModelArtifactId", str)
PredictionArtifactId = NewType("PredictionArtifactId", str)
DecisionArtifactId = NewType("DecisionArtifactId", str)
EnsembleArtifactId = NewType("EnsembleArtifactId", str)
SidecarRecipeId = NewType("SidecarRecipeId", str)
SidecarStateId = NewType("SidecarStateId", str)
SidecarFrameId = NewType("SidecarFrameId", str)
SidecarPackageId = NewType("SidecarPackageId", str)
SidecarCorpusId = NewType("SidecarCorpusId", str)
SemanticContractId = NewType("SemanticContractId", str)
SemanticComponentId = NewType("SemanticComponentId", str)
DecisionStackId = NewType("DecisionStackId", str)
HardGateRuleSetId = NewType("HardGateRuleSetId", str)
RunId = NewType("RunId", str)
SweepSummaryId = NewType("SweepSummaryId", str)
BenchmarkName = NewType("BenchmarkName", str)

NodeKind = Literal[
    "prediction_stage",
    "decision_stage",
    "ensemble_stage",
    "stage_evaluator",
    "pipeline_evaluator",
]
Framing = Literal["discriminator", "estimator", "anomaly_screen"]
SupervisionMode = Literal["supervised", "weakly_supervised", "unsupervised"]
TargetKind = Literal["binary", "multiclass", "regression", "ranking"]
LabelRole = Literal["target", "filter", "auxiliary", "none"]
OutputKind = Literal[
    "binary_score",
    "multiclass_distribution",
    "regression_value",
    "rank_score",
    "anomaly_score",
    "prediction_set",
]
DecisionPolicyType = Literal["threshold", "top_k", "budget", "rule"]
EnsemblePolicyType = Literal["weighted_score", "rank_average", "vote"]
RegistryMode = Literal["file_jsonl"]
SchemaVersion = Literal["v1"]
ArtifactKind = Literal[
    "dataset_export",
    "derived_representation",
    "target_matrix",
    "label_source",
    "label_view",
    "review_queue",
    "split",
    "feature_frame",
    "model",
    "prediction",
    "decision",
    "ensemble",
    "sidecar_state",
    "sidecar_frame",
    "sidecar_package",
    "semantic_contract",
    "decision_stack",
    "denominator_report",
    "train_eligibility",
    "run",
    "sweep_summary",
]
SharedArtifactKind = Literal["model", "prediction", "decision", "ensemble"]
ArtifactReuseStatus = Literal["built", "reused"]
CachePolicy = Literal["reuse_if_fingerprint_match"]
SidecarPromotionStatus = Literal[
    "diagnostic_only",
    "recipe_backed",
    "promotion_candidate",
    "packaged_scorer",
]
TargetDependency = Literal["none", "fit_only", "diagnostic_only"]
SemanticPackageability = Literal[
    "packageable",
    "packageable_if_scorer_exists",
    "diagnostic_only",
    "forbidden",
    "unknown",
]
SidecarMaterializationMode = Literal[
    "train_oof",
    "heldout_safe_transform",
    "fresh_transform",
    "refit_state",
    "diagnostic_transform",
]
SidecarStateRole = Literal[
    "fold_local_oof",
    "heldout_safe_final_fit",
    "frozen_reference",
    "successor_refit",
    "diagnostic_state",
]
LabelAvailabilityPolicy = Literal[
    "labels_unavailable",
    "fit_only_labels_allowed",
    "transform_targets_forbidden",
    "post_transform_evaluation_allowed",
]
DecisionStackStatus = Literal[
    "exploratory",
    "diagnostic_only",
    "promotion_candidate",
    "packageable",
    "blocked",
    "retired",
]
StackStageKind = Literal[
    "hard_gate",
    "model_gate",
    "scorer",
    "ranker",
    "action_head",
    "policy_synthesis",
    "diagnostic",
]
TerminalRoute = Literal[
    "terminal_kill",
    "terminal_no_touch",
    "terminal_abstain",
    "diagnostic_only",
]
StackRouteOutcome = Literal[
    "next_stage",
    "final_candidate_set",
    "terminal_kill",
    "terminal_no_touch",
    "terminal_abstain",
    "diagnostic_only",
    "forbidden",
]
DenominatorAccountingMode = Literal[
    "preserve_full_denominator",
    "survivor_only",
    "diagnostic_subset",
]
PackageValidationStatus = Literal["passed", "blocked"]
ValidationEvidenceKind = Literal["seeded_holdout", "temporal_holdout"]
SplitAssignmentPolicy = Literal["seeded_hash_ratio", "chronological_cut"]
RequiredPackageKind = Literal[
    "none",
    "scorer",
    "reference_package",
    "sidecar_state",
    "decision_stack",
    "denominator_accounting_report",
]
TrainEligibilityStatus = Literal["missing", "train_eligible", "blocked"]
SemanticComponentRole = Literal[
    "gate",
    "scorer",
    "geometry_reference",
    "action_head",
    "ranker",
    "calibrator",
    "policy_rule",
    "diagnostic",
]
FunnelPosition = Literal[
    "denominator",
    "scam_filter",
    "organic_quality",
    "tradability_gate",
    "action_selection",
    "economic_rank",
    "final_slate",
    "review_surface",
]
DecisionPower = Literal[
    "neckbreaker",
    "strong_gate",
    "ranker",
    "tie_breaker",
    "diagnostic_only",
]
SemanticFeatureRole = Literal[
    "raw_signal",
    "fitted_geometry",
    "model_prediction",
    "distance",
    "rank",
    "policy_flag",
    "diagnostic_label",
]
FeatureTimeClass = Literal[
    "ex_ante",
    "fit_label_reference",
    "oof_prediction",
    "final_fit_prediction",
    "posthoc_diagnostic",
    "forbidden_target",
]
FitTimeLabelDependency = Literal[
    "none",
    "ad_labels",
    "ad_outcomes",
    "fold_train_labels",
    "historical_reference_labels",
]
ScoredRowDependency = Literal["none", "forbidden"]
FoldSafety = Literal[
    "fold_safe",
    "final_fit_only",
    "not_fold_safe",
    "unknown",
    "not_applicable",
]
FitUniverse = Literal[
    "none",
    "fold_train_only",
    "pull_ad",
    "full_ad",
    "sealed_holdout_forbidden",
    "live_unfitted",
]
ScoreUniverse = Literal[
    "ad_oof",
    "ad_final_fit",
    "temporal_holdout",
    "pull_e",
    "live",
    "diagnostic_ad_only",
]
SemanticOutputKind = Literal[
    "probability",
    "distance",
    "class",
    "rank",
    "flag",
    "score",
    "slate",
]
StackOutputKind = Literal[
    "filtered_population",
    "ranked_slate",
    "action_slate",
    "diagnostic_report",
]
ConsumesPopulation = Literal[
    "root",
    "prior_stage_pass",
    "named_route",
    "full_denominator_with_status",
]
RouteConditionOperator = Literal["==", "!=", ">", ">=", "<", "<=", "="]
HardGateRuleStatus = Literal[
    "candidate",
    "accepted",
    "hot_candidate",
    "diagnostic_only",
    "retired",
]
HardGateRuleAction = Literal["kill", "flag"]
HardGateActionSemantics = Literal[
    "kill_if_any_rule_matches",
    "diagnostic_flags_only",
]
HardGateMissingColumnPolicy = Literal["validation_error"]
HardGateMissingValuePolicy = Literal["no_match", "match", "validation_error"]
HardGatePredicateOperator = Literal[
    "==",
    "!=",
    ">",
    ">=",
    "<",
    "<=",
    "between",
    "in",
    "not_in",
    "is_missing",
    "is_present",
    "within_abs",
]

JSONScalar: TypeAlias = str | int | float | bool | None
JSONValue: TypeAlias = JSONScalar | list[JSONScalar] | dict[str, JSONScalar]
