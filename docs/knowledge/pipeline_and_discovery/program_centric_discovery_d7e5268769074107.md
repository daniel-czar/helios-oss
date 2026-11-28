---
id: d7e5268769074107
kind: kb
title: "Program-Centric Discovery & Decoder Registry + Metrics"
created: 2025-11-25
updated: 2026-11-28
domain: technical
subsystem: pipeline_and_discovery
doc_role: concept
canon_status: current
summary: "Shift discovery to a program-centric, config-driven model supporting multiple AMMs and versions concurrently. Decoder registry keyed by program_id; per-AMM enable flags."
tags: [discovery, decoder, registry, raydium, meteora, pumpswap]
projects: [project_helios]
code_paths:
  - helios/decoders/
  - helios/orchestrator/pipeline/
links: []
---

# Program-centric discovery

Pool discovery is program-centric and driven by configuration, so the RPC
pipeline can watch several AMMs and program versions at once: Raydium v4 AMM,
Raydium CLMM and Meteora DAMM v2. Decoders stay in a registry keyed by
`program_id`, the key snapshots already use.

## Configuration

Per-AMM enable flags, with their defaults:

- `ENABLE_DISCOVERY_RAYDIUM_V4=false`
- `ENABLE_DISCOVERY_RAYDIUM_CLMM=false`
- `ENABLE_DISCOVERY_METEORA_DAMM_V2=false`

The code also has `ENABLE_DISCOVERY_RAYDIUM_CPMM` and
`ENABLE_DISCOVERY_PUMPSWAP_AMM`, both default false.
`ENABLE_DISCOVERY_ORCA_WHIRLPOOL` is defined in `AppConfig`, but nothing
reads it. The log-based Enhanced collector has its own flags,
`ENABLE_ENHANCED_DISCOVERY_*`. Raydium V4, Raydium CPMM and PumpSwap default
to true there; Raydium CLMM and Meteora DAMM v2 default to false.

The program IDs are constants, with no env overrides:
`RAYDIUM_V4_PROGRAM_DEFAULT`, `RAYDIUM_CLMM_PROGRAM_DEFAULT` and
`METEORA_DAMM_V2_PROGRAM_DEFAULT` hold the canonical values.

## Behaviour

- The orchestrator composes one merged program list, `programs`, from the
  enabled flags, and validates each ID as base58 before it subscribes.
- When both are configured, it starts both collectors: Enhanced discovery for
  the programs in its registry (log subscription, then transaction parse) and
  basic discovery for the `programs` list (`programSubscribe`).
- At startup it logs the basic programs and the Enhanced status. It warns
  when both Enhanced and basic discovery are enabled for the same program
  (V4, CLMM, CPMM or PumpSwap). The duplicate subscriptions are tolerated but
  suboptimal: prefer Enhanced for Raydium V4, CPMM and PumpSwap.
- When all per-AMM basic flags are disabled (the default), `programs` is
  empty and the orchestrator logs that basic discovery is disabled. There is
  no fallback program list.

## Metrics

| Metric | Meaning |
| :-- | :-- |
| `helios_rpc_discovery_events_total{program}` | Counter of drained discovery items, labelled by program ID |
| `helios_rpc_discovery_queue_size` | Gauge of the discovery queue size |
| `helios_rpc_decode_probe_total{program,decoder_kind,outcome}` | Probe outcomes: supported or unsupported |
| `helios_rpc_decode_attempts_total{program,decoder_kind}` | Attempts before decode |
| `helios_rpc_decode_success_total{program,decoder_kind}` | Successful decodes |
| `helios_rpc_decode_failure_total{program,decoder_kind,reason}` | Failures, partitioned by reason |
| `helios_rpc_decode_latency_seconds{program,decoder_kind}` | Histogram, buckets `RPC_BUCKETS` |

Keep per-program labels low in cardinality; avoid pool-level labels.

Example Grafana/PromQL queries:

- Discovery rate per program (5m):
  `sum by (program) (rate(helios_rpc_discovery_events_total[5m]))`
- Queue size (single stat): `helios_rpc_discovery_queue_size`
- Decode success rate per program (5m):
  `sum by (program) (rate(helios_rpc_decode_success_total[5m])) / clamp_max(sum by (program) (rate(helios_rpc_decode_attempts_total[5m])), 1)`
- Top failure reasons (1h):
  `topk(5, sum by (reason) (increase(helios_rpc_decode_failure_total[1h])))`
- Decode latency P95 (5m):
  `histogram_quantile(0.95, sum by (le,program,decoder_kind) (rate(helios_rpc_decode_latency_seconds_bucket[5m])))`

On staging, check at boot that the logs show the expected `programs` list
and the Enhanced status, then that discovery events appear and latency stays
within targets.

## Code

- Snapshot registry (program to decoder, metrics init):
  `helios/orchestrator/pipeline/stages/snapshot_stage.py`
  (`SnapshotStage.__init__`, `_decoder_registry`)
- Discovery metrics (events, gauge):
  `helios/orchestrator/pipeline/stages/discovery_stage.py`
  (`DiscoveryStage.__init__`, `DiscoveryStage.process`)
- Program composition and its helper:
  `helios/orchestrator/rpc_pipeline_orchestrator.py`
  (`RpcPipelineOrchestrator.__init__`, `._validate_and_append_program`)
- Meteora default constant: `helios/constants.py`
  (`METEORA_DAMM_V2_PROGRAM_DEFAULT`)
- Config flags: `helios/config.py` (`ENABLE_DISCOVERY_*`,
  `ENABLE_ENHANCED_DISCOVERY_*`)
