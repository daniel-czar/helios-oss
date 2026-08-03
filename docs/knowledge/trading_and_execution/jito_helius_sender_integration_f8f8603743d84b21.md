---
id: f8f8603743d84b21
kind: kb
title: "Jito/Helius Sender Integration — MEV-Protected Transaction Submission"
created: 2025-11-28
updated: 2026-05-04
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
    heading: "3. Architectural Overview"
  - id: f8f8603743d80002
    key: module-structure
    heading: "4. Module Structure"
  - id: f8f8603743d80003
    key: tip-strategy
    heading: "5. Tip Calculation Strategy"
  - id: f8f8603743d80004
    key: transaction-flow
    heading: "6. Transaction Manipulation Flow"
---

# Knowledge Base — Jito/Helius Sender Integration

## 0. Executive Summary

This integration adds MEV-protected transaction submission to the Helios trading system using Jito tips and Helius Sender endpoints. The implementation provides adaptive tip escalation across retry attempts, capped tips to prevent overpaying, and graceful fallback to standard RPC when Jito components fail.

**Key outcomes:**
- MEV protection via Jito tip accounts and stake-weighted leader routing
- Adaptive tip escalation: p50 → p50 → p75 → p95 across slippage retries
- Trade-value-aware tip caps (max 5% of trade value)
- Zero-downtime fallback to standard RPC on failure
- ~700 LOC new module with clean separation from executor

---

## 1. Motivation & Background

### 1.1 Problem Statement

Solana's mempool-less design means transactions are sent directly to leaders. Without MEV protection:
- Transactions can be front-run by searchers monitoring RPC traffic
- Standard RPCs broadcast to all validators, exposing trade intent
- No prioritization mechanism beyond compute unit pricing

### 1.2 Jito Solution

Jito provides:
- **Stake-weighted routing:** Transactions sent only to Jito-enabled leaders (~90% of stake)
- **Tip accounts:** Native SOL tips incentivize validators to include transactions
- **Bundle isolation:** Transactions processed atomically without interleaving

### 1.3 Helius Sender

Helius Sender endpoints provide Jito-compatible submission without requiring bundle construction:
- Regional endpoints (EWR, LAX, FRA, SIN) for latency optimization
- `/fast` suffix routes through Jito stake-weighted leaders
- Handles tip instruction injection automatically (we do manual for control)

### 1.4 Design Goals

1. **Configurable:** Feature-flagged, disabled by default
2. **Adaptive:** Tip escalation across retry attempts
3. **Capped:** Maximum tip as percentage of trade value
4. **Resilient:** Graceful fallback on any Jito failure
5. **Observable:** Logging of tip amounts and escalation

### 1.5 Non-Goals

- Bundle construction (single-transaction tips only)
- Atomic arbitrage (searcher functionality)
- Jupiter integration changes (swap logic unchanged)

---

## 2. Definitions & Terminology

| Term | Definition |
|------|------------|
| **Jito Tip** | Native SOL transfer to a Jito tip account, incentivizing validator inclusion |
| **Tip Floor** | Minimum tip percentiles (p25/p50/p75/p95/p99) from Jito's public API |
| **Helius Sender** | Regional RPC endpoints that route through Jito stake-weighted leaders |
| **ALT** | Address Lookup Table — compact account references in VersionedTransactions |
| **MEV** | Maximal Extractable Value — profit from transaction ordering/front-running |
| **Tip Escalation** | Increasing tip percentile on retry attempts (p50 → p75 → p95) |

---

## 3. Architectural Overview

### 3.1 Component Diagram

