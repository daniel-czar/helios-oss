---
id: 433ed3acd37947b7
kind: kb
title: "Trading Worker Refactor — Modular Three-Phase Architecture"
created: 2025-11-28
updated: 2026-05-04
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
    heading: "3. Architectural Overview"
  - id: a1b2c3d4e5f60002
    key: module-structure
    heading: "4. Module Structure"
  - id: a1b2c3d4e5f60003
    key: wiring
    heading: "6. Integration & Wiring (main.py)"
---

# Knowledge Base — Trading Worker Refactor

## 0. Executive Summary

The monolithic `helios/trading/worker.py` (~1,700 LOC) has been decomposed into
a lean orchestrator (~200 LOC) with specialized components following the
Single Responsibility Principle. The refactor preserves the crash-safe
Three-Phase Transaction pattern while improving maintainability, testability,
and code clarity. An independent regression review validated the behavioral
contracts summarized below.

**Key outcomes:**
- ~88% reduction in orchestrator LOC (1,700 → 200)
- 10 new focused modules with clear boundaries
- Centralized slippage retry logic (previously duplicated)
- Fixed latent `price_resolver` initialization bug in PriceMonitorTask
- Improved logging context (position IDs in retry logs)

---

## 1. Motivation & Background

### 1.1 Problem Statement

The original `worker.py` had grown into a "god object" containing:
- Three-phase transaction orchestration
- Security screening logic
- Slippage retry mechanics (duplicated in BUY and SELL paths)
- Crash recovery and reaper functionality
- Global pause management
- Background tasks (enrichment, price monitoring)

This made the file difficult to navigate, test in isolation, and modify safely.

### 1.2 Design Goals

1. **Single Responsibility:** Each module handles one concern
2. **Behavioral Parity:** Exact preservation of production semantics
3. **Type Safety:** Structured data flow via TypedDict contracts
4. **Testability:** Components injectable and mockable in isolation
5. **No Schema Changes:** Pure code refactor; database unchanged

### 1.3 Non-Goals

- Performance optimization (deferred; parallel Phase 2 is future work)
- New features or behavioral changes
- Database schema modifications

---

## 2. Definitions & Terminology

| Term | Definition |
|------|------------|
| **Three-Phase Pattern** | Crash-safe execution: (1) Claim predictions atomically, (2) Execute trades outside transaction, (3) Reconcile results atomically |
| **ProcessingResult** | TypedDict contract carrying Phase 2 outcomes to Phase 3 |
| **SafetyGatekeeper** | Component managing global trading pause with FAIL-CLOSED semantics |
| **TradeExecutionHandler** | Centralized slippage retry logic for BUY/SELL operations |
| **EntryProcessor** | Phase 2 handler: decision, screening, reservation, execution |
| **ReconciliationHandler** | Phase 3 handler: atomic result persistence and cleanup |
| **RecoveryManager** | Crash recovery, on-chain verification, stale claim reaping |

---

## 3. Architectural Overview

### 3.1 Component Diagram

```
┌─────────────────────────────────────────────────────────────────┐
│                      TradingWorker (Orchestrator)               │
│  • Lifecycle management (run/stop/cleanup)                      │
│  • Phase 1: Claim predictions atomically                        │
│  • Delegates Phase 2 → EntryProcessor                           │
│  • Delegates Phase 3 → ReconciliationHandler                    │
│  • Periodic reaper → RecoveryManager                            │
└─────────────────────────────────────────────────────────────────┘
         │                    │                    │
         ▼                    ▼                    ▼
┌─────────────────┐  ┌─────────────────┐  ┌─────────────────┐
│ SafetyGatekeeper│  │  EntryProcessor │  │ Reconciliation  │
│                 │  │                 │  │    Handler      │
│ • Pause check   │  │ • ML decision   │  │                 │
│ • FAIL-CLOSED   │  │ • Security      │  │ • Atomic commit │
└─────────────────┘  │ • Reservation   │  │ • Position      │
                     │ • Execution     │  │   creation      │
                     └────────┬────────┘  │ • Refunds       │
                              │           └────────┬────────┘
                              ▼                    │
                     ┌─────────────────┐           │
                     │TradeExecution   │           │
                     │    Handler      │◄──────────┘
                     │                 │
                     │ • Slippage      │
                     │   retry loop    │
                     │ • BUY/SELL      │
                     └─────────────────┘
```

### 3.2 Data Flow

1. **Phase 1 (Claim):** TradingWorker claims predictions via `SELECT ... FOR UPDATE SKIP LOCKED`, performs staleness check, returns `List[prediction]`
2. **Phase 2 (Process):** EntryProcessor produces `ProcessingResult` for each prediction (decision → screen → reserve → execute)
3. **Phase 3 (Reconcile):** ReconciliationHandler consumes `List[ProcessingResult]`, atomically creates positions, logs trades, refunds failures

### 3.3 Three-Phase Pattern Preservation

The refactor maintains the original pattern's safety guarantees:

| Phase | Lock Duration | Operations |
|-------|---------------|------------|
| 1. Claim | <50ms | SELECT FOR UPDATE, staleness check |
| 2. Execute | None (no locks) | API calls, on-chain execution |
| 3. Reconcile | <150ms | Position insert, trade log, claim clear |

---

## 4. Module Structure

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

### 4.1 Module Responsibilities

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

---

## 5. Key Technical Decisions

### 5.1 ProcessingResult Contract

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

**Rationale:** TypedDict provides type safety without runtime overhead. The `total=False` allows incremental population during Phase 2.

