"""Unit tests for the bounded run_pipeline native-runtime bootstrap."""

from __future__ import annotations

import subprocess
from pathlib import Path

from dev.ml_lab.scripts import run_pipeline

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_pipeline_requires_faiss_guard_for_reference_faiss_pipeline() -> None:
    """FAISS reference pipelines must request the FAISS-first native guard."""

    pipeline_path = (
        REPO_ROOT
        / "dev"
        / "ml_lab"
        / "specs"
        / "pipelines"
        / "reference"
        / "scam_binary_faiss_single_stage_v1.yaml"
    )

    assert run_pipeline._pipeline_requires_faiss_guard(pipeline_path) is True


def test_pipeline_requires_faiss_guard_skips_non_relational_xgboost_pipeline(
    tmp_path: Path,
) -> None:
    """Non-relational XGBoost pipelines must not import faiss first."""

    pipeline_path = tmp_path / "trajectory_xgb.yaml"
    pipeline_path.write_text(
        "\n".join(
            [
                "schema_version: v1",
                "title: Temp Trajectory XGBoost",
                "pipeline_id: temp_trajectory_xgb_v1",
                "dataset_id: helios_research_v1",
                "export_id: export_seed_v1",
                "default_label_view_id: r_realizable_scam_v1",
                "split_id: pool_split_seed42_v1",
                "nodes:",
                "  - id: buy_stage",
                "    kind: prediction_stage",
                "    feature_frame_id: behavior_trajectory_t15_v1",
                "    model_id: xgb_buy_v1",
                "    output_heads:",
                "      - head_id: buy_binary",
                "        task_id: buy_binary",
                "        output_kind: binary_score",
                "    training_policy:",
                "      mode: oof_kfold",
                "      n_splits: 5",
                "      group_key: pool_address",
                "      final_refit: true",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    assert run_pipeline._pipeline_requires_faiss_guard(pipeline_path) is False


def test_main_runs_worker_with_xgboost_safe_native_runtime(
    monkeypatch,
    capsys,
    tmp_path: Path,
) -> None:
    """run_pipeline.main should prime the worker env before import-heavy work."""

    pipeline_path = tmp_path / "trajectory_xgb.yaml"
    pipeline_path.write_text(
        "\n".join(
            [
                "schema_version: v1",
                "title: Temp Trajectory XGBoost",
                "pipeline_id: temp_trajectory_xgb_v1",
                "dataset_id: helios_research_v1",
                "export_id: export_seed_v1",
                "default_label_view_id: r_realizable_scam_v1",
                "split_id: pool_split_seed42_v1",
                "nodes:",
                "  - id: buy_stage",
                "    kind: prediction_stage",
                "    feature_frame_id: behavior_trajectory_t15_v1",
                "    model_id: xgb_buy_v1",
                "    output_heads:",
                "      - head_id: buy_binary",
                "        task_id: buy_binary",
                "        output_kind: binary_score",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    observed: dict[str, object] = {}

    def fake_run(
        command: list[str],
        *,
        capture_output: bool,
        text: bool,
        env: dict[str, str],
        check: bool,
    ) -> subprocess.CompletedProcess[str]:
        observed["command"] = command
        observed["capture_output"] = capture_output
        observed["text"] = text
        observed["env"] = env
        observed["check"] = check
        return subprocess.CompletedProcess(
            command,
            0,
            stdout="Executed pipeline temp as run temp_run. Metrics: temp.json\n",
            stderr="",
        )

    monkeypatch.delenv(run_pipeline._WORKER_MODE_ENV, raising=False)
    monkeypatch.setattr(run_pipeline.subprocess, "run", fake_run)

    result = run_pipeline.main(
        [
            "--pipeline-spec",
            str(pipeline_path),
            "--ml-lab-root",
            str(tmp_path),
        ]
    )

    assert result == 0
    assert observed["capture_output"] is True
    assert observed["text"] is True
    assert observed["check"] is False
    env = observed["env"]
    assert isinstance(env, dict)
    assert env[run_pipeline._WORKER_MODE_ENV] == "1"
    assert env[run_pipeline._FAISS_IMPORT_FIRST_ENV] == "0"
    assert "Executed pipeline temp as run temp_run." in capsys.readouterr().out