```
┌──────────────────────────────────────────────────────────────────────┐
│                        JupiterExecutor                               │
│  • Dual-path submission logic                                        │
│  • Trade value calculation for tip caps                              │
│  • Circuit breaker + graceful fallback on Jito infra failures        │
└──────────────────────────────────────────────────────────────────────┘
                                   │
                                   ▼
┌──────────────────────────────────────────────────────────────────────┐
│                    JitoExecutorIntegration                           │
│  • Encapsulates all Jito logic                                       │
│  • Orchestrates oracle → strategy → sender                           │
│  • Owns lightweight circuit breaker for Jito path                    │
│  • Returns (signature, tip_paid) tuple                               │
└──────────────────────────────────────────────────────────────────────┘
         │                    │                    │
         ▼                    ▼                    ▼
┌─────────────────┐  ┌─────────────────┐  ┌─────────────────┐
│  JitoTipOracle  │  │ AdaptiveTip     │  │  HeliusSender   │
│                 │  │   Strategy      │  │                 │
│ • Fetch floors  │  │                 │  │ • ALT parsing   │
│ • 30s cache TTL │  │ • Percentile    │  │ • Decompile     │
│ • Fallback vals │  │   selection     │  │ • Add tip ix    │
└─────────────────┘  │ • Trade cap     │  │ • Recompile     │
                     │ • Min floor     │  │ • Sign & send   │
                     └─────────────────┘  └─────────────────┘
```

### 3.2 Dual-Path Submission

```
_send_and_confirm_transaction(swap_tx, trade_value_usd, attempt)
        │
        ├── Jito Enabled + Context Available + Circuit Closed?
        │         │
        │         ├── YES: JitoExecutorIntegration.send_with_mev_protection()
        │         │         • Calculate tip from trade value + attempt
        │         │         • Transform tx + add tip instruction
        │         │         • Submit via Helius Sender
        │         │         └── On Sender infra failure: record CB failure,
        │         │                                   maybe open circuit,
        │         │                                   fall through to standard RPC
        │         │
        │         └── NO: Standard RPC path
        │                  • Deserialize + sign
        │                  • Submit via cycling RPC endpoints
        │
        └── Confirmation loop (same for both paths)
                  • Poll signature status
                  • Probe fallback RPCs after 20s
                  • 90s total timeout
```

### 3.3 Integration with Slippage Retries

The `attempt` parameter flows through the retry system for tip escalation:

```
TradeExecutionHandler._execute_with_retries()
    │
    ├── attempt=0: executor.buy(..., attempt=0) → p50 tip
    │         │
    │         └── SlippageOnchainError
    │
    ├── attempt=1: executor.buy(..., attempt=1) → p50 tip
    │         │
    │         └── SlippageOnchainError
    │
    ├── attempt=2: executor.buy(..., attempt=2) → p75 tip
    │         │
    │         └── SlippageOnchainError
    │
    └── attempt=3: executor.buy(..., attempt=3) → p95 tip
```

---

## 4. Module Structure

```
helios/trading/jito/
├── __init__.py              # Module exports (~60 LOC)
├── constants.py             # Tip accounts, URLs (~30 LOC)
├── tip_oracle.py            # JitoTipOracle (~180 LOC)
├── tip_strategy.py          # AdaptiveTipStrategy (~120 LOC)
├── sender.py                # HeliusSender (~400 LOC)
└── executor_integration.py  # JitoExecutorIntegration (~150 LOC)
```

### 4.1 Module Responsibilities

| Module | Responsibility | Key Methods |
|--------|----------------|-------------|
| `constants.py` | Jito tip accounts, API URLs | `TIP_ACCOUNTS`, `JITO_TIP_FLOOR_URL` |
| `tip_oracle.py` | Fetch/cache tip percentiles | `get_tip_percentiles()`, `get_percentile()` |
| `tip_strategy.py` | Calculate capped tips | `calculate_tip()` |
| `sender.py` | Transform and submit tx | `send_with_tip()` |
| `executor_integration.py` | Orchestrate components + CB | `send_with_mev_protection()`, `is_available()`, `get_circuit_breaker_status()` |

### 4.2 Modified Files

| File | Changes |
|------|---------|
| `helios/config.py` | Added 6 Jito config flags |
| `helios/trading/executor.py` | Jito imports, initialization, dual-path, attempt param |
| `helios/trading/common/execution_handler.py` | Thread attempt through retry loop |

---

## 5. Tip Calculation Strategy

### 5.1 Escalation Schedule

