"""Helpers for synthetic Run 3a bootstrap fixtures."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import pandas as pd


@dataclass(frozen=True)
class BootstrapFixture:
    """Synthetic fixture for the Run 3a bootstrap chain."""

    ml_lab_root: Path
    dataset_spec_path: Path
    label_spec_path: Path
    review_queue_spec_path: Path
    split_spec_path: Path
    feature_spec_path: Path
    task_spec_path: Path
    membership_oracle_path: Path
    dataset_id: str = "fixture_dataset_v1"
    export_id: str = "export_fixture_v1"
    representation_id: str = "dense_grid_15s_v1"
    label_view_id: str = "r_realizable_scam_v1"
    review_queue_id: str = "scam_flag_priority_v1"
    split_id: str = "pool_split_seed42_v1"
    feature_frame_id: str = "frontier_t15_v1"
    task_id: str = "buy_binary_t15_v1"
    pool_alpha: str = "pool_alpha"
    pool_beta: str = "pool_beta"
    pool_gamma: str = "pool_gamma"


TRADER_COHORT_FEATURE_FRAME_ID = "trader_cohort_snapshot_t15_v1"
TRADER_COHORT_FEATURE_COLUMNS = (
    "liquidity_usd_locf",
    "swap_count_15s",
    "unique_traders_15s",
    "unique_traders_24h",
    "volume_15s_usd",
    "buy_volume_15s_usd",
    "sell_volume_15s_usd",
)
TRAJECTORY_FEATURE_FRAME_ID = "behavior_trajectory_t15_v1"
TRAJECTORY_STEP_COUNT = 4
TRAJECTORY_CHANNELS = (
    "price_state",
    "liquidity_usd_locf",
    "swap_count_15s",
    "volume_15s_usd",
    "unique_traders_15s",
)
TRAJECTORY_FEATURE_COLUMNS = tuple(
    f"{channel_name}_step_{step_index:02d}"
    for channel_name in TRAJECTORY_CHANNELS
    for step_index in range(TRAJECTORY_STEP_COUNT)
)
HYBRID_TRAJECTORY_FEATURE_FRAME_ID = "behavior_trajectory_hybrid_t15_v1"
HYBRID_TRAJECTORY_EXTRA_FEATURE_COLUMNS = (
    "liquidity_usd_locf",
    "volume_60s",
)
HYBRID_TRAJECTORY_FEATURE_COLUMNS = (
    *TRAJECTORY_FEATURE_COLUMNS,
    *HYBRID_TRAJECTORY_EXTRA_FEATURE_COLUMNS,
)
DENSE_GRID_SUMMARY_HYBRID_FEATURE_FRAME_ID = "behavior_trajectory_summary_hybrid_t15_v1"
DENSE_GRID_SUMMARY_FEATURE_COLUMNS = (
    "return_15m",
    "realized_vol_15s_mad_preT15",
    "jump_95p_abs_return_15s_preT15",
    "max_drawdown_preT15",
    "buy_pressure_15m",
    "buy_pressure_last120s",
    "net_buy_volume_usd_15m",
    "ofi_reversal_count",
    "liquidity_change_ratio_15m",
    "liquidity_growth_rate_last_5m",
    "volume_liquidity_ratio_15m",
)
DENSE_GRID_SUMMARY_HYBRID_FEATURE_COLUMNS = (
    *TRAJECTORY_FEATURE_COLUMNS,
    *DENSE_GRID_SUMMARY_FEATURE_COLUMNS,
)


def write_trader_cohort_feature_spec(
    *,
    ml_lab_root: Path,
    dataset_id: str,
    export_id: str,
    representation_id: str,
) -> Path:
    """Write the richer immutable cutoff feature spec into a fixture tree."""

    spec_path = (
        ml_lab_root / "specs" / "features" / f"{TRADER_COHORT_FEATURE_FRAME_ID}.yaml"
    )
    spec_path.parent.mkdir(parents=True, exist_ok=True)
    spec_path.write_text(
        "\n".join(
            [
                "schema_version: v1",
                "title: Fixture Trader Cohort Snapshot T15 Feature Frame",
                f"feature_frame_id: {TRADER_COHORT_FEATURE_FRAME_ID}",
                f"dataset_id: {dataset_id}",
                f"export_id: {export_id}",
                "representation_ids:",
                f"  - {representation_id}",
                "cutoff: t15",
                "aggregation_windows:",
                "  - 15s",
                "feature_columns:",
                "  - name: liquidity_usd_locf",
                f"    source: {representation_id}",
                "    description: LOCF liquidity snapshot at cutoff",
                "  - name: swap_count_15s",
                f"    source: {representation_id}",
                "    description: Canonical 15-second swap activity at cutoff",
                "  - name: unique_traders_15s",
                f"    source: {representation_id}",
                "    description: Unique traders over the final 15-second window",
                "  - name: unique_traders_24h",
                f"    source: {representation_id}",
                "    description: Unique trader participation proxy over the trailing 24 hours",
                "  - name: volume_15s_usd",
                f"    source: {representation_id}",
                "    description: Total 15-second USD swap volume at cutoff",
                "  - name: buy_volume_15s_usd",
                f"    source: {representation_id}",
                "    description: Buy-side 15-second USD swap volume at cutoff",
                "  - name: sell_volume_15s_usd",
                f"    source: {representation_id}",
                "    description: Sell-side 15-second USD swap volume at cutoff",
                "preprocessing:",
                "  normalize: false",
                "  imputation: median",
                "  fit_on_train_only: true",
                "",
            ]
        ),
        encoding="utf-8",
    )
    return spec_path


def write_trajectory_feature_spec(
    *,
    ml_lab_root: Path,
    dataset_id: str,
    export_id: str,
    representation_id: str,
) -> Path:
    """Write the immutable trajectory feature spec into a fixture tree."""

    spec_path = (
        ml_lab_root / "specs" / "features" / f"{TRAJECTORY_FEATURE_FRAME_ID}.yaml"
    )
    spec_path.parent.mkdir(parents=True, exist_ok=True)
    feature_lines: list[str] = [
        "schema_version: v1",
        "title: Fixture Behavior Trajectory T15 Feature Frame",
        f"feature_frame_id: {TRAJECTORY_FEATURE_FRAME_ID}",
        f"dataset_id: {dataset_id}",
        f"export_id: {export_id}",
        "representation_ids:",
        f"  - {representation_id}",
        "cutoff: t15",
        "aggregation_windows:",
        "  - 15s",
        "feature_columns:",
    ]
    for channel_name in TRAJECTORY_CHANNELS:
        for step_index in range(TRAJECTORY_STEP_COUNT):
            feature_lines.extend(
                [
                    f"  - name: {channel_name}_step_{step_index:02d}",
                    f"    source: {representation_id}",
                    "    description: Stable channel-major trajectory column",
                ]
            )
    feature_lines.extend(
        [
            "preprocessing:",
            "  normalize: false",
            "  imputation: median",
            "  fit_on_train_only: true",
            "",
        ]
    )
    spec_path.write_text("\n".join(feature_lines), encoding="utf-8")
    return spec_path


def write_hybrid_trajectory_feature_spec(
    *,
    ml_lab_root: Path,
    dataset_id: str,
    export_id: str,
    representation_id: str,
) -> Path:
    """Write the hybrid trajectory feature spec into a fixture tree."""

    spec_path = (
        ml_lab_root
        / "specs"
        / "features"
        / f"{HYBRID_TRAJECTORY_FEATURE_FRAME_ID}.yaml"
    )
    spec_path.parent.mkdir(parents=True, exist_ok=True)
    feature_lines: list[str] = [
        "schema_version: v1",
        "title: Fixture Behavior Trajectory Hybrid T15 Feature Frame",
        f"feature_frame_id: {HYBRID_TRAJECTORY_FEATURE_FRAME_ID}",
        f"dataset_id: {dataset_id}",
        f"export_id: {export_id}",
        "representation_ids:",
        f"  - {representation_id}",
        "cutoff: t15",
        "aggregation_windows:",
        "  - 15s",
        "  - 60s",
        "feature_columns:",
    ]
    for channel_name in TRAJECTORY_CHANNELS:
        for step_index in range(TRAJECTORY_STEP_COUNT):
            feature_lines.extend(
                [
                    f"  - name: {channel_name}_step_{step_index:02d}",
                    f"    source: {representation_id}",
                    "    description: Stable channel-major trajectory column",
                ]
            )
    feature_lines.extend(
        [
            "  - name: liquidity_usd_locf",
            f"    source: {representation_id}",
            "    description: Cutoff-aligned liquidity snapshot appended after the trajectory block",
            "  - name: volume_60s",
            f"    source: {representation_id}",
            "    description: Trailing 60-second volume window appended after the trajectory block",
            "preprocessing:",
            "  normalize: false",
            "  imputation: median",
            "  fit_on_train_only: true",
            "",
        ]
    )
    spec_path.write_text("\n".join(feature_lines), encoding="utf-8")
    return spec_path


def write_dense_grid_summary_hybrid_feature_spec(
    *,
    ml_lab_root: Path,
    dataset_id: str,
    export_id: str,
    representation_id: str,
) -> Path:
    """Write a hybrid trajectory-plus-summary feature spec into a fixture tree."""

    spec_path = (
        ml_lab_root
        / "specs"
        / "features"
        / f"{DENSE_GRID_SUMMARY_HYBRID_FEATURE_FRAME_ID}.yaml"
    )
    spec_path.parent.mkdir(parents=True, exist_ok=True)
    feature_lines: list[str] = [
        "schema_version: v1",
        "title: Fixture Behavior Trajectory Summary Hybrid T15 Feature Frame",
        f"feature_frame_id: {DENSE_GRID_SUMMARY_HYBRID_FEATURE_FRAME_ID}",
        f"dataset_id: {dataset_id}",
        f"export_id: {export_id}",
        "representation_ids:",
        f"  - {representation_id}",
        "cutoff: t15",
        "aggregation_windows:",
        "  - 15s",
        "  - 120s",
        "  - 300s",
        "  - 900s",
        "feature_columns:",
    ]
    for channel_name in TRAJECTORY_CHANNELS:
        for step_index in range(TRAJECTORY_STEP_COUNT):
            feature_lines.extend(
                [
                    f"  - name: {channel_name}_step_{step_index:02d}",
                    f"    source: {representation_id}",
                    "    description: Stable channel-major trajectory column",
                ]
            )
    for column_name, description in (
        (
            "return_15m",
            "First-to-last pre-cutoff price return over the available 15-minute path",
        ),
        (
            "realized_vol_15s_mad_preT15",
            "Median absolute deviation of adjacent 15-second returns before cutoff",
        ),
        (
            "jump_95p_abs_return_15s_preT15",
            "Empirical 95th percentile of absolute adjacent 15-second returns before cutoff",
        ),
        (
            "max_drawdown_preT15",
            "Maximum non-negative price drawdown magnitude over the pre-cutoff path",
        ),
        (
            "buy_pressure_15m",
            "Buy-side volume share over the available trailing 15-minute window",
        ),
        (
            "buy_pressure_last120s",
            "Buy-side volume share over the trailing 120-second window",
        ),
        (
            "net_buy_volume_usd_15m",
            "Net buy minus sell USD volume over the available trailing 15-minute window",
        ),
        (
            "ofi_reversal_count",
            "Count of sign reversals in per-bucket order-flow imbalance before cutoff",
        ),
        (
            "liquidity_change_ratio_15m",
            "First-to-last liquidity change ratio over the available trailing 15-minute path",
        ),
        (
            "liquidity_growth_rate_last_5m",
            "First-to-last liquidity growth ratio over the trailing 5-minute window",
        ),
        (
            "volume_liquidity_ratio_15m",
            "Trailing 15-minute total volume divided by mean trailing liquidity",
        ),
    ):
        feature_lines.extend(
            [
                f"  - name: {column_name}",
                f"    source: {representation_id}",
                f"    description: {description}",
            ]
        )
    feature_lines.extend(
        [
            "preprocessing:",
            "  normalize: false",
            "  imputation: median",
            "  fit_on_train_only: true",
            "",
        ]
    )
    spec_path.write_text("\n".join(feature_lines), encoding="utf-8")
    return spec_path


def _write_pool_sources(
    pools_root: Path,
    pool_address: str,
    *,
    windows_rows: list[dict[str, object]],
    timeseries_rows: list[dict[str, object]],
) -> None:
    """Write one pool's chart-source bundle."""

    pool_root = pools_root / pool_address
    pool_root.mkdir(parents=True, exist_ok=True)

    pd.DataFrame(windows_rows).to_csv(
        pool_root / f"{pool_address}_windows_15s_grid.csv",
        index=False,
    )
    pd.DataFrame(timeseries_rows).to_csv(
        pool_root / f"{pool_address}_pool_timeseries.csv",
        index=False,
    )
    (pool_root / "pool_meta.json").write_text(
        json.dumps(
            {
                "pool_id": pool_address,
                "inception_utc": "2026-01-01T00:00:00+00:00",
                "dex_type": "raydium_cpmm",
                "minutes": 60,
                "baseline_minutes": 15,
                "generated_at_utc": "2026-01-01T00:05:00+00:00",
                "pool_meta": {
                    "pool_address": pool_address,
                    "program_id": "test_program",
                    "token1_address": "So11111111111111111111111111111111111111112",
                    "token2_address": f"{pool_address}_mint",
                    "created_time": "2026-01-01T00:00:00+00:00",
                    "status": "ACTIVE",
                },
                "token_meta": {
                    "So11111111111111111111111111111111111111112": {
                        "symbol": "WSOL",
                        "name": "Wrapped SOL",
                        "decimals": 9,
                    }
                },
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )


def set_fixture_pool_created_times(
    fixture: BootstrapFixture,
    created_times: dict[str, object],
) -> None:
    """Update fixture source pool metadata created_time values before freeze."""

    pools_root = fixture.membership_oracle_path.parent / "visual_charts_full" / "pools"
    for pool_address, created_time in created_times.items():
        metadata_path = pools_root / pool_address / "pool_meta.json"
        payload = json.loads(metadata_path.read_text(encoding="utf-8"))
        pool_meta = payload.get("pool_meta")
        if not isinstance(pool_meta, dict):
            raise TypeError(f"pool_meta.json missing pool_meta object: {metadata_path}")
        pool_meta["created_time"] = created_time
        metadata_path.write_text(
            json.dumps(payload, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )


def build_bootstrap_fixture(tmp_path: Path) -> BootstrapFixture:
    """Create a synthetic Run 3a source bundle plus minimal ML-lab specs."""

    ml_lab_root = tmp_path / "dev" / "ml_lab"
    dataset_root = tmp_path / "dev" / "data" / "fixture_dataset"
    pools_root = dataset_root / "visual_charts_full" / "pools"
    pools_root.mkdir(parents=True, exist_ok=True)
    (ml_lab_root / "specs" / "datasets").mkdir(parents=True, exist_ok=True)
    (ml_lab_root / "specs" / "labels").mkdir(parents=True, exist_ok=True)
    (ml_lab_root / "specs" / "review_queues").mkdir(parents=True, exist_ok=True)
    (ml_lab_root / "specs" / "splits").mkdir(parents=True, exist_ok=True)
    (ml_lab_root / "specs" / "features").mkdir(parents=True, exist_ok=True)
    (ml_lab_root / "specs" / "tasks").mkdir(parents=True, exist_ok=True)

    fixture = BootstrapFixture(
        ml_lab_root=ml_lab_root,
        dataset_spec_path=ml_lab_root
        / "specs"
        / "datasets"
        / "fixture_dataset_v1.yaml",
        label_spec_path=ml_lab_root / "specs" / "labels" / "r_realizable_scam_v1.yaml",
        review_queue_spec_path=ml_lab_root
        / "specs"
        / "review_queues"
        / "scam_flag_priority_v1.yaml",
        split_spec_path=ml_lab_root / "specs" / "splits" / "pool_split_seed42_v1.yaml",
        feature_spec_path=ml_lab_root / "specs" / "features" / "frontier_t15_v1.yaml",
        task_spec_path=ml_lab_root / "specs" / "tasks" / "buy_binary_t15_v1.yaml",
        membership_oracle_path=dataset_root / "pool_list_fixture.csv",
    )

    pd.DataFrame(
        {"pool_address": [fixture.pool_alpha, fixture.pool_beta, fixture.pool_gamma]}
    ).to_csv(fixture.membership_oracle_path, index=False)

    _write_pool_sources(
        pools_root,
        fixture.pool_alpha,
        windows_rows=[
            {
                "window_start": "2026-01-01T00:00:00+00:00",
                "window_end": "2026-01-01T00:00:15+00:00",
                "swap_count": 0,
                "volume_usd": 0.0,
                "buy_volume_usd": 0.0,
                "sell_volume_usd": 0.0,
                "closing_price": 1.0,
                "price_base_per_token": 1.0,
                "multiple": None,
                "price_unit": "USD/token",
            },
            {
                "window_start": "2026-01-01T00:00:15+00:00",
                "window_end": "2026-01-01T00:00:30+00:00",
                "swap_count": 1,
                "volume_usd": 50.0,
                "buy_volume_usd": 30.0,
                "sell_volume_usd": 20.0,
                "closing_price": 1.5,
                "price_base_per_token": 1.5,
                "multiple": 1.5,
                "price_unit": "USD/token",
            },
            {
                "window_start": "2026-01-01T00:00:30+00:00",
                "window_end": "2026-01-01T00:00:45+00:00",
                "swap_count": 1,
                "volume_usd": 120.0,
                "buy_volume_usd": 70.0,
                "sell_volume_usd": 50.0,
                "closing_price": 3.0,
                "price_base_per_token": 3.0,
                "multiple": 3.0,
                "price_unit": "USD/token",
            },
            {
                "window_start": "2026-01-01T00:00:45+00:00",
                "window_end": "2026-01-01T00:01:00+00:00",
                "swap_count": 1,
                "volume_usd": 80.0,
                "buy_volume_usd": 50.0,
                "sell_volume_usd": 30.0,
                "closing_price": 2.0,
                "price_base_per_token": 2.0,
                "multiple": 2.0,
                "price_unit": "USD/token",
            },
        ],
        timeseries_rows=[
            {
                "pool_address": fixture.pool_alpha,
                "timestamp": "2026-01-01T00:00:30+00:00",
                "liquidity_usd": 4000.0,
                "tx_count_15s": 1,
                "unique_traders_15s": 1,
                "unique_traders_24h": 2,
                "volume_15s_usd": 50.0,
                "buy_volume_15s_usd": 30.0,
                "sell_volume_15s_usd": 20.0,
            },
            {
                "pool_address": fixture.pool_alpha,
                "timestamp": "2026-01-01T00:00:45+00:00",
                "liquidity_usd": 6000.0,
                "tx_count_15s": 1,
                "unique_traders_15s": 1,
                "unique_traders_24h": 3,
                "volume_15s_usd": 120.0,
                "buy_volume_15s_usd": 70.0,
                "sell_volume_15s_usd": 50.0,
            },
            {
                "pool_address": fixture.pool_alpha,
                "timestamp": "2026-01-01T00:01:00+00:00",
                "liquidity_usd": 6000.0,
                "tx_count_15s": 1,
                "unique_traders_15s": 1,
                "unique_traders_24h": 5,
                "volume_15s_usd": 80.0,
                "buy_volume_15s_usd": 50.0,
                "sell_volume_15s_usd": 30.0,
            },
        ],
    )

    _write_pool_sources(
        pools_root,
        fixture.pool_beta,
        windows_rows=[
            {
                "window_start": "2026-01-01T00:00:00+00:00",
                "window_end": "2026-01-01T00:00:15+00:00",
                "swap_count": 0,
                "volume_usd": 0.0,
                "buy_volume_usd": 0.0,
                "sell_volume_usd": 0.0,
                "closing_price": 1.0,
                "price_base_per_token": 1.0,
                "multiple": None,
                "price_unit": "USD/token",
            },
            {
                "window_start": "2026-01-01T00:00:15+00:00",
                "window_end": "2026-01-01T00:00:30+00:00",
                "swap_count": 1,
                "volume_usd": 40.0,
                "buy_volume_usd": 20.0,
                "sell_volume_usd": 20.0,
                "closing_price": 5.0,
                "price_base_per_token": 5.0,
                "multiple": 5.0,
                "price_unit": "USD/token",
            },
            {
                "window_start": "2026-01-01T00:00:30+00:00",
                "window_end": "2026-01-01T00:00:45+00:00",
                "swap_count": 1,
                "volume_usd": 90.0,
                "buy_volume_usd": 60.0,
                "sell_volume_usd": 30.0,
                "closing_price": 10.0,
                "price_base_per_token": 10.0,
                "multiple": 10.0,
                "price_unit": "USD/token",
            },
        ],
        timeseries_rows=[
            {
                "pool_address": fixture.pool_beta,
                "timestamp": "2026-01-01T00:00:30+00:00",
                "liquidity_usd": 1000.0,
                "tx_count_15s": 1,
                "unique_traders_15s": 1,
                "unique_traders_24h": 1,
                "volume_15s_usd": 40.0,
                "buy_volume_15s_usd": 20.0,
                "sell_volume_15s_usd": 20.0,
            },
            {
                "pool_address": fixture.pool_beta,
                "timestamp": "2026-01-01T00:00:45+00:00",
                "liquidity_usd": 1200.0,
                "tx_count_15s": 1,
                "unique_traders_15s": 1,
                "unique_traders_24h": 2,
                "volume_15s_usd": 90.0,
                "buy_volume_15s_usd": 60.0,
                "sell_volume_15s_usd": 30.0,
            },
        ],
    )

    _write_pool_sources(
        pools_root,
        fixture.pool_gamma,
        windows_rows=[
            {
                "window_start": "2026-01-01T00:00:00+00:00",
                "window_end": "2026-01-01T00:00:15+00:00",
                "swap_count": 0,
                "volume_usd": 0.0,
                "buy_volume_usd": 0.0,
                "sell_volume_usd": 0.0,
                "closing_price": 1.0,
                "price_base_per_token": 1.0,
                "multiple": None,
                "price_unit": "USD/token",
            },
            {
                "window_start": "2026-01-01T00:00:15+00:00",
                "window_end": "2026-01-01T00:00:30+00:00",
                "swap_count": 0,
                "volume_usd": 0.0,
                "buy_volume_usd": 0.0,
                "sell_volume_usd": 0.0,
                "closing_price": 1.0,
                "price_base_per_token": 1.0,
                "multiple": None,
                "price_unit": "USD/token",
            },
        ],
        timeseries_rows=[
            {
                "pool_address": fixture.pool_gamma,
                "timestamp": "2026-01-01T00:00:30+00:00",
                "liquidity_usd": 8000.0,
                "tx_count_15s": 0,
                "unique_traders_15s": 0,
                "unique_traders_24h": 0,
                "volume_15s_usd": 0.0,
                "buy_volume_15s_usd": 0.0,
                "sell_volume_15s_usd": 0.0,
            }
        ],
    )

    (dataset_root / "visual_charts_full" / "auto_labels_merged.json").write_text(
        json.dumps(
            {
                "version": "fixture_v1",
                "generated_at_utc": "2026-01-01T00:10:00+00:00",
                "sources": ["fixture"],
                "pools": {
                    fixture.pool_alpha: {
                        "auto_tags": ["wash_trading_or_sybil"],
                        "reasons": {"fixture": True},
                    },
                    fixture.pool_beta: {
                        "auto_tags": [],
                        "reasons": {"fixture": True},
                    },
                },
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )

    pd.DataFrame(
        [
            {
                "pool_address": fixture.pool_alpha,
                "same_slot_window_max_single_tx_usd": 0.0,
                "same_slot_window_source": "discovery_slot_window_single_tx_max_v1",
                "same_slot_window_missing_reason": "",
                "discovery_slot_used": 101,
                "window_slots_used": 2,
            },
            {
                "pool_address": fixture.pool_beta,
                "same_slot_window_max_single_tx_usd": 0.0,
                "same_slot_window_source": "discovery_slot_window_single_tx_max_v1",
                "same_slot_window_missing_reason": "",
                "discovery_slot_used": 202,
                "window_slots_used": 2,
            },
            {
                "pool_address": fixture.pool_gamma,
                "same_slot_window_max_single_tx_usd": 0.0,
                "same_slot_window_source": "discovery_slot_window_single_tx_max_v1",
                "same_slot_window_missing_reason": "",
                "discovery_slot_used": 303,
                "window_slots_used": 2,
            },
        ]
    ).to_csv(
        dataset_root / "same_slot_replay_reference.csv",
        index=False,
    )

    r_realizable_reference = pd.DataFrame(
        [
            {
                "pool_address": fixture.pool_alpha,
                "r_realizable": 3.0,
                "r_realizable_ts": "2026-01-01T00:00:45Z",
                "ath_raw": 3.0,
                "ath_raw_ts": "2026-01-01T00:00:45Z",
                "liq_at_r_realizable": 6000.0,
                "liq_at_ath_raw": 6000.0,
                "min_liq_threshold_used": 5000.0,
                "n_realizable_windows": 2,
                "n_total_windows": 3,
                "baseline_missing": False,
                "r_matches_ath": True,
            },
            {
                "pool_address": fixture.pool_beta,
                "r_realizable": None,
                "r_realizable_ts": None,
                "ath_raw": 10.0,
                "ath_raw_ts": "2026-01-01T00:00:45Z",
                "liq_at_r_realizable": None,
                "liq_at_ath_raw": 1200.0,
                "min_liq_threshold_used": 5000.0,
                "n_realizable_windows": 0,
                "n_total_windows": 2,
                "baseline_missing": False,
                "r_matches_ath": False,
            },
            {
                "pool_address": fixture.pool_gamma,
                "r_realizable": None,
                "r_realizable_ts": None,
                "ath_raw": None,
                "ath_raw_ts": None,
                "liq_at_r_realizable": None,
                "liq_at_ath_raw": None,
                "min_liq_threshold_used": 5000.0,
                "n_realizable_windows": 0,
                "n_total_windows": 0,
                "baseline_missing": True,
                "r_matches_ath": False,
            },
        ]
    )
    scam_flags_reference = pd.DataFrame(
        [
            {
                "pool_address": fixture.pool_alpha,
                "scam_flag": 1,
                "auto_tags": "wash_trading_or_sybil",
            },
            {
                "pool_address": fixture.pool_beta,
                "scam_flag": 0,
                "auto_tags": "",
            },
            {
                "pool_address": fixture.pool_gamma,
                "scam_flag": 0,
                "auto_tags": "",
            },
        ]
    )
    training_labels_reference = r_realizable_reference.merge(
        scam_flags_reference,
        on="pool_address",
        how="left",
    )
    training_labels_reference["scam_source"] = "auto"

    r_realizable_reference.to_csv(
        dataset_root / "pool_list_fixture_r_realizable.csv",
        index=False,
    )
    scam_flags_reference.to_csv(
        dataset_root / "pool_list_fixture_scam_flags.csv",
        index=False,
    )
    training_labels_reference.to_csv(
        dataset_root / "pool_list_fixture_training_labels.csv",
        index=False,
    )

    fixture.dataset_spec_path.write_text(
        "\n".join(
            [
                "schema_version: v1",
                "title: Fixture Dataset",
                f"dataset_id: {fixture.dataset_id}",
                f"membership_oracle_path: {fixture.membership_oracle_path}",
                "source_bundle:",
                "  kind: local_backfill_visual_charts",
                f"  visual_charts_pools_root: {pools_root}",
                f"  auto_labels_merged_path: {dataset_root / 'visual_charts_full' / 'auto_labels_merged.json'}",
                f"  same_slot_replay_reference_path: {dataset_root / 'same_slot_replay_reference.csv'}",
                f"  r_realizable_reference_path: {dataset_root / 'pool_list_fixture_r_realizable.csv'}",
                f"  scam_flags_reference_path: {dataset_root / 'pool_list_fixture_scam_flags.csv'}",
                f"  training_labels_reference_path: {dataset_root / 'pool_list_fixture_training_labels.csv'}",
                "horizon: t15_to_exit",
                "required_source_tables:",
                "  - pool_metadata",
                "  - pool_timeseries",
                "  - windows_15s_grid_source",
                "  - auto_labels_reference",
                "export_ids:",
                f"  - {fixture.export_id}",
                f"default_export_id: {fixture.export_id}",
                "representation_ids:",
                f"  - {fixture.representation_id}",
                f"default_representation_id: {fixture.representation_id}",
                "freeze_policy:",
                "  live_data_boundary: freeze_only",
                "  immutable_exports: true",
                "  offline_after_freeze: true",
                "",
            ]
        ),
        encoding="utf-8",
    )

    fixture.label_spec_path.write_text(
        "\n".join(
            [
                "schema_version: v1",
                "title: Fixture Label View",
                f"label_view_id: {fixture.label_view_id}",
                f"dataset_id: {fixture.dataset_id}",
                f"export_id: {fixture.export_id}",
                "source_columns:",
                "  - r_realizable",
                "  - ath_raw",
                "  - baseline_missing",
                "  - scam_flag",
                "  - auto_tags",
                "  - scam_source",
                "output_columns:",
                "  - name: pool_address",
                "    kind: string",
                "  - name: source_export_id",
                "    kind: string",
                "  - name: source_representation_id",
                "    kind: string",
                "  - name: label_spec_id",
                "    kind: string",
                "  - name: r_realizable",
                "    kind: numeric",
                "  - name: r_realizable_ts",
                "    kind: timestamp",
                "  - name: ath_raw",
                "    kind: numeric",
                "  - name: ath_raw_ts",
                "    kind: timestamp",
                "  - name: liq_at_r_realizable",
                "    kind: numeric",
                "  - name: liq_at_ath_raw",
                "    kind: numeric",
                "  - name: min_liq_threshold_used",
                "    kind: numeric",
                "  - name: n_realizable_windows",
                "    kind: numeric",
                "  - name: n_total_windows",
                "    kind: numeric",
                "  - name: baseline_missing",
                "    kind: flag",
                "  - name: r_matches_ath",
                "    kind: flag",
                "  - name: scam_flag",
                "    kind: flag",
                "  - name: auto_tags",
                "    kind: string",
                "  - name: scam_source",
                "    kind: string",
                "primary_outcome_field: r_realizable",
                "weak_label_fields:",
                "  - scam_flag",
                "",
            ]
        ),
        encoding="utf-8",
    )

    fixture.review_queue_spec_path.write_text(
        "\n".join(
            [
                "schema_version: v1",
                "title: Fixture Review Queue",
                f"review_queue_id: {fixture.review_queue_id}",
                f"dataset_id: {fixture.dataset_id}",
                f"label_view_id: {fixture.label_view_id}",
                "selection:",
                "  - field: scam_flag",
                "    operator: eq",
                "    value: 1",
                "priority_order:",
                "  - field: r_realizable",
                "    direction: asc",
                "evidence_policy: linked_bundle_if_available",
                "summary_fields:",
                "  - pool_address",
                "  - scam_flag",
                "  - r_realizable",
                "",
            ]
        ),
        encoding="utf-8",
    )

    fixture.split_spec_path.write_text(
        "\n".join(
            [
                "schema_version: v1",
                "title: Fixture Pool Split",
                f"split_id: {fixture.split_id}",
                f"dataset_id: {fixture.dataset_id}",
                f"export_id: {fixture.export_id}",
                "group_key: pool_address",
                "seed: 42",
                "partitions:",
                "  - name: train",
                "    ratio: 0.5",
                "  - name: validation",
                "    ratio: 0.25",
                "  - name: test",
                "    ratio: 0.25",
                "stratify_fields:",
                "  - scam_flag",
                f"label_view_id: {fixture.label_view_id}",
                "",
            ]
        ),
        encoding="utf-8",
    )

    fixture.feature_spec_path.write_text(
        "\n".join(
            [
                "schema_version: v1",
                "title: Fixture Frontier T15 Feature Frame",
                f"feature_frame_id: {fixture.feature_frame_id}",
                f"dataset_id: {fixture.dataset_id}",
                f"export_id: {fixture.export_id}",
                "representation_ids:",
                f"  - {fixture.representation_id}",
                "cutoff: t15",
                "aggregation_windows:",
                "  - 15s",
                "  - 60s",
                "feature_columns:",
                "  - name: pool_age_seconds",
                f"    source: {fixture.representation_id}",
                "    description: Pool age at cutoff",
                "  - name: liquidity_usd",
                f"    source: {fixture.representation_id}",
                "    description: Liquidity at cutoff",
                "  - name: volume_15s",
                f"    source: {fixture.representation_id}",
                "    description: Recent swap volume",
                "preprocessing:",
                "  normalize: false",
                "  imputation: median",
                "  fit_on_train_only: true",
                "",
            ]
        ),
        encoding="utf-8",
    )

    fixture.task_spec_path.write_text(
        "\n".join(
            [
                "schema_version: v1",
                "title: Fixture Buy Binary Task",
                f"task_id: {fixture.task_id}",
                "framing: discriminator",
                "supervision_mode: supervised",
                "label_role: target",
                "target_kind: binary",
                f"label_view_id: {fixture.label_view_id}",
                "label_fields:",
                "  - r_realizable",
                "target_field: r_realizable",
                "target_definition: r_realizable >= 2.0 after t15 entry",
                "cutoff_minutes: 15",
                "default_output_kind: binary_score",
                "primary_metric: average_precision",
                "evaluation_metrics:",
                "  - average_precision",
                "",
            ]
        ),
        encoding="utf-8",
    )

    return fixture
