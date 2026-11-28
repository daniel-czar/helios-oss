---
id: fd2b2ecd675f45c1
kind: kb
title: "Decoder Selection Registry — Program-ID Routing, Probe Cache, and Layouts"
created: 2025-11-20
updated: 2026-11-28
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
summary: "Program-ID routing, decoder probe cache (TTL-based SUPPORTED/UNSUPPORTED tracking), per-AMM layout dispatch."
tags: [decoder, registry, amm, raydium, meteora, pumpswap]
projects: [project_helios]
code_paths:
  - helios/decoders/
---

# Decoder selection registry

Helios picks the decoder for a liquidity pool from a registry keyed by the
pool's program ID: the on-chain address that identifies a DEX program such
as Raydium V4 AMM or CLMM. A per-pool probe cache stops repeated failed
decodes, AMM layout offsets live in one place, vault classification is
Token-2022-safe, and the snapshot logic stays decoder-agnostic.

Out of scope: detailed CLMM layout offsets (to be added via evidence) and
non-Raydium DEXs.

## Why route by program ID

Correct decoder selection is the foundation of accurate price and TVL.
Routing by program ID is deterministic and auditable. The rejected
alternative, inferring the decoder by inspecting account data, is heavier
and fragile across program versions.

Decoding is strict decode-or-skip, which prevents bad data from entering
the pipeline, and the skip is cached to control cost: an unsupported pool does not repeat
failing RPC calls or spam the logs. Centralised offsets remove magic numbers
and let tests lock against drift. Token-2022 is common enough to get
first-class support in classification and parsing.

## The registry

Each entry maps a program ID to a decoder spec (simplified):

`program_id → { kind: "AMM"|"CLMM", state_decoder, layout?, orientation? }`

- `kind` is the decoder family used for price and TVL: "AMM" or "CLMM".
- `orientation` is an optional hint for protocols with flipped base/quote
  conventions. It exists as a placeholder and is not used yet.

Routing:

1. Look up the pool's program_id in the registry. A pool with no entry is
   marked UNSUPPORTED and skipped, and retried after the TTL.
2. Fetch the pool state over RPC and invoke the decoder.
3. On success cache SUPPORTED; on failure cache UNSUPPORTED for the TTL.
4. Derive `PoolContext.kind` from the registry. Contexts are built only for
   decodable pools, and the downstream snapshot logic stays agnostic.

For example, a pool whose program_id matches `RAYDIUM_V4_PROGRAM` goes to the
AMM decoder; its vaults decode, SUPPORTED is cached, context.kind="AMM", and
its snapshots are persisted.

## Where it lives

- **Orchestrator** (`rpc_pipeline_orchestrator.py`):
  - `_decoder_registry` maps `config.RAYDIUM_V4_PROGRAM` to AMM and
    `config.RAYDIUM_CLMM_PROGRAM` to CLMM (layout optional for CLMM), with
    `orientation="standard"` placeholders.
  - `_probe_cache` stores `{status: SUPPORTED|UNSUPPORTED, ts}`; the TTL is
    `DECODER_PROBE_TTL_SECONDS` (default 1800).
  - `_decode_vaults(rec)` checks the probe cache, fetches the base64 pool
    state, routes to the decoder by registry and caches the result.
- **Decoders:**
  - AMM uses `RAYDIUM_AMM_V4_LAYOUT` for the base and quote vaults, the mints
    and the LP mint, and returns a normalised state.
  - CLMM exposes `base_vault`/`quote_vault` and parses sqrt_price when
    offsets are provided. A pool matching `RAYDIUM_CLMM_PROGRAM` without
    configured offsets is UNSUPPORTED and cached.
- **Snapshotter** (`pool_snapshotter.py`):
  - The vault owner must be in `{TOKEN_PROGRAM_ID, TOKEN_2022_PROGRAM_ID}`,
    checked with `is_allowed_vault_owner`.
  - `parse_spl_amount` reads the SPL amount at offset 64..72 (u64 LE), which
    is the same in the Token and Token-2022 base layouts.
  - Owner and length guards stay in force, with diagnostics on failure.

## Pitfalls

- **Missing registry entry.** The pool is skipped and cached UNSUPPORTED;
  verify the program IDs from config and constants.
- **Token-2022 variants.** If the owner is neither Token nor Token-2022,
  classification fails by design; use the diagnostics to confirm
  parsed.type.
- **CLMM offsets absent.** UNSUPPORTED is expected until offsets are
  provided.

## References

- Design notes (proto, alignment proto, evidence): not distributed
- Code: `helios/orchestrator/rpc_pipeline_orchestrator.py`,
  `helios/decoders/*`, `helios/collectors/pool_snapshotter.py`
