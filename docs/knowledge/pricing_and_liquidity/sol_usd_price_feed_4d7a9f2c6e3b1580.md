---
id: 4d7a9f2c6e3b1580
kind: kb
title: "Central SOL/USD Price Feed with Canary Guard"
created: 2025-01-20
updated: 2026-08-03
domain: technical
subsystem: pricing_and_liquidity
doc_role: concept
canon_status: current
summary: "Multi-protocol on-chain SOL/USD oracle (Raydium/Meteora/Orca committee) with venue-aligned pricing, divergence guard, and circuit breaker."
tags: [pricing, oracle, sol, canary, divergence]
projects: [project_helios]
code_paths:
  - helios/pricing/
links:
  - rel: see_also
    id: 1573a11808a84090
    note: "KB: Fallback Philosophy & System Behavior"
anchors:
  - id: 4d7a9f2c6e3b1580-ARCH
    key: architecture
    heading: "3. Architecture & Components"
  - id: 4d7a9f2c6e3b1580-GUARD
    key: guard-logic
    heading: "4. Divergence Guard Mechanics"
---

# Knowledge Base – Central SOL/USD Price Feed with Canary Guard

## 0. Overview

**Summary:**  
The SOL/USD price feed is now built around an in‑house, multi‑protocol on‑chain oracle. A committee of five deep SOL/direct‑USD pools across three protocols (Raydium, Meteora, Orca) produces a venue‑aligned SOL/USD price that feeds `PriceOracle` and the trading system. External vendor prices (CoinGecko) are no longer part of the live decision path; they are retained only for offline/backfill tooling and non‑critical conversions. The historical divergence guard vs external is effectively neutralised but kept in code for potential future use.

**Scope:**  
Pipeline-owned price infrastructure, divergence detection, circuit breaker mechanics, and operational procedures.

**Non-goals:**  
This KB does not cover ML model inputs, position sizing logic, or Jupiter routing specifics.

---

## 1. Definitions & Terminology

- **Canary** — Internal SOL/USD price derived from a committee of five multi-protocol SOL/direct‑USD pools (4x SOL/USDC + 1x chosen WSOL/USD1 lane) via `MultiPoolOracleStage` and stored in `PriceOracle`
- **External** — SOL/USD price from CoinGecko API (or similar external source), now used only for offline/backfill tools and non‑critical display/fee reporting; not consulted by `get_best_effort_sol_usd()` on the live trading path
- **Divergence** — Percentage difference between canary and external prices (legacy; divergence metric is currently neutralised but retained for possible future guard behaviour)
- **Guard** — Automated circuit breaker that can pause trading on sustained divergence; in the current multi‑pool oracle design, guard state is reset to “inactive” every ops loop and no longer drives `trading:paused`
- **Hysteresis** — Different thresholds for entering/exiting pause state (prevents flapping)
- **Shadow mode** — Dry-run operation that logs but doesn't enforce pauses
- **Reference / committee pool** — A committee row marked with `is_reference_pool=true`; the live set currently includes four SOL/USDC pools and one WSOL/USD1 pool

---

## 2. Background & Context

**Why this exists:**
- Single-source price feeds are vulnerable to API outages or manipulation
- External sources (CoinGecko) may diverge from on-chain reality (Raydium)
- Automated trading needs confidence in price data before opening positions
- Manual monitoring of price divergence doesn't scale

**Historical context:**
- Originally, services fetched prices independently → redundant API calls
- No systematic divergence detection → risk of trading on bad data
- Forced to choose between external accuracy vs on-chain reality

**Solution approach:**
- Centralize price management in pipeline service
- Combine external + on-chain sources with clear precedence
- Implement circuit breaker for automated safety
- Return `None` when uncertain (aligns with asymmetric trading strategy)

---

## 3. Architecture & Components

### Price Oracle (high‑level)
```
PriceOracle (helios/trading/price_oracle.py)
├── Canary store (in‑memory)
│   └── Updated from MultiPoolOracleStage (5-pool multi-protocol committee)
├── External cache (5‑min TTL; optional)
│   └── CoinGecko API – used only for get_sol_usd_price()/backfill, never for live best‑effort path
└── Resolvers
    ├── get_best_effort_sol_usd() → Optional[Decimal]  # multi‑pool canary only
    ├── get_canary_with_confidence() → (price, ts, confidence, pools_used)
    └── get_sol_usd_display() → Decimal (UI only; may fall back to SOL_USD_FALLBACK_DISPLAY)
```

