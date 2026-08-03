---
id: d7e5268769074107
kind: kb
title: "Program-Centric Discovery & Decoder Registry + Metrics"
created: 2025-11-25
updated: 2026-05-04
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

**Overview**
- Shift discovery to a program‑centric, config‑driven model to support multiple AMMs and versions concurrently (Raydium v4 AMM, Raydium CLMM, Meteora DAMM v2).
- Keep decoder registry keyed by `program_id` (already used in snapshots). Add per‑AMM enable flags and program overrides; compose a merged program list for basic discovery.
- Run Enhanced (Raydium v4 logs+parse) alongside basic (programSubscribe list) when configured. Preserve legacy fallback for `RAYDIUM_PROGRAM_IDS_RAW` when all per‑AMM flags are disabled.

**Configuration**
- Flags (defaults):
  - `ENABLE_DISCOVERY_RAYDIUM_V4=true`
  - `ENABLE_DISCOVERY_RAYDIUM_CLMM=false`
  - `ENABLE_DISCOVERY_METEORA_DAMM_V2=false`
- Program overrides (optional):
  - `RAYDIUM_V4_PROGRAM`
  - `RAYDIUM_CLMM_PROGRAM`
  - `METEORA_DAMM_V2_PROGRAM`
- Constants (canonical defaults):
  - `RAYDIUM_V4_PROGRAM_DEFAULT`
  - `RAYDIUM_CLMM_PROGRAM_DEFAULT`
  - `METEORA_DAMM_V2_PROGRAM_DEFAULT`

**Behavior**
- Orchestrator composes `programs` from enabled flags and validates base58 before subscribing.
- Starts both collectors when present: Enhanced for Raydium v4 logs; basic for `programs` list.
- Logs on startup: basic programs, Enhanced status; warns if both Enhanced and basic V4 are enabled (duplicate subscriptions tolerated).
- Legacy fallback: if all per‑AMM flags are disabled, uses `RAYDIUM_PROGRAM_IDS` (parsed from `RAYDIUM_PROGRAM_IDS_RAW`).

**Code Anchors**
- Snapshot registry (program→decoder, metrics init): `helios/orchestrator/pipeline/stages/snapshot_stage.py:45`, `helios/orchestrator/pipeline/stages/snapshot_stage.py:90`
- Discovery metrics (events/gauge): `helios/orchestrator/pipeline/stages/discovery_stage.py:32`, `helios/orchestrator/pipeline/stages/discovery_stage.py:70`
- Orchestrator program composition + helper: `helios/orchestrator/rpc_pipeline_orchestrator.py:164`, `helios/orchestrator/rpc_pipeline_orchestrator.py:279`
- Meteora default constant: `helios/constants.py:218`
- Config flags + overrides: `helios/config.py:80`, `helios/config.py:294`

**Prometheus Metrics**
- Discovery
  - `helios_rpc_discovery_events_total{program}`: Counter of drained discovery items labeled by program id.
  - `helios_rpc_discovery_queue_size`: Gauge of discovery queue size.
- Decode (per program/kind)
  - `helios_rpc_decode_probe_total{program,decoder_kind,outcome}`: supported/unsupported outcomes.
  - `helios_rpc_decode_attempts_total{program,decoder_kind}`: attempts before decode.
  - `helios_rpc_decode_success_total{program,decoder_kind}`: successful decodes.
  - `helios_rpc_decode_failure_total{program,decoder_kind,reason}`: failures partitioned by reason.
  - `helios_rpc_decode_latency_seconds{program,decoder_kind}`: histogram (buckets=`RPC_BUCKETS`).

**Grafana/PromQL Examples**
- Discovery rate per program (5m):
  - `sum by (program) (rate(helios_rpc_discovery_events_total[5m]))`
- Queue size (single‑stat):
  - `helios_rpc_discovery_queue_size`
- Decode success rate per program (5m):
  - `sum by (program) (rate(helios_rpc_decode_success_total[5m])) / clamp_max(sum by (program) (rate(helios_rpc_decode_attempts_total[5m])), 1)`
- Top failure reasons (1h):
  - `topk(5, sum by (reason) (increase(helios_rpc_decode_failure_total[1h])))`
- Decode latency P95 (5m):
  - `histogram_quantile(0.95, sum by (le,program,decoder_kind) (rate(helios_rpc_decode_latency_seconds_bucket[5m])))`

**Migration Notes**
- When any per‑AMM flags are set, `RAYDIUM_PROGRAM_IDS_RAW` is ignored for composing `programs` (deprecated path).
- If you previously used multiple Raydium programs via `RAYDIUM_PROGRAM_IDS_RAW`, enable them explicitly:
  - `ENABLE_DISCOVERY_RAYDIUM_V4=true`
  - `ENABLE_DISCOVERY_RAYDIUM_CLMM=true`

**Operational Tips**
- Prefer Enhanced for Raydium V4 and basic for other AMMs; leaving both V4 Enhanced and V4 basic on is supported but suboptimal — a startup warning is emitted.
- Keep per‑program labels low cardinality; avoid pool‑level labels.
- For staging, verify logs show the expected `programs` list and the Enhanced status at boot; verify discovery events appear and latency remains within targets.
