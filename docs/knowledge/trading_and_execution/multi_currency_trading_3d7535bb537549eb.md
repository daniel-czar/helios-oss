---
id: 3d7535bb537549eb
kind: kb
title: "Multi-Currency Trading (USDC + SOL) — Architecture & Operations"
created: 2025-11-30
updated: 2026-05-04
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
    heading: "3. Core Concepts & Model"
---

# Knowledge Base – Multi-Currency Trading (USDC + SOL)

## 0. Overview

**Summary (1–3 sentences):**
This article explains how Project Helios implements dual-currency trading (USDC + SOL) while keeping USD as the unit of account. It covers the core architecture (bankroll ledger, wallet cache, executor behavior, and live BUY capital source), critical safety invariants, and where recent fixes adjusted logging, metrics, and runtime wiring.

**Scope:**
- Trading service only (`helios/trading/*`, `helios/database/trading.py`).
- Focus on BUY entries (Two-Phase Reservation + execution) and inventory management (SOL/USDC holdings).
- Does not cover prediction generation, RPC pipeline ingestion, or price monitor exit logic in depth.

**Non-goals:**
- Full executor AMM internals (`direct_swap` builders) and Jito integration.
- Detailed PnL analytics beyond what is persisted into `executed_trades`.

---

## 1. Definitions & Terminology

- **Unit of Account (USD)** — All bankroll, risk, PnL, and sizing decisions are expressed in USD, even when trades execute in SOL.
- **Quote-as-base execution** — The system uses the pool’s quote token as the input currency for swaps (USDC for USDC-quoted pools, SOL for SOL-quoted pools).
- **Two-Phase Reservation Protocol** — Ledger-based capital management: PENDING reservation created before execution; then COMMITTED or ROLLED_BACK afterward, with crash-safe reconciliation.
- **WalletBalanceCache** — In-process, 15s TTL cache for wallet USDC/SOL balances, backed by RPC, used for inventory checks, reconciliation, and logging. Phase C live sizing currently bypasses this TTL by calling `get_fresh_balances()` for each wallet-reconciled capital snapshot, so TTL remains a cached/observational-path control rather than the Phase C staleness lever.
- **Live BUY capital source** — Feature-flagged source for BUY approval, sizing, and reservation-time revalidation. `ledger` preserves the legacy path; `wallet_reconciled` uses a typed deployable-capital snapshot derived from wallet spendability, unbacked pending reservations, and reserve policy.
- **Deployable capital** — `wallet_spendable_capital_usd - unbacked_pending_reservations_total_usd - MIN_RESERVE_CAPITAL_USD`, clamped at zero when wallet-reconciled sizing is enabled.
- **Fee buffer** — Minimum SOL required for fees (`SOL_MIN_FEE_BUFFER_LAMPORTS`); if breached, the system halts new trading to avoid self-stranding.
- **Rebalancing** — Periodic SOL/USDC allocation adjustment to target `TARGET_SOL_ALLOCATION_PCT`, subject to drift and self-stranding guards.

---

## 2. Background & Context

- Original trading was USDC-only, with USD as both unit of account and execution currency.
- Many pools are SOL-quoted; trading them via USDC requires extra hops (USDC→SOL→token), increasing fees and failure surface.
- The multi-currency design introduces SOL as an execution currency *only where it reduces hops*, while:
  - Keeping USD as the risk and PnL frame of reference.
  - Preserving crash safety and observability.
- The implementation was governed by a private specification; its evaluation,
  fixes, and retrospective records are withheld from this reference release.

---

## 3. Core Concepts & Model