| Attempt | Percentile | Typical Tip | Rationale |
|---------|------------|-------------|-----------|
| 0 | p50 | ~0.00005 SOL | First attempt, median sufficient |
| 1 | p50 | ~0.00005 SOL | Slippage retry, still try cheap |
| 2 | p75 | ~0.0002 SOL | Escalate for priority |
| 3+ | p95 | ~0.001 SOL | Maximum priority |

### 5.2 Tip Caps

```python
# Maximum tip = min(percentile_tip, trade_value * max_pct, cap)
# Where:
#   percentile_tip = oracle.get_percentile(attempt_percentile)
#   max_pct = 5% of trade value (JITO_MAX_TIP_PCT)
#   cap = implicit by percentile (p95 ~0.001 SOL)

# Example: $50 trade at SOL=$250
trade_value_sol = 50 / 250 = 0.2 SOL
max_tip_from_pct = 0.2 * 0.05 = 0.01 SOL (10,000,000 lamports)
p95_tip = ~1,000,000 lamports (0.001 SOL)
actual_tip = min(1_000_000, 10_000_000) = 1,000,000 lamports

# In production:
#   - trade_value_usd comes from the executor's existing USD sizing
#   - sol_price_usd is resolved via PriceOracle (best-effort SOL/USD feed)
#   - SOL_USD_FALLBACK_PRICE is used only as a last-resort safety net
```

### 5.3 Fallback Values

If Jito tip floor API is unavailable:

| Percentile | Fallback (lamports) | SOL |
|------------|---------------------|-----|
| p25 | 1,000 | 0.000001 |
| p50 | 50,000 | 0.00005 |
| p75 | 200,000 | 0.0002 |
| p95 | 1,000,000 | 0.001 |
| p99 | 10,000,000 | 0.01 |

---

## 6. Transaction Manipulation Flow

### 6.1 Eight-Step Process

`HeliusSender.send_with_tip()` implements:

```
1. Decode base64 → raw bytes
2. Parse MessageV0 header (static accounts, ALT count)
3. Extract ALT addresses from header
4. Fetch ALT accounts via RPC (getMultipleAccounts)
5. Build AddressLookupTableAccount objects
6. Decompile MessageV0 → list of TransactionInstruction
7. Append tip instruction (SystemProgram.transfer to random Jito account)
8. Recompile MessageV0 → sign → serialize → base64 → POST to Sender
```

### 6.2 ALT Parsing Details

```python
# MessageV0 layout:
# [0]: Version prefix (0x80)
# [1..33]: Fee payer (first static account)
# Static accounts follow, then:
# [header_end..]: ALT section

# ALT header per table (1 + 32 + 1 + 1 = 35 bytes min):
# - 1 byte: writable count
# - 32 bytes: ALT address
# - variable: writable indices
# - variable: readonly indices
```

### 6.3 Transaction Size Constraint

Maximum Solana transaction size: **1,232 bytes**

Tip instruction overhead: ~50 bytes (1 account ref + transfer data)

The implementation verifies size before submission and raises `TransactionTooLargeError` if exceeded.

---

## 7. Configuration Reference

### 7.1 Environment Variables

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

### 7.2 Regional Endpoints

| Region | Endpoint |
|--------|----------|
| US East | `https://ewr-sender.helius-rpc.com/fast` |
| US West | `https://lax-sender.helius-rpc.com/fast` |
| Europe | `https://fra-sender.helius-rpc.com/fast` |
| Asia | `https://sin-sender.helius-rpc.com/fast` |

### 7.3 Example Configuration

```bash
# Enable Jito with conservative settings
JITO_ENABLED=true
HELIUS_SENDER_ENDPOINT=https://ewr-sender.helius-rpc.com/fast
JITO_TIP_PERCENTILES=p50,p50,p75,p95
JITO_MAX_TIP_PCT=0.05
JITO_MIN_TIP_LAMPORTS=10000
JITO_TIP_CACHE_TTL_SECONDS=30
```

---

## 8. Error Handling & Fallback

### 8.1 Circuit Breaker Behavior

Jito is treated as an **optional, circuit-breaker-protected overlay** on top of the existing standard RPC path:

- `JitoExecutorIntegration.is_available()` gates the Jito path. It returns `False` when:
  - `JITO_ENABLED=false`, or
  - the circuit is **open** due to recent Sender infra failures, or
  - initialization failed.
