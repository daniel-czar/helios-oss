---
id: f3c000c1566f4769
kind: kb
title: "USD1 Settlement Operations"
created: 2026-04-19
updated: 2026-05-04
domain: technical
subsystem: trading_and_execution
doc_role: reference
canon_status: current
summary: "Operational requirements for USD1 as a stable settlement rail alongside USDC and SOL. USD remains the unit of account; USDC + USD1 share a single stable bucket."
tags: [trading, usd1, settlement, stable, rail]
projects: [project_helios]
code_paths:
  - helios/trading/
links:
  - rel: see_also
    id: 3d7535bb537549eb
    note: "KB: Multi-Currency Trading (USDC + SOL)"
---

# Knowledge Base -- USD1 Settlement Operations

## 0. Overview

This article covers operational requirements for enabling USD1 as a stable settlement rail in the Helios trading service. USD1 settlement allows direct `USD1 -> token` entries and `token -> USD1` exits for USD1-quoted pools, alongside existing USDC and SOL paths.

USD remains the unit of account. USDC and USD1 are settlement rails inside a single stable bucket.

---

## 1. Prerequisites Before Enabling USD1 Settlement

All of the following must be true before setting `ENABLE_USD1_SETTLEMENT=true`:

1. **WS1 market-data parity complete**: `PriceResolver` must support USD1-quoted pools for `liquidity_usd` and token pricing. Without this, `PriceMonitorTask` cannot monitor USD1 positions.

2. **Database migration applied**: The schema must include:
   - `execution_intents.settlement_mint` and `execution_intents.intent_scope`
   - `open_positions.settlement_mint`
   - `trading_inventory_log.usd1_balance_lamports`, `.aggregate_stable_nav_usd`, `.stablecoin_operational_floor_usd`, `.usdc_floor_ratio`, `.usd1_floor_ratio`

3. **Wallet ATAs exist**: The trading wallet must hold Associated Token Accounts for both USDC and USD1. Startup verification will fail if any configured stable rail ATA is missing.

4. **Provider route support**: The configured swap provider must support all four maintenance directions:
   - `USD1 -> WSOL` and `WSOL -> USD1` (top-level rebalance)
   - `USDC -> USD1` and `USD1 -> USDC` (stable-bucket rebalance)
   These are verified at startup via route probes.

5. **Stable bucket shares sum to 1.0**: `USDC_SHARE_STABLE_BUCKET + USD1_SHARE_STABLE_BUCKET` must equal `1.0` within tolerance. Config validation rejects invalid sums at startup.

---

## 2. Configuration Reference

| Variable | Default | Description |
|----------|---------|-------------|
| `ENABLE_USD1_SETTLEMENT` | `true` | Master switch for USD1 settlement |
| `USDC_SHARE_STABLE_BUCKET` | `0.50` | USDC target share within the stable bucket |
| `USD1_SHARE_STABLE_BUCKET` | `0.50` | USD1 target share within the stable bucket |
| `MIN_STABLECOIN_OPERATIONAL_FLOOR_USD` | `0.0` | Per-rail minimum operational balance (USD) |
| `REBALANCE_CHECK_INTERVAL_SECONDS` | `21600` | Rebalance cadence (6 hours) |
| `REBALANCE_DRIFT_THRESHOLD_PCT` | `0.10` | Drift threshold before rebalance triggers |
| `MAINTENANCE_UNKNOWN_VERIFICATION_TIMEOUT_SECONDS` | `900` | Max age before unknown-verification maintenance intents escalate |

---

## 3. What Healthy Rail State Looks Like

When USD1 settlement is healthy, operators should see:

- **Prometheus gauges**:
  - `stablecoin_operational_floor_ratio{mint=<USD1_MINT>}` consistently above `1.0`
  - `stablecoin_operational_floor_breach{mint=<USD1_MINT>}` at `0`
  - `inventory_usd1_lamports` reflects expected USD1 holdings
  - `inventory_nav_usd` reflects total portfolio NAV

- **Logs**: Periodic inventory snapshots showing non-zero USD1 balance.

- **Trade execution**: USD1-quoted BUY signals execute directly as `USD1 -> token`. Matching-quote exits return to USD1.

- **Maintenance**: Stable-bucket rebalance triggers when USDC/USD1 drift exceeds threshold. Top-level SOL/stable rebalance uses the most overweight/underweight rail.

---

## 4. Failure Surfaces and What They Mean

### 4.1 Rail Floor Health Signal

- **Symptom**: `stablecoin_operational_floor_breach{mint=<USD1_MINT>}` = `1`
- **Effect**: The USD1 rail is below its configured operational floor. The runtime does not emit a dedicated `RAIL_BELOW_OPERATIONAL_FLOOR` trade-skip reason today; instead, operators should read the floor gauges as the rail-health signal and the trade-skip reason as the concrete runtime outcome.
- **Resolution**: Background maintenance will attempt to rebalance. If rebalance cannot run or the gauge stays breached, manual wallet top-up may be needed.

### 4.2 Trade Skip: Runtime Rail Inventory Reasons

- **Symptom**: `trade_skip_total{side="BUY", quote="USD1", reason="USD1_INVENTORY_UNAVAILABLE"}` incrementing
- **Effect**: Fresh wallet balances for the USD1 rail were unavailable, or the USD1 rail could not be represented in the spendable-inventory snapshot.
- **Resolution**: Check wallet-cache freshness, RPC health, and whether the USD1 rail is present in the inventory snapshot.

