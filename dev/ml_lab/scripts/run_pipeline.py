#!/usr/bin/env python3
"""Run one validated ML lab pipeline through the generic Phase 4 executor."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path
from typing import Sequence

import yaml  # type: ignore[import-untyped]

from dev.ml_lab.lib.paths import ML_LAB_ROOT

_FAISS_IMPORT_FIRST_ENV = "HELIOS_ML_LAB_IMPORT_FAISS_FIRST"
_WORKER_MODE_ENV = "HELIOS_ML_LAB_RUN_PIPELINE_WORKER"
_FAISS_METHOD = "faiss_neighbor_features"


def build_argument_parser() -> argparse.ArgumentParser:
    """Create the pipeline-runner argument parser."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--pipeline-spec",
        type=Path,
        required=True,
        help="Path to the pipeline spec file to validate and execute.",
    )
    parser.add_argument(
        "--ml-lab-root",
        type=Path,
        default=ML_LAB_ROOT,
        help="Override the ML lab root for test or smoke-run scenarios.",
    )
    parser.add_argument(
        "--benchmark-name",
        action="append",
        default=[],
        help="Attach one stable benchmark name to this run. May be repeated.",
    )
    return parser


def _pipeline_requires_faiss_guard(pipeline_spec_path: Path) -> bool:
    """Return whether a pipeline declares FAISS runtime transforms."""

    payload = yaml.safe_load(pipeline_spec_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        return False
    raw_nodes = payload.get("nodes")
    if not isinstance(raw_nodes, list):
        return False
    for raw_node in raw_nodes:
        if not isinstance(raw_node, dict):
            continue
        if raw_node.get("kind") != "prediction_stage":
            continue
        raw_transforms = raw_node.get("relational_runtime_features")
        if not isinstance(raw_transforms, list):
            continue
        for raw_transform in raw_transforms:
            if not isinstance(raw_transform, dict):
                continue
            if raw_transform.get("method") == _FAISS_METHOD:
                return True
    return False


def _worker_environment(*, pipeline_spec_path: Path) -> dict[str, str]:
    """Return the worker-process environment for one pipeline execution."""

    environment = os.environ.copy()
    environment[_WORKER_MODE_ENV] = "1"
    environment[_FAISS_IMPORT_FIRST_ENV] = (
        "1" if _pipeline_requires_faiss_guard(pipeline_spec_path) else "0"
    )

    repo_root = Path(__file__).resolve().parents[3]
    existing_pythonpath = environment.get("PYTHONPATH")
    repo_root_text = str(repo_root)
    if existing_pythonpath:
        pythonpath_entries = existing_pythonpath.split(os.pathsep)
        if repo_root_text not in pythonpath_entries:
            environment["PYTHONPATH"] = (
                f"{repo_root_text}{os.pathsep}{existing_pythonpath}"
            )
    else:
        environment["PYTHONPATH"] = repo_root_text
    return environment


def _run_worker(argv: Sequence[str], *, pipeline_spec_path: Path) -> int:
    """Run the real executor in a fresh process with a primed native runtime."""

    command = [sys.executable, "-m", "dev.ml_lab.scripts.run_pipeline", *argv]
    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        env=_worker_environment(pipeline_spec_path=pipeline_spec_path),
        check=False,
    )
    if result.stdout:
        print(result.stdout, end="")
    if result.stderr:
        print(result.stderr, end="", file=sys.stderr)
    return int(result.returncode)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the Phase 4 pipeline executor CLI."""

    effective_argv = list(argv) if argv is not None else sys.argv[1:]
    parser = build_argument_parser()
    args = parser.parse_args(effective_argv)
    if os.environ.get(_WORKER_MODE_ENV) != "1":
        return _run_worker(
            [str(argument) for argument in effective_argv],
            pipeline_spec_path=args.pipeline_spec,
        )

    from dev.ml_lab.lib.models import (  # Local import to control native import order.
        ModelExecutionError,
        UnsupportedTrainingPolicyError,
    )
    from dev.ml_lab.lib.pipeline_executor import (
        PipelineExecutionError,
        execute_pipeline_spec,
    )
    from dev.ml_lab.lib.runtime_inputs import RuntimeInputResolutionError
    from dev.ml_lab.lib.specs.loaders import SpecLoaderError
    from dev.ml_lab.lib.specs.validation import SpecValidationError
    from dev.ml_lab.lib.stages.decision import DecisionStageExecutionError
    from dev.ml_lab.lib.stages.ensemble import EnsembleStageExecutionError
    from dev.ml_lab.lib.stages.evaluators import EvaluatorExecutionError
    from dev.ml_lab.lib.stages.prediction import PredictionStageExecutionError
    from dev.ml_lab.lib.tasks import TaskExecutionError

    spec_root = args.ml_lab_root / "specs"
    try:
        result = execute_pipeline_spec(
            args.pipeline_spec,
            spec_root=spec_root,
            benchmark_names=tuple(args.benchmark_name),
            ml_lab_root=args.ml_lab_root,
            repo_root=args.ml_lab_root.parent.parent,
        )
    except (
        DecisionStageExecutionError,
        EnsembleStageExecutionError,
        EvaluatorExecutionError,
        ModelExecutionError,
        PipelineExecutionError,
        PredictionStageExecutionError,
        RuntimeInputResolutionError,
        SpecLoaderError,
        SpecValidationError,
        TaskExecutionError,
        UnsupportedTrainingPolicyError,
    ) as exc:
        parser.error(str(exc))
        return 2

    print(
        "Executed pipeline "
        f"{result.run_manifest.pipeline_id} as run {result.run_id}. "
        f"Metrics: {result.metrics_path}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
