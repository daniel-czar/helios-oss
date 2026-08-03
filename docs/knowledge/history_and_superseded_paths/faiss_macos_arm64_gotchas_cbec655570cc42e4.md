---
id: cbec655570cc42e4
kind: kb
title: "FAISS on macOS ARM64 — libomp Gotcha Guide (historical)"
created: 2026-04-27
updated: 2026-05-04
domain: technical
subsystem: history_and_superseded_paths
doc_role: reference
canon_status: historical
doc_status: final
summary: "Triple-libomp segfault patterns when faiss-cpu, lightgbm, and scikit-learn each ship their own libomp on macOS ARM64. Historical because the runtime no longer uses FAISS."
tags: [history, faiss, libomp, macos, arm64, segfault]
projects: [project_helios]
---

# FAISS on macOS ARM64 — libomp Gotcha Guide

## TL;DR

`faiss-cpu`, `lightgbm`, and `scikit-learn` each ship their **own** copy of `libomp` (OpenMP runtime). On macOS ARM64, only the first one loaded wins, and the others get an ABI-incompatible runtime. This causes **two distinct crashes**:

1. **FAISS native search segfaults** if LightGBM imported first.
2. **LightGBM `joblib.load` segfaults** if FAISS was imported first (even after rule 1 is satisfied).

Both have guards already in this repo. If you hit a segfault touching FAISS or LightGBM on a Mac, this is almost certainly the cause. `KMP_DUPLICATE_LIB_OK=TRUE` does **not** help — the conflict is at the ABI level, not duplicate detection.

---

## The Two Failure Modes

### Mode A — FAISS search crashes (`exit -11` / SIGSEGV)

**Trigger:** Any code path that imports `lightgbm` (directly or transitively via sklearn → models.py → lightgbm) **before** importing `faiss`, then calls `faiss.Index*.search(...)`.

**Symptom:** Hard segfault inside `swigfaiss.search`, no Python traceback. With `PYTHONFAULTHANDLER=1` you'll see the crash at the `index.search` call site.

**Fix:** `import faiss` first, before anything that pulls in LightGBM or sklearn.

### Mode B — LightGBM deserialization crashes

**Trigger:** `joblib.load(...)` (or any unpickle path) on a `LGBMClassifier`/`LGBMRegressor` artifact, when `faiss` is already in `sys.modules`. Crash is inside `lightgbm.basic.__setstate__`.

**Symptom:** Segfault during model load, after import-order Mode A guard already satisfied.

**Fix:** Set `OMP_NUM_THREADS=1` (only on darwin/arm64 with FAISS already imported) before the `joblib.load` call. Use the helper `helios.utils.native_runtime.guard_lightgbm_deserialization_after_faiss()`.

---

## Rules of Thumb

- **Producing or consuming FAISS indices in the same process as LightGBM?** Import `faiss` first. Period.
- **Loading a pickled LightGBM model in a process that has already touched FAISS?** Call `guard_lightgbm_deserialization_after_faiss()` first.
- **Touching neither?** No action needed — the guards are no-ops on Linux/CI and on Macs that don't trip the conditions.
- **Production trading hot path doesn't use FAISS today** — these gotchas live in `dev/ml_lab/` and the prediction model loader. Don't rip out the guards just because prod doesn't currently exercise them.
- **Don't reach for `KMP_DUPLICATE_LIB_OK`.** It does nothing for this class of crash.

---

## Existing Guards in This Repo

| File | What it guards | When it fires |
|------|----------------|---------------|
| `helios/utils/native_runtime.py` | `guard_lightgbm_deserialization_after_faiss()` — sets `OMP_NUM_THREADS=1` if darwin/arm64 + faiss already imported. Has the full git-ref history in its docstring. | Mode B |
| `helios/prediction/model_loader.py` | Lazy-loads FAISS; calls the deserialization guard before `joblib.load`. | Modes A + B |
| `dev/ml_lab/lib/pipeline_executor.py` | Top-of-file `import faiss` before any LightGBM-heavy chain. | Mode A |
| `dev/ml_lab/scripts/run_pipeline.py` | Isolates the FAISS-first bootstrap to actual pipeline runs. | Mode A |
| `tests/ml_lab/conftest.py` | Forces `import faiss` at test collection time. | Mode A (test harness) |
| `tests/ml_lab/test_faiss_omp_guard.py` | Subprocess regression test — fails on `exit -11` if the libomp conflict returns. | Detects regressions |

---

## Diagnosing a Regression

If a Mac dev hits a fresh segfault around FAISS or LightGBM:

1. **Confirm platform.** `python -c "import platform; print(platform.system(), platform.machine())"` — if not `Darwin arm64`, this guide doesn't apply.
2. **Run with faulthandler.** `PYTHONFAULTHANDLER=1 python -m <entry>` — confirm crash is in `swigfaiss.search` (Mode A) or `lightgbm.basic.__setstate__` (Mode B).
3. **Enumerate loaded libomps.** While the process is alive (or use a small repro): `vmmap <pid> | grep -i libomp`. Three distinct libomp paths = the classic conflict.
4. **Run the regression test.**
   ```bash
   pytest tests/ml_lab/test_faiss_omp_guard.py -v
   ```
   If this fails on macOS ARM64, the guard has been removed or bypassed somewhere upstream of it.
5. **Find the offender.** Look for any module that imports `lightgbm` (directly or via `sklearn`) before any guard fires. Common culprit: a new top-level import in `dev/ml_lab/lib/models.py` or `helios/prediction/`.

---

## Minimal Reproducer

```python
# Crashes on macOS ARM64
import lightgbm     # loads Homebrew libomp first
import numpy as np
import faiss        # loads its own libomp second
x = np.random.rand(5, 3).astype(np.float32)
idx = faiss.IndexFlatL2(3); idx.add(x)
idx.search(x, 2)    # SEGFAULT
```

Swap the first two imports → passes.

For Mode B, see `helios/utils/native_runtime.py` and the `tests/prediction/test_model_loader.py` deserialization tests for a working example.

---

## Structural Fix (Conda-forge)

If the import-order discipline becomes too brittle, the structural fix is to install both packages from **conda-forge**, which uses a single shared `libomp`:

```bash
conda install -c conda-forge faiss-cpu lightgbm
```

This eliminates the triple-load entirely. We have not migrated because the current guards are stable and the project's primary install path is pip + venv. If we do migrate, the guards become no-ops but can stay in place defensively.

---

## References

- Runtime guard: `helios/utils/native_runtime.py`
- Regression coverage: `tests/utils/test_native_runtime.py`
