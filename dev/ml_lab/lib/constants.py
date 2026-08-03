"""Runtime constants for the Helios ML lab control plane."""

from __future__ import annotations

SCHEMA_VERSION = "v1"
REGISTRY_MODE = "file_jsonl"
LIVE_DATA_BOUNDARY = "freeze_only"
CANONICAL_ENV_DIR = ".venv"
OFFLINE_REQUIRED_DEFAULT = True

NODE_KINDS = (
    "prediction_stage",
    "decision_stage",
    "ensemble_stage",
    "stage_evaluator",
    "pipeline_evaluator",
)
FRAMINGS = ("discriminator", "estimator", "anomaly_screen")
SUPERVISION_MODES = ("supervised", "weakly_supervised", "unsupervised")
TARGET_KINDS = ("binary", "multiclass", "regression", "ranking")
LABEL_ROLES = ("target", "filter", "auxiliary", "none")
OUTPUT_KINDS = (
    "binary_score",
    "multiclass_distribution",
    "regression_value",
    "rank_score",
    "anomaly_score",
    "prediction_set",
)
DECISION_POLICY_TYPES = ("threshold", "top_k", "budget", "rule")
ENSEMBLE_POLICY_TYPES = ("weighted_score", "rank_average", "vote")
SIDECAR_PROMOTION_STATUSES = (
    "diagnostic_only",
    "recipe_backed",
    "promotion_candidate",
    "packaged_scorer",
)
TARGET_DEPENDENCIES = ("none", "fit_only", "diagnostic_only")
SEMANTIC_PACKAGEABILITIES = (
    "packageable",
    "packageable_if_scorer_exists",
    "diagnostic_only",
    "forbidden",
    "unknown",
)
SIDECAR_MATERIALIZATION_MODES = (
    "train_oof",
    "heldout_safe_transform",
    "fresh_transform",
    "refit_state",
    "diagnostic_transform",
)
SIDECAR_STATE_ROLES = (
    "fold_local_oof",
    "heldout_safe_final_fit",
    "frozen_reference",
    "successor_refit",
    "diagnostic_state",
)
LABEL_AVAILABILITY_POLICIES = (
    "labels_unavailable",
    "fit_only_labels_allowed",
    "transform_targets_forbidden",
    "post_transform_evaluation_allowed",
)
DECISION_STACK_STATUSES = (
    "exploratory",
    "diagnostic_only",
    "promotion_candidate",
    "packageable",
    "blocked",
    "retired",
)
STACK_STAGE_KINDS = (
    "hard_gate",
    "model_gate",
    "scorer",
    "ranker",
    "action_head",
    "policy_synthesis",
    "diagnostic",
)
TERMINAL_ROUTES = (
    "terminal_kill",
    "terminal_no_touch",
    "terminal_abstain",
    "diagnostic_only",
)
STACK_ROUTE_OUTCOMES = (
    "next_stage",
    "final_candidate_set",
    "terminal_kill",
    "terminal_no_touch",
    "terminal_abstain",
    "diagnostic_only",
    "forbidden",
)
DENOMINATOR_ACCOUNTING_MODES = (
    "preserve_full_denominator",
    "survivor_only",
    "diagnostic_subset",
)
PACKAGE_VALIDATION_STATUSES = ("passed", "blocked")
VALIDATION_EVIDENCE_KINDS = ("seeded_holdout", "temporal_holdout")
REQUIRED_PACKAGE_KINDS = (
    "none",
    "scorer",
    "reference_package",
    "sidecar_state",
    "decision_stack",
    "denominator_accounting_report",
)
TRAIN_ELIGIBILITY_STATUSES = ("missing", "train_eligible", "blocked")
SEMANTIC_COMPONENT_ROLES = (
    "gate",
    "scorer",
    "geometry_reference",
    "action_head",
    "ranker",
    "calibrator",
    "policy_rule",
    "diagnostic",
)
FUNNEL_POSITIONS = (
    "denominator",
    "scam_filter",
    "organic_quality",
    "tradability_gate",
    "action_selection",
    "economic_rank",
    "final_slate",
    "review_surface",
)
DECISION_POWERS = (
    "neckbreaker",
    "strong_gate",
    "ranker",
    "tie_breaker",
    "diagnostic_only",
)
SEMANTIC_FEATURE_ROLES = (
    "raw_signal",
    "fitted_geometry",
    "model_prediction",
    "distance",
    "rank",
    "policy_flag",
    "diagnostic_label",
)
FEATURE_TIME_CLASSES = (
    "ex_ante",
    "fit_label_reference",
    "oof_prediction",
    "final_fit_prediction",
    "posthoc_diagnostic",
    "forbidden_target",
)
FIT_TIME_LABEL_DEPENDENCIES = (
    "none",
    "ad_labels",
    "ad_outcomes",
    "fold_train_labels",
    "historical_reference_labels",
)
SCORED_ROW_DEPENDENCIES = ("none", "forbidden")
FOLD_SAFETIES = (
    "fold_safe",
    "final_fit_only",
    "not_fold_safe",
    "unknown",
    "not_applicable",
)
FIT_UNIVERSES = (
    "none",
    "fold_train_only",
    "pull_ad",
    "full_ad",
    "sealed_holdout_forbidden",
    "live_unfitted",
)
SCORE_UNIVERSES = (
    "ad_oof",
    "ad_final_fit",
    "temporal_holdout",
    "pull_e",
    "live",
    "diagnostic_ad_only",
)
SEMANTIC_OUTPUT_KINDS = (
    "probability",
    "distance",
    "class",
    "rank",
    "flag",
    "score",
    "slate",
)
STACK_OUTPUT_KINDS = (
    "filtered_population",
    "ranked_slate",
    "action_slate",
    "diagnostic_report",
)
CONSUMES_POPULATIONS = (
    "root",
    "prior_stage_pass",
    "named_route",
    "full_denominator_with_status",
)
ROUTE_CONDITION_OPERATORS = ("==", "!=", ">", ">=", "<", "<=", "=")
HARD_GATE_RULE_STATUSES = (
    "candidate",
    "accepted",
    "hot_candidate",
    "diagnostic_only",
    "retired",
)
HARD_GATE_RULE_ACTIONS = ("kill", "flag")
HARD_GATE_ACTION_SEMANTICS = (
    "kill_if_any_rule_matches",
    "diagnostic_flags_only",
)
HARD_GATE_MISSING_COLUMN_POLICIES = ("validation_error",)
HARD_GATE_MISSING_VALUE_POLICIES = ("no_match", "match", "validation_error")
HARD_GATE_PREDICATE_OPERATORS = (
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
)

SPEC_FAMILY_DIRS = {
    "datasets": "datasets",
    "labels": "labels",
    "review_queues": "review_queues",
    "splits": "splits",
    "features": "features",
    "filtered_universes": "filtered_universes",
    "tasks": "tasks",
    "models": "models",
    "pipelines": "pipelines",
    "replay_contracts": "replay_contracts",
    "sweeps": "sweeps",
    "sidecar_recipes": "sidecar_recipes",
    "semantic_contracts": "semantic_contracts",
    "decision_stacks": "decision_stacks",
    "hard_gate_rule_sets": "hard_gate_rule_sets",
    "policy_validation_contracts": "policy_validation_contracts",
}
