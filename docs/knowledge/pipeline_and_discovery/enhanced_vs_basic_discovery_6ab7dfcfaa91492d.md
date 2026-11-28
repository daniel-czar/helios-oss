---
id: 6ab7dfcfaa91492d
kind: kb
title: "Discovery Methods — Enhanced (Log-based) vs Basic (ProgramSubscribe)"
created: 2025-11-26
updated: 2026-11-28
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
    heading: "Core differences"
  - id: e1d33e495a3c4a6e
    key: effects
    heading: "Effects and trade-offs"
---

# Enhanced and basic discovery

The RPC pipeline discovers new pools on two paths:

- **Enhanced discovery** subscribes to protocol-specific "initialize" logs,
  then fetches and parses the transaction at once to extract the accounts
  and metadata (open_time, creator, fees).
- **Basic discovery** uses programSubscribe account write notifications: a
  minimal first signal, with RPC calls and validation done later during
  pipeline cycles.

Both feed the orchestrator. Enhanced runs off-cycle, in log callbacks; Basic
feeds a queue that the pipeline stages consume. Enhanced aims to shorten the
time from on-chain pool creation to monitoring with correct accounts and
decimals, and to cut follow-up RPC churn inside the 15s pipeline by
resolving critical data up front; Basic pushes that work into staged
pipeline validation. This page covers the discovery channels and their
operational effect.

Out of scope: a protocol primer; redefining the decoders.

## Per-AMM support

Raydium V4, Raydium CLMM/CPMM, Meteora DAMM v2 and Pump.fun AMM all support
Enhanced discovery behind per-AMM flags. When an Enhanced flag is off, that
program is discovered only if its Basic flag is on; under the defaults,
Raydium CLMM and Meteora DAMM v2 are discovered by neither path.

| AMM | Enhanced flag | Log marker and parser | Default |
| :-- | :-- | :-- | :-- |
| Raydium V4 | `ENABLE_ENHANCED_DISCOVERY_RAYDIUM_V4` | Initialize2, the Raydium AMM pool-creation instruction ("initialize2: InitializeInstruction2") | Enabled |
| Raydium CLMM | `ENABLE_ENHANCED_DISCOVERY_RAYDIUM_CLMM` | `Instruction: CreatePool`, CLMM init parser | Disabled |
| Raydium CPMM | `ENABLE_ENHANCED_DISCOVERY_RAYDIUM_CPMM` | A CPMM `liquidity:...` line, CPMM init parser | Enabled |
| Meteora DAMM v2 | `ENABLE_ENHANCED_DISCOVERY_METEORA_DAMM_V2` | `InitializePool*/MigrationDammV2`, pool-state decode | Disabled |
| Pump.fun AMM | `ENABLE_ENHANCED_DISCOVERY_PUMPSWAP_AMM` | `Instruction: CreatePool` | Enabled |

The Enhanced collector starts only when `POOL_DISCOVERY_ENABLE` is true
(`AppConfig` sets it when `PIPELINE_PROVIDER=helius`) and at least one of
these flags is on.
Each Basic flag, `ENABLE_DISCOVERY_<AMM>`, defaults to false.

## Core differences

| | Enhanced | Basic |
| :-- | :-- | :-- |
| Source of truth | Logs (subscribe_logs) filtered by one program and an initialize indicator, then getTransaction to parse accounts and fields | Program accounts (subscribe_program) over the enabled AMM program IDs; no init parse on arrival |
| Data at discovery | Full pool accounts (state, vaults, mints) plus open_time, creator and creation_fee at once; can auto-insert an accurate row and schedule background age gating | pool_id and program_id first; decoders and validation resolve vaults and mints during later 15s cycles |
| Filtering | Double: program ID and "initialize" log | Enabled programs only (broader, protocol-agnostic) |

## Effects and trade-offs

| | Enhanced | Basic |
| :-- | :-- | :-- |
| Performance and credits | V4: bursty RPC usage on discovery spikes (getTransaction per new pool), but offloads work from the 15s cycles and reaches correctness sooner | Others: spreads RPC usage across cycles; slower to reach the "fully resolved" state (more follow-up getAccountInfo and decoding inside pipeline stages) |
| Cycle latency | Off-cycle, so no increase in 15s cycle time in steady state; slight overhead for age-gating tasks; may raise overall RPC credits at discovery time | More enrichment and validation in the 15s stages for new pools; may add marginal work in early cycles |
| Operational footprint | An init parser to maintain per AMM (init instruction evolution, discriminator checks, account ordering) | Fewer protocol-specific assumptions; relies on the decoders in the snapshot stage |

## What each path does

- **Raydium V4 (Enhanced).** The logs show "initialize2:
  InitializeInstruction2". Helios fetches and parses the transaction,
  extracts the base and quote mints and vaults, inserts the pool row with
  accurate metadata and schedules token age verification.
- **Raydium CLMM and Pump.fun AMM (Enhanced).** The logs include
  "Instruction: CreatePool" for the program. Helios hydrates the
  transaction, infers the pool-owned vaults from `postTokenBalances`,
  derives the base and quote mints (the quote chosen from the global quote
  allow-list) and emits `DiscoveredPoolEnhanced`. For Pump.fun the event
  allows optional auto-insert; for CLMM there is no OpenBook market and
  creation_fee=0 by convention here.
- **Raydium CPMM (Enhanced).** The logs include a CPMM Initialize invocation
  plus a `liquidity:...` summary line. Helios hydrates the transaction,
  decodes the CPMM pool state for the base and quote mints and vaults,
  infers the initial base and quote amounts from `postTokenBalances`, and
  emits `DiscoveredPoolEnhanced` with creator and open_time taken from the
  transaction.
- **Basic (each AMM whose `ENABLE_DISCOVERY_<AMM>` flag is on).** A
  program account update arrives and the orchestrator queues the pool. Later
  cycles decode the state and vaults in the snapshot stage; the pool becomes
  fully monitored as enrichment completes.

## Pitfalls

- **Enhanced parser drift.** Program upgrades or layout changes can break
  init parsers; add strict validation and tests.
- **Duplicate subscriptions.** Avoid enabling both Enhanced and Basic for
  the same AMM without dedup safeguards; the orchestrator warns for Raydium
  V4, CLMM, CPMM and Pump.fun AMM.
- **Downstream expectations.** Keep token age gating in the background and
  non-blocking.

## References

- ADRs: @doc[4e1579c664b94791] (decoder registry, discovery flags)
- Code: `helios/collectors/pool_discovery_enhanced.py`,
  `helios/collectors/pool_discovery.py`,
  `helios/parsers/transaction_parser.py`,
  `helios/orchestrator/pipeline/stages/snapshot_stage.py`
