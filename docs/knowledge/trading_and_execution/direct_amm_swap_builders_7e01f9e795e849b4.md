---
id: 7e01f9e795e849b4
kind: kb
title: "Direct AMM Swap Builders Architecture"
created: 2025-11-29
updated: 2026-11-28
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
    heading: "Core model"
  - id: 7e01f9e795e80002
    key: mechanics
    heading: "How a swap runs"
  - id: 7e01f9e795e80003
    key: examples
    heading: "Example"
---

# Direct AMM swap builders

The direct swap module, `helios/trading/direct_swap/`, builds swap
instructions for supported Solana AMMs (automated market makers: on-chain
programs that swap tokens against liquidity pools using a formula) without
Jupiter's aggregator API. With `SWAP_PROVIDER=direct`, the production-standard
default, hot-path BUYs and SELLs bypass Jupiter. This makes instruction
construction fully visible, saves 200-500ms of latency per trade, and removes
external API dependencies from the critical trading path.

It supports Raydium V4, Raydium CPMM, Meteora DAMM v2 and PumpSwap.

## Background

Helios originally relied only on Jupiter's aggregator API for swap execution.
Jupiter provided automatic routing across DEXes, slippage protection and
compute-unit management, and a simple HTTP interface with quote and swap
endpoints. The dependency also brought:

- **Latency overhead:** 700-1200ms for the quote and swap API calls.
- **Opacity:** instruction construction happened out of sight.
- **External failure modes:** rate limits, circuit-breaker trips, API
  downtime.
- **Platform fees:** 0.2% on public endpoints.

For single-pool swaps, the direct builders construct instructions locally (no
network calls), read pool state directly from RPC, and submit transactions
directly to Solana or Jito. This brings swap construction in-house, in line
with Helios's "proprietary data as alpha" philosophy.

Scope decisions:

- **Four AMMs.** They cover >90% of new token liquidity. Supporting every AMM
  that Jupiter supports was rejected: more AMMs bring diminishing returns and
  a larger maintenance burden.
- **Single-pool swaps only.** Multi-hop routing (for example Token A → USDC →
  Token B) remains Jupiter's domain. Cross-program composability, liquidity
  aggregation across pools and dynamic routing optimisation are also out of
  scope.
