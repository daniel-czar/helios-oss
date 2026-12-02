---
id: 433ed3acd37947b7
kind: kb
title: "Trading Worker Refactor — Modular Three-Phase Architecture"
created: 2025-11-28
updated: 2026-12-01
domain: technical
subsystem: trading_and_execution
doc_role: concept
canon_status: current
summary: "Modular trading-worker architecture with the three-phase Claim → Execute → Reconcile split, mirroring the staged-pipeline decomposition."
tags: [trading, worker, refactor, three-phase, claim, execute, reconcile]
projects: [project_helios]
code_paths:
  - helios/trading/
  - helios/trading/tasks/
links:
  - rel: see_also
    id: 7a386f83b9354995
    note: "KB — RPC Orchestrator Staged Pipeline (analogous decomposition)"
anchors:
  - id: a1b2c3d4e5f60001
    key: architecture
    heading: "Architecture"
  - id: a1b2c3d4e5f60002
    key: module-structure
    heading: "Module layout"
  - id: a1b2c3d4e5f60003
    key: wiring
    heading: "Wiring in main.py"
---

# Trading worker refactor

The refactor split the monolithic `helios/trading/worker.py` (~1,700 LOC) into
a lean orchestrator (~200 LOC) and specialised components, each with a single
responsibility. It kept the crash-safe three-phase transaction pattern and
left behaviour and the database schema unchanged. An independent regression
review validated the behavioural contracts described below.

At the refactor, the outcomes were:

- ~88% fewer orchestrator lines (1,700 → 200);
- 10 new focused modules with clear boundaries;
- one slippage retry implementation in place of two duplicates;
- a fix for a latent `price_resolver` initialisation bug in `PriceMonitorTask`;
- position IDs in the retry logs, where they had been missing.

## Why

The original `worker.py` had grown into a "god object". It held three-phase
orchestration, security screening, slippage retry (duplicated in the BUY and
SELL paths), crash recovery and the reaper, global pause management, and the
background tasks for enrichment and price monitoring. That made it hard to
navigate, to test in isolation and to change safely.

Design goals:

1. **Single responsibility:** each module handles one concern.
2. **Behavioural parity:** production semantics are preserved exactly.
3. **Type safety:** structured data flow through TypedDict contracts.
4. **Testability:** components are injectable and mockable in isolation.
5. **No schema changes:** a pure code refactor; the database is unchanged.

Non-goals: performance optimisation (deferred; a parallel Phase 2 was left as
future work) and any new feature or behaviour change.

## Architecture

The worker runs each batch in three phases. Only the first and last hold
database locks:

| Phase | Lock Duration | Operations |
|-------|---------------|------------|
| 1. Claim | <50ms | SELECT FOR UPDATE, staleness check |
| 2. Execute | None (no locks) | API calls, on-chain execution |
| 3. Reconcile | <150ms | Position insert, trade log, claim clear |

1. **Claim.** `TradingWorker` claims predictions with
   `SELECT ... FOR UPDATE SKIP LOCKED`, checks staleness and returns
   `List[prediction]`.
2. **Execute.** `EntryProcessor` produces one `ProcessingResult` per
   prediction: decision → screen → reserve → execute.
3. **Reconcile.** `ReconciliationHandler` consumes `List[ProcessingResult]`
   and atomically creates positions, logs trades and refunds failures.

| Component | Role |
| :-- | :-- |
| `TradingWorker` | Orchestrator: lifecycle (run/stop/cleanup), the Phase 1 claim, delegation of Phase 2 and Phase 3, and the periodic reaper through `RecoveryManager` |
| `SafetyGatekeeper` | Global trading pause with FAIL-CLOSED semantics |
| `EntryProcessor` | Phase 2: ML decision, security screening, reservation and execution through `TradeExecutionHandler` |
| `TradeScreener` | Security checks |
| `TradeExecutionHandler` | Centralised slippage retry loop for BUY and SELL |
| `ReconciliationHandler` | Phase 3: atomic result persistence (commit, position creation, refunds) and cleanup |
| `RecoveryManager` | Crash recovery, on-chain verification, stale claim reaping (the stale claim timeout is an intentional design choice) |
| `ProcessingResult` | TypedDict contract that carries Phase 2 outcomes to Phase 3 |

## Module layout

