---
id: 44c5895c81ef4cdf
alias: "dynamic clump fire adult visit hurdle"
kind: index
title: "Trading & Execution"
created: 2026-05-04
updated: 2026-05-11
domain: technical
subsystem: trading_and_execution
doc_role: index
canon_status: current
doc_status: final
summary: "Signal claiming, suspended trading posture, execution architecture, position lifecycle, transaction submission, and exit posture lineage."
tags: [trading, execution, signal, position, swap, amm, jito]
projects: [project_helios]
code_paths:
  - helios/trading/
  - helios/trading/direct_swap/
  - helios/trading/tasks/
---

# Trading & Execution

## Charter

This lane explains how a frontier signal turns into an on-chain transaction and how a position is managed until exit. Trading is currently suspended, so pages here should separate execution mechanics from activation status. It covers signal claiming (`SKIP LOCKED`), the three-phase transaction pattern (Claim -> Execute -> Reconcile), position enrichment, the price-monitor task, direct AMM swap builders, Jito/Helius MEV-protected submission, multi-currency trading, and sell-side posture lineage.

## Near-MECE seams

- **Looks adjacent but lives elsewhere — strategy contract (entry/exit rules, target multiples, hold timeouts):** see [`project_and_strategy/`](../project_and_strategy/README.md). This lane executes the contract; that lane states it.
- **Looks adjacent but lives elsewhere — model runtime semantics (how scores are produced):** see [`prediction_and_models/`](../prediction_and_models/README.md). This lane consumes signals; that lane produces them.
- **Looks adjacent but lives elsewhere — pricing interpretation and liquidity computation:** see [`pricing_and_liquidity/`](../pricing_and_liquidity/README.md). This lane consumes prices; that lane derives them.
- **Looks adjacent but lives elsewhere — token safety screening (TokenSniffer/RugCheck/in-house):** see [`safety_and_quality_controls/`](../safety_and_quality_controls/README.md). This lane *consults* the gate; that lane *implements* it.

## Current pages

- `concept`: [Trading Worker Refactor — Modular Three-Phase Architecture](trading_worker_refactor_433ed3acd37947b7.md) — Claim → Execute → Reconcile decomposition.
- `concept`: [Direct AMM Swap Builders Architecture](direct_amm_swap_builders_7e01f9e795e849b4.md) — direct on-chain swap path; per-AMM builders. *(Split candidate, 527 lines — split deferred to a follow-up plan.)*
- `concept`: [Jito/Helius Sender Integration](jito_helius_sender_integration_f8f8603743d84b21.md) — MEV-protected transaction submission. *(Split candidate, 611 lines — split deferred.)*
- `concept`: [Multi-Currency Trading (USDC + SOL)](multi_currency_trading_3d7535bb537549eb.md) — mixed quote-currency flows; wallet caches; metric semantics.
- `reference` (`canon_status: superseded`): [XGB Sell-Side Posture](xgb_sell_side_posture_f2b5bb162072995b.md) — inactive XGB `4x + 6h` sell-posture lineage.
- `reference`: [USD1 Settlement Operations](usd1_settlement_operations_f3c000c1566f4769.md) — USD1 stable rail alongside USDC.
- `reference`: [Swap-Level Persistence Gates](swap_level_persistence_gates_770238d37c60468d.md) — three independent gates controlling per-swap persistence; enablement protocol.
- `reference`: [Prediction and Trading Worker Polling Cadence](prediction_and_trading_worker_polling_cadence_63d5cc492facf982.md) — current 1s polling posture and why it should be revisited.

## Related architecture (non-wiki)

- [Architecture Overview](../../architecture/da3349d4a7994708_architecture_overview.md) — three-phase transaction pattern, Mark-then-Execute
- [Decision Funnel V1 Current Posture](../prediction_and_models/decision_funnel_v1_current_posture_cb98a884e28b374d.md) — current scaffold-versus-activation boundary

## Related runbooks

- [Direct Swap Simulation Runbook](../../runbooks/36cb8020bb904061_direct_swap_simulation_runbook.md)
- [Swap Field Validation Runbook](../../runbooks/a2f3b1d0c9e748aa_swap_field_validation_runbook.md)
- [Render Tiny-Live Deployment Plan](../../runbooks/8512427664be4b3c_render_tiny_live_deployment_plan.md)

## Code paths

- `helios/trading/` — engine, executor, monitor, position lifecycle
- `helios/trading/direct_swap/` — Raydium V4/CPMM, Meteora DAMM v2, Pumpswap builders
- `helios/trading/tasks/` — concurrent trading-service tasks (worker, enrichment, price monitor)

## Historical / superseded

See [`history_and_superseded_paths/`](../history_and_superseded_paths/README.md) for the prior `2x + 6h` sell-side canon (`sell_side_decision_ed074925614fcbf5.md`).

## Known gaps

- Several large pages (`7e01f9e795e849b4`, `f8f8603743d84b21`, `cec36d1001334399` — the last in `safety_and_quality_controls/`) are split candidates in Phase 3.
