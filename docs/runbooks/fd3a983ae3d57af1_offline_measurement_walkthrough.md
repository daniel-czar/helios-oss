---
id: fd3a983ae3d57af1
alias: wood state attitude sibling fish joy
kind: runbook
title: Offline Measurement Walkthrough
created: '2026-08-04'
updated: '2026-11-28'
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

# Offline measurement walkthrough

This walkthrough replays one neutral public-mainnet transaction, already
distributed with the repository, through a real Helios measurement path. It
decodes a pool-specific Raydium V4 swap inside a multi-leg transaction,
derives direct-USD volume and the reserve-based price with shared Helios
logic, and places the event in its UTC-aligned 15-second window.

It needs no network, provider key, PostgreSQL instance, private dataset,
model, label or restored database backup.

```mermaid
flowchart LR
    fixture[("Fixture")] --> decode["Decode swap"]
    decode --> price["Price in USD"]
    price --> window["15 s window"]
    window --> out["JSON output"]
    candle[("Binance candle")] -.-> out
```

## Run it

Leave provider credentials unset, keep PostgreSQL stopped and restore no
database backup: the walkthrough consults none of them. Then, from a fresh
checkout, at the repository root, with Python 3.11:

```bash
python -m scripts.offline_measurement_walkthrough
```

The walkthrough uses only the standard library. The development requirements
are needed only for the verification tests and the quality gate.

## Expected output

The command exits with code `0`, writes nothing to stderr and prints
deterministic JSON on stdout. Check these values:

| Output | Expected |
| :-- | :-- |
| `fixture.network_access`, `fixture.database_access` | both `false` |
| Decoded swap | one inner Raydium swap at slot `366111249`, whose signature links to its [Solscan record](https://solscan.io/tx/56cgNmJ2SZjRRgM5u9yndEyJhfEK9mfqJrJSivMovZRd23mPjsnePA9SP5HHKEqgqM5MziDca258Y3kSpNU7z3gA) |
| Direct USD1 volume | `116.017925`; USD1 is treated at par with USD, with no historical stablecoin FX oracle |
| Frozen Binance SOL/USDT one-minute candle | spans `225.12`–`226.06`, closes at `225.32`; the [source query](https://data-api.binance.vision/api/v3/klines?symbol=SOLUSDT&interval=1m&startTime=1757593920000&endTime=1757593979999&limit=1) is emitted in the output |
| DEX prices against the candle | execution ratio and post-swap reserve price both inside the range, about `-4.00` and `-1.42` basis points from the close |
| Measurement | one fixture-derived 15-second structure spanning `[12:32:15Z, 12:32:30Z)` |
| `scope.measurement_basis` | `single_transaction_fixture` |
| `scope.window_coverage_complete`, `scope.zero_activity_inference` | both `false` |

Binance's official
[kline schema](https://github.com/binance/binance-spot-api-docs/blob/master/rest-api.md#klinecandlestick-data)
labels the array fields used by the frozen comparison. The checked expected
payload is `examples/offline_measurement/expected_measurement.json`.

## Inputs

- **Fixture:** the already-public
  `tests/fixtures/raydium_v4_multi_raylog_56cgNmJ2.json`. The release boundary
  classifies it as neutral protocol evidence, unrelated to Daniel, an
  operator wallet, research-corpus membership or a performance verdict.
- **Manifest:** `examples/offline_measurement/fixture_manifest.json` freezes
  the fixture fingerprint and the pool, mint, decimal and vault context that
  production discovery or database state would normally supply.

## Verify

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

The end-to-end test runs the same public command in a subprocess and compares
its parsed JSON with the checked expected output. CI also runs the command
with `python -S`, before it defines the test suite's syntactic `DATABASE_URL`
placeholder and before it installs third-party dependencies, so both
boundaries stay tested.

## Reading the output

- The counts and volumes come only from the one bundled transaction passed to
  `VolumeCalculator`. They establish that observation and leave the rest of
  the 15-second interval, and the neighbouring intervals, unmeasured; the
  walkthrough makes no zero-activity inference.
- `included_unique_fee_payers` is a fee-payer heuristic in this example, not
  a count of verified beneficial owners.
- The displayed price is the post-swap reserve-implied price. The
  transaction's execution-price ratio is reported separately.
- The Binance candle is an independent sanity reference, not an absolute
  price oracle. It is a CEX SOL/USDT minute candle; the transaction
  is a DEX WSOL/USD1 observation at one instant. Venue, quote asset,
  timestamp and price definition differ, so `difference != error`. The
  relevant result is that both independently derived DEX values are
  contemporaneously plausible and lie inside the external minute range.
- The frozen OHLC observation is third-party Binance market data. Helios
  claims no ownership of it; Apache-2.0 covers only Helios-authored code and
  derived presentation logic.
- The output omits the decoder's instruction-type field: this `jsonParsed`
  fixture does not independently demonstrate instruction discriminator
  decoding.

## Scope

The walkthrough shows that:

- a captured `getTransaction` payload decodes into a typed, pool-specific
  swap using vault balance deltas;
- shared Helios pricing and `VolumeCalculator` logic produce deterministic
  direct-USD values and place the event in an aligned 15-second measurement
  structure.

Outside its scope are: reproduction of the private research dataset or the
paper's results; compatibility across every venue, program version or
provider payload; equivalence to the complete DB-backed `dense_grid_15s_v1`
export pipeline; complete historical activity coverage for the window;
runtime window rotation, release and database persistence; and trading
profitability.

## Troubleshooting

| Symptom | What it means and what to do |
| :-- | :-- |
| Import error | Confirm Python 3.11 and the repository root. The walkthrough has no third-party dependencies, so an import failure is a regression; do not install dependencies to work around it. `requirements-dev.txt` is needed only for tests and quality gates. |
| Output differs from the expected payload | Run the focused tests and inspect decoder, pricing or window-semantic changes before accepting a new snapshot. |
| Database or configuration error | The walkthrough has imported a broader runtime surface than intended. Treat it as a regression; do not work around it by starting PostgreSQL or supplying production configuration. |

## Code

- `scripts/offline_measurement_walkthrough.py` — the command
- `helios/backfill/offline_measurement.py` — the measurement assembly
- `helios/backfill/decoders/raydium_v4.py` — swap decoding
- `helios/utils/pricing_leg.py`, `helios/utils/swap_pricing.py` — direct-USD
  pricing
- `helios/calculators/volume_calculator.py` — 15-second windowing
- `tests/fixtures/raydium_v4_multi_raylog_56cgNmJ2.json` — the fixture
