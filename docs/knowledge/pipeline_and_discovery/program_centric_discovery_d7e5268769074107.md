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

- `ENABLE_DISCOVERY_RAYDIUM_V4=true`
- `ENABLE_DISCOVERY_RAYDIUM_CLMM=false`
- `ENABLE_DISCOVERY_METEORA_DAMM_V2=false`

Optional program overrides are `RAYDIUM_V4_PROGRAM`, `RAYDIUM_CLMM_PROGRAM`
and `METEORA_DAMM_V2_PROGRAM`. The constants `RAYDIUM_V4_PROGRAM_DEFAULT`,
`RAYDIUM_CLMM_PROGRAM_DEFAULT` and `METEORA_DAMM_V2_PROGRAM_DEFAULT` hold the
canonical defaults.

## Behaviour

- The orchestrator composes one merged program list, `programs`, from the
  enabled flags, and validates each ID as base58 before it subscribes.
- When both are configured, it starts both collectors: Enhanced discovery for
  Raydium v4 (log subscription, then transaction parse) and basic discovery
  for the `programs` list (`programSubscribe`).
- At startup it logs the basic programs and the Enhanced status. It warns
  when both Enhanced and basic V4 are enabled. The duplicate subscriptions
  are tolerated but suboptimal: prefer Enhanced for Raydium V4 and basic for
  the other AMMs.
- **Legacy fallback.** When all per-AMM flags are disabled, the orchestrator
  uses `RAYDIUM_PROGRAM_IDS` (parsed from `RAYDIUM_PROGRAM_IDS_RAW`). When any
  per-AMM flag is set, `RAYDIUM_PROGRAM_IDS_RAW` is ignored for composing
  `programs`; it is a deprecated path. If you used several Raydium programs
  through it, enable them explicitly, for example
  `ENABLE_DISCOVERY_RAYDIUM_V4=true` and `ENABLE_DISCOVERY_RAYDIUM_CLMM=true`.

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
  `helios/orchestrator/pipeline/stages/snapshot_stage.py:45`,
  `helios/orchestrator/pipeline/stages/snapshot_stage.py:90`
- Discovery metrics (events, gauge):
  `helios/orchestrator/pipeline/stages/discovery_stage.py:32`,
  `helios/orchestrator/pipeline/stages/discovery_stage.py:70`
- Program composition and its helper:
  `helios/orchestrator/rpc_pipeline_orchestrator.py:164`,
  `helios/orchestrator/rpc_pipeline_orchestrator.py:279`
- Meteora default constant: `helios/constants.py:218`
- Config flags and overrides: `helios/config.py:80`, `helios/config.py:294`
