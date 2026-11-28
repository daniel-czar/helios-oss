---
id: cafefb74ec1cad32
alias: slab water tag subway skull october
kind: runbook
title: "Phase 1 Observability Stack Runbook"
created: 2026-04-14
updated: '2026-11-28'
doc_status: draft
links:
  - rel: see_also
    id: 8512427664be4b3c
    note: "Render tiny-live deployment plan"
---

# Phase 1 observability stack

Use this runbook to verify and operate the phase-1 Prometheus/Grafana
observability stack for Helios, including the lightweight `helios-dashboard`
companion surface. The documented local smoke path is observability-only by
design: `deploy/docker-compose.yml` starts only Prometheus and Grafana, never
Postgres, Alembic migrations or Helios app services.

> **In this distribution:** `deploy/` is not included. This runbook records how the private deployment ran the stack; only the `pytest` HTTP-server checks can run from this checkout.

## Scope

| Surface | Covered as |
| :-- | :-- |
| `helios-prometheus`, `helios-grafana` | safe local smoke via `deploy/docker-compose.yml` |
| `helios-dashboard` | standalone validation |
| `helios-pipeline`, `helios-prediction`, `helios-trading`, `helios-prometheus`, `helios-grafana`, `helios-dashboard` | Render private-service deployment shape |
| Broader local runtime stack | explicit opt-in via `deploy/docker-compose.helios-stack.yml` with profile `helios-stack` |

Out of scope: final alert threshold tuning, rich notification routing, and
full platform-metrics integration outside the Prometheus app-metrics surface.

## Command boundary

The default compose file is the safe path.
`docker compose -f deploy/docker-compose.yml up -d` starts only
`helios-prometheus` and `helios-grafana`. The file contains no `postgres`,
`migrations`, `helios-pipeline`, `helios-prediction` or `helios-trading`
services, no `DATABASE_URL` wiring, no optional `../.env` loading and no app
credential loading path.

Local Helios services need the broader stack. Starting it is an explicit
opt-in exercise, outside this runbook's low-risk path and the safe default
observability smoke:
`docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.helios-stack.yml --profile helios-stack ...`

## Preconditions

Access:

- repo access;
- Docker for the local smoke;
- Render access if you are validating the remote deployment;
- Grafana admin credentials for the target environment;
- dashboard Basic auth credentials for the target environment, if you are
  validating `helios-dashboard`.

The safe local smoke path needs no app credentials and no `DATABASE_URL`.

Configuration and feature flags:

- `METRICS_ENABLED=true` for normal live scraping and for Prometheus/Grafana
  validation with live series.
- `METRICS_ENABLED=false` is a deliberate observability-disable mode: live
  service `/metrics` routes stay bound and return `# metrics disabled\n`,
  while metric factories and backfill metric writes become no-op. When you
  intentionally validate disabled mode, expect targets to stay
  HTTP-reachable while live business metrics disappear.
- `METRICS_HTTP_HOST=0.0.0.0`.
- Per-service metrics ports resolve to `9000` / `9001` / `9002` or
  equivalent overrides. Use service-specific port overrides if multiple
  Helios runtimes share one host.

Change control and backups:

- No special window is required for the observability-only local smoke.
- Use a supervised window if you touch the Render deployment, and log the
  validation window in the normal ops channel.
- No stateful business-data migration is involved. Prometheus TSDB
  persistence is disposable for local smoke.

Baseline:

- Confirm that the three Helios metrics endpoints or their tests are
  reachable.
- Confirm that Grafana provisioning files are present under
  `deploy/observability/grafana/`.

Abort if:

- `/health` returns `503` after service startup should already have
  completed;
- Prometheus config or Grafana provisioning fails to parse;
- alert rule provisioning errors appear in Grafana logs.

## Preparation

1. Confirm that the private deployment inventory defines three Helios private
   services, `helios-prometheus`, `helios-grafana` and `helios-dashboard`.
