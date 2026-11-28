---
id: 677c31bed62b42e9
kind: index
title: "Pipeline & Discovery"
created: 2026-05-04
updated: 2026-11-28
domain: technical
subsystem: pipeline_and_discovery
doc_role: index
canon_status: current
doc_status: final
summary: "RPC pipeline, discovery modes, decoder registry, lifecycle, sampling, pool snapshot flow, pool reaper."
tags: [pipeline, discovery, rpc, decoder, lifecycle, reaper, sampling]
projects: [project_helios]
code_paths:
  - helios/orchestrator/rpc_pipeline_orchestrator.py
  - helios/collectors/
  - helios/decoders/
  - helios/providers/
  - helios/lifecycle_module.py
---

# Pipeline & Discovery

This lane explains how pools enter the system and how their state is kept
fresh: the staged RPC pipeline (Discovery → SyncState → TxDrain → PoolFetch →
Filter → Decimals → Snapshot → Persistence → Canary → Ops), the discovery
modes (Raydium V4/CPMM/CLMM, Meteora DAMM v2, Pumpswap), the program-ID
decoder registry, lifecycle transitions, per-status sampling, the snapshot
flow and the pool reaper.

## Pages

| Page | Role | What it answers |
| :-- | :-- | :-- |
| [Orchestrator Pipeline — Staged Architecture](orchestrator_pipeline_7a386f83b9354995.md) | `concept` | How the 15s RPC cycle splits into state managers and stages, with parity to the legacy monolith. |
| [RPC Ingestion & Filters](rpc_ingestion_and_filters_2d548152c3f74999.md) | `concept` | What comes from WebSocket push and what from HTTP polling, and where each filter applies. |
| [RPC Lifecycle Processor](rpc_lifecycle_processor_5f8a3b7c2d9e6a4b.md) | `concept` | How a background task moves pools from ACTIVE to INACTIVE, and how it ties into sampling and the reaper. |
| [WebSocket Robustness v2](ws_robustness_v2_252c40856f2545bf.md) | `concept` | Heartbeat detection, jittered reconnect, subscription restoration and metrics. |
| [Per-Status Sampling & Split-List Pattern](per_status_sampling_669d4b2a3cd34443.md) | `concept` | How sampling by status cuts HTTP RPC cost: ACTIVE always, EARLY every N, LATE every M. |
| [Program-Centric Discovery & Decoder Registry](program_centric_discovery_d7e5268769074107.md) | `concept` | How config selects the AMM programs to watch: per-AMM enable flags, decoders keyed by `program_id`. |
| [Enhanced vs Basic Discovery](enhanced_vs_basic_discovery_6ab7dfcfaa91492d.md) | `concept` | Log-based versus `programSubscribe`-based discovery, and their trade-offs. |
| [Pool Reaper](pool_reaper_25db9ef86fa04a31.md) | `concept` | When a low-liquidity pool is set `INACTIVE`; current defaults, dry runs, manual reaps. |
| [Decoder Selection Registry](decoder_selection_registry_fd2b2ecd675f45c1.md) | `reference` | Program-ID routing, the probe cache and per-AMM layout dispatch. |
| [Persist Mint Decimals](persist_decimals_2fb4eabb4f384a46.md) | `reference` | How discovered mint decimals are written to `tokens.decimals`. |

## Lives elsewhere

| Topic | Lane |
| :-- | :-- |
| What a reserve means for price and TVL | [`pricing_and_liquidity/`](../pricing_and_liquidity/README.md). This lane decodes the bytes; that lane interprets them. |
| Scam, coordinated-launch and Potemkin labelling of discovered pools | [`safety_and_quality_controls/`](../safety_and_quality_controls/README.md). The reaper *mechanism* is here; reaper *policy and detection* are there. |
| Offline backfill of historical pools for training | [`research_backfill_and_validation/`](../research_backfill_and_validation/README.md) |
| The Solscan-era pipeline | [`history_and_superseded_paths/`](../history_and_superseded_paths/README.md); [Token Timeseries Deprecation](../history_and_superseded_paths/token_timeseries_deprecation_61450f4703dd4ab2.md) covers its data model. |

## Related architecture and runbooks

- [Architecture Overview](../../architecture/da3349d4a7994708_architecture_overview.md) — RPC pipeline section
- [RPC Operational Parity](../observability_and_operations/rpc_ops_parity_4900c3562ab14ff5.md) (in `observability_and_operations/`)
- [Window Aggregation Smoke Commands](../../runbooks/76bddced925e402b_window_aggregation_smoke_commands.md)

## Code

- `helios/orchestrator/rpc_pipeline_orchestrator.py` — pipeline entry point
- `helios/collectors/` — pool snapshotter, volume collector, unique-trader collector
- `helios/decoders/` — AMM/CLMM decoder registry
- `helios/providers/` — RPC client, Helius client, WS client, slot tracker
- `helios/lifecycle_module.py` — lifecycle transitions

## Known gaps

- No page covers the pool-snapshot flow end to end; the orchestrator and
  lifecycle pages and the snapshotter code cover it piecemeal.
