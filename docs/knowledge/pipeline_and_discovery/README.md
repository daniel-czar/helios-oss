---
id: 677c31bed62b42e9
kind: index
title: "Pipeline & Discovery"
created: 2026-05-04
updated: 2026-05-04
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

## Charter

This lane explains how pools enter the system and how their state is kept fresh. It covers the staged RPC pipeline (Discovery → SyncState → TxDrain → PoolFetch → Filter → Decimals → Snapshot → Persistence → Canary → Ops), discovery modes (Raydium V4/CPMM/CLMM, Meteora DAMM v2, Pumpswap), the program-ID decoder registry, lifecycle transitions, per-status sampling, snapshot flow, and the pool reaper.

## Near-MECE seams

- **Looks adjacent but lives elsewhere — pricing interpretation of pool reserves:** what a reserve *means* for price and TVL → see [`pricing_and_liquidity/`](../pricing_and_liquidity/README.md). This lane decodes the bytes; that lane interprets them.
- **Looks adjacent but lives elsewhere — security labelling of discovered pools:** scam/coordinated-launch/Potemkin detection → see [`safety_and_quality_controls/`](../safety_and_quality_controls/README.md). The reaper *mechanism* lives here; reaper *policy and detection* lives there.
- **Looks adjacent but lives elsewhere — training-time backfill of historical pools:** see [`research_backfill_and_validation/`](../research_backfill_and_validation/README.md). Live pipeline lives here; offline backfill lives there.

## Current pages

- `concept`: [Orchestrator Pipeline — Staged Architecture](orchestrator_pipeline_7a386f83b9354995.md) — staged decomposition, 15s cycle, parity with the legacy monolith.
- `concept`: [RPC Ingestion & Filters](rpc_ingestion_and_filters_2d548152c3f74999.md) — WebSocket vs HTTP ingestion modes, filter trade-offs.
- `concept`: [RPC Lifecycle Processor](rpc_lifecycle_processor_5f8a3b7c2d9e6a4b.md) — pool state management, status transitions, sampling/reaper integration.
- `concept`: [WebSocket Robustness v2](ws_robustness_v2_252c40856f2545bf.md) — heartbeat, jittered reconnect, subscription restoration.
- `concept`: [Per-Status Sampling & Split-List Pattern](per_status_sampling_669d4b2a3cd34443.md) — cost/freshness controls; ACTIVE always, EARLY every N, LATE every M.
- `concept`: [Program-Centric Discovery & Decoder Registry](program_centric_discovery_d7e5268769074107.md) — program-ID-keyed registry; per-AMM enable flags.
- `concept`: [Enhanced vs Basic Discovery](enhanced_vs_basic_discovery_6ab7dfcfaa91492d.md) — log-based vs `programSubscribe`-based discovery trade-offs.
- `concept`: [Pool Reaper](pool_reaper_25db9ef86fa04a31.md) — liquidity-threshold inactivation, manual overrides, current defaults.
- `reference`: [Decoder Selection Registry](decoder_selection_registry_fd2b2ecd675f45c1.md) — program-ID routing, probe cache, per-AMM dispatch.
- `reference`: [Persist Mint Decimals](persist_decimals_2fb4eabb4f384a46.md) — decimals persistence into `tokens.decimals`.

## Related architecture (non-wiki)

- [Architecture Overview](../../architecture/da3349d4a7994708_architecture_overview.md) — RPC pipeline section

## Related runbooks

- [RPC Operational Parity](../4900c3562ab14ff5_kb_rpc_ops_parity.md) (currently in legacy flat KB; will live in `observability_and_operations/`)
- [Window Aggregation Smoke Commands](../../runbooks/76bddced925e402b_window_aggregation_smoke_commands.md)

## Code paths

- `helios/orchestrator/rpc_pipeline_orchestrator.py` — pipeline entrypoint
- `helios/collectors/` — pool snapshotter, volume collector, unique-trader collector
- `helios/decoders/` — AMM/CLMM decoder registry
- `helios/providers/` — RPC client, Helius client, WS client, slot tracker
- `helios/lifecycle_module.py` — lifecycle transitions

## Historical / superseded

See [`history_and_superseded_paths/`](../history_and_superseded_paths/README.md) for the Solscan-era pipeline narrative.

## Known gaps

- The pool-snapshot end-to-end flow does not have a dedicated `concept` page yet — it's covered piecemeal across the orchestrator, snapshotter, and lifecycle pages. Candidate for a Phase 4 consolidation page.
