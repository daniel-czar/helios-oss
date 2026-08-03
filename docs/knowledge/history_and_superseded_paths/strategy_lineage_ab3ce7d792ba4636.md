---
id: ab3ce7d792ba4636
kind: kb
title: "Strategy Lineage — How Helios Got to the Current XGB Contract"
created: 2026-05-04
updated: 2026-05-04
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

# Strategy Lineage — How Helios Got to the Current XGB Contract

This page preserves the *why we changed* narrative for the Helios strategy contract. It is the historical-lineage half of the deprecated curated entrypoint (`c151ad3c469820d9`). The present-tense complement — the current canon registry — lives at [`project_and_strategy/canon_registry_c151ad3c469820d9.md`](../project_and_strategy/canon_registry_c151ad3c469820d9.md).

> **canon_status: historical.** Pages and decisions referenced here describe runtimes that **no longer apply**. Read for lineage and rationale, not for present-tense operating truth.

## Prior decision-layer canon

- [DecisionLayer S1 Decision](../decision_layer_s1_9b796ccd690dcd5d.md) — preserves the prior LGBM/conformal/`2x + 6h` canon that the current XGB lane supersedes. *(t=15min family.)*
- [Phase 3A3 Buy-Side Decision](../phase_3a3_buy_side_decision_13aa1777102012c6.md) — preserves the earlier LGBM buy-side canon and its `0.52` research anchor. *(t=15min family.)*
- [Sell-Side Decision](../sell_side_decision_ed074925614fcbf5.md) — preserves the prior sell-side canon where `2x + 6h` displaced the earlier `4x + 6h` winner. *(t=15min family.)*

> Note: these three pages still live at the legacy flat path under `docs/knowledge/`. They are scheduled to move into `history_and_superseded_paths/` as part of Phase 4 of the wiki migration.

## Workbench background (rationale, not contract)

Private implementation and research evidence shaped the path from
LGBM/conformal to XGB. It is useful as bridge context but is not distributed
and is **not** the present-tense runtime contract. Once the tracked decisions,
artifact manifest, config, and runbook landed, those became authoritative.

## What the current contract is

For the present-tense answer (XGB lane, raw-threshold gate, `4x + 6h` exits, `entry_liquidity_usd >= 5000`), see [`canon_registry_c151ad3c469820d9.md`](../project_and_strategy/canon_registry_c151ad3c469820d9.md).
