---
id: fd2b2ecd675f45c1
kind: kb
title: "Decoder Selection Registry — Program-ID Routing, Probe Cache, and Layouts"
created: 2025-11-20
updated: 2026-05-04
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

# Knowledge Base – Decoder Selection Registry

## 0. Overview

This KB explains how Helios selects and applies the correct decoder for a liquidity pool using a registry keyed by program ID. It covers the routing model (program → kind), the probe cache that prevents repeated failed decodes, centralized layout offsets (AMM), Token‑2022‑safe vault classification, and how snapshots remain decoder‑agnostic.

Scope: Orchestrator routing, decoders, snapshotter classification, and related config. Out of scope: detailed CLMM layout offsets (to be added via evidence) and non‑Raydium DEXs.

---

## 1. Definitions & Terminology
- Program ID — On‑chain program address that uniquely identifies a DEX program (e.g., Raydium V4 AMM, CLMM).
- Kind — Decoder family used for price/TVL ("AMM", "CLMM").
- Registry — A mapping from program_id to decoder spec (kind, state decoder, optional layout, orientation hint).
- Probe cache — Per‑pool memory of decode success/failure to avoid thrashing RPC on persistent failures.
- Orientation hint — Optional spec metadata for flipped base/quote conventions (not used yet).

---

## 2. Background & Rationale
- Correct decoder selection is foundational for accurate price/TVL.
- Program‑ID‑driven routing is deterministic and auditable; it avoids implicit, content‑based guessing.
- Strict decode‑or‑skip prevents bad data from entering the pipeline; skip behavior is cached for cost control.
- Centralizing offsets eliminates magic numbers and allows tests to lock against drift.
- Token‑2022 is common enough to justify first‑class support in classification and parsing.

---

## 3. Core Model
- Registry entries (simplified):
  - `program_id → { kind: "AMM"|"CLMM", state_decoder, layout?, orientation? }`
- Routing:
  - Look up the pool’s program_id in the registry, fetch pool state via RPC, invoke the decoder.
  - On success, cache SUPPORTED; on failure, cache UNSUPPORTED for TTL.
  - Derive `PoolContext.kind` from registry; downstream snapshot logic remains agnostic.
- Classification & Parsing:
  - Vault owner must be in `{TOKEN_PROGRAM_ID, TOKEN_2022_PROGRAM_ID}`.
  - SPL amount parse uses `parse_spl_amount` at offset 64..72 (u64 LE), consistent for Token and Token‑2022 base layout.

---

## 4. Mechanics
- Orchestrator (`rpc_pipeline_orchestrator.py`)
  - `_decoder_registry`: maps `config.RAYDIUM_V4_PROGRAM` → AMM, `config.RAYDIUM_CLMM_PROGRAM` → CLMM (layout optional for CLMM), with `orientation="standard"` placeholders.
  - `_probe_cache`: stores `{status: SUPPORTED|UNSUPPORTED, ts}`; TTL via `DECODER_PROBE_TTL_SECONDS` (default 1800).
  - `_decode_vaults(rec)`: checks probe cache → fetches base64 pool state → routes to decoder by registry → caches result.
  - `PoolContext.kind` set from registry; contexts built only for decodable pools.
- Decoders
  - AMM: Uses `RAYDIUM_AMM_V4_LAYOUT` for base/quote vaults, mints, and LP mint; returns normalized state.
  - CLMM: Exposes `base_vault`/`quote_vault` when offsets provided; sqrt_price parsing supported via offsets.
- Snapshotter (`pool_snapshotter.py`)
  - Owner checks via `is_allowed_vault_owner` (Token/Token‑2022)
  - Amount parsing via `parse_spl_amount`
  - Still enforces owner+length guards and diagnostics on failure; strict decode‑or‑skip.

---

## 5. Examples
- AMM (Raydium V4)
  - Pool program_id matches `RAYDIUM_V4_PROGRAM` → AMM decoder → vaults decoded → SUPPORTED cached → context.kind="AMM" → snapshots persisted.
- Unknown program
  - Not in registry → mark UNSUPPORTED → skip snapshotting → retry after TTL.
- CLMM (scaffold)
  - program_id matches `RAYDIUM_CLMM_PROGRAM` → CLMM decoder with optional offsets → vaults present when offsets configured; otherwise UNSUPPORTED and cached.

---

## 6. Pitfalls & Gotchas
- Missing registry entry: pool will be skipped and cached UNSUPPORTED; verify program IDs from config/constants.
- Token‑2022 variants: if owner isn’t Token/Token‑2022, classification fails by design; use diagnostics to confirm parsed.type.
- CLMM offsets absent: expected UNSUPPORTED until offsets are provided.
- Orientation hint: present but unused; intended for future DEXes with flipped base/quote conventions.

---

## 7. FAQ
- Q: Why not infer decoder by inspecting account data?  
  A: It’s heavier and fragile across program versions; program‑ID routing is explicit and auditable.
- Q: Will this handle Token‑2022?  
  A: Yes. Owner allowlist includes Token‑2022; SPL amount parsing is compatible with base layout.
- Q: Why keep a probe cache?  
  A: To avoid repeating failing RPC calls and log spam when a pool is unsupported.
- Q: What does `orientation` do?  
  A: It’s a placeholder to normalize price orientation for protocols with flipped base/quote; not used yet.

---

## 8. References
- Proto: not distributed
- Alignment Proto: not distributed
- Evidence: not distributed
- Code: `helios/orchestrator/rpc_pipeline_orchestrator.py`, `helios/decoders/*`, `helios/collectors/pool_snapshotter.py`