```
helios/trading/
├── worker.py              # Refactored orchestrator (~200 LOC)
├── main.py                # Service entry (updated wiring)
├── schemas/
│   └── processing.py      # ProcessingResult TypedDict
├── common/
│   ├── safety.py          # SafetyGatekeeper
│   └── execution_handler.py # TradeExecutionHandler
├── entry/
│   ├── processor.py       # EntryProcessor (Phase 2)
│   ├── reconciliation.py  # ReconciliationHandler (Phase 3)
│   └── screening.py       # TradeScreener
├── recovery/
│   └── manager.py         # RecoveryManager (reaper + on-chain)
└── tasks/
    ├── enrichment.py      # PositionEnrichmentTask
    └── monitor.py         # PriceMonitorTask
```

Paths below are relative to `helios/trading/`; sizes are as recorded at the
refactor.

| Module | Responsibility | LOC |
|--------|----------------|-----|
| `worker.py` | Orchestration, Phase 1, lifecycle | ~200 |
| `schemas/processing.py` | ProcessingResult TypedDict | ~40 |
| `common/safety.py` | Global pause (FAIL-CLOSED) | ~50 |
| `common/execution_handler.py` | Slippage retry logic | ~80 |
| `entry/processor.py` | Phase 2 processing | ~150 |
| `entry/reconciliation.py` | Phase 3 reconciliation | ~180 |
| `entry/screening.py` | Security checks | ~100 |
| `recovery/manager.py` | Crash recovery, reaper | ~200 |
| `tasks/enrichment.py` | Exit target enrichment | ~80 |
| `tasks/monitor.py` | Position monitoring, sells | ~250 |

## Design decisions

### The ProcessingResult contract

```python
class ProcessingResult(TypedDict, total=False):
    # Core identifiers
    prediction: Dict[str, Any]
    pool_address: str
    worker_id: str
    
    # Decision outcomes
    should_process: bool
    skip_reason: Optional[str]
    block_reason: Optional[str]
    security_result: Optional[Dict[str, Any]]
    trade_size: Optional[Decimal]
    
    # Execution state
    reservation_succeeded: bool
    reserved_amount: Optional[Decimal]
    intent_id: Optional[str]
    execution_success: bool
    execution_receipt: Optional[Dict[str, Any]]
    execution_error: Optional[str]
    
    # Failure classification
    permanent_failure: bool
    permanent_reason: Optional[str]
    critical_failure: bool
```

A TypedDict gives type safety without runtime overhead, and `total=False` lets
Phase 2 fill the result in incrementally.

### One slippage retry implementation

Slippage retry used to be duplicated in
`TradingWorker._execute_buy_with_slippage_retry` and
`PriceMonitorTask._execute_sell`. `TradeExecutionHandler` now holds a single
implementation for BUY and SELL, configured through the `SLIPPAGE_RETRY_*`
settings, with consistent logging that carries context identifiers.

### Fail-closed pause

`SafetyGatekeeper.is_trading_paused()` returns `True` (paused) on a database
query failure, a JSON parse error or any unexpected exception, so any
ambiguity halts entries. A missing key is the one exception: it defaults to
unpaused. Only an operator writes the `trading:paused` key; no component
sets it automatically.

The pause covers entries only; the monitor and enrichment tasks run without
checking it.

### Skipped predictions are cleared via `clear_claims_and_mark_failed()`

Predictions that are skipped (ML said do not buy, dry run, insufficient
capital) are cleared via `clear_claims_and_mark_failed()`, which sets
`predictions_outbox.skipped = TRUE`. This is existing production behaviour,
not a bug:

- the distinction exists at decision level, in the `skip_reason` field;
- the final status comes from `clear_claims_and_mark_failed()` for every
  prediction that was not executed;
- blocked pools stay distinguishable through the `blocked_reason` column.

