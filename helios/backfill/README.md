# Backfill Orchestrator – Parity Backfill for ML Training

This module provides an **offline backfill pipeline** that reuses the live RPC pipeline’s decoders and volume logic to reconstruct swap/TVL features for a curated list of pools. The goal is to produce training data that is as close as possible to **what the production pipeline would have written**, for periods before the pipeline was running.

Distribution boundary: the orchestrator and decoders are included for
inspection. Private operator wrappers, curated pool inputs, labeling tools,
analysis helpers, and their output layout are intentionally not distributed.

Key entrypoints:

- Orchestrator class: `helios.backfill.orchestrator.BackfillOrchestrator`
- CLI wrapper: `python -m helios.backfill.main`
- Operational wrappers: private helpers, not included
- Post-run analysis and manual labeling: private helpers, not included

---

## Usage

### 1. Prerequisites

- Python 3.11, repo venv and dependencies installed:
  ```bash
  cd <repo-root>
  python -m venv .venv
  source .venv/bin/activate
  pip install -r requirements.txt -r requirements-dev.txt
  ```
- `.env` populated (see repo root `AGENTS.md` and `.env.example`), in particular:
  - `DATABASE_URL` – Postgres URL (backfill writes directly into this DB)
  - `HELIUS_API_KEY`, `HELIUS_RPC_URL` – Helius RPC credentials
  - `BACKFILL_MAX_CONCURRENT_RPC`, `BACKFILL_RPC_DELAY_MS` – backfill RPC pacing
  - `BITQUERY_API_KEY` – for generating SOL/USD timeseries (see below)

### 2. Generate SOL/USD Price Timeseries (Bitquery)

Backfill uses a precomputed SOL/USD timeseries CSV for TVL and USD volume:

```bash
PYTHONPATH=. .venv/bin/python <private-sol-usd-timeseries-generator> \
  --start-date 2025-10-01 \
  --end-date   2025-12-04 \
  --interval-seconds 60 \
  --min-amount-usd 500 \
  --clamp-outliers-pct 8 \
  --output-dir ./test_output
```

This produces a file like:

- `test_output/sol_price_timeseries_20251001_20251204_60s_20251204_171612.csv`

Note: SOL/USD for backfill is now read from the `sol_usd_historical` table via `HistoricalSOLUSDProvider`, populated once by `helios/scripts/ingest_historical_sol_usd.py` using Bitquery. The CSV output above is still useful for ad‑hoc validation, but the orchestrator no longer depends on it at runtime.

### 3. Prepare a Pool CSV

Backfill expects a simple CSV with one row per pool:

```csv
pool_address,dex_type,t_inception_utc,note
<pool-address-alpha>,meteora,2025-01-01T00:00:00+00:00,"synthetic example"
<pool-address-beta>,raydium_cpmm,2025-01-02T00:00:00+00:00,"synthetic example"
...
```

Example test set:

- `<private-backfill-pool-csv>`

**Source of truth – inception time**

- The `t_inception_utc` column in this CSV is the **single source of truth** for when backfill starts per pool.
- The orchestrator parses `t_inception_utc` into a UTC `datetime` and:
  - Uses it as the **start time** for the backfill window (`[t_inception, t_inception + duration_minutes]`).
  - Uses it to determine the SOL/USD price range to pre-load for TVL/volume calculations.
- Only when `t_inception_utc` is missing or unparsable does the orchestrator fall back to estimating a creation time from existing DB state / on-chain signatures.

For parity tests, always ensure `t_inception_utc` is populated and accurate;
otherwise, backfill will not target the intended historical window.

Valid `dex_type` values (must match orchestrator/registry):

- `raydium_v4`
- `raydium_cpmm`
- `raydium_clmm`
- `meteora`
- `pumpswap`

### 4. Run the Backfill (Generic)

You can run the orchestrator via the CLI wrapper:

```bash
PYTHONPATH=. .venv/bin/python -m helios.backfill.main \
  --csv <private-backfill-pool-csv> \
  --minutes 15 \
  --api-key "$HELIUS_API_KEY" \
  --rpc-url "$HELIUS_RPC_URL"
```

Recommended pacing (tune to your Helius plan):

- `BACKFILL_RPC_DELAY_MS` is a global pacer between RPC requests (roughly `~1000/delay_ms` req/s).
- `BACKFILL_MAX_CONCURRENT_RPC` bounds in-flight RPC calls (useful to actually reach the pacer target under latency).

Example configurations:

Conservative (~10 req/s):

```bash
BACKFILL_MAX_CONCURRENT_RPC=1 \
BACKFILL_RPC_DELAY_MS=100 \
PYTHONPATH=. .venv/bin/python -m helios.backfill.main ...
```

