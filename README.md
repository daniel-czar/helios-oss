<div align="center">

# Helios

**A production-grade systematic trading system for Solana**

[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-3b6ea5?style=flat-square)](LICENSE)
[![Python 3.11](https://img.shields.io/badge/python-3.11-3b6ea5?style=flat-square)](.python-version)
[![Status: reference release](https://img.shields.io/badge/status-reference%20release-777777?style=flat-square)](CONTRIBUTING.md)

[Quick start](#quick-start) · [Find your way](#find-your-way) · [Architecture](#architecture) · [Research result](#research-result) · [Paper](https://drive.google.com/file/d/1th9m04Zop0y5d9lhAuB9SVniVVTFv-8e/view?usp=drive_link)

</div>

Helios finds new liquidity pools on Solana as they launch and records each
pool's on-chain state every 15 seconds from creation. It runs governed
machine-learning research on that data and executes swaps directly against
AMM programs, with no aggregator on the hot path. It ran live on Solana
mainnet across 2025–2026 as a proprietary trading system, with real trades
held to shakedown volume. Its source has since been published here under
Apache-2.0.

> [!NOTE]
> **Reference release.** Helios is published as a reference architecture:
> this repository ships the code, tests and documentation, and the research
> data, labels and trained models stay private.
> Issues and pull requests are reviewed on a best-effort basis, and forks are
> welcome.

## Quick start

Replay one captured mainnet swap through the Helios measurement path,
offline. You need Python 3.11 and nothing else: no network, database,
credentials or third-party packages.

```bash
git clone https://github.com/daniel-czar/helios-oss.git
cd helios-oss
python3.11 -m scripts.offline_measurement_walkthrough
```

The command decodes a Raydium V4 swap from a captured `getTransaction`
payload, prices it in USD and places it in its 15-second window:

| Field                         | Value                                      |
| :---------------------------- | :----------------------------------------- |
| Swap                          | 0.515 WSOL → 116.02 USD1, slot 366,111,249 |
| Execution ratio               | 225.23 USD1 per SOL                        |
| Post-swap reserve price       | 225.29 USD1 per SOL                        |
| Binance SOL/USDT, same minute | low 225.12 · high 226.06 · close 225.32    |
| Window                        | 2025-09-11, 12:32:15–12:32:30 UTC          |

Both DEX prices fall inside the Binance candle, at −4.00 and −1.42 basis
points from its close. The full JSON is in
[`expected_measurement.json`](examples/offline_measurement/expected_measurement.json);
scope and interpretation are in the
[walkthrough runbook](docs/runbooks/fd3a983ae3d57af1_offline_measurement_walkthrough.md).

## Find your way

| You are …                  | Start with |
| :------------------------- | :--------- |
| Reviewing the engineering  | [Provenance](PROVENANCE.md) → [architecture overview](docs/architecture/da3349d4a7994708_architecture_overview.md) → [ADR index](docs/architecture/adrs/README.md) → `tests/` |
| Building on Solana         | [Decoder registry](docs/knowledge/pipeline_and_discovery/decoder_selection_registry_fd2b2ecd675f45c1.md) · [direct AMM swap builders](docs/knowledge/trading_and_execution/direct_amm_swap_builders_7e01f9e795e849b4.md) · `helios/decoders/` |
| A quant or ML researcher   | [Paper](https://drive.google.com/file/d/1th9m04Zop0y5d9lhAuB9SVniVVTFv-8e/view?usp=drive_link) · [ML Lab](dev/ml_lab/README.md) · [control-plane guide](docs/knowledge/research_backfill_and_validation/ml-lab-control-plane_4e56fe4b26e51c70.md) |
| Operating a similar system | [Runbooks](docs/runbooks/) · [running the services](#running-the-services) · [`.env.example`](.env.example) |
| Browsing the docs          | [Knowledge base](docs/knowledge/README.md) · [engineering primer](docs/architecture/536ea7cf2baf447f_engineering_primer.md) · [ADR index](docs/architecture/adrs/README.md) |
| Citing Helios              | [`CITATION.cff`](CITATION.cff), or GitHub's *Cite this repository* button |
| Reporting a vulnerability  | [`SECURITY.md`](SECURITY.md) |

## Architecture

```mermaid
flowchart LR
    pipeline["Data pipeline"] --> state[("Pool state")]
    state --> prediction["Prediction"]
    prediction --> outbox[("predictions_outbox")]
    outbox --> trading["Trading"]
    lab["ML Lab"] -. "verified models" .-> prediction
```

The pipeline reads Solana over RPC and WebSocket; the trading service sends
swaps straight to the AMM programs. Both stores live in one PostgreSQL
database, which serves the three services as storage and as message bus.

### Data pipeline

`helios/orchestrator/` · `helios/collectors/` · `helios/providers/` · `helios/decoders/`

- New-pool discovery across six AMM families from WebSocket log
  subscriptions, routed through a program-ID decoder registry
- Wall-clock-aligned 15-second snapshots from pool creation: price, reserves,
  TVL, volume windows and unique traders
- WebSocket resilience: heartbeat detection, jittered exponential backoff and
  subscription restore
- Per-status sampling, a liquidity-based reaper, and persistence that records
  whether each row came from live RPC, backfill or legacy import

### Prediction

`helios/prediction/`

- Model loading with SHA-256 checksums verified against a registry
- Split-conformal prediction sets with explicit calibration contracts
- Feature pipeline and signal outbox

### Trading

`helios/trading/`

- Swap transactions built against the pool program directly, with no
  aggregator dependency on the hot path
- Three-phase execution (claim → execute → reconcile) with
  `SELECT … FOR UPDATE SKIP LOCKED`
- Circuit breakers per external API and mark-then-execute position exits
- In-house pre-trade token screening that blocks mints with a freeze
  authority or a Token-2022 transfer hook; its no-sells honeypot check needs
  per-swap persistence, which is off by default

### Research control plane

`dev/ml_lab/`

- Dataset, label and feature specs with validators and a label
  source-of-truth linter
- Sidecar materialization, sequence-tensor and model tooling
- A readiness layer that gates research lanes: sealed-dataset floors,
  dirty-checkout gates, contract snapshot ids
- Fail-closed gates, hash-bound artifacts and promotion rules, with its own
  test suite in `tests/ml_lab/`

## Research result

Helios was built to support a research programme on Solana memecoin launches.
The programme closed on one line: **structure is learnable; magnitude is
not.**

|               | Task                                      | Result                                                                  |
| :------------ | :---------------------------------------- | :---------------------------------------------------------------------- |
| **Structure** | Organic vs. manipulated launch            | ~0.83 AUC                                                               |
|               | Pool death, detected in flight            | ~0.92 per-step AUC, strictly forward                                    |
| **Magnitude** | Ranking which clean launches go on to pay | ~0.54 AUC, where conservative replay economics needed ~2.6× top-k concentration |
|               | Learned exit controllers                  | ≤ ~0.29 of the exit-side oracle prize                                   |

The closure was tested against pre-registered bars, matched random nulls and
liquidity-only baselines, across model families, target functionals,
entry-timing cuts, cohort context, ensembling, deferred-entry triggers and
behavior-state action maps. A sealed holdout pull was left unspent. At the
operator's capital scale, no entry-side edge cleared the bar for deployment,
and trading was suspended.

The paper,
[*Structural Predictability Without Winner Selection: Evidence from High-Frequency On-Chain Solana Launch Data*](https://drive.google.com/file/d/1th9m04Zop0y5d9lhAuB9SVniVVTFv-8e/view?usp=drive_link),
reports the full results on 37,460 launches and more than 200 million
high-frequency observations.

## By the numbers

| Surface                               | Size                                                                           |
| :------------------------------------ | :----------------------------------------------------------------------------- |
| Production code, `helios/`            | ~64.7k lines of Python · 246 files                                             |
| Research control plane, `dev/ml_lab/` | ~50k lines of Python · 132 files                                               |
| Tests, `tests/`                       | ~147k lines · 335 files · 6,200+ tests · ≈ 1.2 : 1 against all shipped Python  |
| Mutation testing, `helios/trading`    | 88.2% of 5,894 mutants killed · Cosmic Ray                                     |
| Architecture decision records         | 167                                                                            |
| Knowledge base                        | 119 pages · 14 runbooks                                                        |
| Pool decoders                         | Raydium V4, Raydium CPMM, Raydium CLMM, Meteora DAMM, PumpSwap, Orca Whirlpool |
| Direct-swap builders                  | Raydium V4, Raydium CPMM, Meteora DAMM v2, PumpSwap                            |

Line counts by `cloc`. The mutation score comes from the private repository
Helios was published from, measured on 2026-04-16 over the whole
`helios/trading` package with its unit tests and nine trading integration
test files.

## Included and withheld

| Included                                       | Withheld                                                  |
| :--------------------------------------------- | :-------------------------------------------------------- |
| Production code for all three services         | Datasets and raw pulls (`dev/ml_lab/datasets/` is a stub) |
| The ML Lab control plane and its tests         | Hand-labelled outcome corpora                             |
| Tests, ADRs, knowledge base and runbooks       | Trained models                                            |
| Incremental Alembic migrations from production | The baseline database schema                              |
| Public mainnet transactions as test fixtures   | Research run and decision records, catalog registries     |

The transaction fixtures are neutral protocol evidence, with no association to
Daniel, an operator wallet, research-corpus membership or any adverse or
performance verdict. Where the documentation refers to private research evidence, it names the
evidence's role and leaves out paths and identifiers.

## Development

```bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements-dev.txt

# Tests mock the database; any syntactically valid URL works.
export DATABASE_URL=postgresql://helios:placeholder@localhost:5432/helios_test

pytest -q
./scripts/check_maintained_quality_gates.sh
```

Expected: **6,203 passed, 50 skipped.** Twenty-one of the skips need the
private research data and carry the marker `requires_private_ml_lab_data`.
For a faster pass, run `pytest -m "not e2e"`.

The quality gate runs Ruff and Black over `helios/`, `tests/`, `dev/ml_lab/`
and the walkthrough script, and mypy over the production package and the
walkthrough. CI also runs the walkthrough with `python -S` before it installs
any dependency, which keeps that script standard-library only.

`pip install .` installs no runtime dependencies: `pyproject.toml` builds
source and wheel metadata only. Use the pinned `requirements-dev.txt` above.

## Running the services

Each service has a production entry point and needs infrastructure you supply.
Configuration flows through `helios/config.py`; the variables are listed in
[`.env.example`](.env.example).

| Service       | Start                                    | Needs                                                                               |
| :------------ | :--------------------------------------- | :---------------------------------------------------------------------------------- |
| Data pipeline | `python -m helios.orchestrator.rpc_main` | PostgreSQL with the Helios base schema, and RPC provider credentials                |
| Prediction    | `python -m helios.prediction.main`       | Trained models in `MODEL_DIR` (default `./models/`) and their `model_registry` rows |
| Trading       | `python -m helios.trading.main`          | The same database, RPC access and a dedicated wallet                                |

The Alembic chain holds the incremental production migrations and expects the
base schema to exist already. Without models, the prediction service stops at
its artifact preflight.

> [!WARNING]
> `TRADING_ENABLED=false` stops new entries, while exit monitoring can keep
> running. Review the whole execution path before you start the trading
> service.

## License

Apache-2.0. See [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE).
Security: [`SECURITY.md`](SECURITY.md) · Contributing:
[`CONTRIBUTING.md`](CONTRIBUTING.md) · Citation: [`CITATION.cff`](CITATION.cff)
