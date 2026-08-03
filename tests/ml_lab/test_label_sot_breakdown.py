"""Tests for standardized label SOT breakdowns."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from dev.ml_lab.lib.label_sot_breakdown import (
    build_label_breakdown_rows,
    format_label_breakdown_markdown,
    label_breakdown_rows_to_frame,
)
from dev.ml_lab.scripts.generate_label_sot_breakdown import (
    main as generate_label_sot_breakdown_main,
)


def _breakdown_frame() -> pd.DataFrame:
    """Return a small fixture covering labels, pulls, and target buckets."""

    return pd.DataFrame(
        [
            {
                "pool_address": "pool_ad_red_ge2",
                "source_pull": "AD",
                "label_class": "red",
                "r_realizable_60s_at_3min": 2.5,
                "survived_g0g1": "no",
            },
            {
                "pool_address": "pool_e_green_below",
                "source_pull": "E",
                "label_class": "green",
                "r_realizable_60s_at_3min": 1.2,
                "survived_g0g1": "yes",
            },
            {
                "pool_address": "pool_f_gray_missing",
                "source_pull": "F",
                "label_class": "gray",
                "r_realizable_60s_at_3min": None,
                "survived_g0g1": "yes",
            },
            {
                "pool_address": "pool_g_unsure_ge2",
                "source_pull": "G",
                "label_class": "unsure",
                "r_realizable_60s_at_3min": 3.0,
                "survived_g0g1": "no",
            },
            {
                "pool_address": "pool_h_gray_below",
                "source_pull": "H",
                "label_class": "gray",
                "r_realizable_60s_at_3min": 0.8,
                "survived_g0g1": "no",
            },
        ]
    )


def test_build_label_breakdown_rows_reports_labels_pulls_and_groups() -> None:
    """Breakdown rows should cover overall, pull, and AD+E/FGH segments."""

    rows = build_label_breakdown_rows(_breakdown_frame())
    frame = label_breakdown_rows_to_frame(rows)

    assert len(frame) == 32
    red_overall = frame.loc[
        frame["segment_type"].eq("overall") & frame["label_class"].eq("red")
    ].iloc[0]
    assert int(red_overall["total_rows"]) == 5
    assert int(red_overall["label_rows"]) == 1
    assert int(red_overall["label_ge2x"]) == 1

    gray_fgh = frame.loc[
        frame["segment"].eq("FGH") & frame["label_class"].eq("gray")
    ].iloc[0]
    assert int(gray_fgh["label_rows"]) == 2
    assert int(gray_fgh["label_below2x"]) == 1
    assert int(gray_fgh["label_target_missing"]) == 1
    assert int(gray_fgh["label_killed_by_g0g1"]) == 1
    assert int(gray_fgh["label_survived_g0g1"]) == 1


def test_format_label_breakdown_markdown_includes_all_labels() -> None:
    """Markdown output should include red, green, gray, and unsure detail."""

    rows = build_label_breakdown_rows(_breakdown_frame())
    markdown = format_label_breakdown_markdown(
        rows=rows,
        doc_id="abc123def4567890",
        doc_alias="alpha beta gamma delta epsilon zeta",
        title="Fixture Label Breakdown",
        source_path=Path("labels.parquet"),
        label_view_id="fixture_sot",
        artifact_id="artifact123",
        companion_csv_path=Path("breakdown.csv"),
        created="2026-06-11",
        updated="2026-06-11",
    )

    assert "## Red Detail" in markdown
    assert "## Green Detail" in markdown
    assert "## Gray Detail" in markdown
    assert "## Unsure Detail" in markdown
    assert "Companion CSV" in markdown


def test_generate_label_sot_breakdown_cli_writes_outputs(tmp_path: Path) -> None:
    """CLI should write markdown and CSV outputs."""

    input_path = tmp_path / "labels.csv"
    output_dir = tmp_path / "outputs"
    _breakdown_frame().to_csv(input_path, index=False)

    exit_code = generate_label_sot_breakdown_main(
        [
            str(input_path),
            "--output-dir",
            str(output_dir),
            "--output-stem",
            "fixture_breakdown",
            "--doc-id",
            "abc123def4567890",
            "--doc-alias",
            "alpha beta gamma delta epsilon zeta",
            "--artifact-id",
            "synthetic_label_artifact_v1",
        ]
    )

    markdown_path = output_dir / "fixture_breakdown.md"
    csv_path = output_dir / "fixture_breakdown.csv"
    assert exit_code == 0
    assert markdown_path.exists()
    assert csv_path.exists()
    assert len(pd.read_csv(csv_path)) == 32
