---
id: fd3a983ae3d57af1
alias: wood state attitude sibling fish joy
kind: runbook
title: Offline Measurement Walkthrough
created: '2026-08-04'
updated: '2026-08-04'
domain: technical
summary: Run a public-mainnet fixture through Helios decoding, direct-USD pricing,
  and deterministic 15-second measurement output without network or database access.
tags:
- helios
- offline-walkthrough
- measurement-instrument
- solana
projects:
- helios
doc_status: final
canon_status: current
subsystem: research-backfill-and-validation
code_paths:
- scripts/offline_measurement_walkthrough.py
- helios/backfill/offline_measurement.py
---

# Offline Measurement Walkthrough

## 0. Overview

This walkthrough exercises one narrow but real Helios measurement path using a
neutral public-mainnet transaction already distributed with the repository.
It decodes a pool-specific Raydium V4 swap inside a multi-leg transaction,
derives direct-USD volume and reserve-based price with shared Helios logic,
places the included event into its UTC-aligned historical 15-second window,
and prints the resulting fixture-derived measurement.

It requires no network, provider key, PostgreSQL instance, private dataset,
model, label, or restored database backup.

### What This Proves

- The captured `getTransaction` payload can be decoded into a typed,
  pool-specific swap using vault balance deltas.
- Existing Helios pricing and `VolumeCalculator` logic produce deterministic
  direct-USD values and place the included event into an aligned 15-second
  measurement structure.

### What This Does Not Prove

- Reproduction of the private research dataset or empirical paper results.
- Compatibility across every venue, program version, or provider payload.
- Equivalence to the complete DB-backed `dense_grid_15s_v1` export pipeline.
- Complete historical activity coverage for the displayed window, or zero
  activity in neighboring windows.
- Trading profitability.

## 1. Safety And Preconditions

- Run from a fresh repository checkout with Python 3.11. The walkthrough
  itself has no third-party Python dependencies; the development requirements
  are needed only for the verification tests and quality gate.
- Do not set provider credentials; the walkthrough does not use them.
- Do not start PostgreSQL or restore a backup; neither is consulted.
- The fixture is the already-public
  `tests/fixtures/raydium_v4_multi_raylog_56cgNmJ2.json`. The repository's
  public-release boundary classifies it as neutral protocol evidence unrelated
  to Daniel, an operator wallet, research-corpus membership, or a performance
  verdict.
- `examples/offline_measurement/fixture_manifest.json` freezes the fixture
  fingerprint and the pool/mint/decimal/vault context that production discovery
  or database state would normally supply.

## 2. Procedure

Run:

```bash
python -m scripts.offline_measurement_walkthrough
```

Expected behavior:

- Exit code `0`.
- No stderr output.
- Deterministic JSON on stdout.
- `fixture.network_access` and `fixture.database_access` are both `false`.
- One decoded inner Raydium swap at slot `366111249`.
- The transaction signature links directly to its
  [Solscan record](https://solscan.io/tx/56cgNmJ2SZjRRgM5u9yndEyJhfEK9mfqJrJSivMovZRd23mPjsnePA9SP5HHKEqgqM5MziDca258Y3kSpNU7z3gA).
- Direct USD1 volume of `116.017925`.
- USD1 is treated at par with USD; no historical stablecoin FX oracle is used.
- The frozen contemporaneous
  [Binance SOL/USDT one-minute candle](https://data-api.binance.vision/api/v3/klines?symbol=SOLUSDT&interval=1m&startTime=1757593920000&endTime=1757593979999&limit=1)
  spans `225.12`–`226.06` and closes at `225.32`; the source query is also
  emitted directly in the output.
- Binance's official
  [kline schema](https://github.com/binance/binance-spot-api-docs/blob/master/rest-api.md#klinecandlestick-data)
  labels the returned array fields used by the frozen comparison.
- The DEX execution ratio and post-swap reserve price both fall within that
  external candle range. They are approximately `-4.00` and `-1.42` basis
  points from the Binance close, respectively.
- One fixture-derived 15-second measurement structure spanning
  `[12:32:15Z, 12:32:30Z)`.
- `scope.measurement_basis` is `single_transaction_fixture`.
- `scope.window_coverage_complete` and `scope.zero_activity_inference` are
  both `false`.

The checked expected payload lives at
`examples/offline_measurement/expected_measurement.json`.

## 3. Verification

Run the focused checks:

```bash
pytest -q \
  tests/backfill/test_offline_measurement.py \
  tests/scripts/test_offline_measurement_walkthrough.py \
  tests/backfill/test_raydium_v4_decoder.py::test_parse_swap_multi_raylog_real_fixture
```

Then run the maintained quality gate:

```bash
./scripts/check_maintained_quality_gates.sh
```

The end-to-end test executes the same public command in a subprocess and
compares its parsed JSON with the checked expected output.
The CI workflow also runs the command before defining the test suite's
syntactic `DATABASE_URL` placeholder and before installing third-party
dependencies, using `python -S` to preserve both boundaries.

## 4. Interpretation

The displayed counts and volumes are derived only from the one bundled
transaction supplied to `VolumeCalculator`. The fixture establishes that
observation; it does not establish that no other target-pool swaps occurred in
the same or neighboring 15-second intervals. Accordingly, the walkthrough
performs no zero-activity inference and is not a complete private dense-research
artifact.

`included_unique_fee_payers` is a fee-payer heuristic in this narrow example,
not a count of verified beneficial owners. The displayed price is the
post-swap reserve-implied price, not the transaction's execution-price ratio.
The Binance candle is an independent sanity reference rather than an absolute
price oracle: it is a CEX SOL/USDT minute candle, while the transaction is a DEX
WSOL/USD1 observation at a specific instant. Venue, quote asset, timestamp, and
price-definition differences mean `difference != error`; the relevant result
is that both independently derived DEX values are contemporaneously plausible
and lie inside the external minute range.
The one frozen OHLC observation remains third-party Binance market data:
Helios claims no ownership of it, and Apache-2.0 covers only Helios-authored
code and derived presentation logic.
The command does not exercise runtime window rotation/release or database
persistence. It also omits the decoder's instruction-type field because this
`jsonParsed` fixture does not independently demonstrate instruction
discriminator decoding.

## 5. Troubleshooting

- **Import error:** Confirm Python 3.11 and the repository root. The walkthrough
  has no third-party dependencies, so an import failure is a regression; do
  not install dependencies to work around it. `requirements-dev.txt` is needed
  only for tests and quality gates.
- **Output differs from the expected payload:** Run the focused tests and inspect
  decoder, pricing, or window-semantic changes before accepting a new snapshot.
- **Database/configuration error:** The walkthrough has imported a broader
  runtime surface than intended. Treat that as a regression; do not work around
  it by starting PostgreSQL or supplying production configuration.

## 6. References

- `helios/backfill/decoders/raydium_v4.py`
- `helios/utils/pricing_leg.py`
- `helios/utils/swap_pricing.py`
- `helios/calculators/volume_calculator.py`
- `helios/backfill/offline_measurement.py`
- `tests/fixtures/raydium_v4_multi_raylog_56cgNmJ2.json`
