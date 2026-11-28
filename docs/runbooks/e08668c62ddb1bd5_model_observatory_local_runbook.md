---
id: e08668c62ddb1bd5
alias: "they crew cover forum random tunnel"
kind: runbook
title: "Model Observatory Local Runbook"
created: 2026-04-23
updated: '2026-11-28'
doc_status: final
summary: "Short local startup and smoke workflow for the Model Observatory FastAPI and vanilla JS viewer."
---

# Model Observatory local startup

This runbook starts and smoke-tests the local Model Observatory viewer. The
Observatory is a local, read-only FastAPI and static JS tool over
`dev/ml_lab` run artifacts; it does not connect to production services or
the live database.

> **In this distribution:** `deploy/` is not included, so the Model Observatory cannot start from this checkout as written.

## Scope

| Item | Value |
| :-- | :-- |
| Machine | local only |
| Project root | `<repo-root>` |
| FastAPI app | `deploy.observability.observatory.app:app` |
| Browser UI | `http://127.0.0.1:8710/` |

Out of scope: production deployment, Render deployment, live database or
trading-service checks, and model training or artifact generation.

## Preconditions

- The existing repo virtualenv at `.venv`.
- Commands run from the repo root.
- ML lab artifacts under `dev/ml_lab/runs/`, if you want non-empty run
  discovery.

## Start

From the repo root:

```bash
.venv/bin/python -m uvicorn deploy.observability.observatory.app:app --host 127.0.0.1 --port 8710
```

Uvicorn starts without import errors, the app binds to `127.0.0.1:8710`, and
startup loads the local run index from ML lab artifacts.

Open the browser UI:

```text
http://127.0.0.1:8710/
```

### Alternate entry point

The app also has a module entry point, which uses the default Observatory
port `8710`:

```bash
.venv/bin/python -m deploy.observability.observatory.app
```

To override the port:

```bash
OBSERVATORY_PORT=8711 .venv/bin/python -m deploy.observability.observatory.app
```

Then open:

```text
http://127.0.0.1:8711/
```

## Smoke checks

Check health:

```bash
curl http://127.0.0.1:8710/api/health
```

The response has this shape; the exact `runs_loaded` value depends on local
artifacts:

```json
{"status":"ok","runs_loaded":112}
```

List the runs:

```bash
curl http://127.0.0.1:8710/api/runs
```

Expect HTTP 200 and a JSON array of discovered runs. An empty array or a low
count means local artifacts are missing or sparse, not that production is
unhealthy.

In the UI:

- Select a run from the model selector.
- Check that Scorecard and Compare render without console-breaking errors.
- Check that Pool Drill-Down paginates and sorts.
- Check that PnL Estimator updates when inputs change.

## Stop

Press `Ctrl-C` in the terminal running Uvicorn. No cleanup is required: the
Observatory only reads ML lab artifacts.

## Troubleshooting

**`Error loading ASGI app. Could not import module "app"`.** The short
`uvicorn app:app` form was run from the wrong directory or without the right
import path. Run the fully qualified command from the repo root, as shown in
[Start](#start).

**Port `8710` is already in use.** Another Observatory or local service
process is bound to the port. Use a different port:

```bash
.venv/bin/python -m uvicorn deploy.observability.observatory.app:app --host 127.0.0.1 --port 8711
```

**The UI loads, but there are no runs.** Local `dev/ml_lab/runs/` artifacts
are absent, or the app was started from the wrong checkout. Confirm that you
are in the intended repo and that local run artifacts exist:

```bash
find dev/ml_lab/runs -maxdepth 1 -type d
```

**Pool Drill-Down or threshold economics shows no data for a run.** Older or
incompatible runs may lack the relevant prediction, decision, label or
feature-frame artifacts. Try a newer run. Missing derived data should render
as a no-data view rather than as a fatal app failure.

## Code

- `deploy/observability/observatory/app.py` — FastAPI app
- `deploy/observability/observatory/data_access.py` — data access
- `deploy/observability/observatory/static/` — static frontend
- Implementation retrospective and archived spec/tracker: private
  observatory evidence, withheld