High-throughput (~500 req/s target; keep some headroom by reducing concurrency if needed):

```bash
BACKFILL_MAX_CONCURRENT_RPC=150 \
BACKFILL_RPC_DELAY_MS=2 \
PYTHONPATH=. .venv/bin/python -m helios.backfill.main ...
```

Watch the logs for rate limiting/retries (e.g. `RPC retry ... status=429`) and tune accordingly.

This will:

- Fetch historical transactions via Helius RPC,
- Parse swaps using the appropriate backfill decoder,
- Aggregate 15-second windows via `VolumeCalculator`,
- Write:
  - `swap_transactions`
  - `volume_windows_15s`
  - `pool_timeseries`
  - `pipeline_write_meta` provenance rows

### 4.1 Transaction Fetching (Performance Note)

Backfill fetches all transactions touching each pool within the target time window.

- **Preferred (Helius full-tx fast-path)**: uses `getTransactionsForAddress` with `transactionDetails="full"` and server-side `filters.blockTime.gte/lt` to stream complete transactions directly (no per-signature `getTransaction` calls).
  - This prevents silent truncation on high-volume pools and avoids an infeasible N+1 RPC pattern.
  - By default, backfill pages the entire `[start,end)` window (no time slicing).
- **Optional (time slicing)**: you can slice the window into smaller chunks to bound extremely bursty pools.
- **Fallbacks**:
  - `getTransactionsForAddress(transactionDetails="signatures")` + per-signature `getTransaction`
  - Standard Solana RPC `getSignaturesForAddress` pagination (newest-first)
  - **Optional (Enhanced SWAP-only signatures)**: uses Helius Enhanced `/addresses/{address}/transactions?type=SWAP` to fetch *only swap* signatures, then uses `getTransaction` only for those signatures.
    - This is useful when the pool/vault address history is polluted by large volumes of non-swap transactions (e.g., bots referencing the address as a read-only account), which can make the full-tx fast-path prohibitively expensive.

Tuning knobs (env vars; used by `helios/backfill/orchestrator.py`):

- `BACKFILL_HELIUS_FULL_TX_ENABLE` (default: `true`): enable the full-tx fast-path.
- `BACKFILL_HELIUS_SLICE_MINUTES` (default: `0`): `0` disables slicing; set e.g. `15` to slice by 15 minutes.
- `BACKFILL_HELIUS_SLICE_PAGE_CAP` (default: `100000`): max pages per slice (or per full window when slicing is disabled). If exceeded, the pool backfill fails fast with an explicit error (no silent truncation).
- `BACKFILL_HELIUS_SLICE_WARN_PAGES` (default: `500`): emits a warning when a single slice exceeds this many pages (helps identify pathological bursts).
- `BACKFILL_HELIUS_ENHANCED_SWAP_SIGNATURES_ENABLE` (default: `false`): enable SWAP-only signature paging via Helius Enhanced API (recommended for address-noisy pools; usually paired with `BACKFILL_HELIUS_FULL_TX_ENABLE=false`).
- `BACKFILL_HELIUS_ENHANCED_SWAP_PAGE_CAP` (default: `50000`): safety cap for Enhanced SWAP paging pages.
- `BACKFILL_HELIUS_ENHANCED_SWAP_CURSOR_MAX_HOURS` (default: `24`): lookahead window (doubling search) to find a cursor signature after `end_ts` so Enhanced paging doesn’t scan swaps after the backfill window.
- `BACKFILL_HELIUS_ENHANCED_SWAP_SLICE_MINUTES` (default: `30`): time-slice the Enhanced SWAP window to reduce the impact of cursor/dup-page issues.
- `BACKFILL_HELIUS_ENHANCED_SWAP_SLICE_PAGE_CAP` (default: `200`): max pages per Enhanced SWAP slice before failing fast.
- `BACKFILL_HELIUS_ENHANCED_SWAP_MIN_SLICE_SECONDS` (default: `60`): minimum slice size when bisecting a failing slice.
- `BACKFILL_GETTRANSACTION_BATCH_SIZE` (default: `250`): chunk size for concurrent `getTransaction` fetches when signature lists are large (prevents spawning tens of thousands of tasks at once).

### 5. Smoke Test Script

The private operator workspace used wrappers for purge-first backfills and
per-pool summaries. Those helpers and their operating notes are not included in
this distribution. Use the shipped CLI directly for code inspection; do not
infer a runnable production procedure from this historical module note.

---

## Post-run Analysis (EDA-light)

The private analyzer generated run-level and per-pool reports. Its relevant
sanity checks were:

- Window shape: `window_end - window_start == 15s`
- Timeseries coverage: `pool_timeseries` rows exist for every run window
- Swap-to-window consistency:
  - `swap_count` matches swaps grouped into the window
  - `closing_price` equals the last swap price (when available)
  - `unique_traders` equals distinct `trader_wallet` count (best-effort)

