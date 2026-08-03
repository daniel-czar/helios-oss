"""Helpers for native runtime conflicts on macOS ARM64.

The runtime first guarded FAISS/libomp load order, then stabilized LightGBM
fit-time execution, and finally narrowed that guard to paths that require it.
One later crash path remained: if FAISS had already been imported,
deserializing a LightGBM artifact via ``joblib.load`` could still die in
``lightgbm.basic.__setstate__``. This helper closes that deserialization gap.
"""

from __future__ import annotations

import os
import platform
import sys


def guard_lightgbm_deserialization_after_faiss() -> None:
    """Stabilize LightGBM joblib loads when FAISS is already imported.

    On macOS ARM64, the FAISS-first libomp guard keeps FAISS native search
    stable, but subsequent LightGBM deserialization can still crash in
    ``lightgbm.basic.__setstate__`` unless the OpenMP thread count is capped.
    Respect any explicit caller override by only setting the environment
    variable when it is absent.
    """

    if sys.platform != "darwin":
        return
    if platform.machine() != "arm64":
        return
    if "faiss" not in sys.modules:
        return
    # ``OMP_NUM_THREADS=1`` is the minimal reliable guard we found for the
    # FAISS-imported-first -> LightGBM-deserialization path on macOS ARM64.
    os.environ.setdefault("OMP_NUM_THREADS", "1")
