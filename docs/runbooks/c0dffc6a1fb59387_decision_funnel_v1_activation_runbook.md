---
id: c0dffc6a1fb59387
alias: "school zoo box disorder float seminar"
kind: runbook
title: "Decision Funnel V1 Activation Runbook"
created: 2026-05-11
updated: '2026-11-28'
doc_status: draft
summary: "Compact operator checklist for activating decision_funnel_v1 after promoted model, manifest, and sidecar artifacts exist."
links:
  - rel: depends_on
    id: cb98a884e28b374d
    note: "Decision Funnel V1 Current Posture"
  - rel: supersedes
    id: 8512427664be4b3c
    note: "Replaces the old XGB tiny-live activation path for future production activation."
---

# Decision funnel v1 activation

This checklist covers activating the `decision_funnel_v1` runtime in
production. Use it only after R&D/product has produced the promoted `decision_funnel_v1`
manifest, model and sidecar artifacts.

> [!WARNING]
> New trading entries are off by default (`TRADING_ENABLED=false`). This
> runbook is a checklist of the work that remains, not permission to activate
> production.

## Remaining work

Activation still needs:

- final A/B/C model scoring artifacts and thresholds;
- the final routing tie-break policy;
- final route-specific exit values;
- promoted sidecar packages for learned data such as neighborhood similarity;
- target `model_registry` rows and deployed `MODEL_DIR` files for the
  promoted bundle;
- production verifier proof against the target database and deployed
  artifact directory;
- a trading go/no-go decision after prediction startup proof.

The current posture and blockers are tracked in
`docs/knowledge/prediction_and_models/decision_funnel_v1_current_posture_cb98a884e28b374d.md`.

## Artifact contracts

| Artifact | Shape or serving contract | Examples and regressions |
| :-- | :-- | :-- |
| Funnel manifest | `helios/prediction/funnel/manifest.py` | `tests/prediction/funnel/test_manifest.py`, `tests/prediction/funnel/test_activation.py` |
| Model stage | `helios/prediction/funnel/models.py` | `tests/prediction/funnel/test_funnel_models.py` |
| Sidecar package | `helios/prediction/funnel/sidecars.py` | `tests/prediction/funnel/test_activation.py` |

The ML Lab sidecar/package source patterns are in
`dev/ml_lab/specs/sidecar_recipes/`, `dev/ml_lab/specs/semantic_contracts/`
and `dev/ml_lab/specs/decision_stacks/`, with
`dev/ml_lab/scripts/materialize_sidecar.py` and
`dev/ml_lab/scripts/validate_sidecar_package.py`.

## Procedure

1. Promote the final funnel manifest, model artifacts and sidecar package
   artifacts into the deployment artifact directory.
2. Register every promoted artifact in `model_registry` with the exact
   artifact name, version, path and checksum that the manifest expects.
3. Configure prediction with:
   - `FRONTIER_RUNTIME_FAMILY=decision_funnel_v1`
   - `PREDICTION_FUNNEL_ARTIFACT_NAME=<promoted_manifest_artifact_name>`
   - `PREDICTION_FUNNEL_ARTIFACT_VERSION=<promoted_manifest_artifact_version>`
   - `MODEL_DIR=/opt/render/project/src/models` on Render
   - `ENABLE_EXIT_MODEL_PREDICTIONS=false`
4. Run the activation verifier, a private operator tool that is not
   distributed, against the intended target database, artifact directory,
   manifest name and manifest version. It must return success and confirm the
   runtime family, topology and artifact directory.
5. If the verifier fails, do not activate. Fix the manifest, registry rows,
   artifact files, model contract, sidecar package or route topology, then
   rerun it.
6. Deploy prediction first, with `TRADING_ENABLED=false`. Inspect the startup
   logs for manifest, model, sidecar, queue and topology verification.
7. Only once prediction startup proof exists, make a separate trading go/no-go
   decision. Trading must still receive only exact singleton `[1]` buy
   signals; durable `[0]` rows are audit-only by default.

## Abort conditions

Stop the activation if:

- the verifier returns nonzero or prints any `issue`;
- the manifest references active hard gates, models, sidecars, tie-breaks,
  terminal routes or exit policies that promoted artifacts/evaluators do not
  back;
- `MODEL_DIR` or `model_registry` points to stale XGB artifacts for the active
  funnel path;
- prediction startup cannot validate the queue schema, retry state or
  route-exit metadata;
- trading enablement is requested before prediction has produced
  verifier-backed startup proof.

## Code

- `helios/config.py` — runtime config
- `helios/utils/frontier_runtime_contract.py` — runtime-family policy
- `helios/prediction/funnel/` — funnel runtime package
- `docs/runbooks/8512427664be4b3c_render_tiny_live_deployment_plan.md` —
  superseded XGB deployment lineage