- **USD accounting ledger, feature-flagged live capital source**
  - **Accounting budget (USD)** is still persisted in `trading_bankroll` and managed by `BankrollManager` (`helios/trading/bankroll.py`); commit/rollback/settlement semantics continue to use the ledger.
  - **Live BUY budget (USD)** can now come from either:
    - legacy `ledger` sizing: `max(0, trading_bankroll - MIN_RESERVE_CAPITAL_USD)`
    - `wallet_reconciled` sizing: typed deployable capital derived from wallet spendability, unbacked pending reservations, and reserve policy
  - **Inventory (USDC/SOL)** lives in the on-chain wallet; `WalletBalanceCache` exposes it as lamports and backs inventory checks, reconciliation, and heartbeat/metrics surfaces.

- **Two-Phase Reservation Protocol**
  - Phase 1 (reserve): `reserve_capital_atomic(amount_usd, prediction_pool_address)` creates a PENDING row in `capital_reservations`.
  - Phase 2 (execute): Execution runs without DB locks; any failure results in immediate rollback to ROLLED_BACK.
  - Phase 3 (reconcile): On success, `commit_reservation(reservation_id, actual_cost_usd)` transitions the reservation to COMMITTED and decrements `trading_bankroll.balance_usd`.
  - On crash, startup reconciliation inspects reservations + `predictions_outbox.pending_tx_sig` and either rolls them back, marks expired no-signature intents failed, or halts on ambiguity.
  - In wallet-reconciled mode, reservation creation revalidates against the current live-buy capital snapshot before inserting a new PENDING row; successful commit/settlement still flows through the ledger path.

- **Quote detection**
  - `TradingDataAccess.get_and_lock_unprocessed_predictions` joins `predictions_outbox` with `pools` to bring in `p.token2_address AS quote_mint`.
  - Downstream code treats `quote_mint` as the authoritative quote token for routing and sizing.

- **Fail-safe semantics**
  - **BUY, SOL-quoted:** must have a best-effort SOL price to size the trade; if unavailable, skip and rollback.
  - **SELL:** always execute when technically possible; PnL may use fallback/estimated FX but execution is prioritized.
  - **Fee buffer:** if SOL fee balance is too low, system halts new entries (and reports via metrics) rather than risking stranded positions.

---

## 4. How It Works (Mechanics)

### 4.1 Flow Overview (Entry)

1. **Claim (Phase 1)** — `TradingWorker._claim_batch()`
   - Claims predictions from `predictions_outbox` using `SELECT ... FOR UPDATE SKIP LOCKED`.
   - Applies freshness checks (with liquidity override) and returns a batch of prediction dicts including `quote_mint`.

2. **Decide & Execute (Phase 2)** — `EntryProcessor.process()`
   - **Decision**: `DecisionAndRiskEngine.should_buy(prediction)` determines whether to open a position and at what USD size. In `wallet_reconciled` mode it computes one shared `LiveBuyCapitalSnapshot` and reuses it for both approval and final sizing.
   - **Security**: `TradeScreener` runs external security checks (TokenSniffer/RugCheck).
   - **Reservation**: `BankrollManager.reserve_capital_atomic(trade_size_usd, pool_address)` creates a PENDING ledger entry if sufficient budget remains. In legacy mode the check is ledger minus reserve minus pending reservations; in wallet-reconciled mode it fails closed on degraded snapshots and revalidates against current deployable capital.
   - **Execution Intent**: `TradingDataAccess.create_execution_intent` records an intent row for crash recovery.
   - **Execution**:
     - USDC-quoted: uses `TradeExecutionHandler` → `JupiterExecutor.buy` with USDC as input.
     - SOL-quoted (when `ENABLE_SOL_INPUT` is true): `_prepare_sol_execution` uses SOL price + wallet cache to size and validate SOL inventory, then `_execute_sol_buy` executes a buy.
   - **Pending signature**: `update_pending_tx_sig` stores an opaque `pending_*` signature, then the real `tx_sig` once known; this drives reconciliation.

3. **Reconcile (Phase 3)** — `ReconciliationHandler.reconcile_batch()`
   - For successful executions:
     - Validates or reconstructs the receipt (via `RecoveryManager` if needed).
     - Creates an `open_positions` row.
     - Commits the reservation (`BankrollManager.commit_reservation`).
     - Logs the BUY via `ExecutedTradesLogger.log_buy(...)`.
   - For failed executions:
     - Ensures reservations are rolled back (Phase 2 already does this; Phase 3 has a safety net).
   - Clears claims and marks predictions processed/failed/blocked.