- **Jupiter as an explicit alternative.** `SWAP_PROVIDER=jupiter` selects the
  Jupiter flow; the direct path never falls back to Jupiter on its own (see
  [Error handling](#error-handling)).

## Supported AMMs

A builder is the AMM-specific class that constructs the swap instruction data
and account list. `get_swap_builder(program_id)` maps each AMM program ID to
exactly one builder:

| AMM | Program ID | Builder | Compute units |
| :-- | :-- | :-- | :-- |
| Raydium V4 | `675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8` | `RaydiumV4Builder` | 400k (Serum CPI) |
| Raydium CPMM | `CPMMoo8L3F4NbTegBCKVNunggL7H1ZpdTHKxQB5qKP1C` | `RaydiumCPMMBuilder` | 200k |
| Meteora DAMM v2 | `cpamdpZCGKUy5JxQXB4dcpGPiikHawvSWAd6mEn1sGG` | `MeteoraDAMMV2Builder` | 200k |
| PumpSwap | `pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA` | `PumpswapBuilder` | 200k |

## Core model

### Pool state

`PoolState` gives one interface to the current reserves, vaults, mints and
configuration of a pool, across all AMMs. A vault is the SPL token account
that holds the pool's liquidity for one side of the pair.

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

### Constant-product math

All supported AMMs use the constant-product formula, `x * y = k` (the product
of the reserves stays constant), with fees:

```python
def calculate_swap_output(reserve_in, reserve_out, amount_in, fee_bps):
    # Apply fee to input
    amount_in_after_fee = amount_in * (10000 - fee_bps) / 10000
    
    # Constant product: out = (reserve_out * amount_in_after_fee) / (reserve_in + amount_in_after_fee)
    amount_out = (reserve_out * amount_in_after_fee) // (reserve_in + amount_in_after_fee)
    return amount_out
```

### Instruction layouts

Each AMM has its own instruction layout. The discriminator, the leading bytes
of the instruction data, tells the on-chain program which instruction it is.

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

Direct PumpSwap buys use `buy_exact_quote_in` because the strategy spends a
fixed quote budget and enforces a minimum base-token fill. Sells use PumpSwap
`sell`.

### Slippage

Slippage is the maximum accepted difference between the expected and the
actual swap output, in basis points. The tolerances are wide by strategic
decision, verified correct in tests:

- **BUY:** 8% production direct-entry base. The global retry ceiling governs
  entries and maintenance swaps.
- **SELL:** 12% production direct-exit base, with a direct-sell rescue
  ceiling of 30% and 10 total attempts for the t=2min PumpSwap strategy.

Jito MEV protection prevents sandwiching, so Helios prefers execution over
precision: wide slippage absorbs fees, taxes, price movement and stale
reserves, and executing at a worse price is better than failing. The settings
are under [Configuration](#configuration).

### PumpSwap cashback

PumpSwap cashback support has two separate pieces:

- **Swap account wiring.** Cashback-enabled PumpSwap buys append the
  `UserVolumeAccumulator` WSOL ATA (associated token account, derived from
  wallet and mint) as the first remaining account. Sells append that WSOL ATA
  followed by the `UserVolumeAccumulator` PDA.
- **Lifecycle setup.** Before a cashback-enabled PumpSwap swap, Helios checks
  whether the trading wallet's Pump AMM `UserVolumeAccumulator` account
  exists. If it is missing, Helios prepends `init_user_volume_accumulator`.
  Helios also prepends an idempotent create-ATA instruction for the
  accumulator WSOL ATA.

Non-cashback PumpSwap trades keep the existing instruction shape, and the
first cashback buy or sell from a wallet cannot fail on an uninitialised
accumulator.

The executor exposes claims as `claim_pumpswap_cashback()`. The claim path
reads the accumulator WSOL ATA balance first, skips the transaction below the
configured minimum, creates the user's WSOL ATA idempotently, and sends
PumpSwap `claim_cashback`.

By default Helios leaves the user's WSOL ATA open after a claim. Callers can
request `unwrap_to_sol=True`, but Helios closes the user's WSOL ATA only when
this claim created it. Existing user WSOL ATAs stay open, so a claim cannot
accidentally sweep unrelated WSOL back to native SOL.

## How a swap runs

1. **The executor determines the swap parameters:** input and output mints,
   the amount to swap, the pool address and the program ID.
2. **The state fetcher retrieves the pool data.** It fetches the pool account
   via RPC, parses it by program ID and fetches the vault balances. For V4 it
   also resolves the Serum accounts (with a 24h cache).
3. **The registry selects the builder:** `get_swap_builder(program_id)`
   returns a builder instance.
4. **The builder calculates the expected output.** It determines the swap
   direction (base→quote or quote→base), applies the constant-product formula
   with fees, and calculates the minimum acceptable output with slippage.
5. **The builder constructs the instruction:** instruction data
   (discriminator + amounts) and the accounts in the order the AMM requires.
   It returns an `Instruction` object.
6. **The executor submits the transaction.** It adds the compute budget and
   priority fee, signs with the trading wallet, and submits via Jito/Helius or
   standard RPC.

### Account ordering

Each AMM requires a specific account order. Raydium V4:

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

### Serum accounts (V4 only)

Raydium V4 integrates with Serum, an order-book DEX, for additional
liquidity, and is the only supported AMM that needs Serum DEX accounts:

1. The pool state contains the Serum market address.
2. The state fetcher reads the market account to find the order-book and
   vault addresses.
3. The results are cached for 24 hours; the Serum structure rarely changes.
4. V4 uses 400k compute units (against 200k for the others) because it makes
   CPI calls (cross-program invocations) to Serum DEX.

### Errors

Each failure mode has its own error type:

```python
DirectSwapError (base)
├── UnsupportedAMMError    # Unknown program ID
├── PoolStateParseError    # Can't parse pool data
├── ZeroReservesError      # Pool has no liquidity
└── InvalidSwapParamsError # Bad input parameters
```

## Executor integration

### Configuration

`JupiterExecutor` takes the direct path through configuration (search
`helios/config.py` for `DIRECT_SWAP_`):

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

Direct sells have their own retry ceiling and retry count. The global
`SLIPPAGE_RETRY_CEILING_BPS` remains suitable for entries and maintenance
swaps, and `SLIPPAGE_RETRY_STEP_BPS` sets the step size for both the buy and
the sell ladder. The sell-specific ceiling keeps the production exit ladder
from silently stopping after one attempt when sell slippage starts above the
global ceiling.

### Routing

The executor routes on `SWAP_PROVIDER`:

```python
# In JupiterExecutor.buy() and sell(), via _execute_direct_buy() / _execute_direct_sell()
if self.config.SWAP_PROVIDER == "direct":
    if not program_id:
        raise ConfigurationError("Direct swap requires program_id")
    if not self._direct.is_supported(program_id):
        raise UnsupportedAMMError(f"AMM {program_id} not supported")
    
    return await self._direct.execute(...)
else:
    # Use existing Jupiter flow
    return await self._execute_swap(...)
```

The program ID reaches the executor by two routes:

- **BUY (entry):** the `predictions_outbox` query joins the `pools` table to
  get `program_id`, which passes through `EntryProcessor` →
  `ExecutionHandler` → `JupiterExecutor`.
- **SELL (exit):** `open_positions` has `pool_address` but lacks
  `program_id`, so `PriceMonitorTask` looks up `program_id` in the `pools`
  table and passes both to `ExecutionHandler` → `JupiterExecutor`.

### Error handling

By design there is **no automatic fallback** to Jupiter; errors fail loudly:

- `UnsupportedAMMError` fails the trade.
- `PoolStateParseError` fails the trade.
- Other errors fail with `ExecutorError`.

Failures stay visible instead of silently degrading to Jupiter.

### Jito tips

The `attempt` parameter threads from `buy()`/`sell()` through the direct
path to submission, so Jito tips escalate on retries (p50 → p50 → p75 → p95), as on the Jupiter path. See
[Jito and Helius Sender integration](jito_helius_sender_integration_f8f8603743d84b21.md).

### Metrics

Direct swap metrics are recorded automatically:

- `helios_direct_swap_attempts_total{amm_type, direction}`
- `helios_direct_swap_success_total{amm_type, direction}`
- `helios_direct_swap_failures_total{amm_type, direction, reason}`
- `helios_direct_swap_latency_seconds{amm_type, phase}`

## Example

A USDC → token swap on Raydium CPMM:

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

## Pitfalls

- **Discriminator mismatches.** A wrong discriminator causes "invalid
  instruction" errors. Always verify discriminators against mainnet
  transactions before deployment. `test_discriminators.py` validates against
  mainnet-verified values and checks the SHA256 derivation for Anchor
  programs. If an AMM upgrades its program, its discriminators and account
  layouts may change: re-verify against mainnet and update the builders.
- **Account ordering.** Accounts in the wrong order cause program errors. Each
  builder has the exact order; never modify it without testing.
- **Stale reserves.** Reserves change between calculation and execution. Pool
  state should ideally be <5 seconds old; the slippage tolerance absorbs the
  rest.
- **Missing Serum accounts (V4).** V4 swaps fail without Serum market data, so
  the state fetcher must resolve and cache the Serum accounts.
- **Token-2022 vs SPL Token.** Using the wrong token program for a Token-2022
  asset fails; the pool state tracks the token program per vault.
- **High-tax tokens.** Tokens with transfer taxes cause slippage failures. The
  wide production slippage settings absorb them, and monitoring detects
  chronic failures.
- **Zero reserves.** A swap on an empty pool raises `ZeroReservesError`;
  handle it gracefully.
- **Changing a built instruction.** Instruction data and accounts are tightly
  coupled; any change requires rebuilding the instruction.

## Testing

Unit tests use mock pool states. For integration testing, consider a mainnet
fork or devnet pools. The discriminator validation tests use empirically
verified constants from `discriminator_verification_*.json` files.

## References

### Code

- Module: `helios/trading/direct_swap/`
- Tests: `tests/trading/direct_swap/` (139 tests collected by `pytest --collect-only`, including comprehensive discriminator validation)
  - `test_math.py` - 21 tests for constant-product AMM math
  - `test_swap_registry.py` - 9 tests for builder registration and AMM labeling
  - `test_builders.py` - 7 tests for instruction construction
  - `test_builder_branches.py` - 30 tests for builder branch cases
  - `test_discriminators.py` - 17 tests for discriminator validation and drift detection
  - `test_state_fetcher.py` - 26 tests for pool-state fetching
  - `test_monitoring.py` - 16 tests for direct-swap metrics
  - `test_executor_integration.py` - 9 tests for JupiterExecutor integration
  - `test_executor_attempt_threading.py` - 4 tests for Jito attempt parameter threading
- Config: `helios/config.py` (search for `DIRECT_SWAP_`)
- Evidence: private discriminator-verification captures (not distributed)

### Design documents (not distributed)

The specification, the phased implementation plan, the retrospective with
implementation results and metrics (updated 2025-11-29 with test addendum),
the discriminator verification (mainnet validation process) and the
code-evidence analysis of the existing decoders.

### External

- [Raydium V4 SDK](https://github.com/raydium-io/raydium-sdk)
- [Raydium CPMM Docs](https://docs.raydium.io/products/cpmm)
- [Meteora DAMM Documentation](https://docs.meteora.ag/)
- [Anchor Discriminator Derivation](https://www.anchor-lang.com/docs/basics/idl#discriminators)
- [Solana Cookbook - PDAs](https://solanacookbook.com/core-concepts/pdas.html)
