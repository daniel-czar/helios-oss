"""Focused tests for the August 2025 baseline replay adapter."""

from __future__ import annotations

from dev.ml_lab.lib.baseline_replay import (
    build_aug2025_baseline_replay,
    render_aug2025_baseline_markdown,
)
from dev.ml_lab.scripts.replay_aug2025_poc import main


def test_baseline_replay_surfaces_bound_mappings_and_gaps() -> None:
    """The adapter should map a bounded subset and report the remaining gaps."""

    result = build_aug2025_baseline_replay()

    assert result.status == "partial_gap"
    assert {mapping.assumption_id for mapping in result.mapped_assumptions} == {
        "binary_positive_class_default",
        "dual_horizon_prediction_result",
    }

    missing = {item.assumption_id for item in result.gap_report.missing_assumptions}
    unmappable = {item.assumption_id for item in result.gap_report.unmappable_features}
    mismatches = {item.assumption_id for item in result.gap_report.contract_mismatches}

    assert missing == {"dense_15s_shadow_fetch_side_effect"}
    assert unmappable == {"legacy_holder_count_feature_proxy"}
    assert mismatches == {
        "mapie_v1_conformal_classifier",
        "calibration_feature_order_exact_match",
    }

    assert all(
        item.legacy_anchor.path.endswith("helios/prediction/prediction_engine.py")
        or item.legacy_anchor.path.endswith("helios/prediction/feature_builder.py")
        for item in result.legacy_assumptions
    )


def test_baseline_replay_renders_a_structured_report() -> None:
    """The markdown report should expose the mappings and the gap payload."""

    result = build_aug2025_baseline_replay()
    markdown = render_aug2025_baseline_markdown(result)

    assert "# August 2025 Baseline Replay" in markdown
    assert "## Bounded Mappings" in markdown
    assert "## Structured Gap Report" in markdown
    assert '"missing_assumptions"' in markdown
    assert "frontier_buy_binary_single_stage_v1.buy_stage.buy_binary" in markdown


def test_replay_cli_prints_the_same_report(capsys) -> None:
    """The CLI wrapper should print the adapter report without failing."""

    exit_code = main([])

    captured = capsys.readouterr()
    assert exit_code == 0
    assert "# August 2025 Baseline Replay" in captured.out
    assert '"contract_mismatches"' in captured.out
