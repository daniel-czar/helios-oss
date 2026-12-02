---
id: 4d7a9f2c6e3b1580
kind: kb
title: "Central SOL/USD Price Feed"
created: 2025-01-20
updated: 2026-12-01
domain: technical
subsystem: pricing_and_liquidity
doc_role: concept
canon_status: current
summary: "Multi-protocol on-chain SOL/USD oracle (Raydium/Meteora/Orca committee) with venue-aligned pricing, the ops loop that records its state, and the manual trading pause."
tags: [pricing, oracle, sol, canary]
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
    heading: "Architecture"
  - id: 4d7a9f2c6e3b1580-PAUSE
    key: trading-pause
    heading: "Trading pause"
---

# Central SOL/USD price feed

Helios prices SOL in USD with an in-house, multi-protocol on-chain oracle. A
committee of five deep SOL/direct-USD pools across three protocols (Raydium,
Meteora, Orca), four SOL/USDC pools plus one chosen WSOL/USD1 lane, produces a
venue-aligned SOL/USD price. That price, the *canary*, is computed by
`MultiPoolOracleStage` and stored in the pipeline's `PriceOracle`. The trading
service recomputes the same committee price in its own process from the
committee pools' latest `pool_timeseries` rows.

External vendor prices are not part of the live decision path, and
`get_best_effort_sol_usd()` does not consult them. The only external SOL/USD
source in the code is offline: `helios/scripts/ingest_historical_sol_usd.py`
loads Bitquery prices into `sol_usd_historical` for backfill. With no
external price on the live path, there is no divergence guard comparing the
canary with one.

This page covers the pipeline-owned price infrastructure, the ops loop, the
trading pause and operational procedures. It does not cover ML model inputs,
position sizing logic or Jupiter routing specifics.

## Why a central feed

Single-source price feeds are vulnerable to API outages or manipulation.
External sources such as CoinGecko may diverge from on-chain reality
(Raydium). Automated trading needs confidence in price data before it opens
positions, and manual monitoring of price divergence does not scale.

Originally, services fetched prices independently. That meant redundant API
calls, no systematic divergence detection and so a risk of trading on bad
data, and a forced choice between external accuracy and on-chain reality.
The feed centralises price management in the pipeline service and returns
`None` when uncertain, in line with the asymmetric trading strategy. The
first version also added a divergence circuit breaker and combined external
and on-chain sources with clear precedence; the multi-pool oracle later made
the on-chain committee the only live source, and the circuit breaker was
removed (see History).

## Architecture

### Price oracle (high‑level)
```
PriceOracle (helios/trading/price_oracle.py)
├── Canary store (in‑memory)
│   └── Updated from MultiPoolOracleStage (5-pool multi-protocol committee)
├── Shared committee path (trading service)
│   └── Latest committee rows from pool_timeseries, recomputed with compute_sol_usd_oracle()
└── Resolvers
    ├── get_best_effort_sol_usd() → Optional[Decimal]  # canary (pipeline) or shared committee path (trading)
    ├── get_canary_with_confidence() → (price, ts, confidence, pools_used)
    └── get_sol_usd_display() → Decimal (display and estimated SELL FX rate; may fall back to SOL_USD_FALLBACK_DISPLAY)
```

Prices are `Decimal` rather than float for financial precision: this
prevents rounding errors from accumulating in price calculations.

### Multi-protocol oracle committee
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

A committee (reference) pool is a `pools` row marked
`is_reference_pool=true`.

