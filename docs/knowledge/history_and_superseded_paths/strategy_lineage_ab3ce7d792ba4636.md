---
id: ab3ce7d792ba4636
kind: kb
title: "Strategy Lineage — How Helios Got to the XGB Contract"
created: 2026-05-04
updated: 2026-11-28
domain: technical
subsystem: history_and_superseded_paths
doc_role: concept
canon_status: historical
doc_status: final
summary: "Lineage of the Helios strategy contract: prior LGBM/conformal canon, earlier `2x + 6h` and `0.52` posture decisions, and the workbench background documents that fed each transition."
tags: [history, lineage, lgbm, conformal, xgb, strategy]
projects: [project_helios]
links:
  - rel: see_also
    id: c151ad3c469820d9
    note: "Current canon registry (the present-tense complement to this lineage)"
---

# Strategy lineage

This page records why the Helios strategy contract moved from the earlier
LGBM/conformal canon to the XGB contract. The runtimes it describes no longer
apply. It is the historical half of the former curated entry point
(`c151ad3c469820d9`); the
[canon registry](../project_and_strategy/canon_registry_c151ad3c469820d9.md)
describes the reference configuration.

## The superseded LGBM decision pages

All three belong to the t=15min family.

- [DecisionLayer S1 Decision](decision_layer_s1_9b796ccd690dcd5d.md): the
  LGBM/conformal/`2x + 6h` canon that the XGB lane superseded.
- [Phase 3A3 Buy-Side Decision](phase_3a3_buy_side_decision_13aa1777102012c6.md):
  the LGBM buy-side canon and its `0.52` research anchor.
- [Sell-Side Decision](sell_side_decision_ed074925614fcbf5.md): the sell-side
  canon in which `2x + 6h` displaced the earlier `4x + 6h` winner.

## Private background

Private implementation and research evidence, not distributed, shaped the
path from LGBM/conformal to XGB. It served as bridge context and was not the
runtime contract: once the tracked decisions, artifact manifest, config and
runbook landed, those became authoritative.

## The XGB contract

The XGB contract that replaced the LGBM canon used the XGB lane, a
raw-threshold gate, `4x + 6h` exits and `entry_liquidity_usd >= 5000`. The
[canon registry](../project_and_strategy/canon_registry_c151ad3c469820d9.md)
describes the reference configuration.