- **Symptom**: `trade_skip_total{side="BUY", quote="USD1", reason="INSUFFICIENT_USD1_SPENDABLE_INVENTORY"}` incrementing
- **Effect**: The USD1 rail exists, but spendable capacity is negative after subtracting outstanding rail locks and the configured operational floor.
- **Resolution**: Wait for outstanding intents to reconcile, reduce `MIN_STABLECOIN_OPERATIONAL_FLOOR_USD` if appropriate, or top up the USD1 rail.

### 4.3 Maintenance Swap Failure

- **Symptom**: `maintenance_swap_total{direction=<dir>, result="failure"}` incrementing
- **Effect**: Background rebalance could not execute. Rail drift persists until next cycle.
- **Resolution**: Check provider health, SOL fee buffer, and self-stranding guard. `rebalance_skip_total{reason="SELF_STRAND_GUARD"}` still marks fee-buffer protection, and `rebalance_skip_total{reason="OUTSTANDING_MAINTENANCE_RECOVERY"}` now marks cycles where a previously-sent maintenance intent blocked fresh maintenance work.

### 4.4 Maintenance Recovery Currently Blocking Fresh Swaps

- **Symptom**: `maintenance_recovery_blocked` = `1`
- **Effect**: At least one outstanding maintenance intent is still unresolved enough to block a fresh maintenance action this cycle. This is the direct Prometheus surface for the pre-timeout degraded state that was previously visible only indirectly through logs or inventory side effects.
- **Resolution**: Check `recovery_outcome_total{stage="maintenance_recovery", ...}` and recent logs for the intent id / tx signature. If the gauge remains high and `unknown_timeout_escalated` does not fire, on-chain verification is still pending and the system is intentionally staying conservative.

### 4.5 Maintenance Unknown-Verification Timeout Escalation

- **Symptom**: `recovery_outcome_total{stage="maintenance_recovery", result="unknown_timeout_escalated"}` incrementing. Log line at CRITICAL level.
- **Effect**: A maintenance swap was sent and its tx signature persisted, but on-chain verification remained `unknown` beyond the configured timeout (default 15 minutes). The rail lock has been released and the intent marked failed to prevent indefinite lock stranding.
- **Severity**: HIGH-IMPORTANCE. This event means a real on-chain transaction may exist whose outcome is unknown. Operator must verify the tx signature manually.
- **Resolution**: Check the tx signature on a block explorer. If the tx succeeded, the wallet balance may already reflect the swap (the next inventory snapshot will pick it up). If the tx truly failed or was dropped, no further action is needed beyond acknowledging the alert.

### 4.6 Startup Failure: Missing ATAs

- **Symptom**: Service fails to start with error mentioning missing Associated Token Accounts.
- **Resolution**: Create the missing ATAs for the trading wallet. For USD1: `spl-token create-account <USD1_MINT> --owner <WALLET_PUBKEY>`.

### 4.7 Startup Failure: Route Probe Failure

- **Symptom**: Service fails to start with error about live entry route, live exit route, maintenance route, or missing USD1 probe pool.
- **Resolution**: Verify the swap provider can quote/build `USD1 -> token`, `token -> USD1`, `USDC <-> USD1`, and `stable <-> SOL`, and confirm the database contains at least one active USD1-quoted non-stable pool for startup probing. Temporary provider outages can also surface here.

---

## 5. Recovery and Restart Behavior

- **Outstanding maintenance intents**: On restart, `_reconcile_outstanding_maintenance_intents()` checks all pending maintenance intents. Confirmed txs are reconciled; failed txs release locks; unknown txs are re-checked (and escalated if timed out).

- **Outstanding trade intents**: Startup reconciliation preserves the `settlement_mint` from the original intent. USD1-funded BUY recovery infers the actual stable input rail from on-chain deltas rather than assuming USDC.

- **Startup verification semantics**: Startup status checks now use transaction-history lookup and require the same recovery threshold as steady-state verification: `confirmed` / `finalized`, or at least one confirmation. A merely present-but-unconfirmed status remains a halt/manual-review case.

- **Rail locks**: Pending and unreconciled intents act as rail locks. These survive restart and prevent double-spending during recovery.

---

## 6. Key Metrics Summary

Floor gauges are refreshed on the periodic inventory-snapshot path. They are the authoritative rail-health indicators, but they are not emitted on every trade-decision edge.

| Metric | Labels | Meaning |
|--------|--------|---------|
| `stablecoin_operational_floor_ratio` | `mint` | Rail balance / configured floor (>1.0 = healthy) |
| `stablecoin_operational_floor_breach` | `mint` | 1 if below floor, 0 if healthy |
| `inventory_usd1_lamports` | — | Current USD1 wallet balance |
| `trade_skip_total` | `side`, `quote`, `reason` | Trades skipped by rail/reason. Current USD1 entry reasons include `USD1_INVENTORY_UNAVAILABLE` and `INSUFFICIENT_USD1_SPENDABLE_INVENTORY`. |
| `maintenance_swap_total` | `direction`, `result` | Maintenance swap outcomes |
| `maintenance_recovery_blocked` | — | 1 while outstanding maintenance recovery is blocking fresh maintenance work, 0 when clear |
| `recovery_outcome_total` | `stage`, `result` | Recovery outcomes including `unknown_timeout_escalated` |
| `rebalance_skip_total` | `reason` | Rebalance operations skipped. Maintenance-related reasons now include `SELF_STRAND_GUARD` and `OUTSTANDING_MAINTENANCE_RECOVERY`. |
| `rebalance_triggered_total` | `direction` | Rebalance operations triggered |
