# Helios — A Production-Grade Systematic Trading System for Solana

> **Maintenance status: reference release.**
> This repository is published as a production-grade *reference architecture*,
> not as a maintained product. Issues and PRs are triaged on a best-effort
> basis with no committed cadence or roadmap. Fork freely — that is the point
> of the license.

Helios is a **production-grade systematic trading system for Solana**, published
as a reference architecture: a decoupled three-service stack that discovers
newly created liquidity pools across multiple AMMs, collects
15-second-resolution account-state time series from pool inception, runs
governed ML research and prediction, and executes direct on-chain swaps without
an aggregator on the hot path. It was built and operated as a private research
system across 2025–2026 and is published here, under Apache-2.0, for the Solana
ecosystem.

**Related paper:** [*The Limits of Predictability in Memecoin Launches:
Evidence from High-Frequency Solana On-Chain Data*](https://drive.google.com/file/d/1th9m04Zop0y5d9lhAuB9SVniVVTFv-8e/view?usp=drive_link)
reports the empirical results of the research programme Helios was built to
support (37,460 launches; more than 200 million high-frequency observations).

**By the numbers** (measured with cloc on this repository):

- ~64.7k lines of production Python (`helios/`, 246 files)
- ~50k lines of ML-research control-plane Python (`dev/ml_lab/`, 132 files —
  spec/label/readiness tooling; see *Research control plane* below)
- ~147k lines of tests (`tests/`, 335 files; 6,200+ tests; test-to-code
  ratio ≈ 1.2:1 against all shipped Python)
- 167 architecture decision records (`docs/architecture/adrs/`)
- 119 knowledge-base pages (`docs/knowledge/`), 14 runbooks (`docs/runbooks/`)
- 6 AMM/CLMM decoder families: Raydium V4, Raydium CPMM, Raydium CLMM,
  Meteora DAMM, Pump.fun AMM (PumpSwap), Orca Whirlpool
- 4 direct-swap transaction builders: Raydium V4, Raydium CPMM,
  Meteora DAMM v2, PumpSwap

## What this is

**Data pipeline** (`helios/orchestrator/`, `helios/collectors/`,
`helios/providers/`, `helios/decoders/`)
- Multi-AMM new-pool discovery via WebSocket log subscriptions, routed
  through a program-ID decoder registry
- 15-second wall-clock-aligned snapshot cycles from pool inception:
  price, reserves, TVL, volume windows, unique-trader tracking
- WebSocket robustness layer: heartbeat detection, jittered exponential
  backoff, subscription restoration
- Pool lifecycle management with per-status sampling and a liquidity-based
  reaper
- Source-aware persistence (live RPC vs backfill vs legacy provenance)

**Prediction service** (`helios/prediction/`)
- Model loading with SHA-256 checksum validation against a registry
- Split-conformal prediction-set wrappers with explicit calibration contracts
- Feature pipeline and signal outbox scaffolding

**Trading service** (`helios/trading/`)
- Direct AMM swap execution — transaction builders that construct swaps
  against pool programs directly, no aggregator dependency on the hot path
- Three-phase transaction pattern (claim → execute → reconcile) with
  `SELECT ... FOR UPDATE SKIP LOCKED` concurrency
- Circuit breakers per external API; mark-then-execute position monitoring
- Pre-trade security screening integrations (TokenSniffer, RugCheck)

**Documentation corpus**
- Start at `docs/knowledge/README.md` (domain-organized wiki),
  `docs/architecture/adrs/` (normative decisions),
  `docs/runbooks/` (operational procedures).

## Five-minute reviewer tour

Helios is published for code inspection and repository-level test validation,
not as a clean-clone deployment bundle. A useful route through the repository
is:

1. Read [`PROVENANCE.md`](PROVENANCE.md) for what ran in production and why it
   was suspended.
2. Read the
   [architecture overview](docs/architecture/da3349d4a7994708_architecture_overview.md)
   for the three-service topology and data flow.
3. Inspect the
   [ADR index](docs/architecture/adrs/README.md) for the decisions behind the
   implementation.
4. Enter the [knowledge base](docs/knowledge/README.md) for subsystem-level
   explanations.
5. Read the [ML Lab overview](dev/ml_lab/README.md) for the governed research
   control plane, then inspect `tests/` for executable evidence.

The service entry points and migrations are retained as production
architecture. They are not a clean-database bootstrap: the public migration
chain is incremental from the private deployment and assumes foundational
tables that are not distributed. The trained-model and research-data layers
are also deliberately withheld.

## What this is not

- **Not a trading strategy, and not a claim of one.** No trained models, no
  datasets, and no labels ship with this repository. Nothing here should be
  read as a representation that any configuration of this software is
  profitable.
- The research programme that this infrastructure served was run to an
  honest negative verdict: at the operator's capital scale, entry-side
  predictive edge did not clear the deployability bar. The infrastructure
  and the engineering discipline are the durable assets — that is what is
  published.
- **Calibrated summary of that verdict** — stated for honesty in both
  directions, because "no deployable edge" is not the same as "no result".
  *Structural* classification worked: organic-vs-manipulated launch
  separation reached ~0.83 AUC, and in-flight pool-death detection ~0.92
  per-step AUC on strictly-forward evaluation. *Magnitude* prediction did
  not: ranking which clean launches go on to pay reached only ~0.54 AUC
  (versus the ~2.6× top-k concentration the conservative replay economics
  required), learned exit controllers captured ≤~0.29 of the exit-side
  oracle prize, and winner-upside timing ~0.075. The programme closed at
  the characterization **"structure is learnable; magnitude is not"** —
  and that closure was earned, not assumed: tested to pre-registered bars
  against matched random nulls and liquidity-only baselines across model
  families, target functionals, entry-timing cuts, cohort context,
  ensembling, deferred-entry triggers, and behavior-state action maps,
  with a sealed holdout pull left unspent.

## Research control plane (`dev/ml_lab/`)

The research control plane that produced and evaluated the programme's
models **is published**: dataset/label/feature spec models and validators,
the label source-of-truth linter, sidecar materialization, sequence-tensor
and model tooling, and the readiness layer that gates research lanes
(sealed-dataset floors, dirty-checkout gates, contract snapshot ids). It is
the part of this repository that shows how the research was *governed*:
fail-closed gates, hash-bound artifacts, and promotion rules rather than ad
hoc notebooks. Its test suite ships alongside it (`tests/ml_lab/`).

## What is withheld (deliberately)

The research **data layer** is withheld: datasets and raw pulls
(`dev/ml_lab/datasets/` ships as a stub), hand-labeled outcome corpora,
trained models, research run/decision records, and the catalog registry and
current-truth files that pin concrete private artifacts (row fingerprints,
artifact hashes, review provenance). Entry-point docs inside `dev/ml_lab/`
carry "in this distribution" banners where their commands need that layer. The
research verdict itself is stated plainly in this README (see "What this is
not" above); the ADR corpus and knowledge base document the infrastructure
and the methodology. Some documentation references still point at private
research evidence. Those documents identify the evidence role without
publishing local paths, run identifiers, or private row-level artifacts.
Neutral public-mainnet transaction fixtures remain in decoder/parser tests as
reproducible protocol evidence; they are not associated with Daniel, an
operator wallet, research-corpus membership, or any adverse/performance verdict.

## Offline measurement walkthrough

The repository includes one intentionally narrow, deterministic example that
turns a bundled public-mainnet `getTransaction` capture into a normalized swap,
direct-USD pricing, and a UTC-aligned 15-second measurement structure:

```bash
python -m scripts.offline_measurement_walkthrough
```

The command requires no network, provider credentials, database, private
dataset, model, label, or third-party Python dependency: Python 3.11 and a
fresh checkout are sufficient. It demonstrates one fixture-derived measurement
observation rather than reproducing the private empirical study, a complete
historical window, or the full DB-backed dense export.
Its output also carries a frozen Binance SOL/USDT minute candle as an
independent contemporaneous sanity reference, with explicit DEX-versus-CEX
caveats and no online lookup during execution.
See the
[offline measurement walkthrough](docs/runbooks/fd3a983ae3d57af1_offline_measurement_walkthrough.md)
for scope, expected output, interpretation, and verification.

## Local inspection and validation

Requirements: Python 3.11. PostgreSQL is not required for the test suite.

```bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements-dev.txt

# The config module validates DATABASE_URL at import time. Tests mock database
# connections, so a syntactically valid placeholder is sufficient.
export DATABASE_URL=postgresql://helios:placeholder@localhost:5432/helios_test

pytest -q
./scripts/check_maintained_quality_gates.sh
```

Expected result in this distribution: **6,203 passed, 50 skipped** — 21 of
the skips are tests marked `requires_private_ml_lab_data`; they exercise the
withheld research data layer and skip here with that reason rather than being
deleted or weakened.

The quality helper covers Ruff and Black across `helios/`, `tests/`,
`dev/ml_lab/`, and the offline walkthrough script, plus mypy across the
production package and walkthrough script. CI exercises the walkthrough with
Python's `-S` flag before installing dependencies to preserve its
standard-library-only import boundary.

**Packaging note:** `pyproject.toml` supports source-archive and wheel metadata
construction for inspection, but deliberately does not declare the runtime
dependency set. `pip install .` by itself is not a supported installation path;
use the pinned development requirements above for repository validation.

## Runtime boundary

The three service entry points are published for architectural inspection.
Running them requires operator-supplied infrastructure and artifacts that are
outside this reference release:

- The data pipeline requires PostgreSQL with an existing Helios-compatible
  foundational schema plus provider credentials. The public Alembic chain
  contains incremental production migrations, not the missing baseline schema.
- The prediction service requires trained artifacts under `MODEL_DIR`
  (default `./models/`) and corresponding `model_registry` rows.
- The trading service is intentionally excluded from the basic setup path.
  `TRADING_ENABLED=false` disables new entries only; it is **not** a global
  process kill switch, and exit monitoring can remain active. Do not start that
  service unless you have reviewed the execution path and intend to operate it.

**Prediction-service note:** no trained models ship with this repository
(see *What is withheld*), so `helios.prediction.main` fails its artifact
preflight by design — it expects model artifacts under `MODEL_DIR`
(default `./models/`) and registered entries in the `model_registry`
table. The service code is published as reference architecture; supply
your own artifacts to run it.

For a shorter test pass:

```bash
pytest -m "not e2e"
```

## License

Apache-2.0 — see [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE). Security policy:
[`SECURITY.md`](SECURITY.md). Contributions: [`CONTRIBUTING.md`](CONTRIBUTING.md).
