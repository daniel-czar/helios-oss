---
id: c0dffc6a1fb59387
alias: "school zoo box disorder float seminar"
kind: runbook
title: "Decision Funnel V1 Activation Runbook"
created: 2026-05-11
updated: 2026-05-11
status: draft
summary: "Compact operator checklist for activating decision_funnel_v1 after promoted model, manifest, and sidecar artifacts exist."
links:
  - rel: depends_on
    id: cb98a884e28b374d
    note: "Decision Funnel V1 Current Posture"
  - rel: supersedes
    id: 8512427664be4b3c
    note: "Replaces the old XGB tiny-live activation path for future production activation."
---

# Decision Funnel V1 Activation Runbook

## So what

Use this only after R&D/product has produced promoted `decision_funnel_v1` manifest, model, and sidecar artifacts. Today, trading is suspended and this runbook is a checklist for what is still not done, not permission to activate production.

## Not Done Yet

- Final A/B/C model scoring artifacts and thresholds.
- Final routing tie-break policy.
- Final route-specific exit values.
- Promoted sidecar packages for learned data such as neighborhood similarity.
- Target `model_registry` rows and deployed `MODEL_DIR` files for the promoted bundle.
- Production verifier proof against the target database and deployed artifact directory.
- Trading go/no-go decision after prediction startup proof.

## Artifact Forms And Syntax

- Funnel manifest shape: `helios/prediction/funnel/manifest.py`; examples/regressions: `tests/prediction/funnel/test_manifest.py` and `tests/prediction/funnel/test_activation.py`.
- Model-stage serving contract: `helios/prediction/funnel/models.py`; examples/regressions: `tests/prediction/funnel/test_models.py`.
- Sidecar package serving contract: `helios/prediction/funnel/sidecars.py`; examples/regressions: `tests/prediction/funnel/test_sidecars.py`.
- ML Lab sidecar/package source patterns: `dev/ml_lab/specs/sidecar_recipes/`, `dev/ml_lab/specs/semantic_contracts/`, `dev/ml_lab/specs/decision_stacks/`, `dev/ml_lab/scripts/materialize_sidecar.py`, and `dev/ml_lab/scripts/validate_sidecar_package.py`.
- Private runtime verifier *(not distributed)*.
- Current posture and blockers: `docs/knowledge/prediction_and_models/decision_funnel_v1_current_posture_cb98a884e28b374d.md`.

## Activation Checklist

1. Promote the final funnel manifest, model artifacts, and sidecar package artifacts into the deployment artifact directory.
2. Register every promoted artifact in `model_registry` with the exact artifact name, version, path, and checksum expected by the manifest.
3. Configure prediction with:
   - `FRONTIER_RUNTIME_FAMILY=decision_funnel_v1`
   - `PREDICTION_FUNNEL_ARTIFACT_NAME=<promoted_manifest_artifact_name>`
   - `PREDICTION_FUNNEL_ARTIFACT_VERSION=<promoted_manifest_artifact_version>`
   - `MODEL_DIR=/opt/render/project/src/models` on Render
   - `ENABLE_EXIT_MODEL_PREDICTIONS=false`
4. Run the private verifier against the intended target database, artifact
   directory, manifest name, and manifest version. The verifier must return
   success and confirm the runtime family, topology, and artifact directory.

5. If the verifier fails, do not activate. Fix the manifest, registry rows, artifact files, model contract, sidecar package, or route topology and rerun.
6. Deploy prediction first with trading still suspended, then inspect startup logs for manifest, model, sidecar, queue, and topology verification.
7. Only after prediction startup proof exists, make a separate trading go/no-go decision. Trading must still receive only exact singleton `[1]` buy signals; durable `[0]` rows are audit-only by default.

## Abort Conditions

- Verifier returns nonzero or prints any `issue`.
- Manifest references active hard gates, models, sidecars, tie-breaks, terminal routes, or exit policies that are not backed by promoted artifacts/evaluators.
- `MODEL_DIR` or `model_registry` points to stale XGB artifacts for the active funnel path.
- Prediction startup cannot validate queue schema, retry state, or route-exit metadata.
- Trading enablement is requested before prediction has produced verifier-backed startup proof.

## References

- Current posture: `docs/knowledge/prediction_and_models/decision_funnel_v1_current_posture_cb98a884e28b374d.md`
- Activation verifier: private operator tool, not distributed
- Runtime config: `helios/config.py`
- Runtime-family policy: `helios/utils/frontier_runtime_contract.py`
- Funnel runtime package: `helios/prediction/funnel/`
- Superseded XGB deployment lineage: `docs/runbooks/8512427664be4b3c_render_tiny_live_deployment_plan.md`
