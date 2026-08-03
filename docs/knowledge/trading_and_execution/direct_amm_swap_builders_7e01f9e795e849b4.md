---
id: 7e01f9e795e849b4
kind: kb
title: "Direct AMM Swap Builders Architecture"
created: 2025-11-29
updated: 2026-08-03
domain: technical
subsystem: trading_and_execution
doc_role: concept
canon_status: current
summary: "Direct on-chain swap execution path (`SWAP_PROVIDER=direct`): per-AMM builders for Raydium V4/CPMM, Meteora DAMM v2, and Pumpswap. Hot-path BUY/SELL bypasses Jupiter."
tags: [trading, swap, raydium, meteora, pumpswap, amm, builder]
projects: [project_helios]
code_paths:
  - helios/trading/direct_swap/
  - helios/trading/engine.py
review_after: 2026-08-04
anchors:
  - id: 7e01f9e795e80001
    key: concepts
    heading: "3. Core Concepts & Model"
  - id: 7e01f9e795e80002
    key: mechanics
    heading: "4. How It Works (Mechanics)"
  - id: 7e01f9e795e80003
    key: examples
    heading: "5. Examples & Use Cases"
---

# Knowledge Base – Direct AMM Swap Builders Architecture

## 0. Overview

**Summary (1–3 sentences):**  
The Direct AMM Swap Builders module (`helios/trading/direct_swap/`) enables Project Helios to construct swap instructions directly for supported Solana AMMs without relying on Jupiter's aggregator API. This architecture provides full transparency, reduces latency by 200-500ms per trade, and eliminates external API dependencies in the critical trading path while maintaining compatibility with Jupiter as a fallback option.

**Scope:**  
This KB covers the architecture, implementation patterns, and operational characteristics of the direct swap module including builder registration, constant-product math, pool state management, and instruction construction for Raydium V4, Raydium CPMM, Meteora DAMM v2, and Pumpswap AMMs.