A separate `skipped` status is a possible enhancement; see
[Follow-ups](#follow-ups-recorded-at-the-refactor).

### Components are built inside the worker

`TradingWorker` constructs `SafetyGatekeeper`, `TradeExecutionHandler`,
`TradeScreener`, `EntryProcessor`, `ReconciliationHandler` and
`RecoveryManager` itself, instead of receiving them from `main.py`.
Injection from `main.py` was rejected to keep `main.py` changes small and the
component wiring self-contained: the orchestrator owns its collaborators.

## Wiring in main.py

```python
# TradingWorker (unchanged signature)
trading_worker = TradingWorker(
    self.config, self.core, risk_engine, self.executor,
    registry, bankroll_manager, trade_logger, self.price_oracle, metrics_manager,
    shutdown_event=self._shutdown_event
)

# PositionEnrichmentTask (db_handler → db_core)
enrichment_task = PositionEnrichmentTask(
    self.config, self.core, registry, metrics_manager,
    shutdown_event=self._shutdown_event
)

# PriceMonitorTask (new: price_resolver injection)
price_resolver = PriceResolver(self.db_handler, self.price_oracle, self.config)

price_monitor = PriceMonitorTask(
    self.config,
    self.core,
    registry,
    self.executor,
    trade_logger,
    metrics_manager,
    price_resolver=price_resolver,
    shutdown_event=self._shutdown_event,
)
```

| Component | Parameter Change |
|-----------|------------------|
| `PositionEnrichmentTask` | `db_handler` → `db_core` (positional) |
| `PriceMonitorTask` | `db_handler` → `db_core` (positional), removed `db_core=` kwarg, added `price_resolver=` |

Current `main.py` also passes `wallet_cache=` to `TradingWorker` and
`PriceMonitorTask`, and builds `PositionEnrichmentTask` only when
`TRADING_USE_LEGACY_EXIT_ENRICHMENT` is on (default `false`) and the frontier
runtime family supports legacy exit predictions.

Pitfalls:

- **`DbCore`, not `TradingDataAccess`.** The tasks receive `DbCore` directly
  and construct their own DAL instance internally. Do not pass
  `TradingDataAccess` to the task constructors.
- **`PriceResolver` is required.** `PriceMonitorTask` needs `price_resolver`
  for canonical live pricing. Without it, exit evaluation fails closed
  instead of falling back to token_timeseries.

## Bugs fixed by the refactor

**`PriceMonitorTask` `price_resolver`.** `PriceMonitorTask.__init__` neither
accepted nor initialised `price_resolver`, but `_get_cached_price` referenced
`self.price_resolver` on the pool-centric live-price path: a latent
AttributeError. The new signature accepts and stores it:

```python
def __init__(
    self,
    ...
    price_resolver: Optional[PriceResolver] = None,
    ...
):
    self.price_resolver = price_resolver
```

**`executor.py` syntax error (pre-existing).** Deployment of the refactor
uncovered and fixed malformed try/except indentation in `executor.py` (now
the `helios/trading/executor/` package):
`except Exception:` sat at the wrong indentation level, and
`await asyncio.sleep(2)` was inside the except block instead of the while
loop.

## Verify

Use the checked-in module layout directly; there is no staging or backup-file
deployment step in this reference release.

```bash
# Syntax check
python -m py_compile helios/trading/main.py
python -m compileall -q helios/trading/executor/

# Import smoke test
python -c "
from helios.trading.worker import TradingWorker
from helios.trading.tasks.enrichment import PositionEnrichmentTask
from helios.trading.tasks.monitor import PriceMonitorTask
from helios.pricing.price_resolver import PriceResolver
print('✓ All imports resolve')
"

# Full service import
python -c "from helios.trading.main import TradingService; print('✓ OK')"
```

Then run `pytest tests/trading/ -v` to check behavioural parity. If tests
fail, treat the checked-in implementation and the regression suite as one
unit: fix the failing behavioural contract rather than restoring an
untracked backup.

## Follow-ups recorded at the refactor

1. **Parallel Phase 2:** process predictions concurrently with
   `asyncio.gather` (Phase 2 was then sequential).
2. **Separate skipped status:** a `clear_claims_and_mark_skipped()` DAL method
   for semantic clarity.
3. **Metrics per component:** component-level timing metrics for the processor
   and reconciler.
4. **Unit test coverage:** focused tests for each extracted component.

## References

- Analogous refactor: KB `7a386f83b9354995`
  ([RPC Orchestrator Pipeline](../pipeline_and_discovery/orchestrator_pipeline_7a386f83b9354995.md))
- Code: `helios/trading/worker.py`, `helios/trading/main.py`, `helios/trading/{common,entry,recovery,tasks,schemas}/`
