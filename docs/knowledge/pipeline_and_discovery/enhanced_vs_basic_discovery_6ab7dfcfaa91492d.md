---
id: 6ab7dfcfaa91492d
kind: kb
title: "Discovery Methods — Enhanced (Log-based) vs Basic (ProgramSubscribe)"
created: 2025-11-26
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: concept
canon_status: current
summary: "Trade-offs between Enhanced (Raydium V4 logs + parse) and Basic (programSubscribe list) discovery modes."
tags: [discovery, websocket, logs, programsubscribe, tradeoff]
projects: [project_helios]
code_paths:
  - helios/providers/
  - helios/orchestrator/pipeline/stages/
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADRs index (discovery and decoder registry decisions)"
anchors:
  - id: 1a1f3b657a2e49a2
    key: differences
    heading: "3. Core Differences"
  - id: e1d33e495a3c4a6e
    key: effects
    heading: "4. Effects & Trade-offs"
---

# Knowledge Base – Enhanced vs Basic Discovery

## 0. Overview

Summary:  
This KB explains the two discovery paths for new pools in the RPC pipeline: Enhanced (log-based Initialize detection + immediate transaction parsing) versus Basic (programSubscribe account updates). It describes how each path works, their operational effects (performance, RPC credits, downstream latency), and how they interact with the broader orchestrator.

Scope:  
Raydium V4, Raydium CLMM/CPMM, Meteora DAMM v2, and Pump.fun AMM all support Enhanced discovery behind per‑AMM flags; the same programs also remain discoverable via the Basic path when the Enhanced flags are disabled.

Non‑goals:  
Not a full protocol primer; does not redefine decoders—focus is on discovery channels and their operational impact.

---

## 1. Definitions & Terminology
- Enhanced Discovery — Log-based subscription to protocol-specific “initialize” events; fetches and parses the transaction immediately to extract accounts and metadata (open_time, creator, fees).  
- Basic Discovery — Program account updates via programSubscribe (account write notifications); minimal initial signal followed by RPC/validation during pipeline cycles.  
- Initialize2 (Raydium V4) — The Raydium AMM pool creation instruction we detect in logs for Enhanced discovery.

---

## 2. Background & Context
- Motivation: Lower the time from on-chain pool creation to being monitored with correct accounts/decimals; reduce follow-up RPC churn inside the 15s pipeline by resolving critical data upfront (Enhanced), or push that work into staged pipeline validation (Basic).
- Architecture: Both paths feed the orchestrator. Enhanced runs off-cycle (log callbacks), Basic feeds a queue consumed by the pipeline stages.
 - Current rollout:
   - Raydium V4: Enhanced enabled by default when `POOL_DISCOVERY_ENABLE` is true (flag: `ENABLE_ENHANCED_DISCOVERY_RAYDIUM_V4`).
   - Raydium CLMM: Enhanced available behind `ENABLE_ENHANCED_DISCOVERY_RAYDIUM_CLMM` (log marker `Instruction: CreatePool`, CLMM init parser), disabled by default; falls back to Basic when the flag is off.
   - Raydium CPMM: Enhanced available behind `ENABLE_ENHANCED_DISCOVERY_RAYDIUM_CPMM` (log marker includes a CPMM `liquidity:...` line, CPMM init parser), disabled by default; falls back to Basic when the flag is off.
   - Meteora DAMM v2: Enhanced available behind `ENABLE_ENHANCED_DISCOVERY_METEORA_DAMM_V2` (log marker `InitializePool*/MigrationDammV2`, pool-state decode), disabled by default; falls back to Basic when the flag is off.
   - Pump.fun AMM: Enhanced available behind `ENABLE_ENHANCED_DISCOVERY_PUMPSWAP_AMM` (log marker `Instruction: CreatePool`), disabled by default; falls back to Basic when the flag is off.

---

## 3. Core Differences
- Source of truth
  - Enhanced: Logs (subscribe_logs) filtered by a specific program + initialize indicator; then getTransaction to parse accounts and fields.  
  - Basic: Program accounts (subscribe_program) over enabled AMM program IDs; no init parse on arrival.
