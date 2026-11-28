---
id: 44c5895c81ef4cdf
alias: "dynamic clump fire adult visit hurdle"
kind: index
title: "Trading & Execution"
created: 2026-05-04
updated: 2026-11-28
domain: technical
subsystem: trading_and_execution
doc_role: index
canon_status: current
doc_status: final
summary: "Signal claiming, the default trading posture, execution architecture, position lifecycle, transaction submission, and exit posture lineage."
tags: [trading, execution, signal, position, swap, amm, jito]
projects: [project_helios]
code_paths:
  - helios/trading/
  - helios/trading/direct_swap/
  - helios/trading/tasks/
---

# Trading & Execution

This lane explains how a frontier signal becomes an on-chain transaction and
how a position is managed until exit: signal claiming (`SKIP LOCKED`), the
three-phase transaction pattern (Claim → Execute → Reconcile), position
enrichment, the price-monitor task, direct AMM swap builders, MEV-protected
submission through Jito and Helius, multi-currency trading, and sell-side
posture lineage. New entries are off by default (`TRADING_ENABLED=false`):
the pages describe execution mechanics, and the activation boundary is in
[Decision Funnel V1 Current Posture](../prediction_and_models/decision_funnel_v1_current_posture_cb98a884e28b374d.md).

## Pages

| Page | Role | What it answers |
| :-- | :-- | :-- |
| [Trading Worker Refactor — Modular Three-Phase Architecture](trading_worker_refactor_433ed3acd37947b7.md) | `concept` | How the monolithic worker became an orchestrator plus components around Claim → Execute → Reconcile. |
| [Direct AMM Swap Builders Architecture](direct_amm_swap_builders_7e01f9e795e849b4.md) | `concept` | The direct on-chain swap path that bypasses Jupiter; per-AMM builders. |
| [Jito/Helius Sender Integration](jito_helius_sender_integration_f8f8603743d84b21.md) | `concept` | MEV-protected submission: Jito tips, the Helius Sender path, fallback to standard RPC. |
| [Multi-Currency Trading (USDC + SOL)](multi_currency_trading_3d7535bb537549eb.md) | `concept` | Trading in USDC or SOL with USD as the unit of account; wallet caches; metric semantics. |
| [XGB Sell-Side Posture](xgb_sell_side_posture_f2b5bb162072995b.md) | `reference`, superseded | The superseded XGB lane's direct `4x + 6h` sell posture. |
| [USD1 Settlement Operations](usd1_settlement_operations_f3c000c1566f4769.md) | `reference` | Running USD1 as a stable rail alongside USDC. |
| [Swap-Level Persistence Gates](swap_level_persistence_gates_770238d37c60468d.md) | `reference` | The three independent gates on per-swap persistence, and how to enable it. |
| [Prediction and Trading Worker Polling Cadence](prediction_and_trading_worker_polling_cadence_63d5cc492facf982.md) | `reference` | The 1s polling posture of both workers, and why it should be revisited. |

The superseded page carries `canon_status: superseded`.

## Lives elsewhere

| Topic | Lane |
| :-- | :-- |
| The strategy contract: entry and exit rules, target multiples, hold timeouts | [`project_and_strategy/`](../project_and_strategy/README.md). This lane executes the contract; that lane states it. |
| How model scores are produced | [`prediction_and_models/`](../prediction_and_models/README.md). This lane consumes signals; that lane produces them. |
| Pricing and liquidity computation | [`pricing_and_liquidity/`](../pricing_and_liquidity/README.md). This lane consumes prices; that lane derives them. |
| Token safety screening (in-house checks, which replaced TokenSniffer/RugCheck) | [`safety_and_quality_controls/`](../safety_and_quality_controls/README.md). This lane *consults* the gate; that lane *implements* it. |
| The prior `2x + 6h` sell-side canon | [`history_and_superseded_paths/`](../history_and_superseded_paths/README.md): [Sell-Side Decision](../history_and_superseded_paths/sell_side_decision_ed074925614fcbf5.md) |

## Related architecture and runbooks

- [Architecture Overview](../../architecture/da3349d4a7994708_architecture_overview.md)
  — three-phase transaction pattern, Mark-then-Execute
- [Direct Swap Simulation Runbook](../../runbooks/36cb8020bb904061_direct_swap_simulation_runbook.md)
- [Swap Field Validation Runbook](../../runbooks/a2f3b1d0c9e748aa_swap_field_validation_runbook.md)
- [Historical Tiny-Live Deployment Plan](../../runbooks/8512427664be4b3c_render_tiny_live_deployment_plan.md)

## Code

- `helios/trading/` — engine, executor, monitor, position lifecycle
- `helios/trading/direct_swap/` — Raydium V4/CPMM, Meteora DAMM v2, Pumpswap
  builders
- `helios/trading/tasks/` — concurrent trading-service tasks (worker,
  enrichment, price monitor)

## Known gaps

- Three long pages are split candidates:
  [Direct AMM Swap Builders](direct_amm_swap_builders_7e01f9e795e849b4.md),
  [Jito/Helius Sender Integration](jito_helius_sender_integration_f8f8603743d84b21.md)
  and, in `safety_and_quality_controls/`,
  [In-House Token Security Checks](../safety_and_quality_controls/inhouse_security_checks_cec36d1001334399.md).
