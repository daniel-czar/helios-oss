---
id: cafefb74ec1cad32
alias: slab water tag subway skull october
kind: runbook
title: "Phase 1 Observability Stack Runbook"
created: 2026-04-14
updated: 2026-04-28
status: draft
links:
  - rel: see_also
    id: 8512427664be4b3c
    note: "Render tiny-live deployment plan"
---

# Runbook – Phase 1 Observability Stack

## 0. Overview

**Summary (1-3 sentences):**  
Use this runbook to verify and operate the phase-1 Prometheus/Grafana observability stack for Helios, including the lightweight `helios-dashboard` companion surface. The documented local smoke path is still intentionally observability-only: `deploy/docker-compose.yml` starts only Prometheus and Grafana, never Postgres, Alembic migrations, or Helios app services.

**Scope:**  
`helios-prometheus` and `helios-grafana` for safe local smoke via `deploy/docker-compose.yml`; standalone validation for `helios-dashboard`; Render private-service deployment shape for `helios-pipeline`, `helios-prediction`, `helios-trading`, `helios-prometheus`, `helios-grafana`, and `helios-dashboard`; explicit opt-in broader local runtime stack via `deploy/docker-compose.helios-stack.yml` with profile `helios-stack`.

**Prerequisites:**  
- Access/roles required:
  - repo access
  - Docker for local smoke
  - no app credentials or `DATABASE_URL` required for the safe local smoke path
  - Render access if you are validating the remote deployment
- Dependencies/feature flags:
  - `METRICS_ENABLED=true` for normal live scraping
  - `METRICS_ENABLED=false` is a deliberate observability-disable mode: live service `/metrics` routes stay bound and return `# metrics disabled\n`, while metric factories and backfill metric writes become no-op
  - per-service metrics ports resolved to `9000` / `9001` / `9002` or equivalent overrides
  - Grafana admin credentials available for the target environment
  - dashboard Basic auth credentials available for the target environment if you are validating `helios-dashboard`
- Change controls/maintenance window:
  - no special window required for observability-only local smoke
  - broader local Helios runtime startup is outside this runbook's low-risk path and should be treated as an explicit opt-in exercise
  - use a supervised window if touching the Render deployment

**Non-goals (optional):**  
- final alert threshold tuning
- rich notification routing
- full platform-metrics integration outside the Prometheus app-metrics surface

---

## 1. Safety & Pre-checks

- Announce/notify:
  - log the validation window in the normal ops channel if you are touching Render
- Snapshot/backups ready?
  - no stateful business-data migration is involved in this runbook
  - Prometheus TSDB persistence is disposable for local smoke
- Safe default command boundary:
  - `docker compose -f deploy/docker-compose.yml up -d` starts only `helios-prometheus` and `helios-grafana`
  - the default compose file contains no `postgres`, `migrations`, `helios-pipeline`, `helios-prediction`, or `helios-trading` services
  - the default compose file contains no `DATABASE_URL` wiring, no optional `../.env` loading, and no app credential loading path
- Broader local app stack:
  - if you intentionally need local Helios services, use `docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.helios-stack.yml --profile helios-stack ...`
  - that broader path is not part of the safe default observability smoke
- Baseline metrics healthy?
  - confirm the three Helios metrics endpoints or their tests are reachable
  - confirm Grafana provisioning files are present under `deploy/observability/grafana/`
- Abort conditions:
  - `/health` returns `503` after service startup should already have completed
  - Prometheus config or Grafana provisioning fails to parse
  - alert rule provisioning errors appear in Grafana logs

---

## 2. Preparation

- Validate config/files/versions:
  - confirm the private deployment inventory defines:
    - three Helios private services
    - `helios-prometheus`
    - `helios-grafana`
    - `helios-dashboard`
  - confirm the repo contains:
    - `deploy/observability/prometheus/prometheus.yml.tmpl`
    - `deploy/observability/prometheus/render-prometheus-config.sh`
    - `deploy/observability/grafana/dashboards/helios-overview.json`
    - `deploy/observability/grafana/dashboards/helios-service-activity.json`
    - `deploy/observability/grafana/provisioning/alerting/*.yml`
    - `deploy/observability/dashboard/Cargo.toml`
    - `deploy/observability/dashboard/src/main.rs`
    - `deploy/observability/dashboard/static/index.html`
