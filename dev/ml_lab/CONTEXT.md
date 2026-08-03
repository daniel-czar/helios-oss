---
id: afc68becb217c3df
alias: "quit crowd will goddess label usage"
kind: note
title: "ML Lab Context"
created: 2026-04-06
updated: 2026-05-09
status: active
summary: "Top-level operating contract for the Helios ML lab workspace."
---

# ML Lab Context

## Operating Rules

- Environment: use the repo `.venv` only.
- Live-data boundary: only freeze or refresh steps may touch live DB or RPC systems.
- Prod DB dense 15s pulls use `export_prod_dense_15s.py`, not `freeze_dataset.py`; closed-window activity must come from `volume_windows_15s`, with `pool_timeseries` limited to as-of state.
- Artifact storage: reusable payloads live in shared `artifacts/` and dataset subtrees.
- Run-folder rule: `runs/<run_id>/` is thin and human-readable; it should point to canonical artifacts instead of duplicating them.
- Immutability: exports, representations, label views, splits, features, models, predictions, and decisions are immutable once materialized.
- Feature-frame immutability stops at materialization-safe preprocessing; train-fit-only preprocessing is applied later at the stage runtime boundary.
- Train eligibility is a human stop gate: a previously sealed/scored export can join a successor fit corpus only when `datasets/<dataset_id>/exports/<export_id>/train_eligibility/manifest.json` exists with `status: train_eligible` and `approved_by: danielczar`.
- Semantic sidecar packages must pass both mechanical replayability and semantic permission checks before feature-frame consumption.
- Temporal holdout is a manifest-backed claim. Do not describe seeded splits as temporal evidence.

## Safe Reuse

- Reuse prior artifacts only when the spec contract and upstream lineage still match.
- Reuse reports, manifests, and summaries as evidence.
- Reuse weak scam labels only with explicit framing and disclosure.
- Treat `r_realizable_scam_v2` and its sibling v2 review/split/feature surfaces as the default scam-gate-aligned bootstrap path; keep `r_realizable_scam_v1` for historical weak-label replay only.
- Use filtered-universe specs for official population control and immutable
  tradeable-universe lineage; keep all-row diagnostics alongside filtered
  results instead of replacing the source denominator story.
- Use replay contracts for source-artifact replay provenance and expected metric
  panels; they are not training specs, deployment certification, or artifact
  promotion approval.
- Reuse a previously sealed/scored export for successor training only after its
  train-eligibility manifest is present. If absent, consumers must fail closed
  rather than infer approval from reports or informal context.
- Reuse sidecar outputs only through a passed sidecar package. Package evidence must bind the sidecar frame, semantic contract, decision-stack contract when present, and denominator accounting.
- Treat `seeded_holdout` and `temporal_holdout` as different validation evidence kinds. Temporal V1 uses `chronological_cut` plus frozen raw `pool_metadata.created_time`.
- When auditing preprocessing alignment, start with `runs/<run_id>/summary.md` and `runs/<run_id>/pipeline_report.md`, then inspect emitted manifests for `columns_with_missing`, `preprocessing_state_fingerprint`, `preprocessing_provenance`, `partition_safety_by_split`, and unified OOF fold-local versus held-out-safe lineage.

## Bounded Task Starters

- Validate the spec tree first:
  `PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/validate_specs.py --path dev/ml_lab/specs`
- Run the single-stage reference and pin the benchmark name:
  `PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/run_pipeline.py --pipeline-spec dev/ml_lab/specs/pipelines/reference/frontier_buy_binary_single_stage_v1.yaml --benchmark-name frontier_buy_binary_single_stage_v1`
- Run the two-stage reference and pin the benchmark name:
  `PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/run_pipeline.py --pipeline-spec dev/ml_lab/specs/pipelines/reference/two_stage_scam_screen_to_buy_v1.yaml --benchmark-name two_stage_scam_screen_to_buy_v1`
- Run the anomaly-sidecar reference and pin the benchmark name:
  `PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/run_pipeline.py --pipeline-spec dev/ml_lab/specs/pipelines/reference/scam_anomaly_sidecar_v1.yaml --benchmark-name scam_anomaly_sidecar_v1`
- Run the bounded threshold sweep, then compare one variant to the named benchmark:
  `PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/run_sweep.py --sweep-spec dev/ml_lab/specs/sweeps/frontier_threshold_matrix_v1.yaml`
- Compare one variant run back to the named benchmark with:
  `PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/compare_runs.py --benchmark-a frontier_buy_binary_single_stage_v1 --run-b <variant-run-id>`
- For review-queue regeneration and evidence-link checks, start from `dev/ml_lab/context/labeling.md`.
- For new prod DB dense 15s data, use `dev/ml_lab/context/operator_guide.md#prod-db-dense-15s-pulls` and run `validate_dense_activity_contract.py` before building feature frames.
- For semantic sidecar work, use `dev/ml_lab/context/operator_guide.md#semantic-sidecar-package-commands`; do not hand-assemble package requests when the builder can derive refs from frame manifests.
- `dev/ml_lab/context/operator_guide.md` is the canonical place for the full bootstrap, pipeline, sweep, compare, and quality-gate sequence.
- For smoke evidence after preprocessing alignment, repin the three named reference benchmarks and confirm their run summaries, pipeline reports, and manifests expose the aligned preprocessing provenance fields.
- For future gated-policy optimization work, start from `dev/ml_lab/context/policy-search-optimizer_3b5498f2d33fd492.md`; it outlines the intended reusable policy-search runner contract.
- For fallback paths after promising-but-not-actionable strategy results, start from `dev/ml_lab/context/worst-case-strategy-resolution-playbook_f2e2f4d452013b02.md`.

## Unsafe Assumptions

- Do not treat enriched training prevalence as live market prevalence.
- Do not treat review queues as final labels unless the label spec says so.
- Do not bypass schema validation with ad hoc YAML or notebook-only conventions.
- Do not move reusable payloads into run folders for convenience.
- Do not train on prod dense exports where canonical 15s activity fields came from `pool_timeseries` snapshot columns instead of closed `volume_windows_15s` rows.
- Do not include a scored export in a successor fit corpus just because its evaluation is complete; train eligibility requires the explicit `approved_by: danielczar` marker.
- Do not package a sidecar frame that used targets during transform, mixes fit and score export identity unsafely, or lacks the required semantic/stack evidence.
- Do not call a package temporal-holdout-safe unless the score split manifest and assignment payload prove `chronological_cut` from frozen raw membership and metadata.