2. Confirm that the repo contains:
   - `deploy/observability/prometheus/prometheus.yml.tmpl`
   - `deploy/observability/prometheus/render-prometheus-config.sh`
   - `deploy/observability/grafana/dashboards/helios-overview.json`
   - `deploy/observability/grafana/dashboards/helios-service-activity.json`
   - `deploy/observability/grafana/provisioning/alerting/*.yml`
   - `deploy/observability/dashboard/Cargo.toml`
   - `deploy/observability/dashboard/src/main.rs`
   - `deploy/observability/dashboard/static/index.html`
3. Optional dry run:
   - run `docker compose -f deploy/docker-compose.yml config`;
   - run `docker compose -f deploy/docker-compose.yml config --services` and
     confirm that only `helios-prometheus` and `helios-grafana` appear;
   - parse the dashboard JSON and alerting YAML before building containers.

## Procedure

1. **Check the health routes.** Validate the three service health routes
   with targeted tests or a running service. Before setup, `/health` returns
   `503` and `reason=metrics_http_server_not_initialized`; after setup, it
   returns `200` with `service`, `metrics_enabled` and `metrics_port`. The
   check is minimal by design and does not prove DB or RPC readiness.
   `metrics_enabled=false` in this payload means the metrics server is alive
   but business metric registration/exposition is intentionally disabled.

2. **Build the observability artifacts locally.** Both
   `docker compose -f deploy/docker-compose.yml build helios-prometheus helios-grafana`
   and `docker build -f deploy/observability/dashboard/Dockerfile .` should
   complete successfully. The compose build validates the safe local Prometheus/Grafana
   smoke path. The standalone Docker build validates the repo-root packaging
   for `helios-dashboard`, which is intentionally not part of the default
   compose stack.

3. **Start the safe local stack** with
   `docker compose -f deploy/docker-compose.yml up -d`. Prometheus becomes
   ready on `http://localhost:9090/-/ready` and Grafana becomes healthy on
   `http://localhost:3000/api/health`. If Helios app services are not
   available locally, Prometheus target data may stay empty or down; that is
   acceptable for provisioning validation.

4. **Verify the Grafana datasource, dashboards and alert rules:**
   - datasource `uid=helios-prometheus` exists without manual UI edits;
   - dashboards `helios-overview` and `helios-service-activity` appear;
   - alert rules `Helios scrape target down` and
     `Helios RPC pipeline stalled` are provisioned;
   - one placeholder/default receiver exists, with no complex routing tree.
     The placeholder receiver is not a production notification strategy.

5. **Verify the dashboard's auth and readiness contract:**
   - `/api/health` returns `200` without auth;
   - `/` returns `401` without auth;
   - authenticated `/` returns the HTML dashboard;
   - with a reachable Prometheus target, the cards populate and degraded
     states stay visible rather than breaking page load.

   Local smoke can point `PROMETHEUS_URL` at a local Prometheus. The deployed
   Render service should prefer `PROMETHEUS_HOSTPORT` from the private
   `helios-prometheus` service.

6. **Optional: collect target data.** Beyond provisioning validation, use
   Render or opt into the separate local Helios runtime stack. This step is
   outside the safe default smoke path. The local command is
   `docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.helios-stack.yml --profile helios-stack up -d postgres migrations helios-pipeline helios-prediction helios-trading`;
   the opt-in stack hard-pins a local Postgres `DATABASE_URL`. Expect:
   - `Targets Up` reaches `3`;
   - `Target Availability` shows the three Helios jobs;
   - pipeline panels show cycle and/or snapshot movement;
   - prediction and trading panels render queries without datasource repair.

7. **Clean up.** `docker compose -f deploy/docker-compose.yml down` removes
   the local observability containers cleanly. Keep volumes only if you
   explicitly want to inspect the local Prometheus TSDB.

## Verify

Smoke tests:

- `pytest -q tests/trading/test_http_server.py tests/prediction/test_prediction_http_server.py tests/orchestrator/test_orchestrator_http_server.py`
- `docker compose -f deploy/docker-compose.yml config`
- `docker compose -f deploy/docker-compose.yml config --services`
- `docker compose -f deploy/docker-compose.yml build helios-prometheus helios-grafana`
- `docker build -f deploy/observability/dashboard/Dockerfile .`

