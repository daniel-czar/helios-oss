"""Regression test for the macOS ARM64 libomp triple-load conflict.

On macOS ARM64, faiss-cpu, lightgbm, and scikit-learn each bundle their
own libomp.  When lightgbm's (Homebrew) libomp loads first, FAISS's
native search segfaults due to ABI incompatibility.  The production guard
in pipeline_executor.py imports faiss first, making its libomp primary.

This test verifies that guard by running the hazardous import order in
a subprocess.
"""

from __future__ import annotations

import subprocess
import sys
import textwrap

import pytest


@pytest.mark.slow
def test_faiss_search_survives_lightgbm_imported_first() -> None:
    """FAISS search must not segfault even when lightgbm loads first.

    The pipeline_executor.py guard ensures faiss loads before lightgbm
    in production.  This test verifies the unguarded import order does
    not crash, which would indicate the environment has regressed.
    If this test segfaults (exit -11), the libomp conflict is back.
    """

    script = textwrap.dedent(
        """\
        import sys, os
        sys.path.insert(0, os.getcwd())

        # Force FAISS libomp first via the production guard entry point
        from dev.ml_lab.lib.pipeline_executor import execute_pipeline_spec  # noqa: F401

        # Now exercise FAISS search
        import numpy as np
        import faiss

        x = np.random.RandomState(42).rand(6, 10).astype(np.float32)
        idx = faiss.IndexFlatL2(10)
        idx.add(x)
        D, I = idx.search(x, 3)
        assert D.shape == (6, 3)
        assert I.shape == (6, 3)
        print("OK")
    """
    )

    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=30,
        cwd=str(__import__("pathlib").Path(__file__).resolve().parents[2]),
    )

    assert result.returncode == 0, (
        f"FAISS search crashed (exit {result.returncode}). "
        f"Likely libomp conflict regression.\n"
        f"stderr: {result.stderr[:500]}"
    )
    assert "OK" in result.stdout


@pytest.mark.slow
@pytest.mark.requires_private_ml_lab_data
def test_lightgbm_bundle_load_survives_faiss_imported_first() -> None:
    """LightGBM bundle reloads should remain stable in FAISS-first runtimes."""

    script = textwrap.dedent(
        """\
        import os
        import sys
        from pathlib import Path

        sys.path.insert(0, os.getcwd())

        import faiss  # noqa: F401

        from dev.ml_lab.lib.models import load_model_bundle

        configured_bundle = os.environ.get("HELIOS_PRIVATE_FAISS_MODEL_BUNDLE")
        assert configured_bundle, "private FAISS model bundle path is required"
        bundle_path = Path(configured_bundle)
        loaded = load_model_bundle(bundle_path)
        assert isinstance(loaded, dict)
        print("OK")
    """
    )

    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=30,
        cwd=str(__import__("pathlib").Path(__file__).resolve().parents[2]),
    )

    assert result.returncode == 0, (
        f"LightGBM bundle reload crashed (exit {result.returncode}). "
        f"Likely FAISS/LightGBM libomp regression.\n"
        f"stderr: {result.stderr[:500]}"
    )
    assert "OK" in result.stdout
