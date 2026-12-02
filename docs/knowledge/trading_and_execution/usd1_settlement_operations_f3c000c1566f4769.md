---
id: f3c000c1566f4769
kind: kb
title: "USD1 Settlement Operations"
created: 2026-04-19
updated: 2026-12-01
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

# USD1 settlement operations

USD1 is a stable settlement rail in the Helios trading service, alongside the
USDC and SOL paths. With it, USD1-quoted pools enter directly as
`USD1 -> token` and exit as `token -> USD1`. USD remains the unit of account;
USDC and USD1 are two rails inside a single stable bucket. The USDC and SOL
model is described in
[Multi-currency trading](multi_currency_trading_3d7535bb537549eb.md).

## Before you enable it

All of these must hold before you set `ENABLE_USD1_SETTLEMENT=true`:

1. **Market-data parity.** `PriceResolver` supports USD1-quoted pools for
   `liquidity_usd` and token pricing. Without it, `PriceMonitorTask` cannot
   monitor USD1 positions.
2. **Migration applied.** The schema includes:
   - `execution_intents.settlement_mint` and `execution_intents.intent_scope`
   - `open_positions.settlement_mint`
   - `trading_inventory_log.usd1_balance_lamports`, `.aggregate_stable_nav_usd`, `.stablecoin_operational_floor_usd`, `.usdc_floor_ratio`, `.usd1_floor_ratio`
3. **Wallet ATAs exist.** The trading wallet holds Associated Token Accounts
   for both USDC and USD1. Startup verification fails if any configured
   stable-rail ATA is missing.
4. **Provider routes.** The configured swap provider supports all four
   maintenance directions, which startup route probes verify:
   - `USD1 -> WSOL` and `WSOL -> USD1` (top-level rebalance)
   - `USDC -> USD1` and `USD1 -> USDC` (stable-bucket rebalance)
5. **Bucket shares sum to 1.0.** `USDC_SHARE_STABLE_BUCKET + USD1_SHARE_STABLE_BUCKET`
   must equal `1.0` within tolerance; config validation rejects other sums at
   startup.

## Configuration

| Variable | Default | Description |
|----------|---------|-------------|
| `ENABLE_USD1_SETTLEMENT` | `true` | Master switch for USD1 settlement |
| `USDC_SHARE_STABLE_BUCKET` | `0.75` when `ENABLE_USD1_SETTLEMENT` (default true), `1.0` otherwise | USDC target share within the stable bucket |
| `USD1_SHARE_STABLE_BUCKET` | `0.25` when `ENABLE_USD1_SETTLEMENT` (default true), `0.0` otherwise | USD1 target share within the stable bucket |
| `MIN_STABLECOIN_OPERATIONAL_FLOOR_USD` | `0.0` | Per-rail minimum operational balance (USD) |
| `REBALANCE_CHECK_INTERVAL_SECONDS` | `21600` | Rebalance cadence (6 hours) |
| `REBALANCE_DRIFT_THRESHOLD_PCT` | `0.10` | Drift threshold before rebalance triggers |
| `MAINTENANCE_UNKNOWN_VERIFICATION_TIMEOUT_SECONDS` | `900` | Max age before unknown-verification maintenance intents escalate |

## Healthy state

- **Gauges:** `stablecoin_operational_floor_ratio{mint=<USD1_MINT>}` stays
  above `1.0`; `stablecoin_operational_floor_breach{mint=<USD1_MINT>}` is
  `0`; `inventory_usd1_lamports` reflects the expected USD1 holdings and
  `inventory_nav_usd` the total portfolio NAV.
- **Logs:** periodic inventory snapshots show a non-zero USD1 balance.
- **Trades:** USD1-quoted BUY signals execute directly as `USD1 -> token`;
  matching-quote exits return to USD1.
- **Maintenance:** with `TRADING_DRY_RUN=false`, a stable-bucket rebalance
  triggers when USDC/USD1 drift exceeds the threshold. The top-level
  SOL/stable rebalance uses the most overweight or underweight rail. With
  `TRADING_DRY_RUN=true` (the default), the worker logs the planned swap and
  records `rebalance_skip_total{reason="DRY_RUN"}` instead.

## Failure modes

