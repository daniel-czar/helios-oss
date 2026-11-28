---
id: 300f18437f4d4db2
kind: index
title: "Data & Contracts"
created: 2026-05-04
updated: 2026-11-28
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

This lane covers the data model and the contracts that move data between
services: the Postgres schema (tables, columns, indexes, constraints), table
ownership (which service writes what), cross-service contracts such as
`predictions_outbox` and the signal-claiming protocol, and the rules of schema
evolution. Start here to learn what shape a row has, who writes it and what
reads it.

The lane has no pages of its own. The schema is partly documented in the
architecture docs; live database snapshots are private.

## Where to read

| Topic | Read |
| :-- | :-- |
| Postgres as message bus | [Architecture Overview](../../architecture/da3349d4a7994708_architecture_overview.md) |
| Schema evolution | `scripts/migrations/` (Alembic) |
| The deprecated `token_timeseries` table | [`history_and_superseded_paths/`](../history_and_superseded_paths/README.md): [Token Timeseries Deprecation](../history_and_superseded_paths/token_timeseries_deprecation_61450f4703dd4ab2.md) |

## Lives elsewhere

| Topic | Lane |
| :-- | :-- |
| The runtime pattern of using tables for coordination | [`runtime_and_services/`](../runtime_and_services/README.md). This lane owns the table shapes and contracts; that lane owns the pattern that consumes them. |
| How data is checked and what backfill writes | [`research_backfill_and_validation/`](../research_backfill_and_validation/README.md) |
| Write-path provenance metadata and write-rate metrics | [`observability_and_operations/`](../observability_and_operations/README.md) |

## Code

- `helios/database/` — DAL, pool, pipeline writes
- `helios/schemas/` — Pydantic boundary models
- `scripts/migrations/` — Alembic migrations, the canonical schema-evolution
  surface

## Known gaps

- No table-ownership map. Deployed-schema snapshots remain private.
- No cross-service contracts reference. It would document
  `predictions_outbox`, the signal-claiming protocol and the exit-signal
  update protocol.
