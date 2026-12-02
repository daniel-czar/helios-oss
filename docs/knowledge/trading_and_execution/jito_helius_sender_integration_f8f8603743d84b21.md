---
id: f8f8603743d84b21
kind: kb
title: "Jito/Helius Sender Integration — MEV-Protected Transaction Submission"
created: 2025-11-28
updated: 2026-12-01
domain: technical
subsystem: trading_and_execution
doc_role: concept
canon_status: current
summary: "MEV-protected transaction submission paths: Jito bundle sender, Helius sender, tip calculation, fallback strategy."
tags: [trading, mev, jito, helius, sender, submission, bundle]
projects: [project_helios]
code_paths:
  - helios/trading/
  - helios/trading/tasks/
review_after: 2026-08-04
links:
  - rel: see_also
    id: 433ed3acd37947b7
    note: "KB — Trading Worker Refactor (provides TradeExecutionHandler)"
  - rel: see_also
    id: 575757058c6743ae
    note: "KB — Unified Price Resolver (provides SOL/USD pricing)"
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADRs 130–138 — Trading execution & MEV (Jito/Helius Sender)"
anchors:
  - id: f8f8603743d80001
    key: architecture
    heading: "Architecture"
  - id: f8f8603743d80002
    key: module-structure
    heading: "Modules"
  - id: f8f8603743d80003
    key: tip-strategy
    heading: "Tip calculation"
  - id: f8f8603743d80004
    key: transaction-flow
    heading: "Transaction rewrite"
---

# Jito and Helius Sender integration

The trading executor can submit swaps with MEV protection (protection against
maximal extractable value: profit taken from transaction ordering and
front-running). It adds a Jito tip to the swap transaction and sends it
through a Helius Sender endpoint, which routes it only to Jito-enabled
leaders. The tip escalates across slippage retries and is capped at a share of
the trade value. When the Sender path fails, the executor falls back to
standard RPC behind a circuit breaker that recovers on its own. The feature is
off by default (`JITO_ENABLED=false`).

## Background

Solana is mempool-less: transactions go directly to leaders. Without MEV
protection, searchers who monitor RPC traffic can front-run a trade, a
standard RPC broadcasts the trade to all validators and exposes its intent,
and compute-unit pricing is the only way to prioritise it.

Jito provides:

- **Stake-weighted routing.** Transactions go only to Jito-enabled leaders
  (~90% of stake).
- **Tip accounts.** A Jito tip is a native SOL transfer to a Jito tip account;
  it gives validators an incentive to include the transaction.
- **Bundle isolation.** Transactions are processed atomically, without
  interleaving.

Helius Sender provides Jito-compatible submission without bundle
construction. Regional endpoints (EWR, LAX, FRA, SIN) reduce latency, and the
`/fast` suffix routes through Jito stake-weighted leaders. Sender can inject
the tip instruction automatically; Helios adds it manually, for control.

Design choices:

- **Jito tips, not Jupiter priority fees.** Priority fees use public
  compute-unit pricing and do not route through Jito; Jito tips give actual
  MEV protection.
- **Single transactions, not bundles.** Helios sends single transactions with
  a tip. Single-transaction tips need no Jito bundle account; the tips go to
  the public Jito tip accounts.

Out of scope: bundle construction, atomic arbitrage (searcher functionality),
and changes to the Jupiter swap logic.

## Architecture

```mermaid
flowchart LR
    swap["Swap transaction"] --> check["Jito path available?"]
    check -->|yes| sender["Tip + Helius Sender"]
    check -->|no| rpc["Standard RPC"]
    sender -.->|Sender infra failure| rpc
    sender --> confirm["Confirmation loop"]
    rpc --> confirm
```

`TransactionSender.send_and_confirm()`
(`helios/trading/executor/transaction_sender.py`) chooses the path. It takes the Jito path when Jito is enabled, the trade context is
available and the circuit is closed. The Jito path needs the
`trade_value_usd` parameter; without it, the trade goes through standard RPC.