### 4.2 Bankroll & Reservation Ledger

- Schema (`scripts/migrations/versions/303de0c61002_add_multi_currency_trading_support.py`):
  - `capital_reservations` with `status = {PENDING, COMMITTED, ROLLED_BACK}` and a **partial unique index** on `(prediction_pool_address) WHERE status = 'PENDING'`.
  - `executed_trades` extended with `fee_sol_lamports`, `fee_usd`, `fee_estimated`, `fx_rate`, `fx_estimated`.
  - `trading_inventory_log` for periodic inventory snapshots.

- DAL (`helios/database/trading.py`):
  - `create_capital_reservation`, `rollback_capital_reservation`, `commit_capital_reservation` implement the state transitions and atomic balance updates.
  - `get_pending_reservations_total` feeds into `BankrollManager.get_available_capital_with_reservations()` for legacy ledger-mode enforcement.
  - `get_unbacked_pending_reservations_total` complements `get_unreconciled_rail_locks()` for Phase C so each PENDING reservation is subtracted exactly once from wallet-reconciled deployable capital.

- BankrollManager (`helios/trading/bankroll.py`):
  - `reserve_capital_atomic` checks `(balance - min_reserve - sum_pending) >= amount_usd` before inserting a PENDING reservation.
  - `commit_reservation` updates both reservation status and `trading_bankroll.balance_usd` in a single CTE statement.
  - `book_revenue` handles SELL proceeds without reservations.
  - In wallet-reconciled mode, `reserve_capital_atomic` rejects degraded/unavailable live-buy snapshots with `capital_snapshot_unavailable` instead of silently falling back to ledger math.

### 4.3 WalletBalanceCache & Inventory

- `WalletBalanceCache` (`helios/trading/wallet.py`):
  - Uses `AsyncClient.get_balance(wallet_pubkey)` for native SOL and `get_token_account_balance(ATA)` for USDC.
  - Caches lamports for both, with a TTL (`WALLET_BALANCE_CACHE_TTL_SECONDS`, default 15s).
  - `invalidate()` forces a refresh on next access; used post-trade.
  - Phase C live sizing does not currently use the cached TTL path: `LiveBuyCapitalProvider` calls `get_fresh_balances()` through `collect_wallet_spendable_capital_breakdown()`, so BUY approval/sizing and reservation-time revalidation are freshness-first and pay the fresh-RPC dependency each time.

- Wiring (`helios/trading/main.py` and `helios/trading/worker.py`):
  - `TradingService.initialize()` creates a single `WalletBalanceCache` bound to the trading wallet and executor RPC client.
  - `TradingWorker` receives `wallet_cache` and passes it to `EntryProcessor`.
  - `EntryProcessor._prepare_sol_execution` and `TradingWorker._log_inventory_snapshot` use the cache for SOL/USDC balances.

### 4.4 Fee Buffer & Rebalancing

- **Fee buffer gate** (`helios/trading/worker.py`):
  - `_check_fee_buffer` runs at the top of the worker loop when `ENABLE_SOL_INPUT` is true and a wallet cache is available.
  - It requires a strict fresh SOL read; if that fresh read is unavailable, the worker halts new entries rather than trusting stale warm cache data.
  - If `sol_balance < SOL_MIN_FEE_BUFFER_LAMPORTS`, it:
    - Logs a critical message.
    - Increments `system_halt_total{reason="FEE_BUFFER_BREACH"}` via `TradingMetricsManager.increment_system_halt`.
    - Marks the worker as not running (no new entries).