- Enable/confirm feature flags:
  - `METRICS_ENABLED=true` for normal Prometheus/Grafana validation with live series
  - `METRICS_HTTP_HOST=0.0.0.0`
  - service-specific port overrides if multiple Helios runtimes share one host
  - If intentionally validating disabled mode, set `METRICS_ENABLED=false` and expect targets to stay HTTP-reachable while live business metrics disappear.
- Warm-up/dry-run (optional):
  - run `docker compose -f deploy/docker-compose.yml config`
  - run `docker compose -f deploy/docker-compose.yml config --services` and confirm only `helios-prometheus` and `helios-grafana` appear
  - parse the dashboard JSON and alerting YAML before building containers

---

## 3. Procedure (step-by-step)

1. **Action:** Validate the three service health routes with targeted tests or a running service.  
   **Expected:** Before setup, `/health` returns `503` and `reason=metrics_http_server_not_initialized`; after setup, it returns `200` with `service`, `metrics_enabled`, and `metrics_port`.  
   **Notes:** This is intentionally minimal. It does not prove DB or RPC readiness. `metrics_enabled=false` in this payload means the metrics server is alive but business metric registration/exposition is intentionally disabled.

2. **Action:** Build the observability artifacts locally.
   **Expected:** `docker compose -f deploy/docker-compose.yml build helios-prometheus helios-grafana` and `docker build -f deploy/observability/dashboard/Dockerfile .` both complete successfully.
   **Notes:** The compose build validates the safe local Prometheus/Grafana smoke path. The standalone Docker build validates the repo-root packaging for `helios-dashboard`, which intentionally is not part of the default compose stack.

3. **Action:** Start the safe local observability stack.  
   **Expected:**  
   - Prometheus becomes ready on `http://localhost:9090/-/ready`
   - Grafana becomes healthy on `http://localhost:3000/api/health`  
   **Notes:** This command intentionally starts only Prometheus and Grafana. If Helios app services are not available locally, Prometheus target data may stay empty or down; that is acceptable for provisioning validation.

4. **Action:** Verify Grafana datasource, dashboards, and alert rules.  
   **Expected:**  
   - datasource `uid=helios-prometheus` exists without manual UI edits
   - dashboards `helios-overview` and `helios-service-activity` appear
   - alert rules `Helios scrape target down` and `Helios RPC pipeline stalled` are provisioned
   - one placeholder/default receiver exists and there is no complex routing tree  
   **Notes:** The placeholder receiver is intentionally not a production notification strategy.

5. **Action:** Verify the lightweight dashboard auth and readiness contract.
   **Expected:**
   - `/api/health` returns `200` without auth
   - `/` returns `401` without auth
   - authenticated `/` returns the HTML dashboard
   - with a reachable Prometheus target, the cards populate and degraded states stay visible rather than breaking page load
   **Notes:** Local smoke can point `PROMETHEUS_URL` at a local Prometheus. The deployed Render service should prefer `PROMETHEUS_HOSTPORT` from the private `helios-prometheus` service.

6. **Action:** If you need target data beyond provisioning validation, use Render or explicitly opt into the separate local Helios runtime stack.
   **Expected:**
   - `Targets Up` reaches `3`
   - `Target Availability` shows the three Helios jobs
   - pipeline panels show cycle and/or snapshot movement
   - prediction and trading panels render queries without datasource repair  
   **Notes:** This is outside the safe default smoke path. Optional local command: `docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.helios-stack.yml --profile helios-stack up -d postgres migrations helios-pipeline helios-prediction helios-trading`. The opt-in stack hard-pins a local Postgres `DATABASE_URL`, but it remains a broader runtime exercise rather than the default smoke command.

7. **Action:** Clean up the local smoke stack after verification.
   **Expected:** `docker compose -f deploy/docker-compose.yml down` removes the local observability containers cleanly.  
   **Notes:** Keep volumes only if you explicitly want to inspect the local Prometheus TSDB.

---

## 4. Verification

- Smoke tests:
  - `pytest -q tests/trading/test_http_server.py tests/prediction/test_prediction_http_server.py tests/orchestrator/test_orchestrator_http_server.py`
  - `docker compose -f deploy/docker-compose.yml config`
  - `docker compose -f deploy/docker-compose.yml config --services`
  - `docker compose -f deploy/docker-compose.yml build helios-prometheus helios-grafana`
  - `docker build -f deploy/observability/dashboard/Dockerfile .`
