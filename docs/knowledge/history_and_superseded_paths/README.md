---
id: 6b3c8616c83a4a55
alias: "hen tomorrow mad motor pigeon clever"
kind: index
title: "History & Superseded Paths"
created: 2026-05-04
updated: 2026-11-28
domain: technical
subsystem: history_and_superseded_paths
doc_role: index
canon_status: current
doc_status: final
summary: "Pages explaining decisions and runtimes that no longer apply. Linked from current pages where lineage matters."
tags: [history, lineage, superseded, archive]
projects: [project_helios]
code_paths: []
---

# History & Superseded Paths

This lane keeps the substantive narratives about decisions and runtimes that
**no longer describe today's truth**. Read it for *why we changed*; pages in
other lanes link here where the lineage matters.

Every content page here has `canon_status: historical`. This index has
`canon_status: current` because it is a live navigation surface.

## Pages

| Page | Role | What it records |
| :-- | :-- | :-- |
| [Strategy Lineage — How Helios Got to the XGB Contract](strategy_lineage_ab3ce7d792ba4636.md) | `concept` | The bridge from the LGBM/conformal canon to the XGB contract, via the `2x + 6h` and `0.52` decision documents. |
| [DecisionLayer S1 Decision](decision_layer_s1_9b796ccd690dcd5d.md) | `concept` | The LGBM/conformal/`2x` decision layer; superseded by XGB, now lineage behind the decision-funnel scaffold. |
| [Phase 3A3 Buy-Side Decision](phase_3a3_buy_side_decision_13aa1777102012c6.md) | `concept` | The earlier LGBM buy-side canon and its `0.52` research anchor. |
| [Sell-Side Decision](sell_side_decision_ed074925614fcbf5.md) | `concept` | The prior `2x + 6h` sell-side canon. |
| [Token Timeseries Deprecation Rationale](token_timeseries_deprecation_61450f4703dd4ab2.md) | `concept` | Why `token_timeseries` existed, and why it no longer does. |
| [FAISS macOS ARM64 — libomp Gotcha Guide](faiss_macos_arm64_gotchas_cbec655570cc42e4.md) | `reference` | Triple-libomp segfault patterns. The runtime no longer uses FAISS; the guards still matter in `dev/ml_lab/` and the model loader. |

## Lives elsewhere

| Topic | Where |
| :-- | :-- |
| Redirect stubs ("this page moved to X") | At the old path, with `kind: note` and `work_status: obsolete`. This lane carries only substantive narratives. |
| The strategy contract in force | [`project_and_strategy/`](../project_and_strategy/README.md) |
| The decisions themselves | The [ADR Index](../../architecture/adrs/README.md) and the individual ADR docs; this lane carries the narrative explanations. |

The lane holds no runbooks and tracks no code paths: the code it describes is
gone or rewritten, and code that a historical page mentions belongs to another
lane.

## Authoring historical pages

- Set `canon_status: historical`.
- Set `doc_status: final`; historical pages are frozen.
- Omit `code_paths`.
- Open with a short statement of what replaced the page, linking to the
  current canonical page.
