---
id: 2fb4eabb4f384a46
kind: kb
title: "Persist Mint Decimals in RPC Pipeline"
created: 2025-11-22
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
summary: "Persist SPL mint decimals discovered by the RPC pipeline into tokens.decimals. Removes the last dependency on the deprecated token_timeseries while keeping tokens authoritative for static fields."
tags: [decimals, mint, persistence, tokens, schema]
projects: [project_helios]
code_paths:
  - helios/database/pipeline.py
  - helios/collectors/
---

# Overview
Persist SPL mint `decimals` discovered by the RPC pipeline into `tokens.decimals`. This removes the last dependency on the deprecated token_timeseries while keeping the tokens table authoritative for static token fields.

# How It Works
- Read path: orchestrator calls DAL `get_token_decimals_batch(addresses)` to get current decimals (0 for NULL/missing).
- Fallback resolution: orchestrator batches `getMultipleAccounts` (encoding=jsonParsed) to resolve missing decimals and caches them in-memory.
- Diff & persist: only mints that were NULL/0 in DB and now have >0 are persisted via DAL `update_token_decimals_bulk` off the event loop; batch capped (≤500).
- Guard: controlled by `ENABLE_DECIMALS_PERSISTENCE` (default True).

# DAL Methods
1) get_token_decimals_batch(addresses: list[str]) -> dict[str,int]
   - SELECT address, decimals FROM tokens WHERE address = ANY(%s)
   - Returns 0 for NULL/missing decimals.

2) update_token_decimals_bulk(updates: list[tuple[str,int]]) -> int
   - UPSERT with WHERE guard:
     ```sql
     INSERT INTO tokens (address, decimals)
     VALUES %s
     ON CONFLICT (address) DO UPDATE
     SET decimals = EXCLUDED.decimals,
         updated_at = NOW()
     WHERE tokens.decimals IS NULL OR tokens.decimals <= 0
     RETURNING address;
     ```
   - Decimals sanitized to [1..24]. Returns number of rows affected.

Note on execute_values expansion
- DbCore helper `_execute_bulk_upsert_with_results` uses `psycopg2.extras.execute_values` with `VALUES %s` and a values_list of 2‑tuples `(address, decimals)`.
- psycopg2 automatically infers the template to `(%s,%s)`; no explicit template is required. RETURNING rows are fetched and counted.

# Orchestrator Integration
- After filling missing decimals via RPC fallback, compute diff against the original DB map and persist only newly discovered valid values.
- Writes are done via `asyncio.to_thread` to avoid blocking the 15s cadence; logs `DECIMALS_UPSERT count=N`.

# Configuration
- `ENABLE_DECIMALS_PERSISTENCE` (bool, default True). When disabled, runtime still resolves decimals for math but does not write them to DB.

# Practical Middle Ground (Optional Volume Hook)
- VolumeCollector can opportunistically persist decimals:
  - After `_get_decimals(mint)` resolves, enqueue `(mint, dec)`; flush periodically (≤500 per flush) via the same DAL method, off-loop.
  - Guarded by `ENABLE_DECIMALS_PERSISTENCE`; dedupe and sanitize.
  - Pros: faster hydration for WS-only windows and skipped samples. Cons: extra writer path/complexity; minor additional DB traffic.
- This is optional; orchestrator path alone is sufficient.

# Troubleshooting
- “No decimals persisted”:
  - Verify `ENABLE_DECIMALS_PERSISTENCE=True` and check for `DECIMALS_UPSERT` logs.
  - Ensure tokens table exists with `decimals` column (see live schema link above).
  - Look for exception logs from the off-loop persistence step.
- “Permission/role errors”: ensure the pipeline service role can UPDATE/INSERT `public.tokens`.
- “Unexpected high write volume”: verify diff logic and WHERE guard; confirm batch cap in logs/metrics.

# References
- Live schema: `tokens.decimals` column in the deployed database
- Orchestrator code paths: helios/orchestrator/rpc_pipeline_orchestrator.py
- DAL implementation: helios/database/pipeline.py
