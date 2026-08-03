"""Standard breakdowns for ML-lab label SOT payloads."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable, Literal

import pandas as pd

DEFAULT_LABEL_CLASSES: tuple[str, ...] = ("red", "green", "gray", "unsure")
DEFAULT_TARGET_COLUMN = "r_realizable_60s_at_3min"
DEFAULT_SOURCE_PULL_COLUMN = "source_pull"
DEFAULT_G0G1_COLUMN = "survived_g0g1"

SegmentType = Literal["overall", "pull", "pull_group"]


@dataclass(frozen=True)
class LabelBreakdownRow:
    """One label-count breakdown row for one segment."""

    segment_type: SegmentType
    segment: str
    label_class: str
    total_rows: int
    label_rows: int
    label_share_of_rows: float
    label_ge2x: int
    label_below2x: int
    label_target_missing: int
    label_valid_t3_rows: int
    label_ge2x_share_of_valid_label: float
    label_killed_by_g0g1: int
    label_survived_g0g1: int
    label_unknown_g0g1: int
    label_killed_by_g0g1_share_of_label: float

    def as_dict(self) -> dict[str, str | int | float]:
        """Return a CSV/JSON-compatible row payload."""

        payload = asdict(self)
        return {
            str(key): value
            for key, value in payload.items()
            if isinstance(value, (str, int, float))
        }


def build_label_breakdown_rows(
    frame: pd.DataFrame,
    *,
    label_classes: Iterable[str] = DEFAULT_LABEL_CLASSES,
    target_column: str = DEFAULT_TARGET_COLUMN,
    source_pull_column: str = DEFAULT_SOURCE_PULL_COLUMN,
    g0g1_column: str = DEFAULT_G0G1_COLUMN,
) -> list[LabelBreakdownRow]:
    """Build standardized label breakdown rows.

    Args:
        frame: Label SOT dataframe.
        label_classes: Label classes to report.
        target_column: Numeric T3 target column used for `ge2x` and `below2x`.
        source_pull_column: Source-pull column used for per-pull grouping.

    Returns:
        list[LabelBreakdownRow]: Overall, per-pull, and pull-group rows.

    Raises:
        ValueError: If required columns are absent.
    """

    required = {"label_class", source_pull_column, target_column, g0g1_column}
    missing = sorted(required - set(frame.columns))
    if missing:
        raise ValueError(f"label breakdown missing required columns: {missing}")

    working = frame.copy()
    working["label_class"] = working["label_class"].astype("string")
    working[source_pull_column] = working[source_pull_column].astype("string")
    working["_target"] = pd.to_numeric(working[target_column], errors="coerce")
    working["_target_bucket"] = _target_buckets(working["_target"])
    working["_g0g1_bucket"] = _g0g1_buckets(working[g0g1_column])
    working["_pull_group"] = working[source_pull_column].map(_pull_group)

    rows: list[LabelBreakdownRow] = []
    labels = tuple(label_classes)
    rows.extend(_rows_for_segment(working, "overall", "ALL", labels))

    for source_pull in _ordered_segments(working[source_pull_column].dropna().unique()):
        pull_frame = working.loc[working[source_pull_column].eq(source_pull)]
        rows.extend(_rows_for_segment(pull_frame, "pull", str(source_pull), labels))

    for pull_group in _ordered_segments(working["_pull_group"].dropna().unique()):
        group_frame = working.loc[working["_pull_group"].eq(pull_group)]
        rows.extend(
            _rows_for_segment(group_frame, "pull_group", str(pull_group), labels)
        )

    return rows


def label_breakdown_rows_to_frame(rows: list[LabelBreakdownRow]) -> pd.DataFrame:
    """Convert breakdown rows into a dataframe."""

    return pd.DataFrame([row.as_dict() for row in rows])


def write_label_breakdown_outputs(
    *,
    rows: list[LabelBreakdownRow],
    output_dir: Path,
    output_stem: str,
    doc_id: str,
    doc_alias: str,
    title: str,
    source_path: Path,
    label_view_id: str,
    artifact_id: str,
    created: str,
    updated: str,
) -> tuple[Path, Path]:
    """Write markdown and CSV breakdown outputs."""

    output_dir.mkdir(parents=True, exist_ok=True)
    csv_path = output_dir / f"{output_stem}.csv"
    markdown_path = output_dir / f"{output_stem}.md"

    breakdown = label_breakdown_rows_to_frame(rows)
    breakdown.to_csv(csv_path, index=False, float_format="%.6f")
    markdown_path.write_text(
        format_label_breakdown_markdown(
            rows=rows,
            doc_id=doc_id,
            doc_alias=doc_alias,
            title=title,
            source_path=source_path,
            label_view_id=label_view_id,
            artifact_id=artifact_id,
            companion_csv_path=csv_path,
            created=created,
            updated=updated,
        ),
        encoding="utf-8",
    )
    return markdown_path, csv_path


def format_label_breakdown_markdown(
    *,
    rows: list[LabelBreakdownRow],
    doc_id: str,
    doc_alias: str,
    title: str,
    source_path: Path,
    label_view_id: str,
    artifact_id: str,
    companion_csv_path: Path,
    created: str,
    updated: str,
) -> str:
    """Format a markdown overview for label breakdown rows."""

    frame = label_breakdown_rows_to_frame(rows)
    labels = tuple(frame["label_class"].drop_duplicates().tolist())
    total_rows = int(frame.loc[frame["segment_type"].eq("overall"), "total_rows"].max())
    label_totals = frame.loc[
        frame["segment_type"].eq("overall"),
        [
            "label_class",
            "label_rows",
            "label_share_of_rows",
            "label_ge2x",
            "label_below2x",
            "label_target_missing",
            "label_valid_t3_rows",
            "label_ge2x_share_of_valid_label",
            "label_killed_by_g0g1",
            "label_survived_g0g1",
            "label_unknown_g0g1",
            "label_killed_by_g0g1_share_of_label",
        ],
    ]

    lines = [
        "---",
        f"id: {doc_id}",
        "kind: analysis",
        f'title: "{title}"',
        f"created: {created}",
        f"updated: {updated}",
        "status: complete",
        f'alias: "{doc_alias}"',
        f'summary: "Standardized red/green/gray/unsure breakdown for {label_view_id}."',
        "tags: [project-helios, ml-lab, labels, stage2-buyside, label-breakdown]",
        "---",
        "",
        f"# {title}",
        "",
        "## So What",
        "",
        (
            f"The current `{label_view_id}` has `{_fmt_int(total_rows)}` rows. "
            "The table below splits each label by T3 target bucket and by source pull."
        ),
        "",
        "## Source",
        "",
        f"- SOT: `{label_view_id}`",
        f"- Artifact id: `{artifact_id}`",
        f"- Input path: `{source_path.as_posix()}`",
        f"- Companion CSV: `{companion_csv_path.as_posix()}`",
        "",
        "## Definitions",
        "",
        "- Label classes: `red`, `green`, `gray`, and `unsure`.",
        "- `ge2x` and `below2x`: computed from `r_realizable_60s_at_3min`.",
        "- `target_missing`: `r_realizable_60s_at_3min` is null/missing.",
        "- `label_ge2x_share_of_valid_label`: `label_ge2x / (label_ge2x + label_below2x)`.",
        "",
        "## Label Totals",
        "",
        _markdown_table(
            label_totals,
            [
                "label_class",
                "label_rows",
                "label_share_of_rows",
                "label_ge2x",
                "label_below2x",
                "label_target_missing",
                "label_valid_t3_rows",
                "label_ge2x_share_of_valid_label",
            ],
        ),
        "",
        "## Per Pull",
        "",
        _markdown_table(
            frame.loc[frame["segment_type"].eq("pull")],
            [
                "segment",
                "label_class",
                "total_rows",
                "label_rows",
                "label_share_of_rows",
                "label_ge2x",
                "label_below2x",
                "label_target_missing",
                "label_killed_by_g0g1",
                "label_survived_g0g1",
            ],
        ),
        "",
        "## AD+E Versus FGH",
        "",
        _markdown_table(
            frame.loc[frame["segment_type"].eq("pull_group")],
            [
                "segment",
                "label_class",
                "total_rows",
                "label_rows",
                "label_share_of_rows",
                "label_ge2x",
                "label_below2x",
                "label_target_missing",
                "label_killed_by_g0g1",
                "label_survived_g0g1",
            ],
        ),
    ]

    for label in labels:
        label_frame = frame.loc[frame["label_class"].eq(label)]
        overall = label_frame.loc[label_frame["segment_type"].eq("overall")].iloc[0]
        lines.extend(
            [
                "",
                f"## {str(label).title()} Detail",
                "",
                (
                    f"`{label}` rows: `{_fmt_int(int(overall['label_rows']))}` "
                    f"of `{_fmt_int(int(overall['total_rows']))}` "
                    f"({_fmt_pct(float(overall['label_share_of_rows']))}). "
                    f"T3 split: `{_fmt_int(int(overall['label_ge2x']))}` ge2x, "
                    f"`{_fmt_int(int(overall['label_below2x']))}` below2x, "
                    f"`{_fmt_int(int(overall['label_target_missing']))}` target-missing."
                ),
                (
                    f"G0/G1 route split: `{_fmt_int(int(overall['label_killed_by_g0g1']))}` killed, "
                    f"`{_fmt_int(int(overall['label_survived_g0g1']))}` survived."
                ),
            ]
        )

    lines.append("")
    return "\n".join(lines)


def _rows_for_segment(
    frame: pd.DataFrame,
    segment_type: SegmentType,
    segment: str,
    label_classes: tuple[str, ...],
) -> list[LabelBreakdownRow]:
    total_rows = int(len(frame))
    rows: list[LabelBreakdownRow] = []
    for label_class in label_classes:
        label_frame = frame.loc[frame["label_class"].eq(label_class)]
        bucket_counts = label_frame["_target_bucket"].value_counts().to_dict()
        label_ge2x = int(bucket_counts.get("ge2x", 0))
        label_below2x = int(bucket_counts.get("below2x", 0))
        label_target_missing = int(bucket_counts.get("target_missing", 0))
        label_valid_t3_rows = label_ge2x + label_below2x
        g0g1_counts = label_frame["_g0g1_bucket"].value_counts().to_dict()
        label_killed_by_g0g1 = int(g0g1_counts.get("killed_by_g0g1", 0))
        label_survived_g0g1 = int(g0g1_counts.get("survived_g0g1", 0))
        label_unknown_g0g1 = int(g0g1_counts.get("unknown", 0))
        label_rows = int(len(label_frame))
        rows.append(
            LabelBreakdownRow(
                segment_type=segment_type,
                segment=segment,
                label_class=label_class,
                total_rows=total_rows,
                label_rows=label_rows,
                label_share_of_rows=label_rows / total_rows if total_rows else 0.0,
                label_ge2x=label_ge2x,
                label_below2x=label_below2x,
                label_target_missing=label_target_missing,
                label_valid_t3_rows=label_valid_t3_rows,
                label_ge2x_share_of_valid_label=(
                    label_ge2x / label_valid_t3_rows if label_valid_t3_rows else 0.0
                ),
                label_killed_by_g0g1=label_killed_by_g0g1,
                label_survived_g0g1=label_survived_g0g1,
                label_unknown_g0g1=label_unknown_g0g1,
                label_killed_by_g0g1_share_of_label=(
                    label_killed_by_g0g1 / label_rows if label_rows else 0.0
                ),
            )
        )
    return rows


def _target_buckets(targets: pd.Series) -> pd.Series:
    buckets = pd.Series("target_missing", index=targets.index, dtype="object")
    buckets.loc[targets.notna() & targets.ge(2.0)] = "ge2x"
    buckets.loc[targets.notna() & targets.lt(2.0)] = "below2x"
    return buckets


def _g0g1_buckets(values: pd.Series) -> pd.Series:
    normalized = values.astype("string").str.strip().str.lower()
    buckets = pd.Series("unknown", index=values.index, dtype="object")
    buckets.loc[normalized.eq("yes")] = "survived_g0g1"
    buckets.loc[normalized.eq("no")] = "killed_by_g0g1"
    return buckets


def _pull_group(source_pull: object) -> str:
    pull = str(source_pull)
    if pull in {"AD", "E"}:
        return "AD+E"
    if pull in {"F", "G", "H"}:
        return "FGH"
    return "OTHER"


def _ordered_segments(values: Iterable[object]) -> list[str]:
    order = {"ALL": 0, "AD": 1, "E": 2, "F": 3, "G": 4, "H": 5, "AD+E": 6, "FGH": 7}
    normalized = [str(value) for value in values]
    return sorted(normalized, key=lambda value: (order.get(value, 100), value))


def _markdown_table(frame: pd.DataFrame, columns: list[str]) -> str:
    display = frame.loc[:, columns].copy()
    for column in display.columns:
        if column.endswith("_share_of_rows") or column.endswith(
            "_share_of_valid_label"
        ):
            display[column] = display[column].map(lambda value: _fmt_pct(float(value)))
        elif pd.api.types.is_integer_dtype(display[column]):
            display[column] = display[column].map(lambda value: _fmt_int(int(value)))
    header = "| " + " | ".join(columns) + " |"
    separator = "| " + " | ".join("---" for _ in columns) + " |"
    rows = [
        "| " + " | ".join(str(value) for value in record) + " |"
        for record in display.to_numpy().tolist()
    ]
    return "\n".join([header, separator, *rows])


def _fmt_int(value: int) -> str:
    return f"{value:,}"


def _fmt_pct(value: float) -> str:
    return f"{value:.1%}"