- A **consecutive failure counter** is maintained for Sender infra failures. When it reaches `JITO_CB_FAILURE_THRESHOLD`:
  - The circuit transitions to **OPEN**.
  - Jito is suspended for `JITO_CB_SUSPENSION_SECONDS`.
  - Subsequent trades bypass Jito and use the standard RPC path while suspended.
- Any **successful call to Helius Sender that returns a signature** resets the failure counter and closes the circuit.

In other words, Jito can be temporarily unavailable, but it **auto-recovers** after the suspension window. The standard RPC path remains the baseline and is always used when the circuit is open.

### 8.2 Failure Modes & Handling

| Failure | Handling |
|---------|----------|
| Tip oracle API error | Use fallback percentile values; does **not** open the circuit |
| Transaction too large | Raise `TransactionTooLargeError` (no retry via Jito); does **not** open the circuit |
| Sender infra error (unreachable/5xx/timeout) | Log warning, record CB failure; when threshold reached, open circuit and use standard RPC while suspended |
| ALT fetch infra failure | Treat as Sender infra error: record CB failure, possibly open circuit, and use standard RPC while suspended |
| ALT decode/parsing bug | Raise `SenderError` and log; counts as CB failure if classified as Sender infra issue, otherwise surfaced for debugging |
| Initialization failure | Log warning, mark Jito as unavailable; standard RPC used exclusively until restart |

### 8.3 What Counts as a Jito Circuit Breaker Failure

The circuit breaker protects against **Helius Sender infrastructure failures**, not on-chain transaction outcomes:

| Scenario | Counts as CB Failure? | Why |
|----------|----------------------|-----|
| **Helius Sender endpoint unreachable** | ✅ Yes | Infrastructure problem |
| **HTTP 5xx from Helius** | ✅ Yes | Infrastructure problem |
| **HTTP timeout** | ✅ Yes | Infrastructure problem |
| **Helius rejects tx before submission** (e.g., invalid signature, malformed tx) | ✅ Yes | `SenderError` raised before chain submission |
| **Transaction too large after adding tip** | ❌ No | Per-transaction issue, not systemic |
| **Tx accepted by Helius but dropped on-chain** | ❌ No | Helius path worked, chain issue |
| **Tx accepted but fails with program error** | ❌ No | Helius path worked, program issue |
| **Tx accepted but blockhash expired** | ❌ No | Helius path worked, timing issue |
| **Slippage exceeded** | ❌ No | Market/price movement, handled by executor retry logic |

Once `_submit_to_sender()` successfully returns a signature, that call is considered a **circuit-breaker success** regardless of the eventual on-chain outcome. On-chain behavior continues to be handled by the executor’s existing confirmation and retry logic.

---

## 9. Observability

### 9.1 Logging

```python
# Successful Jito submission
logger.info(
    f"Jito transaction confirmed: {tx_sig}, tip_paid={tip_lamports} lamports"
)

# Fallback triggered
logger.warning(
    f"Jito submission failed ({error}), falling back to standard RPC"
)

# Initialization
logger.info(
    f"Jito MEV protection enabled: endpoint={endpoint}, percentiles={percentiles}"
)

# Circuit breaker state changes (example)
logger.warning(
    "Jito circuit breaker OPEN after %d failures, suspending for %ds",
    failure_count,
    suspension_seconds,
)
logger.info(
    "Jito circuit breaker CLOSED, resuming MEV-protected path",
)
```

### 9.2 Prometheus Metrics (Implemented)

The Jito integration exposes a dedicated **`jito`** metrics namespace via Prometheus:

- `helios_jito_submissions_total{status}` (Counter)  
  Status values:
  - `success` — Transaction accepted by Helius Sender and signature returned
  - `sender_error` — SenderError / infra failure before chain submission
  - `too_large` — TransactionTooLargeError (tx+tip exceeds size limit)
  - `circuit_open` — Rejected because the Jito circuit breaker was open