**Non-goals:**  
- Multi-hop routing (remains Jupiter's domain)
- Cross-program composability
- Liquidity aggregation across multiple pools
- Dynamic routing optimization

---

## 1. Definitions & Terminology

- **AMM (Automated Market Maker)** — On-chain program that enables token swaps using liquidity pools and mathematical formulas
- **Builder** — AMM-specific class that constructs swap instruction data and account lists
- **Discriminator** — Leading bytes in instruction data that identify the instruction type to the on-chain program
- **Pool State** — Current reserves, vaults, mints, and configuration of a liquidity pool
- **Slippage** — Maximum acceptable difference between expected and actual swap output (in basis points)
- **Constant-Product Formula** — `x * y = k` AMM math where reserves maintain a constant product
- **Serum** — Order book DEX that Raydium V4 integrates with for additional liquidity
- **Vault** — SPL token account holding pool liquidity for one side of a pair
- **ATA (Associated Token Account)** — User's token account derived from wallet and mint
- **CPI (Cross-Program Invocation)** — When one program calls another (e.g., V4 calling Serum)

---

## 2. Background & Context

Project Helios originally relied exclusively on Jupiter's aggregator API for swap execution, which provided:
- Automatic routing across multiple DEXes
- Slippage protection and compute unit management
- Simple HTTP interface with quote/swap endpoints

However, this dependency introduced:
- **Latency overhead**: 700-1200ms for quote + swap API calls
- **Opacity**: No visibility into instruction construction
- **External failure modes**: Rate limits, circuit breaker trips, API downtime
- **Platform fees**: 0.2% on public endpoints

The direct swap builders eliminate these issues for single-pool swaps by:
- Constructing instructions locally (no network calls)
- Reading pool state directly from RPC
- Submitting transactions directly to Solana/Jito
- Maintaining Jupiter compatibility as a fallback

This aligns with Helios's "proprietary data as alpha" philosophy by bringing swap construction in-house.

---

## 3. Core Concepts & Model

### 3.1 Registry Pattern

The module uses a registry pattern for AMM selection:
```python
program_id → SwapBuilder class → Instruction
```

Each AMM program ID maps to exactly one builder implementation:
- `675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8` → `RaydiumV4Builder`
- `CPMMoo8L3F4NbTegBCKVNunggL7H1ZpdTHKxQB5qKP1C` → `RaydiumCPMMBuilder`
- `cpamdpZCGKUy5JxQXB4dcpGPiikHawvSWAd6mEn1sGG` → `MeteoraDAMMV2Builder`
- `pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA` → `PumpswapBuilder`

### 3.2 Pool State Abstraction

The `PoolState` dataclass provides a unified interface across all AMMs:
```python
@dataclass
class PoolState:
    pool_address: str      # Pool account
    program_id: str        # AMM program
    base_vault: str        # Base token vault
    quote_vault: str       # Quote token vault
    base_mint: str         # Base token mint
    quote_mint: str        # Quote token mint
    base_reserve: int      # Current base balance
    quote_reserve: int     # Current quote balance
    base_decimals: int     # Base token decimals
    quote_decimals: int    # Quote token decimals
    fee_bps: int          # Fee in basis points
    extra: dict           # AMM-specific data (e.g., Serum accounts)
```

### 3.3 Constant-Product Math

All supported AMMs use the constant-product formula with fees:
```python
def calculate_swap_output(reserve_in, reserve_out, amount_in, fee_bps):
    # Apply fee to input
    amount_in_after_fee = amount_in * (10000 - fee_bps) / 10000
    
    # Constant product: out = (reserve_out * amount_in_after_fee) / (reserve_in + amount_in_after_fee)
    amount_out = (reserve_out * amount_in_after_fee) // (reserve_in + amount_in_after_fee)
    return amount_out
```

### 3.4 Slippage Strategy

**Wide default tolerances** (strategic decision - verified correct in tests):
- BUY: 8% production direct-entry base, with the global retry ceiling governing
  entries and maintenance swaps.
- SELL: 12% production direct-exit base, with a direct-sell rescue ceiling of
  30% and 10 total attempts for the t=2min PumpSwap strategy.

Rationale:
- Jito MEV protection prevents sandwiching
- Wide slippage absorbs fees, taxes, and staleness
- Better to execute at worse price than fail

### 3.5 Instruction Format

Each AMM has a specific instruction layout:

**Raydium V4** (17 bytes):
```
[0]     discriminator (0x09 for swap_base_in - verified)
[1:9]   amount_in (u64 LE)
[9:17]  min_amount_out (u64 LE)
```

**Anchor Programs** (24 bytes - CPMM, Meteora, PumpSwap sell):
```
[0:8]   discriminator (8-byte Anchor discriminator - mainnet verified)
        CPMM: 8fbe5adac41e33de (SHA256 derived)
        Meteora: f8c69e91e17587c8
        PumpSwap sell: 33e685a4017f83ad
[8:16]  amount_in (u64 LE)
[16:24] min_amount_out (u64 LE)
```

**PumpSwap buy_exact_quote_in** (25 bytes):
```
[0:8]   discriminator: c62e1552b4d9e870
[8:16]  spendable_quote_in (u64 LE)
[16:24] min_base_amount_out (u64 LE)
[24]    track_volume (OptionBool encoded as bool)
```

Helios uses PumpSwap `buy_exact_quote_in` for direct buys because the strategy
spends a fixed quote budget and enforces a minimum base-token fill. The sell
path continues to use PumpSwap `sell`.

### 3.6 PumpSwap Cashback Lifecycle

PumpSwap cashback support has two separate pieces:

- Swap account wiring: cashback-enabled PumpSwap buys append the
  `UserVolumeAccumulator` WSOL ATA as the first remaining account; sells append
  that WSOL ATA followed by the `UserVolumeAccumulator` PDA.
- Lifecycle setup: before a cashback-enabled PumpSwap swap, Helios checks
  whether the trading wallet's Pump AMM `UserVolumeAccumulator` account exists.
  If it is missing, Helios prepends `init_user_volume_accumulator`. Helios also
  prepends an idempotent create-ATA instruction for the accumulator WSOL ATA.

This keeps non-cashback PumpSwap trades on the existing instruction shape while
preventing first-wallet cashback buys or sells from failing because the
accumulator lifecycle was never initialized.

Claim support is exposed through the executor as `claim_pumpswap_cashback()`.
The claim path reads the accumulator WSOL ATA balance first, skips the
transaction below the configured minimum, creates the user's WSOL ATA
idempotently, and sends PumpSwap `claim_cashback`.

By default Helios leaves the user's WSOL ATA open after claim. Callers can
request `unwrap_to_sol=True`, but Helios only closes the user's WSOL ATA when
this claim created it. Existing user WSOL ATAs stay open so claim support
cannot accidentally sweep unrelated WSOL back to native SOL.

---

## 4. How It Works (Mechanics)

### 4.1 Swap Execution Flow

```
1. Executor determines swap parameters:
   - Input/output mints
   - Amount to swap
   - Pool address and program ID

2. State Fetcher retrieves pool data:
   - Fetches pool account via RPC
   - Parses based on program ID
   - Fetches vault balances
   - For V4: resolves Serum accounts (with 24h cache)
   
3. Registry selects appropriate builder:
   get_swap_builder(program_id) → Builder instance
   
4. Builder calculates expected output:
   - Determines swap direction (base→quote or quote→base)
   - Applies constant-product formula with fees
   - Calculates minimum acceptable output with slippage
   
5. Builder constructs instruction:
   - Creates instruction data (discriminator + amounts)
   - Orders accounts per AMM requirements
   - Returns Instruction object
   
6. Executor submits transaction:
   - Adds compute budget and priority fee
   - Signs with trading wallet
   - Submits via Jito/Helius or standard RPC
```

### 4.2 Account Ordering (Critical)

Each AMM requires specific account ordering. Example for Raydium V4:

```python
accounts = [
    TOKEN_PROGRAM_ID,           # 0
    amm_id (pool),              # 1
    amm_authority,              # 2
    amm_open_orders,            # 3
    amm_target_orders,          # 4
    pool_coin_token_account,    # 5 (base vault)
    pool_pc_token_account,      # 6 (quote vault)
    serum_program_id,           # 7
    serum_market,               # 8
    serum_bids,                 # 9
    serum_asks,                 # 10
    serum_event_queue,          # 11
    serum_coin_vault,           # 12
    serum_pc_vault,             # 13
    serum_vault_signer,         # 14
    user_source_token,          # 15
    user_destination_token,     # 16
    user_source_owner,          # 17 (signer)
]
```

### 4.3 Serum Integration (V4 Only)

Raydium V4 uniquely requires Serum DEX accounts:
1. Pool state contains Serum market address
2. State fetcher reads market account to find orderbook/vault addresses
3. Results cached for 24 hours (Serum structure rarely changes)
4. V4 uses 400k compute units (vs 200k for others) due to Serum CPI

### 4.4 Error Handling

Layered error types for different failure modes:
```python
DirectSwapError (base)
├── UnsupportedAMMError    # Unknown program ID
├── PoolStateParseError    # Can't parse pool data
├── ZeroReservesError      # Pool has no liquidity
└── InvalidSwapParamsError # Bad input parameters
```

---

## 5. Examples & Use Cases

### Example A: Simple USDC → Token Swap (Raydium CPMM)

```python
# 1. Fetch pool state
pool_state = await state_fetcher.fetch_pool_state(
    pool_address="<public-cpmm-pool-address>",
    program_id=RAYDIUM_CPMM_PROGRAM,
    base_decimals=6,   # Token
    quote_decimals=6,  # USDC
)

# 2. Get builder
builder = get_swap_builder(RAYDIUM_CPMM_PROGRAM)

# 3. Calculate output
expected_out = builder.calculate_output(
    pool_state=pool_state,
    input_mint=USDC_MINT,
    amount_in=1_000_000,  # 1 USDC
)

# 4. Build instruction
min_out = calculate_min_output(expected_out, slippage_bps=1000)
instructions = builder.build_swap_instructions(
    pool_state=pool_state,
    input_mint=USDC_MINT,
    amount_in=1_000_000,
    min_amount_out=min_out,
    user_wallet=wallet_pubkey,
    user_input_ata=usdc_ata,
    user_output_ata=token_ata,
)
```

### Example B: High-Value Trade with Custom Slippage

```python
# Trading 100 SOL with tighter slippage for large trade
config.DIRECT_SWAP_SELL_SLIPPAGE_BPS = 500  # 5% instead of 15%

builder = get_swap_builder(RAYDIUM_V4_PROGRAM)
# V4 requires Serum accounts in pool_state.extra
pool_state = await state_fetcher.fetch_pool_state(...)

expected_out = builder.calculate_output(
    pool_state=pool_state,
    input_mint=WSOL_MINT,
    amount_in=100_000_000_000,  # 100 SOL
)

# Apply custom slippage
min_out = calculate_min_output(expected_out, slippage_bps=500)
```

### Example C: Fallback to Jupiter on Error

```python
try:
    # Try direct swap first
    builder = get_swap_builder(program_id)
    instructions = builder.build_swap_instructions(...)
    tx = await build_and_send_transaction(instructions)
except (UnsupportedAMMError, PoolStateParseError) as e:
    # Fallback to Jupiter for unsupported AMMs or parse failures
    logger.warning(f"Direct swap failed: {e}, falling back to Jupiter")
    quote = await jupiter_client.get_quote(...)
    tx = await jupiter_client.get_swap_transaction(quote)
```

---

## 6. Integration with JupiterExecutor

### 6.1 Configuration

The direct swap module is integrated into `JupiterExecutor` via configuration:
```python
# In .env or environment
SWAP_PROVIDER=direct  # production-standard default; "jupiter" remains an explicit override
SLIPPAGE_RETRY_ENABLED=true
SLIPPAGE_RETRY_MAX_ATTEMPTS=2       # entry/maintenance retry count
SLIPPAGE_RETRY_STEP_BPS=200        # shared retry increment
SLIPPAGE_RETRY_CEILING_BPS=1000    # entry/maintenance ceiling
DIRECT_SWAP_BUY_SLIPPAGE_BPS=800    # 8% entry base for fresh pools
DIRECT_SWAP_SELL_SLIPPAGE_BPS=1200  # 12% exit base
DIRECT_SWAP_SELL_SLIPPAGE_CEILING_BPS=3000  # 30% exit rescue cap
DIRECT_SWAP_SELL_SLIPPAGE_RETRY_MAX_ATTEMPTS=9  # 10 total exit attempts
```

Direct sells intentionally support route-specific retry ceiling and retry-count
overrides. The global `SLIPPAGE_RETRY_CEILING_BPS` remains suitable for entries
and maintenance swaps, and `SLIPPAGE_RETRY_STEP_BPS` still controls the step
size for both buy and sell ladders. The sell-specific ceiling prevents the
production exit ladder from silently stopping after one attempt when sell
slippage starts above the global ceiling.

### 6.2 Routing Logic

The executor routes based on `SWAP_PROVIDER` config:
```python
# In JupiterExecutor.buy() and sell()
if self.config.SWAP_PROVIDER == "direct":
    if not program_id:
        raise ConfigurationError("Direct swap requires program_id")
    if not self._is_supported_direct_swap_amm(program_id):
        raise UnsupportedAMMError(f"AMM {program_id} not supported")
    
    return await self._execute_direct_swap(...)
else:
    # Use existing Jupiter flow
    return await self._execute_swap(...)
```

### 6.3 Program ID Threading

**BUY Path (Entry)**:
1. `predictions_outbox` query JOINs with `pools` table to get `program_id`
2. Passed through `EntryProcessor` → `ExecutionHandler` → `JupiterExecutor`

**SELL Path (Exit)**:
1. `open_positions` has `pool_address` but not `program_id`
2. `PriceMonitorTask` looks up `program_id` from `pools` table
3. Passes both to `ExecutionHandler` → `JupiterExecutor`

### 6.4 Error Handling Strategy

**NO automatic fallback** — Per design, errors fail loudly:
- `UnsupportedAMMError` → Fails the trade
- `PoolStateParseError` → Fails the trade
- Other errors → Fail with `ExecutorError`

This ensures issues are visible rather than silently degrading to Jupiter.

### 6.5 Metrics Integration

Direct swap metrics are automatically recorded:
- `helios_direct_swap_attempts_total{amm_type, direction}`
- `helios_direct_swap_success_total{amm_type, direction}`
- `helios_direct_swap_failures_total{amm_type, direction, reason}`
- `helios_direct_swap_latency_seconds{amm_type, phase}`

---

## 7. Pitfalls & Gotchas

### 7.1 Discriminator Mismatches
**Problem**: Using wrong discriminator causes "invalid instruction" errors  
**Solution**: Always verify discriminators against mainnet transactions before deployment  
**Mitigation**: Comprehensive discriminator tests added (`test_discriminators.py`) that validate against mainnet-verified values and check SHA256 derivation for Anchor programs

### 6.2 Account Ordering
**Problem**: Accounts in wrong order cause program errors  
**Solution**: Each builder has exact account ordering; never modify without testing

### 6.3 Stale Reserves
**Problem**: Pool reserves change between calculation and execution  
**Solution**: Wide slippage tolerances (10-15%) absorb staleness

### 6.4 Missing Serum Accounts (V4)
**Problem**: V4 swaps fail without Serum market data  
**Solution**: State fetcher must resolve and cache Serum accounts

### 6.5 Token-2022 vs SPL Token
**Problem**: Using wrong token program for Token-2022 assets  
**Solution**: Pool state tracks token program per vault

### 6.6 High-Tax Tokens
**Problem**: Tokens with transfer taxes cause slippage failures  
**Solution**: Wide slippage defaults; monitoring detects chronic failures

### 6.7 Zero Reserves
**Problem**: Attempting swap on empty pool  
**Solution**: `ZeroReservesError` raised; handle gracefully

---

## 7. FAQ

**Q: Why not support all AMMs that Jupiter supports?**  
A: We target the 4 AMMs covering >90% of new token liquidity. Supporting more AMMs has diminishing returns and increases maintenance burden.

**Q: How do we handle multi-hop swaps (e.g., Token A → USDC → Token B)?**  
A: Multi-hop remains Jupiter's domain. Direct swaps are for single-pool trades only.

**Q: What happens if an AMM upgrades its program?**  
A: Discriminators and account layouts may change. We must re-verify against mainnet and update builders accordingly.

**Q: Why such wide slippage defaults (10-15%)?**  
A: Strategic decision - Jito protects from MEV, so we prefer execution over precision. Wide slippage absorbs fees, taxes, and price movement.

**Q: How does Jito tip escalation work with direct swaps?**  
A: As of 2025-11-29, the `attempt` parameter threads through from buy()/sell() to _execute_direct_swap() to _send_and_confirm_transaction(). This enables tip escalation on retries: p50 → p50 → p75 → p95, matching Jupiter path behavior.

**Q: How fresh does pool state need to be?**  
A: Ideally <5 seconds old. Staleness is absorbed by slippage tolerance.

**Q: Can we modify instruction data after building?**  
A: No - instruction data and accounts are tightly coupled. Any modification requires rebuilding.

**Q: Why does V4 need 400k compute units while others need 200k?**  
A: V4 makes CPI calls to Serum DEX, which consumes additional compute.

**Q: How do we test without mainnet access?**  
A: Unit tests use mock pool states. For integration testing, consider mainnet fork or devnet pools. Discriminator validation tests use empirically verified constants from `discriminator_verification_*.json` files.

---

## 8. References

### Internal Documentation
- Spec: not distributed - Direct AMM Swap Builders specification
- Implementation Plan: not distributed - Phased implementation guide
- Retrospective: not distributed - Implementation results and metrics (updated 2025-11-29 with test addendum)
- Discriminator Verification: not distributed - Mainnet validation process
- Code Evidence: not distributed - Existing decoder analysis

### Code Locations
- Module: `helios/trading/direct_swap/`
- Tests: `tests/trading/direct_swap/` (61 tests including comprehensive discriminator validation)
  - `test_math.py` - 20 tests for constant-product AMM math
  - `test_registry.py` - 9 tests for builder registration and AMM labeling
  - `test_builders.py` - 5 tests for instruction construction
  - `test_discriminators.py` - 14 tests for discriminator validation and drift detection
  - `test_executor_integration.py` - 9 tests for JupiterExecutor integration
  - `test_executor_attempt_threading.py` - 4 tests for Jito attempt parameter threading
- Config: `helios/config.py` (search for `DIRECT_SWAP_`)
- Evidence: private discriminator-verification captures (not distributed)

### External References
- [Raydium V4 SDK](https://github.com/raydium-io/raydium-sdk)
- [Raydium CPMM Docs](https://docs.raydium.io/products/cpmm)
- [Meteora DAMM Documentation](https://docs.meteora.ag/)
- [Anchor Discriminator Derivation](https://www.anchor-lang.com/docs/basics/idl#discriminators)
- [Solana Cookbook - PDAs](https://solanacookbook.com/core-concepts/pdas.html)