- Safety checks:
  - default compose config lists only `helios-prometheus` and `helios-grafana`
  - default compose config contains no `DATABASE_URL`, `env_file`, `postgres`, `migrations`, or Helios app services
- Metrics:
  - `up{job=~"helios-(pipeline|prediction|trading)"}` → expected: `3` healthy targets when all services are running
  - `helios_rpc_cycle_duration_seconds_count` → expected: increments when the pipeline is making progress
  - `helios_prediction_frontier_predictions_total` and `helios_trading_buys_executed_total` → expected: render cleanly in Grafana even if current values are zero
  - Disabled-mode check: with `METRICS_ENABLED=false`, `/metrics` should return exactly `# metrics disabled\n`; Prometheus target reachability may stay green, but live Helios series should not be emitted.
- Logs:
  - Grafana logs should show provisioning without datasource/dashboard/alerting errors
  - Prometheus should load the rendered config without template-substitution failures
  - `helios-dashboard` should log its startup port and Prometheus target without leaking credentials
- Data checks (if relevant):
  - Grafana API search shows both dashboard UIDs
  - Grafana alerting API shows the two phase-1 rules

---

## 5. Rollback

- Trigger/criteria for rollback:
  - dashboard JSON or alert provisioning repeatedly fails to load
  - `/health` semantics break existing startup expectations
  - Prometheus or Grafana changes block the existing deployment path
- Steps to revert changes (mirror of Procedure):
  1. revert the Track C asset changes and redeploy the previous Grafana/Prometheus images
  2. revert the `/health` route changes if a downstream dependency assumed unconditional `200`
  3. remove the new runbook/docs references if the observability rollout is paused
- Post-rollback verification:
  - Grafana returns to the previous dashboard/alert baseline
  - the Helios services still expose `/metrics` in enabled mode, or the explicit disabled exposition contract when `METRICS_ENABLED=false`
  - targeted HTTP-server tests pass on the fallback revision
- Communication/incident notes:
  - record whether the blocker was provisioning format, query correctness, or startup semantics

---

## 6. Troubleshooting

- Prometheus container exits immediately → missing `HELIOS_*_DISCOVERY_HOST` env vars or template-render failure → inspect `render-prometheus-config.sh` logs and env wiring
- Grafana starts but dashboards are missing → dashboard JSON failed to parse or wrong provisioning path → inspect Grafana logs and confirm files landed under `/var/lib/grafana/dashboards/helios/`
- Alert rules do not appear → provisioning schema rejected → inspect Grafana startup logs for alerting parser errors
- `helios-dashboard` `/api/health` returns `401` → auth middleware is wrapping the readiness route → split the public health route from the protected operator router
- `helios-dashboard` loads but all cards stay stale → wrong `PROMETHEUS_HOSTPORT` or Prometheus is unreachable → inspect dashboard proxy logs and verify private-service hostport wiring
- `/health` stays `503` in a running service → the metrics HTTP server setup path did not inject its AppState/config → inspect service startup logs around `setup_http_server`
- `Targets Up` never reaches `3` → target discovery or service bind issue → inspect Prometheus targets and confirm the three service ports are listening on the expected hostnames

---

## 7. Observability & Alerts

- Dashboards:
  - `Helios Dashboard`
  - `Helios Overview`
  - `Helios Service Activity`
- Alerts:
  - `Helios scrape target down`
  - `Helios RPC pipeline stalled`
- Receiver posture:
  - one placeholder/default Grafana receiver only
  - replace it with a real notification integration later; do not add routing-tree complexity in phase 1

---

## 8. Post-run Notes (optional)

- Cleanup tasks:
  - replace the placeholder Grafana receiver before relying on alerts for operator paging
  - extend panels only after phase-1 metrics prove stable in live use
- Follow-ups / tickets:
  - decide whether to add a truly reliable third alert after real operating experience
  - decide whether to surface Render platform metrics as a second Grafana datasource later

---

## 9. References

- Spec: not distributed
- Implementation plan: not distributed
- Related runbook: @doc[8512427664be4b3c]
- KB article: @doc[85cc54d2832a496a]
