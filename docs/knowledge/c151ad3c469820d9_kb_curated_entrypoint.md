---
id: a01d3032fb744542
kind: note
title: "Moved — Curated KB Entrypoint, split (tombstone)"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: project_and_strategy
doc_role: bridge
canon_status: superseded
doc_status: final
work_status: obsolete
resolution: completed
resolution_summary: "Split into a current-canon registry page (id c151ad3c469820d9 preserved at project_and_strategy/canon_registry_c151ad3c469820d9.md) and a historical-lineage page (new id ab3ce7d792ba4636 at history_and_superseded_paths/strategy_lineage_ab3ce7d792ba4636.md). Wiki home moved to docs/knowledge/README.md. Subsystem deep dives now live in their respective lane READMEs."
links:
  - rel: supersedes
    id: c151ad3c469820d9
    note: "Original id preserved on the current-canon registry page"
  - rel: see_also
    id: ab3ce7d792ba4636
    note: "Historical lineage half of the split"
  - rel: see_also
    id: 11600602cc16f24e
    note: "New wiki home"
---

# This page has been split

The legacy curated KB entrypoint
(`c151ad3c469820d9_kb_curated_entrypoint.md`) mixed three roles. As of the
wiki migration (private migration records and implementation workbench not
distributed), it has been split into:

| Successor | Lane | Notes |
|---|---|---|
| [Helios Canon Registry — Current Strategy and Runtime](project_and_strategy/canon_registry_c151ad3c469820d9.md) | `project_and_strategy` | Carries the **current-canon** half. The original `id` `c151ad3c469820d9` is preserved on this page so that `@doc[c151ad3c469820d9]` references continue to resolve to the canon registry. |
| [Strategy Lineage — How Helios Got to the Current XGB Contract](history_and_superseded_paths/strategy_lineage_ab3ce7d792ba4636.md) | `history_and_superseded_paths` | Carries the **historical-lineage** half (prior LGBM/conformal canon, `2x + 6h` posture, `0.52` research anchor, related workbench background). New `id` `ab3ce7d792ba4636`. |

The "Wiki Home" role this page used to play has moved to [`docs/knowledge/README.md`](README.md). The "Subsystem Deep Dives" pointers have been absorbed by the individual lane READMEs (each lane now lists its own current pages).

If you arrived here from a stale link, choose the successor that matches your question:

- "What is the system doing **right now**?" → canon registry.
- "**Why** did we change?" → strategy lineage.
- "Where do I start exploring the wiki?" → wiki home.
