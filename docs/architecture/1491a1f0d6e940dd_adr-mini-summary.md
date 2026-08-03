---
id: ecc7ebec21774ffa
kind: note
title: "Moved — ADR Mini Summary, folded into ADR README (tombstone)"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: project_and_strategy
doc_role: bridge
canon_status: superseded
doc_status: final
work_status: obsolete
resolution: completed
resolution_summary: "Curated content folded into docs/architecture/adrs/README.md (which inherits id 4e1579c664b94791). Original mini-summary id 1491a1f0d6e940dd is preserved in the supersedes chain; private migration records are withheld."
tags: [adr, tombstone, migration]
projects: [project_helios]
links:
  - rel: supersedes
    id: 1491a1f0d6e940dd
    note: "Original mini-summary id; preserved in the supersedes chain since content folded forward"
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README — folded content lives here"
---

# This page has been folded forward

The curated content of this mini-summary has been folded into the new ADR
README. As of the ADR ledger split (private migration records not distributed):

- **New entry point:** [`adrs/README.md`](adrs/README.md) — carries the curated index, the operational reading order, the renumbering notes, and the historical/narrowed-decisions list that this mini-summary used to host. The README inherits the original ADR ledger id `4e1579c664b94791`.
- **Per-ADR canonical content:** `adrs/adr-NNN-<topic>_<id>.md`.
- **Dated reconciliation narratives:** the post-`v0.10.0` capability wave note and the XGB-promotion contract pass note now live as standalone pages under [`docs/knowledge/project_and_strategy/`](../knowledge/project_and_strategy/README.md), with `canon_status: historical`.

The original mini-summary id `1491a1f0d6e940dd` is preserved here in the
supersedes chain. Navigate forward to the new README at `adrs/README.md`.
