---
id: 3d7535bb537549eb
kind: kb
title: "Multi-Currency Trading (USDC + SOL) — Architecture & Operations"
created: 2025-11-30
updated: 2026-12-01
domain: technical
subsystem: trading_and_execution
doc_role: concept
canon_status: current
summary: "Operational shape for mixed quote-currency trading flows: USDC and SOL settlement rails, wallet caches, metric semantics."
tags: [trading, currency, usdc, sol, settlement, wallet]
projects: [project_helios]
code_paths:
  - helios/trading/
  - helios/trading/tasks/
anchors:
  - id: 3d7535bb537549eb
    key: concepts
    heading: "Core model"
---

# Multi-currency trading (USDC and SOL)

The Helios trading service executes trades in USDC or SOL and keeps USD as the
unit of account: bankroll, risk, PnL and sizing decisions are all in USD, even
when a trade executes in SOL. Swaps use the pool's quote token as the input
currency ("quote-as-base execution"): USDC for USDC-quoted pools, SOL for
SOL-quoted pools.

Trading was originally USDC-only, with USD as both unit of account and
execution currency. Many pools are SOL-quoted, and trading them through USDC
needs extra hops (USDC→SOL→token) that add fees and failure surface. SOL is
therefore an execution currency *only where it reduces hops*; USD stays the
frame of reference for risk and PnL, and crash safety and observability are
preserved. A private specification governed the implementation; its
evaluation, fixes and retrospective records are withheld from this reference
release.

This page covers the trading service (`helios/trading/*`,
`helios/database/trading.py`): BUY entries (reservation and execution) and
SOL/USDC inventory. It does not cover in depth prediction generation, RPC
pipeline ingestion, price monitor exit logic, the executor's AMM internals
(`direct_swap` builders), Jito integration, or PnL analytics beyond what is
persisted into `executed_trades`. See also
[USD1 settlement operations](usd1_settlement_operations_f3c000c1566f4769.md).

## Core model

**Accounting ledger.** The accounting budget (USD) is persisted in
`trading_bankroll` and managed by `BankrollManager`
(`helios/trading/bankroll.py`). Reservation commit, rollback, settlement and
realized-PnL bookkeeping always go through the ledger.

**Live BUY capital source.** A feature flag, `LIVE_BUY_CAPITAL_SOURCE`,
selects the source for BUY approval, sizing and reservation-time
revalidation:

| Source | Live BUY budget (USD) |
| :-- | :-- |
| `ledger` (legacy path) | `max(0, trading_bankroll - MIN_RESERVE_CAPITAL_USD)` |
| `wallet_reconciled` | deployable capital, `wallet_spendable_capital_usd - unbacked_pending_reservations_total_usd - MIN_RESERVE_CAPITAL_USD`, clamped at zero; taken from a typed snapshot of wallet spendability, unbacked pending reservations and reserve policy |

The code calls wallet-reconciled sizing "Phase C". It does not retire the
ledger bankroll: it changes only the source for live BUY approval, sizing and
reservation-time revalidation.

**Why the bankroll stays USD-only.** Tracking SOL exposure in the bankroll
directly was rejected. A USD-only bankroll keeps risk budgeting simple and
avoids coupling it to inventory fluctuations. Periodic rebalancing and
inventory logging handle SOL exposure instead, and the core risk-budget
semantics stay unchanged.

**Quote detection.** `TradingDataAccess.get_and_lock_unprocessed_predictions`
joins `predictions_outbox` with `pools` to bring in
`p.token2_address AS quote_mint`. Downstream code treats `quote_mint` as the
authoritative quote token for routing and sizing.

**Fail-safe semantics.**

- **BUY, SOL-quoted:** needs a best-effort SOL price to size the trade;
  without one, the BUY is skipped and the reservation rolled back.
- **SELL:** always executes when technically possible. PnL may use fallback or
  estimated FX, but execution comes first.