### Data flow
```
Every 15 seconds (main pipeline cycle):
1. SnapshotStage produces pool snapshots for all tracked pools (including oracle committee pools).
2. MultiPoolOracleStage:
   a. Filters snapshots down to the configured committee (four SOL/USDC pools plus the chosen WSOL/USD1 pool).
   b. Enforces snapshot freshness and SOL/direct‑USD pool orientation.
   c. Aggregates prices via median + outlier rejection, with graceful degradation (5→4→3→2→1→0 pools).
3. When the committee returns a price, PriceOracle.update_canary() is called with price, timestamp, confidence, and pools_used.

Every 60 seconds (ops loop):
1. Read the current canary via get_canary_with_confidence().
2. Persist oracle state to pipeline_state:
   - sol_usd_oracle_price
   - sol_usd_oracle_timestamp
   - sol_usd_oracle_confidence
   - sol_usd_oracle_pools_used (JSON list)
   With no fresh canary, skip this step and increment
   helios_sol_usd_unavailable_total instead.
3. Set helios_sol_usd_divergence_pct to 0. The loop never writes `trading:paused`.

Note: The ops loop fetches no external price. No code writes the reference_prices table; the table and its migration remain.
```

## Current runtime behaviour

- The oracle publishes only `sol_usd_oracle_*` state, through the ops loop;
  the four keys in the data flow above are the authoritative runtime keys.
- The runtime accepts the SOL/direct‑USD pairs `WSOL/USDC`, `USDC/WSOL`,
  `WSOL/USD1` and `USD1/WSOL`, with no USD1-specific peg validation.
- Committee pool exclusions use reasons such as `stale`,
  `missing_timestamp`, `missing_price` and `unsupported_pair`.
- The WS1 downstream contract treats USD1 as a direct-USD quote across the
  shipped market-data path. `PriceResolver` values USD1-quoted pools directly
  in USD, for both `pool_timeseries.liquidity_usd` and trading monitor price
  reads, and frontier prediction eligibility follows from non-null
  `liquidity_usd`, not from any prediction-specific USD1 branch.

### Price orientation

Pools can be oriented as SOL/direct‑USD or direct‑USD/SOL. Never assume the
orientation: always verify the token order and invert if necessary.

```python
# SOL/direct-USD orientation (token1=SOL, token2 in {USDC, USD1})
price = snapshot['token1_price_vs_token2']  # Already direct-USD per SOL

# direct-USD/SOL orientation (token1 in {USDC, USD1}, token2=SOL)
price = 1.0 / snapshot['token1_price_vs_token2']  # Must invert
```

A wrong orientation gives a price of 0.005 instead of 200. The result is
incorrect oracle output or a spurious pool exclusion, and misleading
`sol_usd_oracle_pools_used` diagnostics.

### Fallback behaviour

When the committee has no trustworthy price, the feed returns `None` rather
than a degraded fallback. The pipeline and the trading service both drop
committee rows older than `ORACLE_POOL_FRESHNESS_SECONDS` (default 60). The
pipeline updates the canary only when the committee returns a price, so its
last good canary stays in use for up to `SOL_USD_CANARY_TTL_SECONDS`
(default 300). The trading service's price lapses once every committee row
is older than 60 s.
The key principle is *"Uncertainty should halt new actions, not force
exits"*; see @doc[1573a11808a84090] for the complete fallback philosophy. By
service:

- **Pipeline:** continues collecting data. Live WSOL-leg volume is valued
  at `SOL_USD_FALLBACK_DISPLAY`.
- **Prediction:** skips WSOL-quoted pools, whose `liquidity_usd` stays `NULL`
  without a price.
- **Trading:** SOL-quoted BUYs do not go ahead. They are skipped at
  execution (`SOL_PRICE_UNAVAILABLE`) while the pool's latest `liquidity_usd`
  is still set, and rejected by the risk engine (`liquidity_check_error`)
  once it is `NULL`. USDC- and USD1-quoted entries continue under the default
  `LIVE_BUY_CAPITAL_SOURCE=ledger`; with `wallet_reconciled` and the default
  `ENABLE_SOL_INPUT=true`, every BUY is rejected
  (`capital_snapshot_unavailable`). Price-based exits on WSOL-quoted
  pools wait, and the max-hold-time exit still fires.

During a Solana outage, committee snapshots go stale, the oracle can degrade
toward lower confidence or `None`, and downstream consumers naturally stop
treating the oracle as fresh.