- Data richness at discovery
  - Enhanced: Full pool accounts (state/vaults/mints) + open_time, creator, creation_fee immediately available; can auto-insert an accurate row and schedule background age gating.  
  - Basic: Emits pool_id + program_id first; decoders and validation resolve vaults/mints during subsequent 15s cycles.
- Filtering
  - Enhanced: Doubly filtered (program ID + “initialize” log).  
  - Basic: Filtered by enabled programs only (broader, protocol-agnostic path).

---

## 4. Effects & Trade-offs
- Performance / Credits
  - Enhanced (V4): Bursty RPC usage on discovery spikes (getTransaction per new pool) but offloads work from 15s cycles and accelerates correctness.  
  - Basic (others): Spreads RPC usage across cycles; slower to reach “fully resolved” state (more follow-up getAccountInfo/decoding inside pipeline stages).
- Cycle latency
  - Enhanced: Minimal impact on the 15s loop (runs off-cycle); slight overhead for age‑gating tasks.  
  - Basic: More enrichment/validation performed during 15s stages for new pools; may add marginal work in early cycles.
- Operational footprint
  - Enhanced: Parser maintenance per AMM (init instruction evolution, discriminator checks, account ordering).  
  - Basic: Fewer protocol-specific assumptions; relies on decoders in the snapshot stage.

---

## 5. Examples & Use Cases
- Enhanced (Raydium V4):  
  Logs show “initialize2: InitializeInstruction2” → we fetch and parse the tx, extract base/quote mints and vaults, insert pool row with accurate metadata, and schedule token age verification.
- Enhanced (Raydium CLMM):  
  Logs include “Instruction: CreatePool” for the CLMM program → we hydrate the transaction, infer pool-owned vaults from `postTokenBalances`, derive base/quote mints (quote chosen from the global quote allow-list), and emit `DiscoveredPoolEnhanced` (no OpenBook market, creation_fee=0 by convention here).  
- Enhanced (Pump.fun AMM):  
  Logs include “Instruction: CreatePool” for the Pump.fun AMM program → we hydrate the transaction, infer pool-owned vaults from `postTokenBalances`, derive base/quote mints (quote chosen from the global quote allow-list), and emit `DiscoveredPoolEnhanced` for optional auto-insert.
 - Enhanced (Raydium CPMM):  
  Logs include a CPMM Initialize invocation plus a `liquidity:...` summary line → we hydrate the transaction, decode the CPMM pool state to obtain base/quote mints and vaults, infer initial base/quote amounts from `postTokenBalances`, and emit `DiscoveredPoolEnhanced` with creator and open_time derived from the transaction.
- Basic (Meteora/CPMM and Pump.fun/CLMM when Enhanced is disabled):  
  Program account update arrives → orchestrator queues the pool → subsequent cycles decode state/vaults via snapshot stage; pool becomes fully monitored as enrichment completes.

---

## 6. Pitfalls & Gotchas
- Enhanced parser drift: Program upgrades or layout changes can break init parsers; add strict validation and tests.  
- Duplicate subscriptions: Avoid enabling both Enhanced and Basic for the same AMM without dedup safeguards (the orchestrator warns for Raydium V4).  
- Downstream expectations: Ensure token age gating remains background/non-blocking.

---

## 7. FAQ
- Q: Can we enable Enhanced for other AMMs right away?  
  A: Not without writing AMM-specific init parsers. The Enhanced collector is V4‑specific today; generalization requires per‑AMM parser modules and multi‑program routing.
- Q: Does Enhanced increase 15s cycle time?  
  A: No in steady state; Enhanced work runs off-cycle. It may increase overall RPC credits at discovery time.

---

## 8. References
- ADRs: @doc[4e1579c664b94791] (decoder registry, discovery flags)
- Code: `helios/collectors/pool_discovery_enhanced.py`, `helios/collectors/pool_discovery.py`, `helios/parsers/transaction_parser.py`, `helios/orchestrator/pipeline/stages/snapshot_stage.py`
