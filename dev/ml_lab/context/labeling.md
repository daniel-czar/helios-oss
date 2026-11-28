---
id: 46a94dfdbff3c4c6
alias: "effort engine legal lend detail glide"
kind: note
title: "ML Lab Labeling Contract"
created: 2026-04-06
updated: 2026-11-28
status: active
summary: "Label-view and review-loop rules for the ML lab workspace."
---

# Labeling contract

These rules govern label views and the review loop in the ML lab workspace.

## Label views

- Label views are separate from tasks, review queues, and overrides.
- `scam_flag` is a weak-label surface, not authoritative ground truth.
- `r_realizable_scam_v2` is the default freeze-compatible scam-gate replay
  successor; `r_realizable_scam_v1` remains a historical weak-label lineage
  surface.
- Outcome-oriented tasks should default to `r_realizable` semantics unless a
  task spec says otherwise.
- External TXT / CSV labels must be imported with `import_label_source.py`
  before any label-view materialization consumes them.
- Cutoff-sensitive target fields such as `r_realizable_60s_at_2min` must carry
  target semantics, and task `cutoff_minutes` must match those semantics.
- When label semantics change, materialize a new `label_view_id` and a
  matching new `review_queue_id`; do not overwrite prior queue artifacts.

## Review queues

- Review queues are prioritization artifacts, not silent training targets.
- The default review queue surface is
  `dev/ml_lab/specs/review_queues/scam_gate_replay_priority_v2.yaml`.
  Regenerate the default queue with:
  `PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/build_review_queue.py --review-queue-spec dev/ml_lab/specs/review_queues/scam_gate_replay_priority_v2.yaml --label-view r_realizable_scam_v2`
- Summarize review queue deltas by row count, pool ordering, and
  `evidence_path` / `evidence_missing` changes relative to the prior queue.