- **Rebalancing** (`TradingWorker._check_and_rebalance`):
  - Periodic check based on `REBALANCE_CHECK_INTERVAL_SECONDS`.
  - Computes NAV in USD from a strict fresh SOL/USDC wallet snapshot plus the price oracle.
  - If a fresh inventory snapshot is unavailable, the rebalance check logs and skips rather than using stale cached balances.
  - If drift from `TARGET_SOL_ALLOCATION_PCT` exceeds `REBALANCE_DRIFT_THRESHOLD_PCT` and NAV is above a minimum, it logs that a rebalance is needed.
  - A self-stranding guard ensures `(sol_lamports - estimated_fee) > SOL_MIN_FEE_BUFFER_LAMPORTS` before any hypothetical swap.
  - Metrics record `rebalance_skip_total{reason="SELF_STRAND_GUARD"}` and `rebalance_triggered_total{direction="BUY_SOL"|"SELL_SOL"}`.

### 4.5 Metrics & Observability

- **TradingMetricsManager** (`helios/trading/metrics.py`) now exposes:
  - `increment_trade_skip(side, quote, reason)` → `trade_skip_total{side,quote,reason}`.
  - `increment_rebalance_skip(reason)` → `rebalance_skip_total{reason}`.
  - `increment_rebalance_triggered(direction)` → `rebalance_triggered_total{direction}`.
  - `increment_system_halt(reason)` → `system_halt_total{reason}`.
  - `increment_reservation_revalidation_reject(reason)` → `reservation_revalidation_reject_total{reason}`.
  - live-buy gauges for:
    - `live_buy_deployable_capital_usd`
    - `live_buy_unbacked_pending_reservations_usd`
    - `live_buy_capital_degraded`
    - `live_buy_capital_source{source=...}`

- Call sites:
  - `EntryProcessor._prepare_sol_execution` uses `increment_trade_skip` for SOL-quoted BUY skips (price unavailable, insufficient SOL).
  - `TradingWorker` uses `increment_rebalance_skip`, `increment_rebalance_triggered`, and `increment_system_halt` around rebalancing and halt conditions.
  - `EntryProcessor` increments `reservation_revalidation_reject_total{reason=...}` when reservation-time capital revalidation vetoes a BUY after earlier approval.
  - Heartbeat now distinguishes ledger bankroll, capital source, deployable capital, wallet spendable capital, unbacked pending reservations, and degraded snapshot state. In wallet-reconciled mode, failed direct ledger comparisons remain visible as unavailable rather than being backfilled from cached ledger reads.

### 4.6 FX / Fee Logging

- **Executor** (`helios/trading/executor.py`) returns `TradeReceipt` with:
  - `tx_sig`, `price_usd`, `qty_in`, `qty_out`, `fee_lamports`, `input_mint`, `output_mint`, `slippage_bps`, `slot`, `block_time`.
  - For SOL-quoted routes, upstream logic can augment the receipt with `fx_rate` and `fx_estimated`.

- **Logger** (`helios/trading/logger.py`):
  - `log_buy` / `log_sell` convert `fee_lamports` to `fee_usd` and attach `fee_usd` to the receipt before calling `_execute_*_log`.
  - `_execute_buy_log` and `_execute_sell_log`:
    - Quantize `qty` and `price_usd`.
    - Normalize integer metadata (`slot`, `block_time`, `slippage_bps`).
    - Persist `fee_sol_lamports`, `fee_usd`, `fee_estimated`, `fx_rate`, `fx_estimated` alongside the trade.
  - This ensures the schema from the migration is actually populated and supports accurate audit/PnL over SOL routes.

---

## 5. Examples & Use Cases

- **Example A: USDC-quoted BUY (USDC input only)**
  - Quote mint is USDC; `ENABLE_SOL_INPUT` flag is irrelevant.
  - Reservation occurs in USD; executor performs USDC→token swap; logger records:
    - `fee_sol_lamports` (priority fee), `fee_usd` (via oracle), `fx_rate = NULL`.
  - Wallet cache is unused in execution but participates in periodic inventory logging.

