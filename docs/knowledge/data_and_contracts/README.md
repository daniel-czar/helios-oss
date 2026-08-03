---
id: 300f18437f4d4db2
kind: index
title: "Data & Contracts"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: data_and_contracts
doc_role: index
canon_status: current
doc_status: final
summary: "Database schema, table ownership, cross-service contracts, schema evolution rules."
tags: [database, schema, contracts, postgres, migration]
projects: [project_helios]
code_paths:
  - helios/database/
  - helios/schemas/
  - scripts/migrations/
---

# Data & Contracts

## Charter

This lane owns the data model and the contracts that move data between services. It covers the Postgres schema (tables, columns, indexes, constraints), table ownership (which service writes what), cross-service contracts like `predictions_outbox` and the signal-claiming protocol, and the rules of schema evolution.

If you need to know what shape a row has, who writes it, and what reads from it — start here.

## Near-MECE seams

- **Looks adjacent but lives elsewhere — runtime use of Postgres as a message bus:** the *pattern* of using DB tables for coordination → see [`runtime_and_services/`](../runtime_and_services/README.md). This lane owns the *table shapes* and *contracts*, not the runtime pattern that consumes them.
- **Looks adjacent but lives elsewhere — validation and backfill semantics:** how data is checked, what backfill writes → see [`research_backfill_and_validation/`](../research_backfill_and_validation/README.md).
- **Looks adjacent but lives elsewhere — write-path observability:** provenance metadata and write-rate metrics → see [`observability_and_operations/`](../observability_and_operations/README.md).

## Current pages

*Lane is currently sparse. The schema is partially documented across the
architecture corpus; live database snapshots are private. This lane will host
explanatory companions as schema-related material is re-homed.*

## Related architecture (non-wiki)

- [Architecture Overview](../../architecture/da3349d4a7994708_architecture_overview.md) — Postgres as message bus

## Related runbooks

- *(none yet specifically scoped to schema)*

## Code paths

- `helios/database/` — DAL, pool, pipeline writes
- `helios/schemas/` — Pydantic boundary models
- `scripts/migrations/` — Alembic migrations (canonical schema evolution surface)

## Historical / superseded

- See [`history_and_superseded_paths/`](../history_and_superseded_paths/README.md) for the deprecated `token_timeseries` table narrative.

## Known gaps

- No master "table ownership map" page yet. Deployed-schema snapshots remain
  private.
- No "cross-service contracts" reference page yet (would document `predictions_outbox`, signal-claiming protocol, exit-signal update protocol). Strong candidate for a Phase 4 write-up.