- `helios_jito_tip_lamports` (Histogram)  
  - Buckets (lamports): `1000, 5000, 10000, 25000, 50000, 100000, 250000, 500000, 1000000, 5000000`  
  - Observes tip amounts paid on successful Jito submissions.

- `helios_jito_tip_percentile_used_total{percentile}` (Counter)  
  - `percentile` ∈ `{p25,p50,p75,p95,p99}`  
  - Tracks which Jito tip percentiles are actually used per attempt.

- `helios_jito_submission_duration_seconds` (Histogram)  
  - Buckets (seconds): `0.1, 0.25, 0.5, 1.0, 2.0, 5.0, 10.0, 30.0`  
  - End‑to‑end latency of `send_with_mev_protection()` (includes short‑circuit `circuit_open` paths).

- `helios_jito_circuit_breaker_state` (Gauge)  
  - `0` = circuit closed / Jito path available  
  - `1` = circuit open / Jito suspended

- `helios_jito_circuit_breaker_trips_total` (Counter)  
  - Counts how many times the Jito circuit transitioned to OPEN due to infra failures.

- `helios_jito_fallback_total{reason}` (Counter)  
  - `reason` ∈ `{circuit_open, sender_error, too_large, disabled}`  
  - `circuit_open` — CB open, standard RPC used  
  - `sender_error` — Jito infra failure, fell back to standard RPC  
  - `too_large` — Tx too large with tip, fell back to standard RPC  
  - `disabled` — Jito not enabled/configured or missing trade context; standard RPC used

---

## 10. SOL Balance Management

### 10.1 Tip Cost Analysis

Assuming p95 tips (~0.001 SOL) on every trade:
- 100 trades/day × 0.001 SOL = 0.1 SOL/day
- 1,000 trades/day × 0.001 SOL = 1 SOL/day

### 10.2 Recommended SOL Buffer

Maintain **~2 SOL** in trading wallet for tips:
- Covers ~2,000 trades at p95 (worst case)
- Covers ~40,000 trades at p50 (typical)
- Monitor balance weekly, top up as needed

### 10.3 Top-Up Strategy

No automatic SOL conversion implemented (per design decision). Manual top-ups required:
1. Monitor wallet SOL balance via Solana explorer
2. Transfer SOL from separate account when < 0.5 SOL
3. Consider alert at 0.2 SOL threshold

---

## 11. Testing Recommendations

### 11.1 Unit Tests

```python
# Test tip calculation
async def test_tip_escalation():
    strategy = AdaptiveTipStrategy(["p50", "p50", "p75", "p95"], ...)
    oracle = MockOracle({"p50": 50000, "p75": 200000, "p95": 1000000})
    
    assert await strategy.calculate_tip(..., attempt=0) == 50000
    assert await strategy.calculate_tip(..., attempt=2) == 200000
    assert await strategy.calculate_tip(..., attempt=3) == 1000000

# Test tip cap
async def test_tip_capped_by_trade_value():
    # Small trade: tip capped by 5% of value
    tip = await strategy.calculate_tip(
        trade_value_usd=Decimal("10"),  # $10 trade
        sol_price_usd=Decimal("250"),   # 0.04 SOL trade value
        ...
    )
    max_tip = 0.04 * 0.05 * 1e9  # 2,000,000 lamports
    assert tip <= max_tip

# Test circuit breaker transitions
async def test_jito_circuit_breaker_opens_and_closes():
    integration = JitoExecutorIntegration(...)
    # Force consecutive Sender infra failures
    for _ in range(config.JITO_CB_FAILURE_THRESHOLD):
        with pytest.raises(SenderError):
            await integration.send_with_mev_protection(...)
    status = integration.get_circuit_breaker_status()
    assert status.state == "OPEN"

    # After suspension, successful call should close the circuit
    await asyncio.sleep(config.JITO_CB_SUSPENSION_SECONDS)
    await integration.send_with_mev_protection(...)  # succeeds
    status = integration.get_circuit_breaker_status()
    assert status.state == "CLOSED"
```

### 11.2 Integration Tests