### Multi-Protocol Oracle Committee
```
5-Pool Committee (ORACLE_COMMITTEE_POOLS):
├── Raydium V4 AMM
│   └── 58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2 (~$3.5M TVL)
├── Raydium CLMM
│   └── 3ucNos4NbumPLZNWztqGHNFFgkHeRMBQAVemeeomsUxv (~$5M TVL)
├── Meteora DAMM v2
│   └── 8Pm2kZpnxD3hoMmt4bjStX2Pw2Z9abpbHzZxMPqxPmie (~$7M TVL)
└── Orca Whirlpool CLMM
    └── Czfq3xZZDmsdGdUyrNLtRhGc47cXcZtLG4crryfu44zE (~$36M TVL)
└── Raydium CLMM WSOL/USD1
    └── AQAGYQsdU853WAKhXM79CgNdoyhrRwXvYHX6qrDyC1FS (chosen USD1 lane)

Benefits:
- Protocol diversification (3 independent protocols)
- Direct-USD committee semantics across WSOL/USDC and WSOL/USD1
- No USD1-specific peg guard in the live path; existing freshness and outlier gates remain the safeguards
- Requires 3 protocol failures to break oracle
- Higher combined TVL for better price discovery
```

### Data Flow
```
Every 15 seconds (main pipeline cycle):
1. SnapshotStage produces pool snapshots for all tracked pools (including oracle committee pools).
2. MultiPoolOracleStage:
   a. Filters snapshots down to the configured committee (four SOL/USDC pools plus the chosen WSOL/USD1 pool).
   b. Enforces snapshot freshness and SOL/direct‑USD pool orientation.
   c. Aggregates prices via median + outlier rejection, with graceful degradation (5→4→3→2→1→0 pools).
3. PriceOracle.update_canary() is called with price, timestamp, confidence, and pools_used.

Every 60 seconds (ops loop):
1. Read the current canary via get_canary_with_confidence().
2. Persist oracle state to pipeline_state:
   - sol_usd_oracle_price
   - sol_usd_oracle_timestamp
   - sol_usd_oracle_confidence
   - sol_usd_oracle_pools_used (JSON list)
3. Reset divergence/guard state and metrics (no `trading:paused` writes).

Note: External vendor fetches (CoinGecko) are confined to backfill/auxiliary paths. The ops loop no longer fetches external prices or writes to reference_prices.
```

### Cache-Aware Timing
- **Ops loop**: Runs every 60 seconds
- **External API**: Called every 5 minutes (cache TTL)
- **Result**: 1-minute monitoring granularity on free tier (<10K API calls/month)

---

## 4. Current Runtime Behavior

> **Oracle v2.1 (Apr 19, 2026):** Reintroduced the chosen Raydium CLMM `WSOL/USD1` pool `AQAGYQsdU853WAKhXM79CgNdoyhrRwXvYHX6qrDyC1FS` into the live committee. The runtime now accepts SOL/direct‑USD pairs (`WSOL/USDC`, `USDC/WSOL`, `WSOL/USD1`, `USD1/WSOL`) without reintroducing USD1-specific peg validation or changing freshness, confidence, or outlier behavior.

**Live behavior:**
- The oracle publishes only `sol_usd_oracle_*` state through the ops loop.
- Current authoritative runtime keys are:
  - `sol_usd_oracle_price`
  - `sol_usd_oracle_timestamp`
  - `sol_usd_oracle_confidence`
  - `sol_usd_oracle_pools_used`
- WS1 downstream contract now assumes USD1 is a direct-USD quote across the shipped market-data path:
  - `PriceResolver` can value USD1-quoted pools directly in USD for both `pool_timeseries.liquidity_usd` and trading monitor price reads
  - frontier prediction eligibility follows from non-null `liquidity_usd`, not from any prediction-specific USD1 branch
- Committee pool exclusions still use the existing reasons such as `stale`, `missing_timestamp`, `missing_price`, and `unsupported_pair`.
- The old divergence guard vs external vendors is historical context only on the current live path:
  - the ops loop resets guard state every cycle
  - it does not write `trading:paused` from SOL/USD divergence
  - it does not persist fresh `reference_prices` rows for live oracle operation

**Historical context:**
- **Oracle v2 (Dec 13, 2025):** Upgraded from a 3-pool Raydium-only committee with USD1 peg validation to a 4-pool multi-protocol all-SOL/USDC committee.
- **Oracle v2.1 (Apr 19, 2026):** Added the chosen WSOL/USD1 lane back into the live committee while keeping the same freshness, confidence, outlier, and metrics semantics.

---

## 5. Operational Procedures

### Deployment Sequence

**Phase 1: Setup**
```bash
# Run migration
alembic upgrade head

# Verify committee/reference rows
psql -c "SELECT pool_address, token1_address, token2_address, status, is_reference_pool
         FROM pools
         WHERE is_reference_pool=true
         ORDER BY pool_address"
```

