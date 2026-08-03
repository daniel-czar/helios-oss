"""Compatibility re-exports for the runtime companion helpers.

The canonical runtime helper module is now `runtime_companion.py`. This shim
stays in place so historical tests, docs, and narrow tooling can keep importing
the legacy path while the repo truth migrates to the honest companion naming.
"""

from __future__ import annotations

from .runtime_companion import (
    BinaryThresholdConformalClassifier,
    BinaryThresholdGateClassifier,
    RuntimeCompanionError,
    build_runtime_prediction_set_classifier,
)

RuntimeConformalError = RuntimeCompanionError

__all__ = [
    "BinaryThresholdConformalClassifier",
    "BinaryThresholdGateClassifier",
    "RuntimeCompanionError",
    "RuntimeConformalError",
    "build_runtime_prediction_set_classifier",
]
