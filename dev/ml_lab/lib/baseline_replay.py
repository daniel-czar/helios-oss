"""Baseline replay adapter for the August 2025 Helios POC.

The adapter inspects the legacy ``helios/prediction`` implementation, attempts a
bounded mapping into the checked-in ``dev/ml_lab`` reference surfaces, and emits
a structured gap report whenever the legacy workflow cannot be represented
cleanly without redefining canonical ML-lab assumptions.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Final, Literal, Sequence

from dev.ml_lab.lib.paths import ML_LAB_ROOT, repo_root_for_ml_lab_root

ReplayStatus = Literal["mapped", "partial_gap"]
GapCategory = Literal["missing_assumption", "unmappable_feature", "contract_mismatch"]


@dataclass(frozen=True)
class SourceAnchor:
    """Point to one source line used by the replay adapter."""

    path: str
    line: int


@dataclass(frozen=True)
class ReplayMapping:
    """Describe one legacy assumption that maps into ML-lab."""

    assumption_id: str
    legacy_anchor: SourceAnchor
    local_target: str
    local_anchor: SourceAnchor
    note: str


@dataclass(frozen=True)
class GapItem:
    """Describe one incompatibility discovered by the replay adapter."""

    assumption_id: str
    legacy_anchor: SourceAnchor
    detail: str
    local_target: str | None = None


@dataclass(frozen=True)
class BaselineGapReport:
    """Structured gap report produced when the baseline mapping is incomplete."""

    missing_assumptions: tuple[GapItem, ...]
    unmappable_features: tuple[GapItem, ...]
    contract_mismatches: tuple[GapItem, ...]

    def is_empty(self) -> bool:
        """Return whether the report has no gaps."""

        return (
            not self.missing_assumptions
            and not self.unmappable_features
            and not self.contract_mismatches
        )

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-compatible representation of the gap report."""

        return {
            "missing_assumptions": [asdict(item) for item in self.missing_assumptions],
            "unmappable_features": [asdict(item) for item in self.unmappable_features],
            "contract_mismatches": [asdict(item) for item in self.contract_mismatches],
        }


