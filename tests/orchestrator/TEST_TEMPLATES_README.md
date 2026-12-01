# RPC Orchestrator Coverage Tests - Templates

These three test files are designed as **high-impact templates** to push orchestrator coverage past 75%. Each targets a major uncovered block with comprehensive test patterns you can replicate.

## Files Created

### 1. `test_rpc_orchestrator_coverage_per_cycle_summary.py`
**Target**: Lines 1090-1121 (Per-cycle summary block)

**What it covers**:
- Cycle index incrementation
- `h_cycle.observe()` histogram recording
- Modulo-10 persistence logic (`db.set_pipeline_state_value`)
- Summary logging without format errors

**Key patterns**:
```python
# Start with _cycle_index=9 to hit modulo-10 on first cycle
o._cycle_index = 9

# Use tracking histogram to verify observe() calls
class _Hist:
    def __init__(self):
        self.observations = []
    def observe(self, v):
        self.observations.append(v)

# Assert persistence only happens at modulo-10
assert o._cycle_index == 10
db.set_pipeline_state_value.assert_called_once_with("rpc:cycle_index", "10")
```

**Tests included**:
1. `test_per_cycle_summary_with_modulo_10_persistence` - Full happy path
2. `test_per_cycle_summary_skips_persistence_when_not_modulo_10` - Verifies conditional logic

---

### 2. `test_rpc_orchestrator_coverage_lifecycle_giveup.py`
**Target**: Lines 1366-1400 (Lifecycle processor give-up/backoff path)

**What it covers**:
- Consecutive failure handling
- Exponential backoff with sleep tracking
- Error counter and threshold logic
- Recovery and error counter reset

**Key patterns**:
```python
# Control when lifecycle fails vs succeeds
lifecycle_calls = {"count": 0}

async def _controlled_to_thread(fn, *args, **kwargs):
    if "lifecycle" in str(fn):
        lifecycle_calls["count"] += 1
        if lifecycle_calls["count"] <= 2:
            raise RuntimeError("Failure")
        return None  # Succeed on third call
    return fn(*args, **kwargs)

# Track sleep durations to verify backoff
sleep_durations = []
async def _tracked_sleep(duration):
    sleep_durations.append(duration)
    if len(sleep_durations) >= 4:
        o._running = False
```

**Tests included**:
1. `test_lifecycle_processor_consecutive_failures_then_recovery` - Main supervision path
2. `test_lifecycle_processor_backoff_escalation` - Verifies exponential backoff
3. `test_lifecycle_processor_recovery_resets_error_counter` - Tests error counter reset
4. `test_lifecycle_processor_handles_empty_pool_list` - Edge case handling

---

### 3. `test_rpc_orchestrator_coverage_decode_error_metrics.py`
**Target**: Lines 763-766, 817-818 (Prefetch decode error metrics)

**What it covers**:
- `tick_with_prefetched()` decode failures
- `c_snap_err.labels(reason='decode').inc()` metric recording
- Fallback to `tick()` behavior
- Double-error paths (GMA + decode failures)

**Key patterns**:
```python
# Track label calls to verify reason='decode'
class _Counter:
    def __init__(self):
        self.count = 0
        self.label_calls = []
    
    def labels(self, **kwargs):
        self.label_calls.append(kwargs)
        return self

# Make specific pools fail decode
async def _twf(ctx, window_swaps, current_slot=None, prefetched=None):
    if ctx.pool_id == "DECODE_FAIL":
        raise ValueError("Decode error")
    return {...}

# Assert specific label was used
decode_errors = [
    call for call in o.metrics.c_snap_err.label_calls
    if call.get("reason") == "decode"
]
assert len(decode_errors) >= 1
```

**Tests included**:
1. `test_prefetch_decode_error_increments_metric_with_reason_label` - Main decode error path
2. `test_prefetch_gma_failure_followed_by_decode_error` - Nested error handling
3. `test_decode_error_with_unsupported_program` - Strict decode-or-skip policy

---

## Common Patterns Across All Tests

