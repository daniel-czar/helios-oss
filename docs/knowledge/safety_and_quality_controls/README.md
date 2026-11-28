---
id: 919ceda1fabc4d8c
kind: index
title: "Safety & Quality Controls"
created: 2026-05-04
updated: 2026-11-28
domain: technical
subsystem: safety_and_quality_controls
doc_role: index
canon_status: current
doc_status: final
summary: "Token safety checks, in-house security checks, pool labeller, scam-gate, coordinated-launch detection, reaper policy."
tags: [security, safety, scam, labeller, screening, rugcheck, tokensniffer]
projects: [project_helios]
code_paths:
  - helios/security/
  - helios/labeller/
  - helios/scam_gate/
---

# Safety & Quality Controls

This lane covers the policies and detection layers that decide which pools and
tokens Helios will not trade: the in-house token security checks (which
replaced TokenSniffer and RugCheck), the pool labeller, scam-gate forensics,
coordinated-launch detection, the Potemkin-pool concept, and the *policy*
layer of the pool reaper. Start here to learn why a pool was excluded.

## Pages

| Page | Role | What it answers |
| :-- | :-- | :-- |
| [In-House Token Security Checks](inhouse_security_checks_cec36d1001334399.md) | `concept` | Which Solana-native checks run before a buy, and why EVM honeypots do not apply. |
| [Coordinated Launch Detection — Pool Labeller](coordinated_launch_detection_c8a9b2d4e6f74521.md) | `concept` | The Pool Labeller's heuristic labels, which the Reaper consumes for kill decisions. |
| [Potemkin Pool & Staircase Scheme](potemkin_pool_f3477539f5de4630.md) | `concept` | Two concrete coordinated launch patterns and their tells; academic for trading. |
| [Toxic Cluster Terminology](toxic_cluster_terminology_d190b03eb2fbf194.md) | `glossary` | Standard wording for toxic pools, creator-funding graphs, blacklist artifacts and gallery cards. |

## Lives elsewhere

| Topic | Lane |
| :-- | :-- |
| The reaper mechanism: the loop, the candidate query, the inactivation write | [`pipeline_and_discovery/`](../pipeline_and_discovery/README.md). This lane carries the *liquidity-threshold policy* and the *forensic detection*; that lane carries the *plumbing*. |
| How a screening result becomes "skip this trade" | [`trading_and_execution/`](../trading_and_execution/README.md) |

## Related architecture and runbooks

- [Architecture Overview](../../architecture/da3349d4a7994708_architecture_overview.md)
  — pre-trade security screening section
- [Scam Blacklist Builder and CEX Snapshot Runbook](../../runbooks/d329860db6560006_scam_blacklist_builder_and_cex_snapshot_runbook.md)

## Code

- `helios/security/` — in-house token safety checks, which replaced the
  TokenSniffer/RugCheck integration
- `helios/labeller/` — pool labelling heuristics
- `helios/scam_gate/` — scam-gate forensics, blacklist traversal

## Known gaps

- No scam-classification master document; the Potemkin-pool page calls for
  one. The toxic-cluster terminology page standardizes wording only.
- The reaper policy (the liquidity-threshold rationale, and when it changes)
  has no page of its own;
  [Pool Reaper](../pipeline_and_discovery/pool_reaper_25db9ef86fa04a31.md)
  covers part of it.
- [In-House Token Security Checks](inhouse_security_checks_cec36d1001334399.md)
  is a split candidate.