1. **Devnet submission:** Real Jito tip on devnet/testnet
2. **Transaction size:** Verify tip instruction fits within 1,232 bytes
3. **Fallback behavior:** Simulate Sender infra failures, verify standard RPC used while circuit is OPEN and Jito auto-recovers after `JITO_CB_SUSPENSION_SECONDS`
4. **ALT parsing:** Test with various Jupiter swap transactions

### 11.3 Manual Verification

```bash
# Check transaction on Solscan
# 1. Execute trade with JITO_ENABLED=true
# 2. Find transaction signature in logs
# 3. Verify tip transfer instruction present
# 4. Verify recipient is Jito tip account
```

---

## 12. Pitfalls & Gotchas

1. **SOL balance:** Jito tips require SOL, not USDC. Monitor wallet balance.

2. **Sender endpoint region:** Choose endpoint closest to your deployment (EWR for US East).

3. **Tip percentile parsing:** `JITO_TIP_PERCENTILES` must be CSV without spaces: `p50,p50,p75,p95`

4. **Trade value context:** Jito path requires `trade_value_usd` parameter. Without it, falls back to standard RPC.

5. **SOL price fallback:** First uses the shared `PriceOracle` (best-effort SOL/USD); only when that is unavailable does it fall back to `SOL_USD_FALLBACK_PRICE` (180.0) from config/constants. Update the fallback periodically.

6. **Circuit breaker lifetime:** Jito is suspended only while the circuit is OPEN (after reaching `JITO_CB_FAILURE_THRESHOLD` infra failures) and automatically re-enables after `JITO_CB_SUSPENSION_SECONDS`. It no longer stays disabled for the entire executor lifetime.

7. **No bundle support:** This implementation sends single transactions, not bundles. For atomic multi-tx, additional work needed.

8. **Transaction size:** Jupiter swaps with many routes may exceed size limit with tip. Watch for `TransactionTooLargeError`.

---

## 13. FAQ

**Q: Does this require a Jito bundle account?**
A: No. Single-transaction tips don't require bundle accounts. Tips go to public Jito tip accounts.

**Q: What if Helius Sender is down?**
A: The system gracefully falls back to standard RPC submission. Trade still executes, just without MEV protection.

**Q: Why not use Jupiter's priority fee feature instead?**
A: Jupiter priority fees use compute unit pricing, which is public and doesn't route through Jito. Jito tips provide actual MEV protection.

**Q: Can I adjust tip percentiles per trade type?**
A: Currently no. The same escalation schedule applies to BUYs and SELLs. Future enhancement could differentiate.

**Q: Why manual SOL top-ups instead of auto-conversion?**
A: Avoids complexity of SOL↔USDC swaps in trading wallet. USDC-only strategy is maintained; SOL is operational overhead.

**Q: What's the latency impact?**
A: Minimal. Tip floor API is cached (30s TTL). Transaction manipulation is local (no network). Sender submission replaces standard RPC.

**Q: Is this compatible with the three-phase transaction pattern?**
A: Yes. Jito submission happens in Phase 2 (outside DB transaction), same as standard RPC submission.

---

## 14. Future Work

1. **Prometheus metrics:** Add tip amount histograms, escalation counters, fallback tracking
2. **SOL balance alerts:** Telegram notification when wallet SOL drops below threshold
3. **Per-trade-type percentiles:** Different escalation for BUY vs SELL
4. **Bundle support:** For atomic multi-transaction operations
5. **Dynamic endpoint selection:** Auto-select closest regional endpoint
6. **Tip effectiveness tracking:** Compare confirmation times Jito vs standard

---

## 15. References

- Jito Documentation: https://docs.jito.wtf/lowlatencytxnsend/
- Jito Tip Accounts: https://docs.jito.wtf/lowlatencytxnsend/#tip-accounts
- Helius Sender: https://docs.helius.dev/solana-rpc-nodes/sending-transactions
- Solana Transaction Limits: https://solana.com/docs/core/transactions#transaction-size
- Code: `helios/trading/jito/`, `helios/trading/executor.py`, `helios/config.py`
- Related KB: `433ed3acd37947b7` (Trading Worker Refactor)
- [ADR index](../../architecture/adrs/README.md) — ADRs 130–138 cover the
  trading-execution and MEV path, tips, fallback, and feature flag.
