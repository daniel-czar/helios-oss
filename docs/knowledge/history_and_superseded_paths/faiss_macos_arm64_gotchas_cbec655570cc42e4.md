---
id: cbec655570cc42e4
kind: kb
title: "FAISS on macOS ARM64 — libomp Gotcha Guide (historical)"
created: 2026-04-27
updated: 2026-11-28
domain: technical
subsystem: history_and_superseded_paths
doc_role: reference
canon_status: historical
doc_status: final
summary: "Triple-libomp segfault patterns when faiss-cpu, lightgbm, and scikit-learn each ship their own libomp on macOS ARM64. Historical because the runtime no longer uses FAISS."
tags: [history, faiss, libomp, macos, arm64, segfault]
projects: [project_helios]
---

# FAISS on macOS ARM64: the libomp conflict

`faiss-cpu`, `lightgbm` and `scikit-learn` each ship their **own** copy of
`libomp`, the OpenMP runtime. On macOS ARM64 only the first one loaded wins,
and the others get an ABI-incompatible runtime. This causes two distinct
segfaults, both guarded in this repo. A segfault that touches FAISS or
LightGBM on a Mac almost certainly has this cause.

The page is historical because the production trading hot path does not use
FAISS. The conflict still applies in `dev/ml_lab/` and in the prediction model
loader, so do not remove the guards because production does not exercise
them. On Linux/CI, and on Macs that do not meet the conditions, the guards are
no-ops.

`KMP_DUPLICATE_LIB_OK=TRUE` does **not** help: the conflict is at the ABI
level, not in duplicate detection.

## The two failure modes

### Mode A: FAISS search crashes (`exit -11` / SIGSEGV)

- **Trigger:** a code path imports `lightgbm` (directly or transitively via
  sklearn → models.py → lightgbm) **before** `faiss`, then calls
  `faiss.Index*.search(...)`.
- **Symptom:** a hard segfault inside `swigfaiss.search` with no Python
  traceback. With `PYTHONFAULTHANDLER=1` the crash shows at the `index.search`
  call site.
- **Fix:** `import faiss` first, before anything that pulls in LightGBM or
  sklearn. This applies to any process that produces or consumes FAISS
  indices alongside LightGBM.

### Mode B: LightGBM deserialization crashes

- **Trigger:** `joblib.load(...)`, or any unpickle path, on an
  `LGBMClassifier`/`LGBMRegressor` artifact while `faiss` is already in
  `sys.modules`.
- **Symptom:** a segfault inside `lightgbm.basic.__setstate__` during model
  load, even when the Mode A import order is satisfied.
- **Fix:** call
  `helios.utils.native_runtime.guard_lightgbm_deserialization_after_faiss()`
  before `joblib.load`. It sets `OMP_NUM_THREADS=1`, only on darwin/arm64 with
  FAISS already imported and only when `OMP_NUM_THREADS` is not already set.

## Guards in this repo

| File | What it guards | Mode |
|------|----------------|------|
| `helios/utils/native_runtime.py` | `guard_lightgbm_deserialization_after_faiss()` sets `OMP_NUM_THREADS=1` if darwin/arm64 and faiss is already imported. Its docstring records how the guard evolved. | Mode B |
| `helios/prediction/model_loader.py` | Lazy-loads FAISS; calls the deserialization guard before `joblib.load`. | Modes A + B |
| `dev/ml_lab/lib/pipeline_executor.py` | Top-of-file `import faiss` before any LightGBM-heavy chain. | Mode A |
| `dev/ml_lab/scripts/run_pipeline.py` | Isolates the FAISS-first bootstrap to actual pipeline runs. | Mode A |
| `tests/ml_lab/conftest.py` | Forces `import faiss` at test collection time. | Mode A (test harness) |
| `tests/ml_lab/test_faiss_omp_guard.py` | Subprocess regression test; fails on `exit -11` if the libomp conflict returns. | Detects regressions |

## Diagnosing a regression

If a Mac developer hits a fresh segfault around FAISS or LightGBM:

1. **Confirm the platform.**
   `python -c "import platform; print(platform.system(), platform.machine())"`.
   If it is not `Darwin arm64`, this page does not apply.
2. **Run with faulthandler.** `PYTHONFAULTHANDLER=1 python -m <entry>`.
   Confirm that the crash is in `swigfaiss.search` (Mode A) or
   `lightgbm.basic.__setstate__` (Mode B).
3. **List the loaded libomps.** While the process is alive, or with a small
   repro: `vmmap <pid> | grep -i libomp`. Three distinct libomp paths mean the
   classic conflict.
4. **Run the regression test.**
   ```bash
   pytest tests/ml_lab/test_faiss_omp_guard.py -v
   ```
   If it fails on macOS ARM64, the guard has been removed or bypassed
   somewhere upstream of it.
5. **Find the offender.** Look for any module that imports `lightgbm`
   (directly or via `sklearn`) before a guard fires. A common culprit is a new
   top-level import in `dev/ml_lab/lib/models.py` or `helios/prediction/`.

## Minimal reproducer

```python
# Crashes on macOS ARM64
import lightgbm     # loads Homebrew libomp first
import numpy as np
import faiss        # loads its own libomp second
x = np.random.rand(5, 3).astype(np.float32)
idx = faiss.IndexFlatL2(3); idx.add(x)
idx.search(x, 2)    # SEGFAULT
```

Swap the first two imports and it passes. For Mode B, see
`helios/utils/native_runtime.py` and the deserialization tests in
`tests/prediction/test_model_loader.py`.

## Alternative not taken: conda-forge

Installing both packages from **conda-forge**, which uses a single shared
`libomp`, removes the triple load entirely:

```bash
conda install -c conda-forge faiss-cpu lightgbm
```

The project did not migrate, because the guards are stable and the primary
install path is pip + venv. It remains the structural fix if import-order discipline
becomes too brittle. After such a migration the guards become no-ops and can
stay in place defensively.

## References

- Runtime guard: `helios/utils/native_runtime.py`
- Regression coverage: `tests/prediction/test_model_loader.py` (the
  LightGBM guard in `native_runtime`) and `tests/ml_lab/test_faiss_omp_guard.py`
  (the FAISS-first import order in `pipeline_executor.py`).
