---
id: e08668c62ddb1bd5
alias: "they crew cover forum random tunnel"
kind: runbook
title: "Model Observatory Local Runbook"
created: 2026-04-23
updated: 2026-04-23
status: ready
summary: "Short local startup and smoke workflow for the Model Observatory FastAPI and vanilla JS viewer."
---

# Runbook - Model Observatory Local Startup

## 0. Overview

**Summary:**
Use this runbook to start and smoke-test the local Model Observatory viewer. The Observatory is a local read-only FastAPI and static JS tool over `dev/ml_lab` run artifacts; it does not connect to production services or the live database.

**Scope:**
- Local machine only
- Project root: `<repo-root>`
- FastAPI app: `deploy.observability.observatory.app:app`
- Browser UI: `http://127.0.0.1:8710/`

**Prerequisites:**
- Use the existing repo virtualenv at `.venv`.
- Run commands from the repo root.
- ML lab artifacts should exist under `dev/ml_lab/runs/` if you want non-empty run discovery.

**Non-goals:**
- Production deployment
- Render deployment
- Live database or trading-service checks
- Model training or artifact generation

## 1. Start

From repo root:

```bash
.venv/bin/python -m uvicorn deploy.observability.observatory.app:app --host 127.0.0.1 --port 8710
```

Expected:

- Uvicorn starts without import errors.
- The app binds to `127.0.0.1:8710`.
- Startup loads the local run index from ML lab artifacts.

Open the browser UI:

```text
http://127.0.0.1:8710/
```

## 2. Smoke Checks

Health:

```bash
curl http://127.0.0.1:8710/api/health
```

Expected shape:

```json
{"status":"ok","runs_loaded":112}
```

The exact `runs_loaded` value depends on local artifacts.

Run list:

```bash
curl http://127.0.0.1:8710/api/runs
```

Expected:

- HTTP 200
- JSON array of discovered runs
- Empty array or low count means local artifacts are missing or sparse, not that production is unhealthy

UI smoke:

- Select a run from the model selector.
- Check Scorecard and Compare render without console-breaking errors.
- Check Pool Drill-Down paginates and sorts.
- Check PnL Estimator updates when inputs change.

## 3. Alternate Entry Point

The app also has a module entrypoint:

```bash
.venv/bin/python -m deploy.observability.observatory.app
```

This uses the default Observatory port `8710`.

To override the port:

```bash
OBSERVATORY_PORT=8711 .venv/bin/python -m deploy.observability.observatory.app
```

Then open:

```text
http://127.0.0.1:8711/
```

## 4. Stop

Press `Ctrl-C` in the terminal running Uvicorn.

No cleanup is required. The Observatory is read-only over ML lab artifacts.

## 5. Troubleshooting

**Symptom:** `Error loading ASGI app. Could not import module "app"`
**Cause:** The short `uvicorn app:app` form was run from the wrong directory or without the right import path.
**Remedy:** Run the fully qualified command from repo root:

```bash
.venv/bin/python -m uvicorn deploy.observability.observatory.app:app --host 127.0.0.1 --port 8710
```

**Symptom:** Port `8710` is already in use.
**Cause:** Another Observatory or local service process is bound to the port.
**Remedy:** Use a different port:

```bash
.venv/bin/python -m uvicorn deploy.observability.observatory.app:app --host 127.0.0.1 --port 8711
```

**Symptom:** UI loads, but there are no runs.
**Cause:** Local `dev/ml_lab/runs/` artifacts are absent or the app was started from the wrong checkout.
**Remedy:** Confirm you are in the intended repo and that local run artifacts exist:

```bash
find dev/ml_lab/runs -maxdepth 1 -type d
```

**Symptom:** Pool Drill-Down or threshold economics shows no data for a run.
**Cause:** Older or incompatible runs may not have the relevant prediction, decision, label, or feature-frame artifacts.
**Remedy:** Try a newer run. Missing derived data should render as no-data UI, not as a fatal app failure.

## 6. References

- FastAPI app: `deploy/observability/observatory/app.py`
- Data access: `deploy/observability/observatory/data_access.py`
- Static frontend: `deploy/observability/observatory/static/`
- Implementation retrospective: private evidence withheld
- Archived spec/tracker:
  private observatory evidence (withheld)
