# tests/ml_lab/conftest.py
"""ML-lab test configuration.

IMPORTANT: The faiss import below MUST remain at the top of this file.
FAISS and LightGBM both bundle their own libomp (OpenMP) on macOS ARM64.
If LightGBM's libomp loads first, FAISS's native search crashes with a
segfault due to ABI incompatibility between the three libomp copies
(Homebrew, sklearn-bundled, faiss-bundled). Importing faiss first ensures
its libomp initializes the OpenMP runtime, which is compatible with
subsequent FAISS native calls.

Background: FAISS and LightGBM both bundle libomp; importing LightGBM first
can bind an incompatible runtime and segfault when FAISS loads afterwards.
"""

try:
    import faiss  # noqa: F401 — force FAISS libomp to load before LightGBM
except (ImportError, OSError):
    pass

from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]

# The private ml_lab data layer counts as present only when ALL sentinel paths
# exist. The sanitized OSS export withholds these surfaces, so tests marked
# requires_private_ml_lab_data skip there while running unchanged in the
# private repo.
_PRIVATE_ML_LAB_DATA_SENTINELS = (
    _REPO_ROOT / "dev/ml_lab/datasets/helios_research_v1",
    _REPO_ROOT / "dev/ml_lab/artifacts",
    _REPO_ROOT / "dev/ml_lab/catalog/dataset_pulls.yaml",
)


def _private_ml_lab_data_present() -> bool:
    """Return True iff every private ml_lab data-layer sentinel path exists."""
    return all(path.exists() for path in _PRIVATE_ML_LAB_DATA_SENTINELS)


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    """Skip requires_private_ml_lab_data tests when the data layer is absent."""
    if _private_ml_lab_data_present():
        return
    skip_missing_data = pytest.mark.skip(
        reason="requires the private ml_lab data layer (withheld in this distribution)"
    )
    for item in items:
        if item.get_closest_marker("requires_private_ml_lab_data") is not None:
            item.add_marker(skip_missing_data)