Safety checks: the default compose config lists only `helios-prometheus` and
`helios-grafana`, and contains no `DATABASE_URL`, `env_file`, `postgres`,
`migrations` or Helios app services.

Metrics:

- `up{job=~"helios-(pipeline|prediction|trading)"}`: `3` healthy targets
  when all services are running.
- `helios_rpc_cycle_duration_seconds_count`: increments when the pipeline is
  making progress.
- `helios_prediction_frontier_predictions_total` and
  `helios_trading_buys_executed_total`: render cleanly in Grafana even if
  current values are zero.
- Disabled mode: with `METRICS_ENABLED=false`, `/metrics` should return
  exactly `# metrics disabled\n`. Prometheus target reachability may stay
  green, but live Helios series should not be emitted.

Logs:

- Grafana logs show provisioning without datasource, dashboard or alerting
  errors.
- Prometheus loads the rendered config without template-substitution
  failures.
- `helios-dashboard` logs its startup port and Prometheus target without
  leaking credentials.

Data checks, if relevant: the Grafana API search shows both dashboard UIDs,
and the Grafana alerting API shows the two phase-1 rules.

## Rollback

Roll back when:

- dashboard JSON or alert provisioning repeatedly fails to load;
- `/health` semantics break existing startup expectations;
- Prometheus or Grafana changes block the existing deployment path.

Steps, mirroring the procedure:

1. Revert the Track C asset changes and redeploy the previous
   Grafana/Prometheus images.
2. Revert the `/health` route changes if a downstream dependency assumed an
   unconditional `200`.
3. Remove the new runbook/docs references if the observability rollout is
   paused.

After rollback, verify that:

- Grafana returns to the previous dashboard/alert baseline;
- the Helios services still expose `/metrics` in enabled mode, or the
  explicit disabled exposition contract when `METRICS_ENABLED=false`;
- targeted HTTP-server tests pass on the fallback revision.

Record whether the blocker was provisioning format, query correctness or
startup semantics.

## Troubleshooting

| Symptom | Likely cause | Action |
| :-- | :-- | :-- |
| Prometheus container exits immediately | Missing `HELIOS_*_DISCOVERY_HOST` env vars or template-render failure | Inspect `render-prometheus-config.sh` logs and env wiring. |
| Grafana starts but dashboards are missing | Dashboard JSON failed to parse, or wrong provisioning path | Inspect Grafana logs and confirm the files landed under `/var/lib/grafana/dashboards/helios/`. |
| Alert rules do not appear | Provisioning schema rejected | Inspect Grafana startup logs for alerting parser errors. |
| `helios-dashboard` `/api/health` returns `401` | Auth middleware is wrapping the readiness route | Split the public health route from the protected operator router. |
| `helios-dashboard` loads but all cards stay stale | Wrong `PROMETHEUS_HOSTPORT`, or Prometheus is unreachable | Inspect dashboard proxy logs and verify the private-service hostport wiring. |
| `/health` stays `503` in a running service | The metrics HTTP server setup path did not inject its AppState/config | Inspect service startup logs around `setup_http_server`. |
| `Targets Up` never reaches `3` | Target discovery or service bind issue | Inspect Prometheus targets and confirm the three service ports are listening on the expected hostnames. |

## Dashboards and alerts

- Dashboards: `Helios Dashboard`, `Helios Overview`, `Helios Service Activity`.
- Alerts: `Helios scrape target down`, `Helios RPC pipeline stalled`.
- Receiver: one placeholder/default Grafana receiver only. Do not add
  routing-tree complexity in phase 1. Replace the receiver with a real notification
  integration before relying on alerts for operator paging.

## Open items

These follow-ups were recorded for after phase 1:

- Extend panels only after phase-1 metrics prove stable in live use.
- Decide whether to add a truly reliable third alert after real operating
  experience.
- Decide whether to surface Render platform metrics as a second Grafana
  datasource later.

## References

- Spec: not distributed
- Implementation plan: not distributed
- Related runbook: @doc[8512427664be4b3c]
- KB article: @doc[85cc54d2832a496a]