- **Fee buffer:** a low SOL fee balance halts new entries; see
  [Fee buffer and rebalancing](#fee-buffer-and-rebalancing).

## Capital reservations

The two-phase reservation protocol manages capital through the ledger: a
PENDING reservation is created before execution and becomes COMMITTED or
ROLLED_BACK afterwards, with crash-safe reconciliation at startup.

- **Reserve.** `reserve_capital_atomic(amount_usd, prediction_pool_address)`
  creates a PENDING row in `capital_reservations` if enough budget remains.
  In ledger mode, `reserve_capital_atomic` checks
  `(balance - min_reserve - sum_pending) >= amount_usd`. In wallet-reconciled
  mode it revalidates against the current live-buy capital snapshot before
  inserting the row, and it rejects degraded or unavailable snapshots with
  `capital_snapshot_unavailable` instead of silently falling back to ledger
  math.
- **Execute.** Execution runs without DB locks. Any failure rolls the
  reservation back to ROLLED_BACK at once.
- **Commit.** On success,
  `commit_reservation(reservation_id, actual_cost_usd)` moves the reservation
  to COMMITTED and decrements `trading_bankroll.balance_usd`;
  `commit_reservation` updates both in a single CTE statement.
- **SELL proceeds** are booked by `book_revenue`, without a reservation.

**After a crash**, startup reconciliation
(`_reconcile_stuck_reservations_on_startup`) inspects `capital_reservations`
joined with `predictions_outbox.pending_tx_sig` and `open_positions`:

- reservations with unknown or ambiguous real signatures, or with fresh
  no-signature intents, halt the worker;
- reservations that clearly failed, that expired past the intent timeout
  without a durable signature, or that lack any unreconciled intent are rolled
  back and their predictions marked skipped (`skipped = TRUE`, via
  `clear_claims_and_mark_failed`); expired no-signature intents are marked
  failed.

**Schema** (`scripts/migrations/versions/303de0c61002_fixed_multi_currency_trading_support.py`):

- `capital_reservations` with `status = {PENDING, COMMITTED, ROLLED_BACK}` and
  a **partial unique index** on `(prediction_pool_address) WHERE status = 'PENDING'`;
- `executed_trades` extended with `fee_sol_lamports`, `fee_usd`,
  `fee_estimated`, `fx_rate`, `fx_estimated`;
- `trading_inventory_log` for periodic inventory snapshots.

**DAL** (`helios/database/trading.py`):

- `create_capital_reservation`, `rollback_capital_reservation` and
  `commit_capital_reservation` implement the state transitions and atomic
  balance updates.
- `get_pending_reservations_total` feeds
  `BankrollManager.get_available_capital_with_reservations()` for ledger-mode
  enforcement.
- `get_unbacked_pending_reservations_total` complements
  `get_unreconciled_rail_locks()` in Phase C, so each PENDING reservation is
  subtracted exactly once from wallet-reconciled deployable capital.

## Entry flow

1. **Claim (Phase 1)** — `TradingWorker._claim_batch()` claims predictions
   from `predictions_outbox` with `SELECT ... FOR UPDATE SKIP LOCKED`, applies
   freshness checks (with a liquidity override) and returns a batch of
   prediction dicts that include `quote_mint`.
2. **Decide and execute (Phase 2)** — `EntryProcessor.process()`:
   - **Decision:** `DecisionAndRiskEngine.should_buy(prediction)` decides
     whether to open a position and at what USD size. In `wallet_reconciled`
     mode it computes one shared `LiveBuyCapitalSnapshot` and reuses it for
     approval and final sizing.
   - **Security:** `TradeScreener` runs the in-house token safety checks
     (`TokenSafetyChecker`).
   - **Reservation:**
     `BankrollManager.reserve_capital_atomic(trade_size_usd, pool_address)`
     creates the PENDING entry, as described under
     [Capital reservations](#capital-reservations).
   - **Execution intent:** `TradingDataAccess.create_execution_intent` records
     an intent row for crash recovery.
   - **Execution, USDC-quoted:** `TradeExecutionHandler` → `JupiterExecutor.buy`
     with USDC as input. The wallet cache plays no part in this execution, and
     `ENABLE_SOL_INPUT` is irrelevant to it.
   - **Execution, SOL-quoted** (with `ENABLE_SOL_INPUT=true`):
     `_prepare_sol_execution` calls `get_best_effort_sol_usd()` and checks
     staleness against thresholds, converts the USD trade size to SOL
     lamports, and makes a strict fresh SOL inventory read to ensure
     `sol_lamports >= trade + fee buffer`. If the fresh read is unavailable,
     the trade is skipped fail-closed. `_execute_sol_buy` then delegates to
     `TradeExecutionHandler.execute_sol_buy` → `JupiterExecutor.buy_with_sol`
     (WSOL → token via `direct_swap` builders), records `entry_fx_rate` /
     `entry_fx_estimated` on the ProcessingResult, and adds `fx_rate` and
     `fx_estimated` to the executor receipt so that `ExecutedTradesLogger` can
     persist the entry's FX columns.
   - **Pending signature:** `update_pending_tx_sig` stores an opaque
     `pending_*` signature, then the real `tx_sig` once known; reconciliation
     depends on it.
3. **Reconcile (Phase 3)** — `ReconciliationHandler.reconcile_batch()`:
   - for a successful execution, it validates or reconstructs the receipt
     (through `RecoveryManager` if needed), creates an `open_positions` row,
     commits the reservation (`BankrollManager.commit_reservation`) and logs
     the BUY with `ExecutedTradesLogger.log_buy(...)`;
   - for a failed execution, it makes sure the reservation is rolled back.
     Phase 2 already does this; Phase 3 is a safety net;
   - it clears claims and marks predictions processed, failed or blocked.

## Wallet balance cache

USDC and SOL inventory lives in the on-chain wallet. `WalletBalanceCache`
(`helios/trading/wallet.py`) is an in-process cache of those balances, backed
by RPC. It exposes them as lamports and backs inventory checks,
reconciliation, and the heartbeat and metrics surfaces. It reads native SOL with
`AsyncClient.get_balance(wallet_pubkey)` and USDC with
`get_token_account_balance(ATA)`, and caches both in lamports for
`WALLET_BALANCE_CACHE_TTL_SECONDS` (default 15s). `invalidate()` forces a
refresh on the next access; it runs after each trade.

`TradingService.initialize()` (`helios/trading/main.py`) creates a single
`WalletBalanceCache` bound to the trading wallet and the executor RPC client.
`TradingWorker` (`helios/trading/worker.py`) receives it as `wallet_cache` and
passes it to `EntryProcessor`. `EntryProcessor._prepare_sol_execution` and
`TradingWorker._log_inventory_snapshot` use it for SOL/USDC balances.

The TTL governs only the cached, observational path. Approval-critical paths
make strict fresh reads and never fall back to stale data:

- the SOL entry gate, the fee-buffer gate and the rebalance decision path;
- Phase C live sizing (`LIVE_BUY_CAPITAL_SOURCE=wallet_reconciled`):
  `LiveBuyCapitalProvider` calls `get_fresh_balances()` through
  `collect_wallet_spendable_capital_breakdown()` for each wallet-reconciled
  capital snapshot, so BUY approval, sizing and reservation-time revalidation
  are freshness-first and pay the fresh-RPC dependency every time.

Inventory snapshot logging still uses the cached path, because it is
observational rather than approval-critical. Changing
`WALLET_BALANCE_CACHE_TTL_SECONDS` therefore does not change the staleness of
BUY approval or sizing.

## Fee buffer and rebalancing

**Fee buffer gate** (`helios/trading/worker.py`). The fee buffer is the
minimum SOL kept for fees (`SOL_MIN_FEE_BUFFER_LAMPORTS`); when it is
breached, the system halts new trading, and reports it in metrics, rather than
risk stranding positions. `_check_fee_buffer` runs at the top of the worker
loop when `ENABLE_SOL_INPUT` is true and a wallet cache is available. It
requires a strict fresh SOL read; if that read is unavailable, the worker
halts new entries rather than trust stale warm cache data. If
`sol_balance < SOL_MIN_FEE_BUFFER_LAMPORTS`, the gate:

- logs a critical message;
- increments `system_halt_total{reason="FEE_BUFFER_BREACH"}` through
  `TradingMetricsManager.increment_system_halt`;
- marks the worker as not running, so it takes no new entries.

The worker loop then exits and does not resume, so restart the worker after
topping up SOL; a failed balance read also halts the worker and is recorded
as `system_halt_total{reason="FEE_BUFFER_CHECK_ERROR"}`, not
`FEE_BUFFER_BREACH`.

**Rebalancing** (`TradingWorker._check_and_rebalance`) adjusts the SOL/stable
allocation (the stable bucket is USDC plus USD1 when `ENABLE_USD1_SETTLEMENT`
is on, the default) towards `TARGET_SOL_ALLOCATION_PCT`, subject to drift and
self-stranding guards. It runs every `REBALANCE_CHECK_INTERVAL_SECONDS`:

- It computes NAV in USD from a strict fresh SOL and stable-rail wallet
  snapshot plus the price oracle. Without a fresh snapshot, it logs and skips rather than
  use stale cached balances.
- If drift from `TARGET_SOL_ALLOCATION_PCT` exceeds
  `REBALANCE_DRIFT_THRESHOLD_PCT` and NAV is above a minimum, it plans at
  most one maintenance swap and executes it when `TRADING_DRY_RUN=false`.
- With `TRADING_DRY_RUN=true` (the default), it logs the planned swap at info
  level ("DRY RUN: Skipping maintenance swap"), sends nothing, and waits a
  full `REBALANCE_CHECK_INTERVAL_SECONDS` before it plans again.
- A self-stranding guard requires
  `(sol_lamports - estimated_fee) > SOL_MIN_FEE_BUFFER_LAMPORTS` before any
  swap.
- It records `rebalance_skip_total{reason="SELF_STRAND_GUARD"|"DRY_RUN"}` and
  `rebalance_triggered_total{direction="BUY_SOL"|"SELL_SOL"}`.

## Metrics and heartbeat

`TradingMetricsManager` (`helios/trading/metrics.py`) exposes:

| Method | Metric |
| :-- | :-- |
| `increment_trade_skip(side, quote, reason)` | `trade_skip_total{side,quote,reason}` |
| `increment_rebalance_skip(reason)` | `rebalance_skip_total{reason}` |
| `increment_rebalance_triggered(direction)` | `rebalance_triggered_total{direction}` |
| `increment_system_halt(reason)` | `system_halt_total{reason}` |
| `increment_reservation_revalidation_reject(reason)` | `reservation_revalidation_reject_total{reason}` |

It also sets the live-buy gauges `live_buy_deployable_capital_usd`,
`live_buy_unbacked_pending_reservations_usd`, `live_buy_capital_degraded` and
`live_buy_capital_source{source=...}`.

Call sites:

- `EntryProcessor._prepare_sol_execution` uses `increment_trade_skip` for
  SOL-quoted BUY skips (price unavailable, insufficient SOL).
- `TradingWorker` uses `increment_rebalance_skip`,
  `increment_rebalance_triggered` and `increment_system_halt` around
  rebalancing and halt conditions.
- `EntryProcessor` increments `reservation_revalidation_reject_total{reason=...}`
  when reservation-time capital revalidation vetoes a BUY after earlier
  approval.

The heartbeat distinguishes ledger bankroll, capital source, deployable
capital, wallet spendable capital, unbacked pending reservations and degraded
snapshot state. In wallet-reconciled mode, a failed direct ledger comparison
stays visible as unavailable rather than being backfilled from cached ledger
reads.

## FX and fee logging

The executor (`helios/trading/executor/` package; `TradeReceipt` is defined in
`executor/types.py`) returns a `TradeReceipt` with
`tx_sig`, `price_usd`, `qty_in`, `qty_out`, `fee_lamports`, `input_mint`,
`output_mint`, `slippage_bps`, `slot` and `block_time`. For SOL-quoted routes,
upstream logic can add `fx_rate` and `fx_estimated` to the receipt.

The logger (`helios/trading/logger.py`):

- `log_buy` / `log_sell` convert `fee_lamports` to `fee_usd` and attach
  `fee_usd` to the receipt before calling `_execute_*_log`.
- `_execute_buy_log` and `_execute_sell_log` quantize `qty` and `price_usd`,
  normalize the integer metadata (`slot`, `block_time`, `slippage_bps`), and
  persist `fee_sol_lamports`, `fee_usd`, `fee_estimated`, `fx_rate` and
  `fx_estimated` with the trade. This populates the migration's columns and
  supports accurate audit and PnL over SOL routes.
- If the fee oracle fails, the logger catches the error, logs it, defaults
  `fee_usd` to 0 and still persists the trade. Execution history is kept, and
  the failure surfaces as a monitoring issue.

## Pitfalls

- **Disabling SOL input.** `ENABLE_SOL_INPUT` defaults to `true`, as part of
  the production-standard runtime. Operators who disable it explicitly should
  expect the live trading universe to contract back away from SOL-quoted
  pools.
- **FX fields can be NULL.** A USDC-quoted trade records `fee_sol_lamports`
  (the priority fee) and `fee_usd` (through the oracle), but has
  `fx_rate = NULL` and `fx_estimated = FALSE`. Consumers of `executed_trades`
  must handle `NULL` FX gracefully.
- **Metrics mocks in tests.** Many tests inject AsyncMocks for metrics, so a
  regression in `TradingMetricsManager` may go unnoticed unless you add
  explicit tests for new methods.

## References

- Specification, analysis and retrospective: not distributed.
- Code:
  - `helios/trading/bankroll.py`
  - `helios/database/trading.py`
  - `helios/trading/entry/processor.py`
  - `helios/trading/entry/reconciliation.py`
  - `helios/trading/logger.py`
  - `helios/trading/metrics.py`
  - `helios/trading/wallet.py`
  - `helios/trading/worker.py`
  - `helios/trading/main.py`