## Trading pause

The global trading pause is the `trading:paused` key in `pipeline_state`. It
is a manual operator control (ADR-066): no Helios component writes it, and
the SOL/USD feed never sets it. `SafetyGatekeeper.is_trading_paused()` blocks
new entries while the key holds `"paused": true` and treats a read or parse
error as paused. A missing key or null value means unpaused. Exits continue
during a pause.

A missing SOL/USD price does not pause trading. It skips SOL-quoted BUYs one
at a time (`SOL_PRICE_UNAVAILABLE`), as described under Fallback behaviour.

The ops loop sets `helios_sol_usd_divergence_pct` to 0 on every cycle: with
no external price on the live path there is nothing to diverge from.

## Configuration

| Variable | Default | Purpose |
|----------|---------|---------|
| `ENABLE_SOL_USD_CANARY` | true | Starts the ops loop that persists `sol_usd_oracle_*` state (needs a reference-pool row); the oracle stage runs regardless |
| `SOL_USD_FALLBACK_DISPLAY` | 70.0 | Fallback price when the oracle has none: display, estimated SELL FX rate, fee USD and live WSOL-leg volume (`lamports_to_usd`), Jito tips (see @doc[1573a11808a84090]) |
| `ORACLE_POOL_FRESHNESS_SECONDS` | configured in `AppConfig` | Max age for committee pool snapshots |
| `MAX_ORACLE_OUTLIER_DEVIATION` | configured in `AppConfig` | Max deviation from median when aggregating 3+ pools |
| `MAX_ORACLE_POOL_DEVIATION` | configured in `AppConfig` | Max deviation between 2 pools when only two remain |

Thresholds are loaded at startup and cannot change without a restart; plan
threshold changes during maintenance windows.

## Deploy and verify

1. Set up: run the migration and verify the committee/reference rows.

   ```bash
   # Run migration
   alembic upgrade head

   # Verify committee/reference rows
   psql -c "SELECT pool_address, token1_address, token2_address, status, is_reference_pool
            FROM pools
            WHERE is_reference_pool=true
            ORDER BY pool_address"
   ```

2. Startup: confirm the pipeline resolved the expected committee rows.

   ```bash
   # Confirm pipeline startup resolved the expected committee rows
   grep "Resolved SOL/USD oracle committee from DB" logs/helios.log
   ```

3. Runtime: inspect the last oracle values persisted by the ops loop.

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

Expected runtime proof:

- `sol_usd_oracle_price` is non-null and recent.
- `sol_usd_oracle_confidence` reflects the current committee health.
- `sol_usd_oracle_pools_used` is a JSON list of the committee pools that
  actually participated in the last oracle update. When the chosen USD1 lane
  is healthy and fresh, it can include
  `AQAGYQsdU853WAKhXM79CgNdoyhrRwXvYHX6qrDyC1FS`.

To prove the USD1 lane is actually live, check `sol_usd_oracle_pools_used`
in `pipeline_state` and the
`helios_sol_usd_oracle_pool_used_total{pool="AQAGYQsd..."}` counter. DB row
presence alone is not enough.

## Monitoring and manual fixes

Metrics:

- `helios_sol_usd_oracle_price` — current aggregated SOL/USD price (gauge)
- `helios_sol_usd_oracle_confidence{level=...}` — current confidence level
  (gauge family)
- `helios_sol_usd_oracle_pool_used_total{pool=...}` — committee pool
  participation counter
- `helios_sol_usd_oracle_pool_excluded_total{pool=...,reason=...}` —
  committee pool exclusion counter

Inspect committee usage and exclusion metrics:

```bash
curl -s http://localhost:9090/metrics | grep helios_sol_usd_oracle_
```

To fix missing committee rows or bad metadata, use the private runtime-bundle
verifier (not distributed) to verify or repair the committee/reference-pool
DB surface. If startup logs show missing committee pools, correct the DB rows
first, then restart the pipeline so the committee is re-resolved.

