---
id: 2fb4eabb4f384a46
kind: kb
title: "Persist Mint Decimals in RPC Pipeline"
created: 2025-11-22
updated: 2026-12-01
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

# Persisting mint decimals

The RPC pipeline persists the SPL mint `decimals` it discovers into
`tokens.decimals`. This removes the last dependency on the deprecated
token_timeseries and keeps the tokens table authoritative for static token
fields.

## How it works

1. `DecimalsStage` reads current decimals with
   `get_token_decimals_batch(addresses)`.
2. It resolves missing ones with batched `getMultipleAccounts`
   (encoding=jsonParsed) through `DecimalsCache` and caches them in memory.
3. It diffs the result against the original DB map. Only mints that were
   NULL or 0 in the database and now have a value above 0 are written.
4. It writes them, with the token supply, through
   `update_token_decimals_and_supply_bulk` in `asyncio.to_thread`, as a
   background task, so the write does not block the 15s cadence. A batch
   holds at most 500 mints; each write logs `DECIMALS_SUPPLY_UPSERT count=N`.

`ENABLE_DECIMALS_PERSISTENCE` (bool, default True) guards the write. When it
is disabled, the runtime still resolves decimals for math but does not write
them to the database.

## DAL methods

1) get_token_decimals_batch(addresses: list[str]) -> dict[str,int]
   - SELECT address, decimals FROM tokens WHERE address = ANY(%s)
   - Returns 0 for NULL/missing decimals.

2) update_token_decimals_and_supply_bulk(updates: list[tuple[str,int,str]]) -> int
   - UPSERT with WHERE guard:
     ```sql
     INSERT INTO tokens (address, decimals, supply)
     VALUES %s
     ON CONFLICT (address) DO UPDATE
     SET decimals = EXCLUDED.decimals,
         supply = EXCLUDED.supply,
         updated_at = NOW()
     WHERE tokens.decimals IS NULL
        OR tokens.decimals <= 0
        OR tokens.supply IS NULL
        OR tokens.supply = '0'
     RETURNING address;
     ```
   - Decimals sanitized to [1..24]; a non-numeric supply drops the row, and a
     missing supply is stored as `'0'`. Returns number of rows affected.

The DbCore helper `_execute_bulk_upsert_with_results` passes 3-tuples
`(address, decimals, supply)` to `psycopg2.extras.execute_values` with
`VALUES %s`. psycopg2 infers the template `(%s,%s,%s)`, so none is given
explicitly; the helper fetches and counts the RETURNING rows.

## Optional VolumeCollector hook

The stage path alone is sufficient, and it is the only live writer.
`VolumeCollector` has no decimals write hook. The idea was for it to persist
decimals opportunistically: after `_get_decimals(mint)` resolves, enqueue
`(mint, dec)` and flush periodically, at most 500 per flush, through the same
DAL method off the loop, guarded by `ENABLE_DECIMALS_PERSISTENCE`, deduped
and sanitised. Pro: faster hydration for WS-only windows and skipped
samples. Con: an extra writer path, more complexity, slightly more DB
traffic.

## Troubleshooting

- **No decimals persisted.** Verify `ENABLE_DECIMALS_PERSISTENCE=True` and
  look for `DECIMALS_SUPPLY_UPSERT` logs. Check that the tokens table has the
  `decimals` column, and look for exception logs from the off-loop write.
- **Permission or role errors.** The pipeline service role needs UPDATE and
  INSERT on `public.tokens`.
- **Unexpectedly high write volume.** Verify the diff logic and the WHERE
  guard; confirm the batch cap in logs or metrics.

## References

- Live schema: the `tokens.decimals` column in the deployed database
- Stage code: `helios/orchestrator/pipeline/stages/decimals_stage.py`
- DAL implementation: `helios/database/pipeline.py`