### 5.2 Centralized Slippage Retry

Previously, slippage retry logic was duplicated in:
- `TradingWorker._execute_buy_with_slippage_retry`
- `PriceMonitorTask._execute_sell`

Now unified in `TradeExecutionHandler`:
- Single implementation for BUY and SELL
- Configurable via `SLIPPAGE_RETRY_*` settings
- Consistent logging with context identifiers

### 5.3 FAIL-CLOSED Pause Semantics

`SafetyGatekeeper.is_trading_paused()` returns `True` (paused) on:
- Database query failure
- JSON parse error
- Missing key (default: unpaused)
- Any unexpected exception

This ensures the system fails safe by halting entries on any ambiguity.

### 5.4 Skip vs Failed Semantics (Preserved)

The peer review identified that "skipped" predictions (ML said don't buy, dry run, insufficient capital) are marked as "failed" for claim-clearing purposes. This is **existing production behavior**, not a bug:
- The distinction exists at the decision level (`skip_reason` field)
- Final status uses `clear_claims_and_mark_failed()` for all non-executed predictions
- Future enhancement could add separate `skipped` status if needed

---

## 6. Integration & Wiring (main.py)

### 6.1 Import Changes

```python
# Before
from helios.trading.worker import TradingWorker, PositionEnrichmentTask, PriceMonitorTask

# After
from helios.trading.worker import TradingWorker
from helios.trading.tasks.enrichment import PositionEnrichmentTask
from helios.trading.tasks.monitor import PriceMonitorTask
from helios.pricing.price_resolver import PriceResolver
```

### 6.2 Component Construction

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

### 6.3 Signature Changes Summary

| Component | Parameter Change |
|-----------|------------------|
| `PositionEnrichmentTask` | `db_handler` → `db_core` (positional) |
| `PriceMonitorTask` | `db_handler` → `db_core` (positional), removed `db_core=` kwarg, added `price_resolver=` |

---

## 7. Peer Review Validation

An independent regression review analyzed the refactored code. All findings
were validated:

| Finding | Verdict | Rationale |
|---------|---------|-----------|
| Skip vs Failed semantics | Preserved | Existing production behavior |
| Blocked pools marking | Preserved | `blocked_reason` column provides distinction |
| Pause scope (entry-only) | Preserved | Monitor/enrichment tasks don't check pause |
| Recovery timing | Design choice | Stale claim timeout is intentional |
| Context IDs in logs | Improvement | Refactored code adds position IDs (was missing) |
| `price_resolver` init | Bug fixed | Original had latent AttributeError |

---

## 8. Bug Fixes Included

### 8.1 PriceMonitorTask price_resolver Initialization

**Original bug:** `PriceMonitorTask.__init__` did not accept or initialize `price_resolver`, but `_get_cached_price` referenced `self.price_resolver` on the pool-centric live-price path.

**Fix:** New signature properly accepts and stores `price_resolver`:
```python
def __init__(
    self,
    ...
    price_resolver: Optional[PriceResolver] = None,
    ...
):
    self.price_resolver = price_resolver
```

### 8.2 executor.py Syntax Error (Pre-existing)

During deployment, a pre-existing syntax error in `executor.py` was discovered and fixed:
- Malformed try/except indentation around line 705
- `except Exception:` was at wrong indentation level
- `await asyncio.sleep(2)` was inside except block instead of while loop

---

## 9. Verification

Use the checked-in module layout directly; there is no staging or backup-file
deployment step in this reference release.

```bash
# Syntax check
python -m py_compile helios/trading/main.py
python -m py_compile helios/trading/executor.py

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

---

## 10. Pitfalls & Gotchas

1. **DbCore vs TradingDataAccess:** Tasks now receive `DbCore` directly and construct their own DAL instance internally. Don't pass `TradingDataAccess` to task constructors.

2. **PriceResolver dependency:** `PriceMonitorTask` requires `price_resolver` for canonical live pricing. Forgetting this now fail-closes exit evaluation instead of falling back to token_timeseries.

3. **Internal component construction:** `TradingWorker` internally constructs `SafetyGatekeeper`, `TradeExecutionHandler`, `TradeScreener`, `EntryProcessor`, `ReconciliationHandler`, and `RecoveryManager`. These are not injected from `main.py`.

4. **Test suite:** Run `pytest tests/trading/ -v` to verify behavioral parity.

---

## 11. Future Work

1. **Parallel Phase 2:** Use `asyncio.gather` to process predictions concurrently (currently sequential)
2. **Separate skipped status:** Add `clear_claims_and_mark_skipped()` DAL method for semantic clarity
3. **Metrics per component:** Add component-level metrics for processor/reconciler timing
4. **Unit test coverage:** Add focused tests for each extracted component

---

## 12. FAQ

**Q: Does this change database schemas?**
A: No. This is a pure code refactor with no schema changes.

**Q: Is behavior identical to the previous worker?**
A: Yes. All behavioral contracts are preserved. The peer review validated this.

**Q: Why not inject components from main.py?**
A: To minimize main.py changes and keep component wiring self-contained. The orchestrator owns its collaborators.

**Q: What if tests fail?**
A: Treat the checked-in implementation and regression suite as one unit; fix
the failing behavioral contract rather than restoring an untracked backup.

---

## 13. References

- Analogous refactor: KB `7a386f83b9354995` (RPC Orchestrator Pipeline)
- Code: `helios/trading/worker.py`, `helios/trading/main.py`, `helios/trading/{common,entry,recovery,tasks,schemas}/`
