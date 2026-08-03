---
id: 6b3c8616c83a4a55
alias: "hen tomorrow mad motor pigeon clever"
kind: index
title: "History & Superseded Paths"
created: 2026-05-04
updated: 2026-05-11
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

## Charter

This lane preserves substantive narratives about decisions and runtimes that **no longer describe today's truth**. Read pages here for *why we changed*, not for *how things work now*. Current pages in other lanes link here when lineage is load-bearing.

The lane's index page itself has `canon_status: current` (it is a live navigation surface), but every content page in this lane should have `canon_status: historical`.

## Near-MECE seams

- **Looks adjacent but lives elsewhere — tombstone redirect stubs:** the very thin "this page moved to X" stubs that Phase 3 of the wiki migration leaves at old paths → those live at the *old path*, not in this lane. They have `work_status: obsolete` and `kind: note`. This lane carries only substantive historical narratives.
- **Looks adjacent but lives elsewhere — currently-active strategy contract:** see [`project_and_strategy/`](../project_and_strategy/README.md). That lane states what is true *now*.

## Current pages

This lane carries pages with `canon_status: historical`.

- `concept` (historical): [Strategy Lineage — How Helios Got to the Current XGB Contract](strategy_lineage_ab3ce7d792ba4636.md) — bridge narrative covering prior LGBM/conformal canon, the XGB promotion lane, and the `2x + 6h` / `0.52` decision documents.
- `concept` (historical): [DecisionLayer S1 Decision](decision_layer_s1_9b796ccd690dcd5d.md) — prior LGBM/conformal/`2x` decision-layer canon (later superseded by XGB, now lineage behind the decision-funnel scaffold).
- `concept` (historical): [Phase 3A3 Buy-Side Decision](phase_3a3_buy_side_decision_13aa1777102012c6.md) — earlier LGBM buy-side canon, `0.52` research anchor.
- `concept` (historical): [Sell-Side Decision](sell_side_decision_ed074925614fcbf5.md) — prior sell-side canon.
- `concept` (historical): [Token Timeseries Deprecation Rationale](token_timeseries_deprecation_61450f4703dd4ab2.md) — why `token_timeseries` existed and why it doesn't.
- `reference` (historical): [FAISS macOS ARM64 — libomp Gotcha Guide](faiss_macos_arm64_gotchas_cbec655570cc42e4.md) — triple-libomp segfault patterns. Runtime no longer uses FAISS.

## Related architecture (non-wiki)

- *(historical ADR material lives in `docs/architecture/4e1579c664b94791_ADRs.md` and individual ADR docs; this lane only carries narrative explanations, not decisions themselves)*

## Related runbooks

- *(none — superseded runbooks belong in `docs/_archive/runbooks/` if archived, not here)*

## Code paths

- *(none — by definition the code is gone or rewritten; if a historical page references code, it lives in another lane)*

## Authoring notes for historical pages

- Set `canon_status: historical`.
- Set `doc_status: final` — historical pages are frozen by definition.
- Omit `code_paths` (no live code surface to track).
- Add a short top-of-page banner stating *what replaced this* and a link to the current canonical page.

## Known gaps

- Lane is currently empty pending Phase 3/4 migrations.