## Pitfalls

- **Checking only DB row presence.** Committee rows can exist and be flagged
  while one or more of them is silently excluded at runtime. Always inspect
  `sol_usd_oracle_pools_used` and the oracle exclusion metrics after startup.
- **Forgetting reference pool setup.** One or more committee rows may be
  missing, inactive, or not flagged with `is_reference_pool=true`. Update the
  pools table before deployment:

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

- **Expecting an automatic pause on a bad price.** Nothing sets
  `trading:paused`. A missing SOL/USD price skips SOL-quoted BUYs per trade;
  only an operator can pause all entries. Judge oracle health from
  `sol_usd_oracle_*` state, committee row verification and the oracle pool
  exclusion metrics.

## History

- **External price polling.** The ops loop (every 60 seconds) used to call
  the external API every 5 minutes (its cache TTL), which gave 1-minute
  monitoring granularity on the free tier (<10K API calls/month). The ops
  loop no longer fetches external prices.
- **2025-12-12: initial multi-pool oracle.** Replaced the single-pool canary
  with a 3-pool committee, added USD1 peg validation, and implemented
  graceful degradation (3→2→1→0 pools).
- **2025-12-13: Oracle v2 (multi-protocol).** Upgraded from the 3-pool
  Raydium-only committee with USD1 peg validation to a 4-pool
  multi-protocol, all-SOL/USDC committee. It added the Meteora DAMM v2 pool
  `8Pm2kZpnxD3hoMmt4bjStX2Pw2Z9abpbHzZxMPqxPmie` and the Orca Whirlpool pool
  `Czfq3xZZDmsdGdUyrNLtRhGc47cXcZtLG4crryfu44zE`, removed the Raydium CLMM
  SOL/USD1 pool (eliminating USD1 peg risk), and simplified
  `MultiPoolOracleStage` by removing the USD1 peg validation logic. All
  committee pools were now SOL/USDC pairs, for consistency. Breaking the
  oracle required 3 independent protocol failures (improved resilience).
- **2026-04-19: Oracle v2.1 (direct-USD committee refresh).** Reintroduced
  the chosen Raydium CLMM WSOL/USD1 pool
  `AQAGYQsdU853WAKhXM79CgNdoyhrRwXvYHX6qrDyC1FS` and generalised
  `MultiPoolOracleStage` pair handling from SOL/USDC-only to SOL/direct‑USD.
  Freshness, confidence, outlier rejection and emitted metrics stayed
  unchanged; USD1 peg validation and divergence-guard logic were not
  reintroduced.
- **Divergence guard removed.** The guard compared the canary with an
  external price and could write `trading:paused`, with hysteresis
  (ADR-115) and a shadow mode (ADR-116). Once the live path stopped fetching
  an external price, nothing called its pause writer. Its flags
  (`ENABLE_SOL_USD_CANARY_GUARD`, `CANARY_*`, `ENABLE_CANARY_ALERTS`), its
  metrics `helios_canary_guard_active` and
  `helios_canary_guard_would_trigger_total`, and the pause writer were then
  removed.
- **Reference-price writer and CoinGecko cache removed.** The
  `reference_prices` writer (`upsert_reference_price`) and its toggle
  `ENABLE_CANARY_TIMESERIES` had no caller, and the CoinGecko cache
  `helios/backfill/sol_usd_cache.py` had no importer; both were removed with
  the `COINGECKO_*` settings.

## References

- Implementation spec "Central SOL/USD Price Feed v2" and retrospective
  "Implementation Lessons": not distributed.
- Fallback philosophy: @doc[1573a11808a84090] "System Behavior During
  Uncertainty"
- Code: `helios/trading/price_oracle.py`,
  `helios/orchestrator/rpc_pipeline_orchestrator.py`
- Config: `helios/config.py` (SOL/USD section)
- Migration: `scripts/migrations/versions/reference_prices_20250120.py`
- SQL fallback: `scripts/migrations/20250120_reference_prices.sql`