The analyzer, report filenames, and private run-folder topology are withheld.

## Internal Mechanics (Parity Highlights)

- **Pool registration for parity**
  - `_ensure_pool_registered()` seeds a minimal row into `pools` if it does not exist, using:
    - `program_id` mapped from `dex_type` via `RAYDIUM_V4_PROGRAM_DEFAULT`, `RAYDIUM_CLMM_PROGRAM_DEFAULT`, `RAYDIUM_CPMM_PROGRAM_DEFAULT`, `METEORA_DAMM_V2_PROGRAM_DEFAULT`, `PUMPSWAP_AMM_PROGRAM_DEFAULT`.
    - `token1_address` / `token1_account` from `base_mint` / `base_vault`.
    - `token2_address` / `token2_account` from `quote_mint` / `quote_vault`.
    - `created_time` ≈ true inception (from earliest tx blockTime).
  - This ensures `pool_timeseries` writes succeed and the shape of the data matches what the live pipeline would produce.

- **Swap parsing**
  - Backfill decoders live under `helios/backfill/decoders/` and mirror the live pipeline decoders:
    - `raydium_v4`, `raydium_cpmm`, `raydium_clmm`, `meteora_damm`, `pumpswap`.
  - All vault-delta decoders share `VaultDeltaDecoder`, which:
    - Computes vault deltas to infer `direction`, `input_amount_raw`, `output_amount_raw`.
    - Uses `blockTime` for `timestamp`; swaps with missing `blockTime` are **skipped** instead of stamped with `datetime.now()`.
    - Extracts post-swap reserves (`pool_coin_after`, `pool_pc_after`) for TVL.

- **Volume and TVL**
  - `VolumeCalculator` aggregates 15s windows into `volume_windows_15s`:
    - `volume_usd`, `buy_volume_usd`, `sell_volume_usd`.
    - `swap_count`, `unique_traders` (via `trader_wallet`).
    - `closing_price`, `volume_base_raw`, `volume_quote_raw`.
    - Keeps `last_swap_in_window` for reserve-based TVL.
  - Backfill orchestrator:
    - Uses `_detect_canonical_leg(base_mint, quote_mint)` to find the USD/SOL leg:
      - Treats `USDC`, `USDT`, `USD1` as USD-like.
      - Treats `WSOL` as SOL-like.
      - Returns `(mint, "base"|"quote")` when exactly one leg is USD/SOL.
    - Per-swap `volume_usd`:
      - Uses the canonical leg and direction to choose the correct raw amount.
      - Converts via decimals; for:
        - `USDC`/`USDT`/`USD1` → direct USD.
        - `WSOL` → `amount_ui * SOL/USD(ts)` via `HistoricalSOLUSDProvider` backed by `sol_usd_historical`.
    - TVL / `liquidity_usd` per 15s window:
      - Uses post-swap reserves (`pool_coin_after`, `pool_pc_after`).
      - Computes `base_ui`, `quote_ui` from decimals.
      - Uses canonical leg; TVL in leg units ≈ `2 * reserves_of_leg` (50/50 pools).
      - Converts to USD:
        - `USDC`/`USDT`/`USD1` → direct TVL.
        - `WSOL` → TVL * SOL/USD (minute-level).

- **Decimals and rate limiting**
  - `DecimalsCache` now exposes an async `get(mint)` wrapper and is pre-populated from the DB `tokens` table on startup.
  - Backfill tracks:
    - `decimal_cache_hits` vs `decimal_rpc_lookups`.
  - RPC pacing:
    - `BACKFILL_MAX_CONCURRENT_RPC` + `BACKFILL_RPC_DELAY_MS` bound concurrent `getTransaction` calls.

---

## FAQ – Differences vs Production Pipeline

These are the **intentional, bounded differences** between backfill and the live RPC pipeline.

## Known Limitations

- 24h rolling windows (as a streaming concept) are not reconstructed end-to-end; backfill focuses on 15s windows and 24h aggregates derived from them.
- `unique_traders_windows` and `pool_traders` tables are not written by backfill.
- `lifecycle_stage` in `pool_timeseries` is hardcoded to `ACTIVE` for all backfill windows (no lifecycle transitions are simulated).

### Q1: Is SOL price identical to production?

- **Backfill**:
  - Uses Bitquery-derived DEX-only minute-level SOL/USD prices, ingested into `sol_usd_historical` and served via `HistoricalSOLUSDProvider`.
- **Production**:
  - Uses the in-house multi-pool on-chain SOL/USD oracle (committee of Raydium SOL/stable pools) in `PriceOracle`.