- **Jito path.** `JitoExecutorIntegration.send_with_mev_protection()`
  calculates the tip from the trade value and the attempt number, rewrites the
  transaction to add the tip instruction, and submits it through Helius
  Sender. A Sender infrastructure failure counts toward the circuit breaker
  (see [Failure handling](#failure-handling)), and the trade falls through to
  standard RPC.
- **Standard RPC path.** The executor deserialises and signs the transaction
  and submits it through cycling RPC endpoints. If Helius Sender is down, the
  trade still executes this way, without MEV protection.
- **Confirmation.** Both paths share one confirmation loop: it polls the
  signature status, probes fallback RPCs after 20 s, and times out after 90 s
  in total.

Jito submission happens in Phase 2 of the three-phase transaction pattern,
outside the database transaction, the same as standard RPC submission.

## Modules

| Component | Module (in `helios/trading/jito/`) | Role | Key methods |
| :-- | :-- | :-- | :-- |
| `JitoExecutorIntegration` | `executor_integration.py` | Holds all Jito logic, runs oracle → strategy → sender, and owns the lightweight circuit breaker for the Jito path. Returns a `(signature, tip_paid)` tuple. | `send_with_mev_protection()`, `is_available()`, `get_circuit_breaker_status()` |
| `JitoTipOracle` | `tip_oracle.py` | Fetches and caches tip percentiles (30 s cache TTL), with fallback values | `get_tip_lamports()`, `get_all_percentiles()` |
| `AdaptiveTipStrategy` | `tip_strategy.py` | Selects the percentile and applies the trade-value cap and the minimum floor | `calculate_tip()` |
| `HeliusSender` | `sender.py` | Rewrites the transaction with the tip, signs it and submits it | `send_with_tip()` |
| — | `constants.py` | Jito tip accounts and API URLs | `TIP_ACCOUNTS`, `JITO_TIP_FLOOR_URL` |

`JupiterExecutor` (an alias of `TradeExecutor` in the `helios/trading/executor/`
package) computes the trade value for the tip cap and takes the `attempt`
parameter; `TransactionSender` (`executor/transaction_sender.py`) holds the
dual-path submission, and `JitoAdapter` (`executor/jito_adapter.py`) wires in
the Jito integration. `helios/trading/common/execution_handler.py` threads `attempt`
through the slippage retry loop, and `helios/config.py` holds the settings.

## Tip calculation

### Escalation

`TradeExecutionHandler._execute_with_retries()` calls the executor with the
attempt number (`executor.buy(..., attempt=N)`). With the default
`SLIPPAGE_RETRY_ENABLED=false`, a trade makes one attempt. With it on, each
`SlippageOnchainError` starts the next attempt, for up to
`SLIPPAGE_RETRY_MAX_ATTEMPTS` (default 4) retries or until the slippage
ceiling, and each attempt takes the next percentile from
`JITO_TIP_PERCENTILES`:

| Attempt | Percentile | Typical Tip | Rationale |
|---------|------------|-------------|-----------|
| 0 | p50 | ~0.00005 SOL | First attempt, median sufficient |
| 1 | p50 | ~0.00005 SOL | Slippage retry, still try cheap |
| 2 | p75 | ~0.0002 SOL | Escalate for priority |
| 3+ | p95 | ~0.001 SOL | Maximum priority |

The same schedule applies to BUYs and SELLs.

### Cap

The tip is the selected percentile, capped at `JITO_MAX_TIP_PCT` (5%) of the
trade value, with a floor of `JITO_MIN_TIP_LAMPORTS`:

```python
# Maximum tip = min(percentile_tip, trade_value * max_pct, cap)
# Where:
#   percentile_tip = oracle.get_tip_lamports(attempt_percentile)
#   max_pct = 5% of trade value (JITO_MAX_TIP_PCT)
#   cap = implicit by percentile (p95 ~0.001 SOL)

# Example: $50 trade at SOL=$250
trade_value_sol = 50 / 250 = 0.2 SOL
max_tip_from_pct = 0.2 * 0.05 = 0.01 SOL (10,000,000 lamports)
p95_tip = ~1,000,000 lamports (0.001 SOL)
actual_tip = min(1_000_000, 10_000_000) = 1,000,000 lamports

# In production:
#   - trade_value_usd comes from the swap's stable leg (USDC/USD1 amount),
#     or from its WSOL leg valued at sol_price_usd
#   - sol_price_usd is resolved via PriceOracle (best-effort SOL/USD feed)
#   - SOL_USD_FALLBACK_DISPLAY is used only as a last-resort safety net
```

The SOL price comes from the shared `PriceOracle` (best-effort SOL/USD). Only
when that is unavailable does `JitoAdapter.get_effective_sol_price()` fall
back to `SOL_USD_FALLBACK_DISPLAY` (default 70.0, env-overridable, in
`helios/config.py`). Update the fallback periodically.

On the aggregator path, `TradeExecutor._calculate_trade_value_usd()` values a
swap with no stable leg but a WSOL leg (token → WSOL exits, WSOL input) at
this same SOL price and passes the price on to the sender. The tip cap is
then the swap's SOL amount × `JITO_MAX_TIP_PCT`, whatever the price's
accuracy. When Jito is not configured (`JitoAdapter.is_configured` is false,
as with the default `JITO_ENABLED=false`), the value is unused and the
method returns 0 for a WSOL leg without looking up a SOL price.

### Tip floors and fallback values

The tip floor is the set of tip percentiles (p25/p50/p75/p95/p99) from Jito's
public API (`JITO_TIP_FLOOR_URL`). `JitoTipOracle` caches it for
`JITO_TIP_CACHE_TTL_SECONDS`. If the API is unavailable, the oracle uses its
last cached values or, if it has none:

| Percentile | Fallback (lamports) | SOL |
|------------|---------------------|-----|
| p25 | 10,000 | 0.00001 |
| p50 | 50,000 | 0.00005 |
| p75 | 200,000 | 0.0002 |
| p95 | 1,000,000 | 0.001 |
| p99 | 10,000,000 | 0.01 |

## Transaction rewrite

`HeliusSender.send_with_tip()` rewrites the swap transaction in eight steps:

```
1. Decode base64 → raw bytes
2. Deserialize VersionedTransaction (solders) → MessageV0
3. Read ALT keys from message.address_table_lookups
4. Fetch each ALT account via RPC (getAccountInfo)
5. Parse ALT data → AddressLookupTableAccount objects
6. Decompile MessageV0 → list of TransactionInstruction
7. Append tip instruction (SystemProgram.transfer to random Jito account)
8. Recompile MessageV0 → sign → serialize → base64 → POST to Sender
```

An Address Lookup Table (ALT) holds compact account references for a
VersionedTransaction. The sender deserialises the message with `solders` and
parses only the ALT account data by hand:

```python
# ALT account data (HeliusSender._parse_alt_addresses):
# [0..56]: header (ALT_HEADER_SIZE_BYTES = 56)
# [56..]:  addresses, 32 bytes each (PUBKEY_SIZE_BYTES)
```

A Solana transaction can be at most **1,232 bytes**. The tip instruction adds
about 50 bytes (one account reference plus the transfer data). The sender
checks the size before submission and raises `TransactionTooLargeError` if the
limit is exceeded. Jupiter swaps with many routes can exceed it once the tip
is added.

The latency cost is minimal. The tip floor is cached (30 s TTL), Sender
submission replaces standard RPC submission, and the rewrite runs locally
apart from the ALT fetch in step 4.

## Configuration

| Variable | Type | Default | Description |
|----------|------|---------|-------------|
| `JITO_ENABLED` | bool | `false` | Master feature flag |
| `HELIUS_SENDER_ENDPOINT` | str | `https://ewr-sender.helius-rpc.com/fast` | Regional sender URL |
| `JITO_TIP_PERCENTILES` | str | `p50,p50,p75,p95` | CSV escalation schedule |
| `JITO_MAX_TIP_PCT` | Decimal | `0.05` | Max tip as % of trade |
| `JITO_MIN_TIP_LAMPORTS` | int | `10000` | Minimum tip floor |
| `JITO_TIP_CACHE_TTL_SECONDS` | int | `30` | Tip oracle cache TTL |
| `JITO_CB_FAILURE_THRESHOLD` | int | `3` | Consecutive Sender infra failures before the circuit opens |
| `JITO_CB_SUSPENSION_SECONDS` | int | `60` | Suspension duration before auto-retrying Jito path |

`JITO_TIP_PERCENTILES` is a comma-separated list, for example
`p50,p50,p75,p95`; the config strips spaces around entries.

Choose the endpoint closest to the deployment (EWR for US East):

| Region | Endpoint |
|--------|----------|
| US East | `https://ewr-sender.helius-rpc.com/fast` |
| US West | `https://lax-sender.helius-rpc.com/fast` |
| Europe | `https://fra-sender.helius-rpc.com/fast` |
| Asia | `https://sin-sender.helius-rpc.com/fast` |

Example configuration:

```bash
# Enable Jito with conservative settings
JITO_ENABLED=true
HELIUS_SENDER_ENDPOINT=https://ewr-sender.helius-rpc.com/fast
JITO_TIP_PERCENTILES=p50,p50,p75,p95
JITO_MAX_TIP_PCT=0.05
JITO_MIN_TIP_LAMPORTS=10000
JITO_TIP_CACHE_TTL_SECONDS=30
```

## Failure handling

Jito is an optional overlay on the standard RPC path, protected by a circuit
breaker. The standard RPC path stays the baseline and is always used while
the circuit is open.

- `JitoAdapter.is_available()` (`helios/trading/executor/jito_adapter.py`)
  gates the Jito path. It returns `False` when `JITO_ENABLED=false`, when
  initialisation failed, or when `JitoExecutorIntegration.is_available()`
  reports the circuit open after recent Sender infrastructure failures.
- The integration counts consecutive Sender infrastructure failures. When the
  count reaches `JITO_CB_FAILURE_THRESHOLD`, the circuit opens and Jito is
  suspended for `JITO_CB_SUSPENSION_SECONDS`. After the suspension window,
  Jito recovers automatically.
- Any successful call to Helius Sender that returns a signature resets the
  failure counter.

The circuit breaker counts Helius Sender infrastructure failures only. Once
`_submit_to_sender()` returns a signature, the call is a circuit-breaker
success whatever its on-chain outcome; the executor's existing confirmation
and retry logic handles what happens on chain.

| Failure | Counts as a breaker failure? | Handling |
| :-- | :-- | :-- |
| Helius Sender endpoint unreachable, HTTP 5xx, or HTTP timeout | Yes: infrastructure problem | Log a warning and record the failure; at the threshold, open the circuit and use standard RPC while suspended |
| ALT fetch infrastructure failure | Yes: treated as a Sender infrastructure error | Same as above |
| Helius rejects the transaction before submission (for example invalid signature, malformed transaction) | Yes: `SenderError` is raised before chain submission | Recorded as a breaker failure |
| ALT decode or parsing bug | Yes: `send_with_tip()` wraps any unexpected exception in `SenderError` | Logged with traceback and recorded as a breaker failure |
| Transaction too large after adding the tip | No: a per-transaction issue, not systemic | Raise `TransactionTooLargeError`; no retry via Jito |
| Tip oracle API error | No | Use the last cached percentiles, else the fallback values |
| Initialisation failure | — | Log a warning and mark Jito unavailable; standard RPC is used exclusively until restart |
| Accepted by Helius, then dropped on chain, failed with a program error, or blockhash expired | No: the Helius path worked; a chain, program or timing issue | Executor confirmation and retry logic |
| Slippage exceeded | No: market or price movement | Executor retry logic |

## Observability

The integration logs the tip paid with each Jito transaction that Sender
accepts, each
fallback to standard RPC with its error, the endpoint and percentile schedule
at initialisation, and each circuit-breaker change (opened, with the failure
count and suspension time; closed, resuming the MEV-protected path).

Prometheus metrics, in the `jito` namespace:

| Metric | Type | Meaning |
| :-- | :-- | :-- |
| `helios_jito_submissions_total{status}` | Counter | Submissions by status: `success` (Helius Sender accepted the transaction and returned a signature), `sender_error` (`SenderError` or infrastructure failure before chain submission), `too_large` (`TransactionTooLargeError`: transaction plus tip exceeds the size limit), `circuit_open` (rejected because the circuit was open) |
| `helios_jito_tip_lamports` | Histogram | Tips paid on successful submissions. Buckets (lamports): `1000, 5000, 10000, 25000, 50000, 100000, 250000, 500000, 1000000, 5000000` |
| `helios_jito_tip_percentile_used_total{percentile}` | Counter | Which percentile each attempt used; `percentile` ∈ `{p25,p50,p75,p95,p99}` |
| `helios_jito_submission_duration_seconds` | Histogram | End-to-end latency of `send_with_mev_protection()`, including short-circuited `circuit_open` calls. Buckets (seconds): `0.1, 0.25, 0.5, 1.0, 2.0, 5.0, 10.0, 30.0` |
| `helios_jito_circuit_breaker_state` | Gauge | `0` = circuit closed, Jito path available; `1` = circuit open, Jito suspended |
| `helios_jito_circuit_breaker_trips_total` | Counter | Times the circuit opened because of infrastructure failures |
| `helios_jito_fallback_total{reason}` | Counter | Fallbacks to standard RPC by `reason` ∈ `{circuit_open, sender_error, too_large, disabled}`: `circuit_open` (circuit open), `sender_error` (Jito infrastructure failure), `too_large` (transaction too large with the tip), `disabled` (Jito not enabled or configured, or trade context missing) |

## SOL for tips

Jito tips are paid in SOL, not USDC, so the trading wallet needs a SOL
balance. With p95 tips (~0.001 SOL) on every trade, 100 trades a day cost
0.1 SOL a day and 1,000 trades a day cost 1 SOL a day.

Keep **~2 SOL** in the trading wallet for tips. That covers ~2,000 trades at
p95 (worst case) or ~40,000 trades at p50 (typical). Check the balance weekly
and top it up as needed.

Nothing tops up SOL for tips automatically (`_check_and_replenish_sol` only
logs). Top up by hand:

1. Monitor the wallet's SOL balance in a Solana explorer.
2. Transfer SOL from a separate account when the balance is below 0.5 SOL.
3. Consider an alert at 0.2 SOL.

## Testing

Unit tests should cover the escalation schedule, the trade-value cap and the
circuit-breaker transitions: open after `JITO_CB_FAILURE_THRESHOLD`
consecutive Sender failures, closed again once `JITO_CB_SUSPENSION_SECONDS`
have passed.

Recommended integration tests:

1. **Devnet submission:** a real Jito tip on devnet or testnet.
2. **Transaction size:** the tip instruction fits within 1,232 bytes.
3. **Fallback behaviour:** simulate Sender infrastructure failures; check that
   standard RPC is used while the circuit is open and that Jito recovers
   after `JITO_CB_SUSPENSION_SECONDS`.
4. **ALT parsing:** various Jupiter swap transactions.

To check a submission by hand on Solscan:

1. Execute a trade with `JITO_ENABLED=true`.
2. Find the transaction signature in the logs.
3. Check that the tip transfer instruction is present.
4. Check that the recipient is a Jito tip account.

## Not implemented

- **SOL balance alerts:** a Telegram notification when the wallet's SOL drops
  below a threshold.
- **Per-trade-type percentiles:** a different escalation for BUY and SELL.
- **Bundle support:** for atomic multi-transaction operations.
- **Dynamic endpoint selection:** automatic choice of the closest regional
  endpoint.
- **Tip effectiveness tracking:** comparing confirmation times for Jito and
  standard submission.

## References

- Jito documentation: https://docs.jito.wtf/lowlatencytxnsend/
- Jito tip accounts: https://docs.jito.wtf/lowlatencytxnsend/#tip-accounts
- Helius Sender: https://docs.helius.dev/solana-rpc-nodes/sending-transactions
- Solana transaction limits: https://solana.com/docs/core/transactions#transaction-size
- Code: `helios/trading/jito/`, `helios/trading/executor/`, `helios/config.py`
- Related KB: [Trading Worker Refactor](trading_worker_refactor_433ed3acd37947b7.md)
  (`433ed3acd37947b7`)
- [ADR index](../../architecture/adrs/README.md) — ADRs 130–138 cover the
  trading-execution and MEV path, tips, fallback, and feature flag.