@dataclass(frozen=True)
class BaselineReplayResult:
    """Hold the replay summary, mappings, and the structured gap report."""

    status: ReplayStatus
    legacy_assumptions: tuple[GapItem, ...]
    mapped_assumptions: tuple[ReplayMapping, ...]
    gap_report: BaselineGapReport

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-compatible replay payload."""

        return {
            "status": self.status,
            "legacy_assumptions": [asdict(item) for item in self.legacy_assumptions],
            "mapped_assumptions": [asdict(item) for item in self.mapped_assumptions],
            "gap_report": self.gap_report.to_dict(),
        }


@dataclass(frozen=True)
class _LegacyRule:
    """Static rule describing one legacy assumption to inspect."""

    assumption_id: str
    source_path: str
    markers: tuple[str, ...]
    note: str
    category: GapCategory | None
    local_target: str | None
    local_path: str | None
    local_markers: tuple[str, ...] = ()


_LEGACY_RULES: Final[tuple[_LegacyRule, ...]] = (
    _LegacyRule(
        assumption_id="binary_positive_class_default",
        source_path="helios/prediction/prediction_engine.py",
        markers=("assuming binary [0,1]",),
        note="The frontier model falls back to a binary [0, 1] class interpretation.",
        category=None,
        local_target="frontier_buy_binary_single_stage_v1.buy_stage.buy_binary",
        local_path="dev/ml_lab/specs/pipelines/reference/frontier_buy_binary_single_stage_v1.yaml",
        local_markers=("id: buy_stage", "head_id: buy_binary"),
    ),
    _LegacyRule(
        assumption_id="dual_horizon_prediction_result",
        source_path="helios/prediction/prediction_engine.py",
        markers=("PredictionResult", "buy_prediction_set", "exit_bucket"),
        note="The legacy engine emits a combined buy-plus-exit result payload.",
        category=None,
        local_target="frontier_buy_exit_multi_output_v1.frontier_stage",
        local_path="dev/ml_lab/specs/pipelines/reference/frontier_buy_exit_multi_output_v1.yaml",
        local_markers=("id: frontier_stage", "head_id: exit_multiple_bucket"),
    ),
    _LegacyRule(
        assumption_id="mapie_v1_conformal_classifier",
        source_path="helios/prediction/prediction_engine.py",
        markers=("MAPIE>=1.0.0 required", "SplitConformalClassifier"),
        note="The legacy frontier path requires a conformal wrapper with calibration.",
        category="contract_mismatch",
        local_target="frontier_buy_binary_single_stage_v1 / frontier_buy_exit_multi_output_v1",
        local_path="dev/ml_lab/specs/pipelines/reference/frontier_buy_exit_multi_output_v1.yaml",
        local_markers=("kind: prediction_stage", "head_id: buy_binary"),
    ),
    _LegacyRule(
        assumption_id="calibration_feature_order_exact_match",
        source_path="helios/prediction/prediction_engine.py",
        markers=("Calibration set feature mismatch", "expected_features ="),
        note="Legacy calibration expects a byte-for-byte feature order match.",
        category="contract_mismatch",
        local_target="frontier_t15_v1.feature_columns",
        local_path="dev/ml_lab/specs/features/frontier_t15_v1.yaml",
        local_markers=("feature_columns:", "cutoff: t15"),
    ),
    _LegacyRule(
        assumption_id="legacy_holder_count_feature_proxy",
        source_path="helios/prediction/feature_builder.py",
        markers=("Using unique_traders_24h as holder_count proxy", "holder_count"),
        note="The legacy builder can synthesize holder_count from pool activity.",
        category="unmappable_feature",
        local_target="frontier_t15_v1.feature_columns",
        local_path="dev/ml_lab/specs/features/frontier_t15_v1.yaml",
        local_markers=("name: pool_age_seconds", "name: liquidity_usd"),
    ),
    _LegacyRule(
        assumption_id="dense_15s_shadow_fetch_side_effect",
        source_path="helios/prediction/prediction_engine.py",
        markers=("shadow_fetch_dense_15s_base_frame",),
        note="The legacy engine may kick off a dense 15s shadow fetch as a side effect.",
        category="missing_assumption",
        local_target="frontier_t15_v1 representation only",
        local_path="dev/ml_lab/specs/features/frontier_t15_v1.yaml",
        local_markers=("representation_ids:", "dense_grid_15s_v1"),
    ),
)


def _read_source_lines(path: Path) -> list[str]:
    """Return one source file as 1-based line-addressable text."""

    return path.read_text(encoding="utf-8").splitlines()


def _find_anchor(path: Path, markers: Sequence[str]) -> SourceAnchor:
    """Return the first line containing all markers."""

    lines = _read_source_lines(path)
    for index, line in enumerate(lines, start=1):
        if all(marker in line for marker in markers):
            return SourceAnchor(path=path.as_posix(), line=index)
    for index, line in enumerate(lines, start=1):
        if any(marker in line for marker in markers):
            return SourceAnchor(path=path.as_posix(), line=index)
    raise ValueError(f"could not locate markers in {path.as_posix()}")


def _find_local_anchor(path: Path, markers: Sequence[str]) -> SourceAnchor:
    """Return the local ML-lab line used as the mapping target."""

    return _find_anchor(path, markers)


def _collect_legacy_rules(
    *, repo_root: Path
) -> tuple[tuple[_LegacyRule, SourceAnchor], ...]:
    """Collect legacy rules with concrete source anchors."""

    anchored_rules: list[tuple[_LegacyRule, SourceAnchor]] = []
    for rule in _LEGACY_RULES:
        source_anchor = _find_anchor(repo_root / rule.source_path, rule.markers)
        anchored_rules.append((rule, source_anchor))
    return tuple(anchored_rules)


def build_aug2025_baseline_replay(
    *,
    ml_lab_root: Path = ML_LAB_ROOT,
    repo_root: Path | None = None,
) -> BaselineReplayResult:
    """Inspect the legacy prediction code and build the replay gap report.

    Args:
        ml_lab_root: Root of the checked-in ML-lab workspace.
        repo_root: Optional repository root. When omitted, infer it from
            ``ml_lab_root``.

    Returns:
        BaselineReplayResult: A typed replay summary containing the bounded
        mappings and structured gap report.
    """

    resolved_repo_root = repo_root or repo_root_for_ml_lab_root(ml_lab_root)
    anchored_rules = _collect_legacy_rules(repo_root=resolved_repo_root)
    mapped_assumptions: list[ReplayMapping] = []
    missing_assumptions: list[GapItem] = []
    unmappable_features: list[GapItem] = []
    contract_mismatches: list[GapItem] = []

    for rule, legacy_anchor in anchored_rules:
        if rule.category is None:
            assert rule.local_target is not None
            assert rule.local_path is not None
            local_anchor = _find_local_anchor(
                resolved_repo_root / rule.local_path,
                rule.local_markers,
            )
            mapped_assumptions.append(
                ReplayMapping(
                    assumption_id=rule.assumption_id,
                    legacy_anchor=legacy_anchor,
                    local_target=rule.local_target,
                    local_anchor=local_anchor,
                    note=rule.note,
                )
            )
            continue

        item = GapItem(
            assumption_id=rule.assumption_id,
            legacy_anchor=legacy_anchor,
            detail=rule.note,
            local_target=rule.local_target,
        )
        if rule.category == "missing_assumption":
            missing_assumptions.append(item)
        elif rule.category == "unmappable_feature":
            unmappable_features.append(item)
        else:
            contract_mismatches.append(item)

    gap_report = BaselineGapReport(
        missing_assumptions=tuple(missing_assumptions),
        unmappable_features=tuple(unmappable_features),
        contract_mismatches=tuple(contract_mismatches),
    )

    status: ReplayStatus = "mapped" if gap_report.is_empty() else "partial_gap"
    legacy_assumptions = tuple(
        GapItem(
            assumption_id=rule.assumption_id,
            legacy_anchor=legacy_anchor,
            detail=rule.note,
            local_target=rule.local_target,
        )
        for rule, legacy_anchor in anchored_rules
    )
    return BaselineReplayResult(
        status=status,
        legacy_assumptions=legacy_assumptions,
        mapped_assumptions=tuple(mapped_assumptions),
        gap_report=gap_report,
    )


def render_aug2025_baseline_markdown(result: BaselineReplayResult) -> str:
    """Render one baseline replay result as operator-facing markdown."""

    lines: list[str] = [
        "# August 2025 Baseline Replay\n\n",
        f"- Status: `{result.status}`\n",
        f"- Legacy assumptions inspected: `{len(result.legacy_assumptions)}`\n",
        f"- Mapped assumptions: `{len(result.mapped_assumptions)}`\n",
        f"- Missing assumptions: `{len(result.gap_report.missing_assumptions)}`\n",
        f"- Unmappable features: `{len(result.gap_report.unmappable_features)}`\n",
        f"- Contract mismatches: `{len(result.gap_report.contract_mismatches)}`\n\n",
    ]

    if result.mapped_assumptions:
        lines.append("## Bounded Mappings\n\n")
        for mapping in result.mapped_assumptions:
            lines.append(
                f"- `{mapping.assumption_id}` -> `{mapping.local_target}`\n"
                f"  - legacy: `{mapping.legacy_anchor.path}:{mapping.legacy_anchor.line}`\n"
                f"  - local: `{mapping.local_anchor.path}:{mapping.local_anchor.line}`\n"
                f"  - note: {mapping.note}\n"
            )
        lines.append("\n")

    lines.append("## Structured Gap Report\n\n")
    lines.append("```json\n")
    lines.append(
        f"{json.dumps(result.gap_report.to_dict(), indent=2, sort_keys=True)}\n"
    )
    lines.append("```\n")
    return "".join(lines)
