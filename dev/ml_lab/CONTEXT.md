---
id: afc68becb217c3df
alias: "quit crowd will goddess label usage"
kind: note
title: "ML Lab Context"
created: 2026-04-06
updated: 2026-11-28
status: active
summary: "Top-level operating contract for the Helios ML lab workspace."
---

# ML Lab Context

This is the top-level operating contract for the ML lab workspace.
`dev/ml_lab/context/operator_guide.md` is the canonical place for the full
bootstrap, pipeline, sweep, compare, and quality-gate sequence.

## Rules

- Use the repo `.venv` only.
- Only freeze or refresh steps may touch live DB or RPC systems.
- Prod DB dense 15s pulls use `export_prod_dense_15s.py`, not
  `freeze_dataset.py`. Closed-window activity must come from
  `volume_windows_15s`; `pool_timeseries` is limited to as-of state. Do not
  train on a prod dense export whose canonical 15s activity fields came from
  `pool_timeseries` snapshot columns instead of closed `volume_windows_15s`
  rows.
- Reusable payloads live in shared `artifacts/` and dataset subtrees. Do not
  move them into run folders for convenience.
- `runs/<run_id>/` is thin and human-readable; it should point to canonical
  artifacts instead of duplicating them.
- Exports, representations, label views, splits, features, models,
  predictions, and decisions are immutable once materialized.
- Feature-frame immutability stops at materialization-safe preprocessing;
  train-fit-only preprocessing is applied later, at the stage runtime boundary.
- Do not bypass schema validation with ad hoc YAML or notebook-only
  conventions.

## Training and evidence gates

- **Train eligibility is a human stop gate.** A previously sealed/scored export
  can join a successor fit corpus only when
  `datasets/<dataset_id>/exports/<export_id>/train_eligibility/manifest.json`
  exists with `status: train_eligible` and `approved_by: danielczar`. A
  completed evaluation is not approval. If the manifest is absent, consumers
  must fail closed rather than infer approval from reports or informal
  context.
- **Sidecar packages.** Reuse sidecar outputs only through a passed sidecar
  package. A package must pass both mechanical replayability and semantic
  permission checks before feature-frame consumption, and its evidence must
  bind the sidecar frame, semantic contract, decision-stack contract when
  present, and denominator accounting. Do not package a sidecar frame that
  used targets during transform, mixes fit and score export identity unsafely,
  or lacks the required semantic/stack evidence.
- **Holdout claims.** `seeded_holdout` and `temporal_holdout` are different
  validation evidence kinds; do not describe seeded splits as temporal
  evidence. Temporal holdout is a manifest-backed claim: Temporal V1 uses
  `chronological_cut` plus frozen raw `pool_metadata.created_time`. Do not
  call a package temporal-holdout-safe unless the score split manifest and
  assignment payload prove `chronological_cut` from frozen raw membership and
  metadata.

## Reuse and interpretation

- Reuse prior artifacts only when the spec contract and upstream lineage still
  match. Reuse reports, manifests, and summaries as evidence.
- Treat `r_realizable_scam_v2` and its sibling v2 review/split/feature surfaces
  as the default scam-gate-aligned bootstrap path. Keep `r_realizable_scam_v1`
  for historical weak-label replay only. Reuse weak scam labels only with
  explicit framing and disclosure.
- Use filtered-universe specs for official population control and immutable
  tradeable-universe lineage. Keep all-row diagnostics alongside filtered
  results instead of replacing the source denominator story.
- Use replay contracts for source-artifact replay provenance and expected
  metric panels. They are not training specs, deployment certification, or
  artifact promotion approval.
- Enriched training prevalence is not live market prevalence.
- Review queues are not final labels unless the label spec says so.
- To audit preprocessing alignment, start with `runs/<run_id>/summary.md` and
  `runs/<run_id>/pipeline_report.md`, then inspect emitted manifests for
  `columns_with_missing`, `preprocessing_state_fingerprint`,
  `preprocessing_provenance`, `partition_safety_by_split`, and unified OOF
  fold-local versus held-out-safe lineage.

## Task starters

- Validate the spec tree first:
  `PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/validate_specs.py --path dev/ml_lab/specs`
- Run each reference pipeline and pin its benchmark name. The single-stage
  reference:
  `PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/run_pipeline.py --pipeline-spec dev/ml_lab/specs/pipelines/reference/frontier_buy_binary_single_stage_v1.yaml --benchmark-name frontier_buy_binary_single_stage_v1`
- The two-stage reference:
  `PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/run_pipeline.py --pipeline-spec dev/ml_lab/specs/pipelines/reference/two_stage_scam_screen_to_buy_v1.yaml --benchmark-name two_stage_scam_screen_to_buy_v1`
- The anomaly-sidecar reference:
  `PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/run_pipeline.py --pipeline-spec dev/ml_lab/specs/pipelines/reference/scam_anomaly_sidecar_v1.yaml --benchmark-name scam_anomaly_sidecar_v1`
- Run the bounded threshold sweep:
  `PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/run_sweep.py --sweep-spec dev/ml_lab/specs/sweeps/frontier_threshold_matrix_v1.yaml`
- Then compare one variant run with the named benchmark:
  `PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/compare_runs.py --benchmark-a frontier_buy_binary_single_stage_v1 --run-b <variant-run-id>`
- For smoke evidence after preprocessing alignment, repin the three named
  reference benchmarks and confirm that their run summaries, pipeline reports,
  and manifests expose the aligned preprocessing provenance fields.
- For review-queue regeneration and evidence-link checks, start from
  `dev/ml_lab/context/labeling.md`.
- For new prod DB dense 15s data, use
  `dev/ml_lab/context/operator_guide.md#prod-db-dense-15s-pulls` and run
  `validate_dense_activity_contract.py` before building feature frames.
- For semantic sidecar work, use
  `dev/ml_lab/context/operator_guide.md#semantic-sidecar-package-commands`. Do
  not hand-assemble package requests when the builder can derive refs from
  frame manifests.
- For gated-policy optimization, start from
  `dev/ml_lab/context/policy-search-optimizer_3b5498f2d33fd492.md`, which
  proposes a reusable policy-search runner. The runner is not built.
- For fallback paths after promising-but-not-actionable strategy results,
  start from
  `dev/ml_lab/context/worst-case-strategy-resolution-playbook_f2e2f4d452013b02.md`.
