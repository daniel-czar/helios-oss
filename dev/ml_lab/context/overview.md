---
id: 202e965495530bf9
alias: "cage input news click cost wish"
kind: note
title: "ML Lab Overview"
created: 2026-04-06
updated: 2026-05-09
status: active
summary: "High-level overview of the ML lab workspace contract."
---

# Overview

- `dev/ml_lab/` is the repo-native workspace for bounded, reproducible ML iteration.
- YAML specs are the control plane.
- Typed Python models validate the control plane before any expensive work runs.
- Cached artifacts are shared and immutable; run folders stay thin.
- Semantic sidecar work is split into mechanical recipes, learned-state/frame
  manifests, semantic contracts, decision-stack contracts, and package evidence.
- Sidecar outputs can feed feature frames only after the package validator proves
  lifecycle, target-blind audit, semantic permission, routing evidence, and
  denominator accounting.
- `seeded_holdout` and `temporal_holdout` are separate evidence claims; temporal
  claims require `chronological_cut` split manifests backed by frozen raw
  `pool_metadata.created_time` proof.