### Setup Pattern
```python
def _cfg(**overrides):
    base = dict(
        HELIUS_API_KEY="key",
        HELIUS_RPC_URL="https://dummy",
        HELIUS_WSS_URL="wss://dummy",
        # ... minimal required config
    )
    base.update(overrides)
    return SimpleNamespace(**base)

@pytest.mark.asyncio
async def test_something(monkeypatch):
    cfg = _cfg()
    db = MagicMock()
    
    with patch("helios.orchestrator.rpc_pipeline_orchestrator.HeliusClient"), \
         patch("helios.orchestrator.rpc_pipeline_orchestrator.WebSocketConnectionManager"):
        o = RpcPipelineOrchestrator(cfg, db)
```

### Minimal Pool Setup
```python
db.get_pools_by_status.return_value = [{
    "pool_address": "TEST",
    "program_id": "RAY",
    "token1_address": "bm",
    "token1_account": "",
    "token2_address": "qm",
    "token2_account": "",
    "status": "ACTIVE",
    "is_reference_pool": False
}]
```

### Fast Async Execution
```python
# Make to_thread synchronous for tests
async def _immediate(fn, *a, **k):
    return fn(*a, **k)
monkeypatch.setattr(asyncio, "to_thread", _immediate)

# Make sleep fast
async def _fast_sleep(duration):
    await asyncio.sleep(0.001)  # 1ms instead of seconds
monkeypatch.setattr(asyncio, "sleep", _fast_sleep)
```

### Logger No-op
```python
with patch("helios.orchestrator.rpc_pipeline_orchestrator.logger") as mock_logger:
    mock_logger.info = MagicMock()
    mock_logger.warning = MagicMock()
    mock_logger.error = MagicMock()
    # ... test code
```

---

## How to Use These Templates

### For Tier 2 Items (Good Value):

**Stop() branches (lines 402-434)**:
- Adapt `test_rpc_orchestrator_coverage_batch31_stop_basic.py` pattern
- Add tests for discovery_enhanced, ops_guard_task cancellation
- Already have `test_stop_cancels_ops_guard_task` - expand on it

**Filter logs + skip metrics (lines 539-560)**:
- Use per-cycle summary test structure
- Add MONITOR_ONLY_ALLOWED_QUOTES filter logic
- Track `c_skipped_pools_total.labels(status=...).inc()` calls

**Decimals persistence failure (lines 600-606)**:
- Set `ENABLE_DECIMALS_PERSISTENCE=True`
- Make `db.pipeline.update_token_decimals_and_supply_bulk` raise
- Verify cycle continues (error is suppressed)

### For Tier 3 Items (Nice to Have):

**Transaction drain branches (lines 446-472)**:
- Mock `_tx.get_completed_buckets` to return non-empty list
- Verify drain logic processes and logs correctly

**Lifecycle DB adapter returns (lines 1422+)**:
- These are small guard returns in the DB adapter
- Low priority, but can add simple tests that exercise each branch

---

## Running These Tests

```bash
# Run all three templates
pytest test_rpc_orchestrator_coverage_per_cycle_summary.py -v
pytest test_rpc_orchestrator_coverage_lifecycle_giveup.py -v
pytest test_rpc_orchestrator_coverage_decode_error_metrics.py -v

# Run with coverage
pytest test_rpc_orchestrator_coverage_per_cycle_summary.py \
  --cov=helios.orchestrator.rpc_pipeline_orchestrator \
  --cov-report=term-missing

# All together
pytest test_rpc_orchestrator_coverage_*.py \
  --cov=helios.orchestrator.rpc_pipeline_orchestrator \
  --cov-report=html
```

---

## Expected Coverage Impact

Based on line counts:
- **Per-cycle summary**: ~30 lines → +2-3% coverage
- **Lifecycle give-up**: ~35 lines → +2-3% coverage  
- **Decode error metrics**: ~20 lines → +1-2% coverage

**Combined**: Should push from 75% → **80-83%** coverage

---

## Next Steps

1. **Verify these run**: Copy to your test suite and run them
2. **Check coverage**: See actual coverage increase
3. **Replicate patterns**: Use these as templates for remaining Tier 2/3 items
4. **Iterate**: Add more tests following these same patterns

The key insight: These tests are **deterministic, fast, and focused**. They mock external boundaries heavily while testing orchestration logic thoroughly.

Let me know if you need any adjustments or want me to tackle more gaps!
