---
id: 919ceda1fabc4d8c
kind: index
title: "Safety & Quality Controls"
created: 2026-05-04
updated: 2026-05-14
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

## Charter

This lane owns the policies and detection layers that decide which pools and tokens we will not trade. It covers external token-safety checks (TokenSniffer, RugCheck), in-house security checks, the pool labeller, scam-gate forensics, coordinated-launch pattern detection, the Potemkin-pool concept, and the *policy* layer of the pool reaper (the *mechanism* of reaping is in `pipeline_and_discovery/`).

If you need to know why a pool was excluded — start here.

## Near-MECE seams

- **Looks adjacent but lives elsewhere — pool reaper mechanism:** the cron loop, the candidate query, the inactivation write → see [`pipeline_and_discovery/`](../pipeline_and_discovery/README.md). This lane carries the *liquidity-threshold policy* and the *forensic detection*; that lane carries the *plumbing*.
- **Looks adjacent but lives elsewhere — trade-time gating logic:** how a screening result becomes a "skip this trade" → see [`trading_and_execution/`](../trading_and_execution/README.md).

## Current pages

- `concept`: [In-House Token Security Checks](inhouse_security_checks_cec36d1001334399.md) — Solana-native detection, why EVM honeypots don't apply. *(Split candidate, 551 lines — split deferred to a follow-up plan.)*
- `concept`: [Coordinated Launch Detection — Pool Labeller](coordinated_launch_detection_c8a9b2d4e6f74521.md) — Pool Labeller heuristics; works alongside the Reaper.
- `concept`: [Potemkin Pool & Staircase Scheme](potemkin_pool_f3477539f5de4630.md) — concrete adversarial launch patterns; currently academic for trading.
- `glossary`: [Toxic Cluster Terminology](toxic_cluster_terminology_d190b03eb2fbf194.md) — standard wording for toxic pools, creator-funding graphs, blacklist artifacts, and gallery cards.

## Related architecture (non-wiki)

- [Architecture Overview](../../architecture/da3349d4a7994708_architecture_overview.md) — pre-trade security screening section

## Related runbooks

- [Scam Blacklist Builder and CEX Snapshot Runbook](../../runbooks/d329860db6560006_scam_blacklist_builder_and_cex_snapshot_runbook.md)

## Code paths

- `helios/security/` — TokenSniffer/RugCheck integration, circuit breakers
- `helios/labeller/` — pool labelling heuristics
- `helios/scam_gate/` — scam-gate forensics, blacklist traversal

## Historical / superseded

- *(none currently)*

## Known gaps

- A broader "scam classification master document" is still needed (called out on the Potemkin-pool page itself). The toxic-cluster terminology page only standardizes wording.
- The reaper-policy half (liquidity threshold rationale, when it changes) does not yet have its own page; today it's covered partly inside `pipeline_and_discovery/25db9ef86fa04a31_pool-reaper-kb.md`.