**Phase 2: Startup verification**
```bash
# Confirm pipeline startup resolved the expected committee rows
grep "Resolved SOL/USD oracle committee from DB" logs/helios.log
```

**Phase 3: Runtime verification**
```sql
SELECT key, value, updated_at
FROM pipeline_state
WHERE key IN (
  'sol_usd_oracle_price',
  'sol_usd_oracle_timestamp',
  'sol_usd_oracle_confidence',
  'sol_usd_oracle_pools_used'
);
```

**Expected runtime proof:**
- `sol_usd_oracle_price` is non-null and recent.
- `sol_usd_oracle_confidence` reflects the current committee health.
- `sol_usd_oracle_pools_used` is a JSON list of committee pools that actually participated in the last oracle update.
- When the chosen USD1 lane is healthy and fresh, `sol_usd_oracle_pools_used` can include `AQAGYQsdU853WAKhXM79CgNdoyhrRwXvYHX6qrDyC1FS`.

### Manual Interventions

**Inspect last oracle values persisted by ops loop:**
```sql
SELECT key, value, updated_at
FROM pipeline_state
WHERE key IN (
  'sol_usd_oracle_price',
  'sol_usd_oracle_timestamp',
  'sol_usd_oracle_confidence',
  'sol_usd_oracle_pools_used'
);
```

**Inspect committee usage / exclusion metrics:**
```bash
curl -s http://localhost:9090/metrics | grep helios_sol_usd_oracle_
```

**Fix missing committee rows or bad metadata:**
- Use the private runtime-bundle verifier (not distributed) to verify or repair
  the committee/reference-pool DB surface.
- If startup logs show missing committee pools, correct the DB rows first, then restart the pipeline so the committee is re-resolved.

---

## 6. Configuration Reference

| Variable | Default | Purpose |
|----------|---------|---------|
| `ENABLE_SOL_USD_CANARY` | true | Master switch for feature |
| `SOL_USD_FALLBACK_DISPLAY` | 200.0 | Display-only fallback |
| `ORACLE_POOL_FRESHNESS_SECONDS` | configured in `AppConfig` | Max age for committee pool snapshots |
| `MAX_ORACLE_OUTLIER_DEVIATION` | configured in `AppConfig` | Max deviation from median when aggregating 3+ pools |
| `MAX_ORACLE_POOL_DEVIATION` | configured in `AppConfig` | Max deviation between 2 pools when only two remain |

**Legacy / compatibility-only config residue:**
- Guard- and `reference_prices`-related envs still exist in config for historical compatibility, but they are not the authoritative live-proof surface for the current oracle path.

---

## 7. Price Orientation Handling

**Critical implementation detail:** Pools can be oriented as SOL/direct‑USD or direct‑USD/SOL.

```python
# SOL/direct-USD orientation (token1=SOL, token2 in {USDC, USD1})
price = snapshot['token1_price_vs_token2']  # Already direct-USD per SOL

# direct-USD/SOL orientation (token1 in {USDC, USD1}, token2=SOL)
price = 1.0 / snapshot['token1_price_vs_token2']  # Must invert
```

**Why this matters:**
- Wrong orientation → price of 0.005 instead of 200
- Incorrect oracle output or spurious pool exclusion
- Misleading `sol_usd_oracle_pools_used` diagnostics

---

## 8. Fallback Philosophy

When both price sources are stale, the system returns `None` rather than degraded fallbacks.

**Key principle:** *"Uncertainty should halt new actions, not force exits"*

See @doc[1573a11808a84090] for complete fallback philosophy.