- **Example B: SOL-quoted BUY with sufficient SOL and fresh price**
  - `quote_mint` is WSOL; `ENABLE_SOL_INPUT=true`.
  - `_prepare_sol_execution`:
    - Calls `get_best_effort_sol_usd()`, checks staleness vs thresholds.
    - Converts USD trade size to SOL lamports.
    - Calls a strict fresh SOL inventory read to ensure `sol_lamports >= trade + fee buffer`; if the fresh read is unavailable, the trade is skipped fail-closed.
  - `_execute_sol_buy`:
    - Delegates to `TradeExecutionHandler.execute_sol_buy` → `JupiterExecutor.buy_with_sol` (WSOL → token via `direct_swap` builders).
    - Records `entry_fx_rate` / `entry_fx_estimated` on the ProcessingResult.
    - Augments the executor receipt with `fx_rate` and `fx_estimated` so `ExecutedTradesLogger` can persist FX columns for the entry.

- **Example C: Low SOL fee buffer**
  - `ENABLE_SOL_INPUT=true`.
  - Fee buffer check sees `sol_balance < SOL_MIN_FEE_BUFFER_LAMPORTS`.
  - Worker logs a critical message, records `system_halt_total{reason="FEE_BUFFER_BREACH"}`, and stops processing new entries until SOL is replenished.

---

## 6. Pitfalls & Gotchas

- **Enabling SOL input too early**
  - `ENABLE_SOL_INPUT` is now part of the production-standard runtime. If operators disable it explicitly, they should also expect the live trading universe to contract back away from SOL-quoted pools.

- **Assuming FX fields are always present**
  - USDC-quoted trades have `fx_rate = NULL` and `fx_estimated = FALSE` today; consumers of `executed_trades` must handle `NULL` FX gracefully.

- **Metrics vs mocks in tests**
  - Many tests inject AsyncMocks for metrics, so regressions in `TradingMetricsManager` may not be caught unless you add explicit tests for the new methods.

- **Wallet cache staleness**
  - Wallet balances are cached with TTL for routine access and logging, but the SOL entry gate, fee-buffer gate, and rebalance decision path now use strict fresh reads rather than stale fallback. Inventory snapshot logging still uses the cached path because it is observational rather than approval-critical.
  - `LIVE_BUY_CAPITAL_SOURCE=wallet_reconciled` currently follows the same freshness-first posture: Phase C sizing calls the fresh wallet-read path directly, so changing `WALLET_BALANCE_CACHE_TTL_SECONDS` does not change BUY approval/sizing staleness today.

---

## 7. FAQ

- **Q: Why not track SOL exposure in the bankroll directly?**
  **A:** The bankroll is intentionally USD-only to keep risk budgeting simple and avoid coupling to inventory fluctuations. SOL exposure is handled via periodic rebalancing and inventory logging, not by changing the core risk budget semantics.

- **Q: What happens if the logger fails to compute `fee_usd`?**
  **A:** The logger catches fee-oracle failures, logs an error, and defaults `fee_usd` to 0 while still persisting the trade; this preserves execution history while signaling a monitoring issue.

- **Q: How are PENDING reservations cleaned up if the worker crashes?**
  **A:** At startup, `_reconcile_stuck_reservations_on_startup` inspects `capital_reservations` joined with `predictions_outbox.pending_tx_sig` and `open_positions`. Reservations with unknown/ambiguous real signatures or fresh no-signature intents cause a halt; those clearly failed, expired past the intent timeout without a durable signature, or lacking any unreconciled intent are rolled back and predictions marked skipped.

- **Q: Does wallet-reconciled sizing retire the ledger bankroll?**
  **A:** No. Phase C changes the source used for live BUY approval, sizing, and reservation-time revalidation, but ledger accounting still drives reservation commit, settlement, and realized-PnL bookkeeping.

---

## 8. References

- Spec: not distributed
- Analysis: not distributed
- Retro: not distributed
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