**Practical difference:**  
Both paths are DEX-aligned and vendor-free at runtime, but backfill uses precomputed minute-level historical data from Bitquery, while production uses live on-chain committee pricing. Small numerical differences are expected; for ML features (TVL, USD volume, slopes) the shapes and relative moves are aligned, but you should not expect bit-for-bit equality of USD numbers.

### Q2: How close is TVL (`liquidity_usd`) to production?

- Uses the same conceptual formula:
  - Post-swap reserves (`pool_coin_after`, `pool_pc_after`) from decoders.
  - Decimals from `DecimalsCache`.
  - Canonical USD/SOL leg detection (USDC/USDT/USD1/WSOL).
  - TVL in leg units ≈ `2 * reserves_of_leg`.
  - USD conversion:
    - Direct for USDC/USDT/USD1.
    - Via SOL/USD for WSOL.
- **Differences vs live pipeline:**
  - Backfill only reconstructs TVL for the backfilled window; live pipeline keeps TVL up to “now”.
  - Backfill currently treats all windows as `lifecycle_stage = 1` (ACTIVE) in `pool_timeseries` for simplicity; production uses the full lifecycle (ACTIVE / EARLY_COOLDOWN / LATE_COOLDOWN).

### Q3: Are volume windows (`volume_windows_15s`) identical?

- Both backfill and production use `VolumeCalculator` with 15-second windows:
  - `volume_usd`, `buy_volume_usd`, `sell_volume_usd`.
  - `swap_count`, `unique_traders`.
  - `closing_price` from swap prices.
- Backfill:
  - Only writes 15-second windows (`volume_windows_15s`).
  - Does not currently write the 24h unique trader windows or `pool_traders` tables.
- Production:
  - Writes the same `volume_windows_15s`.
  - May also write additional 24h aggregations (unique traders, pool_traders) depending on configuration.

For training, the 15s windows and swaps are the primary source of features and are parity-aligned.

### Q4: What about swap timestamps and missing `blockTime`?

- **Backfill**:
  - For vault-delta decoders, swaps with missing or falsey `blockTime` are **skipped entirely**.
  - This avoids “now-ish” timestamps and ensures every kept swap has a matching SOL/USD price bucket.
- **Production**:
  - Uses live transaction streams; in practice, `blockTime` is almost always present for finalized mainnet swaps. The corner case where `blockTime` is missing is rare.

Design choice: backfill favors **data quality over completeness** for historical reconstruction, which is preferable for ML training (no misaligned timestamps).

### Q5: How are pools represented vs production discovery?

- Backfill:
  - Uses `_resolve_pool_context()` to decode pool state (mints, vaults).
  - Calls `_ensure_pool_registered()` to insert a **minimal** `pools` row if missing.
    - `status = 'ACTIVE'`.
    - `potentially_established = False`.
    - Many ancillary columns (`creator`, `lp_token_address`, etc.) are left `NULL`.
- Production:
  - Uses the discovery pipeline (WS logs + RPC) to populate a richer `pools` row with:
    - Creator address, LP mint, initial reserves, creation fee, validation status, etc.
  - Lifecycle processor updates `status` and `potentially_established` over time.

For training, the key parity requirement is that there **is** a `pools` row so that `pool_timeseries` can be written without FK issues. The richer discovery metadata is mostly orthogonal to the features used in ML.

### Q6: Are RPC limits and backoff identical?

- Backfill:
  - Uses `BACKFILL_MAX_CONCURRENT_RPC` + `BACKFILL_RPC_DELAY_MS` to control concurrent `getTransaction` calls.
  - `RpcClient` has its own 3x retry with exponential backoff for `429/5xx` responses.
- Production:
  - Uses `HeliusClient` pacing based on `HeliusRPC.RPC_RATE_LIMIT` (tier-specific) and per-endpoint locks.

The differences are operational (cost/latency) rather than behavioral; the **results** of `getTransaction`/`getSignaturesForAddress` are the same, just spaced differently.

### Q7: Does backfill write everything production does?

- Backfill writes:
  - `pools` (minimal seeding for parity, if missing).
  - `swap_transactions`.
  - `volume_windows_15s`.
  - `pool_timeseries`.
  - `pipeline_write_meta` for `swap_transactions` and `volume_windows_15s`.
- Production additionally writes (depending on configuration):
  - Unique trader windows (`unique_traders_windows`).
  - Per-pool trader stats (`pool_traders`).
  - Additional monitoring / discovery tables.

If you need parity for those additional tables as well, the backfill can be extended to call the corresponding DAL methods once the training requirements crystallize.

---

This README is meant as a living document; when new differences vs production are discovered or closed, update the FAQ to keep the contract between backfill and the live pipeline explicit. 