**Behavior by service:**
- **Pipeline**: Continues collecting data
- **Prediction**: Skips (can't compute features without price)
- **Trading**: Pauses new entries, holds existing positions

---

## 9. Monitoring & Observability

### Key Metrics
- `helios_sol_usd_oracle_price` — Current aggregated SOL/USD price (gauge)
- `helios_sol_usd_oracle_confidence{level=...}` — Current confidence level (gauge family)
- `helios_sol_usd_oracle_pool_used_total{pool=...}` — Committee pool participation counter
- `helios_sol_usd_oracle_pool_excluded_total{pool=...,reason=...}` — Committee pool exclusion counter

### DB / state queries
```sql
SELECT key, value, updated_at
FROM pipeline_state
WHERE key IN (
  'sol_usd_oracle_price',
  'sol_usd_oracle_timestamp',
  'sol_usd_oracle_confidence',
  'sol_usd_oracle_pools_used'
)
ORDER BY key;
```

---

## 10. Common Pitfalls & Solutions

### Pitfall 1: Only checking DB row presence
**Problem:** Committee rows exist and are flagged, but one or more rows are silently excluded at runtime  
**Solution:** Always inspect `sol_usd_oracle_pools_used` and the oracle exclusion metrics after startup

### Pitfall 2: Forgetting reference pool setup
**Problem:** One or more committee rows are missing, inactive, or not flagged with `is_reference_pool=true`  
**Solution:** Update the pools table before deployment
```sql
UPDATE pools SET is_reference_pool = true 
WHERE pool_address IN (
    '58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2',  -- Raydium V4
    '3ucNos4NbumPLZNWztqGHNFFgkHeRMBQAVemeeomsUxv',  -- Raydium CLMM
    '8Pm2kZpnxD3hoMmt4bjStX2Pw2Z9abpbHzZxMPqxPmie',  -- Meteora DAMM v2
    'Czfq3xZZDmsdGdUyrNLtRhGc47cXcZtLG4crryfu44zE',  -- Orca Whirlpool
    'AQAGYQsdU853WAKhXM79CgNdoyhrRwXvYHX6qrDyC1FS'   -- Raydium CLMM WSOL/USD1
);
```

### Pitfall 3: Assuming price orientation
**Problem:** Not checking if pool is SOL/direct‑USD vs direct‑USD/SOL  
**Solution:** Always verify token order and invert if necessary

### Pitfall 4: Treating legacy guard config as live protection
**Problem:** Assuming old guard/reference-price toggles are the live oracle control plane  
**Solution:** Use `sol_usd_oracle_*` state, committee row verification, and oracle pool exclusion metrics as the authoritative operator surface

---

## 11. FAQ

**Q: How do I prove the USD1 lane is actually live?**  
A: Check `sol_usd_oracle_pools_used` in `pipeline_state` and the `helios_sol_usd_oracle_pool_used_total{pool="AQAGYQsd..."}` counter. DB row presence alone is not enough.

**Q: What happens during a Solana outage?**  
A: Committee snapshots go stale, the oracle can degrade toward lower confidence or `None`, and downstream consumers naturally stop treating the oracle as fresh.

**Q: Can I change thresholds without restart?**  
A: No, thresholds are loaded at startup. Plan threshold changes during maintenance windows.

**Q: Why Decimal instead of float?**  
A: Financial precision. Prevents accumulation of rounding errors in price calculations.

**Q: Does the current live path still rely on external vendor prices for enforcement?**  
A: No. External vendor prices are not part of the live decision path for the current oracle runtime.

---

## 12. References

- Implementation Spec: not distributed "Central SOL/USD Price Feed v2"
- Fallback Philosophy: @doc[1573a11808a84090] "System Behavior During Uncertainty"
- Retrospective: not distributed "Implementation Lessons"
- Code: `helios/trading/price_oracle.py`, `helios/orchestrator/rpc_pipeline_orchestrator.py`
- Config: `helios/config.py` (SOL/USD section)
- Migration: `scripts/migrations/versions/reference_prices_20250120.py`
- SQL fallback: `scripts/migrations/20250120_reference_prices.sql`

---

## 13. Changelog

### 2026-04-19: Oracle v2.1 direct-USD committee refresh
- Reintroduced the chosen Raydium CLMM WSOL/USD1 pool: `AQAGYQsdU853WAKhXM79CgNdoyhrRwXvYHX6qrDyC1FS`
- Generalized `MultiPoolOracleStage` pair handling from SOL/USDC-only to SOL/direct‑USD
- Kept freshness, confidence, outlier rejection, and emitted metrics unchanged
- Did not reintroduce USD1 peg validation or divergence-guard logic

### 2025-12-13: Multi-Protocol Oracle v2
- Upgraded from 3-pool Raydium-only to 4-pool multi-protocol committee
- Added Meteora DAMM v2 pool: `8Pm2kZpnxD3hoMmt4bjStX2Pw2Z9abpbHzZxMPqxPmie`
- Added Orca Whirlpool pool: `Czfq3xZZDmsdGdUyrNLtRhGc47cXcZtLG4crryfu44zE`
- Removed Raydium CLMM SOL/USD1 pool (eliminated USD1 peg risk)
- Simplified `MultiPoolOracleStage` by removing USD1 peg validation logic
- All committee pools now SOL/USDC pairs for consistency
- Requires 3 independent protocol failures to break oracle (improved resilience)

### 2025-12-12: Initial Multi-Pool Oracle
- Replaced single-pool canary with 3-pool committee
- Added USD1 peg validation
- Implemented graceful degradation (3→2→1→0 pools)