| Symptom | Meaning | Action |
| :-- | :-- | :-- |
| `stablecoin_operational_floor_breach{mint=<USD1_MINT>}` = `1` | The USD1 rail is below its configured operational floor. The runtime emits no dedicated `RAIL_BELOW_OPERATIONAL_FLOOR` trade-skip reason: the floor gauges are the rail-health signal, and the trade-skip reason is the concrete runtime outcome. | With `TRADING_DRY_RUN=false`, background maintenance attempts a rebalance. If it cannot run, or the gauge stays breached, a manual wallet top-up may be needed. |
| `trade_skip_total{side="BUY", quote="USD1", reason="USD1_INVENTORY_UNAVAILABLE"}` rising | Fresh wallet balances for the USD1 rail were unavailable, or the rail could not be represented in the spendable-inventory snapshot. | Check wallet-cache freshness, RPC health, and whether the USD1 rail is present in the inventory snapshot. |
| `trade_skip_total{side="BUY", quote="USD1", reason="INSUFFICIENT_USD1_SPENDABLE_INVENTORY"}` rising | The rail exists, but spendable capacity is negative after subtracting outstanding rail locks and the configured operational floor. | Wait for outstanding intents to reconcile, reduce `MIN_STABLECOIN_OPERATIONAL_FLOOR_USD` if appropriate, or top up the USD1 rail. |
| `maintenance_swap_total{direction=<dir>, result="failure"}` rising | A background rebalance could not execute; rail drift persists until the next cycle. | Check provider health, the SOL fee buffer and the self-stranding guard. `rebalance_skip_total{reason="SELF_STRAND_GUARD"}` marks fee-buffer protection; `rebalance_skip_total{reason="OUTSTANDING_MAINTENANCE_RECOVERY"}` marks cycles in which a previously sent maintenance intent blocked fresh maintenance work. |
| `maintenance_recovery_blocked` = `1` | At least one outstanding maintenance intent is unresolved enough to block a fresh maintenance action this cycle. The gauge exposes this pre-timeout degraded state directly in Prometheus. | Check `recovery_outcome_total{stage="maintenance_recovery", ...}` and recent logs for the intent id and tx signature. If the gauge stays high and `unknown_timeout_escalated` does not fire, on-chain verification is still pending and the system is deliberately staying conservative. |
| Service fails to start, citing missing Associated Token Accounts | A configured stable-rail ATA is missing. | Create the missing ATAs for the trading wallet. For USD1: `spl-token create-account <USD1_MINT> --owner <WALLET_PUBKEY>`. |
| Service fails to start, citing the live entry route, live exit route, maintenance route, or a missing USD1 probe pool | A startup route probe failed. Temporary provider outages can also surface here. | Verify that the swap provider can quote and build `USD1 -> token`, `token -> USD1`, `USDC <-> USD1` and `stable <-> SOL`, and that the database holds at least one active USD1-quoted non-stable pool for startup probing. |

### Unknown-verification timeout escalation

**Symptom:**
`recovery_outcome_total{stage="maintenance_recovery", result="unknown_timeout_escalated"}`
rises, with a log line at CRITICAL level.

A maintenance swap was sent and its tx signature persisted, but on-chain
verification stayed `unknown` beyond the configured timeout (default 15
minutes). The runtime has released the rail lock and marked the intent failed,
so the lock cannot strand indefinitely.

> [!WARNING]
> This is a high-importance event: a real on-chain transaction may exist
> whose outcome is unknown. Verify the tx signature manually.

Check the signature on a block explorer. If the transaction succeeded, the
wallet balance may already reflect the swap, and the next inventory snapshot
picks it up. If it failed or was dropped, acknowledge the alert; nothing else
is needed.

## Recovery and restart

- **Outstanding maintenance intents.** On restart,
  `_reconcile_outstanding_maintenance_intents()` checks every pending
  maintenance intent. Confirmed transactions are reconciled, failed ones
  release their locks, and unknown ones are checked again (and escalated if
  timed out).
- **Outstanding trade intents.** Startup reconciliation keeps the
  `settlement_mint` of the original intent. Recovery of a USD1-funded BUY
  infers the actual stable input rail from on-chain deltas instead of
  assuming USDC.
- **Startup verification.** Startup status checks use transaction-history
  lookup and require the same recovery threshold as steady-state
  verification: `confirmed` / `finalized`, or at least one confirmation. A
  status that is present but unconfirmed stays a halt / manual-review case.
- **Rail locks.** Pending and unreconciled intents act as rail locks. They
  survive restart and prevent double-spending during recovery.

## Metrics

The periodic inventory-snapshot path refreshes the floor gauges. They are the
authoritative rail-health indicators, but they are not emitted on every
trade-decision edge.

| Metric | Labels | Meaning |
|--------|--------|---------|
| `stablecoin_operational_floor_ratio` | `mint` | Rail balance / configured floor (>1.0 = healthy) |
| `stablecoin_operational_floor_breach` | `mint` | 1 if below floor, 0 if healthy |
| `inventory_usd1_lamports` | — | Current USD1 wallet balance |
| `trade_skip_total` | `side`, `quote`, `reason` | Trades skipped by rail/reason. USD1 entry reasons include `USD1_INVENTORY_UNAVAILABLE` and `INSUFFICIENT_USD1_SPENDABLE_INVENTORY`. |
| `maintenance_swap_total` | `direction`, `result` | Maintenance swap outcomes |
| `maintenance_recovery_blocked` | — | 1 while outstanding maintenance recovery is blocking fresh maintenance work, 0 when clear |
| `recovery_outcome_total` | `stage`, `result` | Recovery outcomes including `unknown_timeout_escalated` |
| `rebalance_skip_total` | `reason` | Rebalance operations skipped. Maintenance-related reasons include `SELF_STRAND_GUARD`, `OUTSTANDING_MAINTENANCE_RECOVERY` and `DRY_RUN`. |
| `rebalance_triggered_total` | `direction` | Rebalance operations triggered |
