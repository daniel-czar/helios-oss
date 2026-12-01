---
id: cec36d1001334399
kind: kb
title: "In-House Token Security Checks — Solana-Native Detection Architecture"
created: 2025-12-10
updated: 2026-12-01
domain: technical
subsystem: safety_and_quality_controls
doc_role: concept
canon_status: current
summary: "Solana-native token-safety detection: why EVM honeypot patterns don't apply, what does, detection-vector taxonomy, integration points."
tags: [security, solana, honeypot, detection, safety, screening]
projects: [project_helios]
code_paths:
  - helios/security/
review_after: 2026-08-04
links:
  - rel: see_also
    id: f3477539f5de4630
    note: "KB: Coordinated Launch Pattern Detection (Potemkin Pool)"
anchors:
  - id: 7a8b9c0d1e2f3a4b
    key: solana-honeypot
    heading: "Why EVM honeypots do not exist on Solana"
  - id: 5c6d7e8f9a0b1c2d
    key: detection-vectors
    heading: "Detection vectors"
---

# In-house token security checks

Before Helios buys a token, `TokenSafetyChecker` runs Solana-native safety
checks in place of external providers (TokenSniffer, RugCheck). The checks
use the token's mint account, fetched over RPC on first use and cached, and
Helios's swap history to detect freeze authority, Token-2022 transfer hooks
and empirical honeypots, with no external provider cost.

They cover contract-level checks (mint authority, freeze authority, Token-2022
extensions) and empirical honeypot detection. Behavioral scams such as the
Potemkin Pool and the Staircase Scheme are covered in @doc[f3477539f5de4630].
Out of scope: wallet and holder forensics, on-chain transaction simulation,
and EVM or cross-chain security analysis.

## Why the external providers were replaced

Helios first used TokenSniffer and RugCheck for pre-trade scam detection.
Manual validation of ~170 pools showed these limits:

| Issue | Impact |
| :-- | :-- |
| EVM-centric analysis | The providers are designed for Ethereum and BSC, where custom token contracts are common; their checks map poorly to Solana's shared program architecture. |
| Missed sophisticated scams | Behavioral manipulation (Potemkin Pool, Staircase Scheme) passed the external checks; the labeller's checks for both patterns are still stubs (@doc[c8a9b2d4e6f74521]). |
| False positives | Known good tokens were flagged as risky by heuristics that do not apply to Solana. |
| Redundant data | Contract-level checks (mint and freeze authority) are trivial to extract from RPC data Helios already fetches. |
| Cost | $0.01-0.02 per API call for checks Helios can do better itself. |

Because the providers miss the hard (behavioral) scams, their contract checks
are trivial to replicate, and Solana's attack surface is narrower and well
defined, Helios replaced them entirely. Keeping them as a backup was
rejected: they check nothing Helios cannot check from its own data, their
behavioral analysis is EVM-focused and misses Solana patterns, and they would
add cost, latency and dependency risk for no benefit.

## Why EVM honeypots do not exist on Solana

On EVM chains each token deploys its own contract with a custom `transfer()`
function, which can carry any logic: blacklists, hidden fees, sell
restrictions, owner-only whitelists. For example:

```solidity
// EVM honeypot example
function transfer(address to, uint256 amount) public {
    require(whitelist[msg.sender], "Not whitelisted");  // Only creator can sell
    _transfer(msg.sender, to, amount);
}
```

On Solana there is no per-token transfer function. Every standard token uses
the same Transfer instruction in the shared, immutable SPL Token Program,
which applies the same logic to all tokens: check account ownership, check
frozen status, update balances. No custom logic is possible:

```rust
// Simplified SPL Token transfer (shared by ALL tokens)
pub fn process_transfer(accounts: &[AccountInfo], amount: u64) -> ProgramResult {
    // 1. Verify signers
    // 2. Check accounts not frozen
    // 3. Debit source, credit destination
    // NO CUSTOM LOGIC INJECTION POINT
}
```

Token creators cannot modify this code; they can only configure the token's
metadata and authorities at creation time. An EVM-style honeypot, where
`transfer()` reverts on sells, is therefore impossible on a standard SPL
token.

## The Solana attack surface

All standard Solana tokens use the SPL Token Program
(`TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA`) for transfers, minting and
burning. The Token-2022 Program
(`TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb`) extends it with optional
extensions, including transfer hooks, metadata pointers and transfer fees. A
transfer fee is deducted on every transfer; it affects economics and is not a
security concern.

With this shared program model, only three vectors can block a sell. There is
no equivalent of EVM's hidden logic in a transfer function.

| Vector | Mechanism | Prevalence | Detection |
| :-- | :-- | :-- | :-- |
| Freeze authority | The authority holder freezes the buyer's token account | Rare (obvious red flag) | Check `freezeAuthority` field |
| Token-2022 TransferHook | A custom program invoked on every transfer can reject it | ~5% of memecoins | Check for TransferHook extension |
| AMM manipulation | A rogue AMM program rejects sells | 0% (Helios uses only known AMMs) | N/A |

## Two layers

Helios security runs in two complementary layers. Layer 2 screens each BUY
that passes the ML decision; if the checker failed to initialize, the screen
passes every BUY (`not_initialized`). Layer 1 acts only when the labeller is
enabled and out of dry run.

| Layer | Component | Checks | Catches |
| :-- | :-- | :-- | :-- |
| 1. Behavioral detection | Pool Labeller and Reaper | Implemented: majority of supply outside the pool (Raydium V4 and CPMM pools only) and high initial liquidity. Only the supply label can kill a pool: high initial liquidity kills only together with a post-inception LP add. The Potemkin Pool (same-block coordination, supply drain) and Staircase Scheme (post-inception LP adds) checks are stubs that leave their labels NULL (@doc[c8a9b2d4e6f74521]). Off by default (`LABELLER_ENABLED=false`) and in dry run by default (`LABELLER_DRY_RUN=true`). | Economically sophisticated manipulation where the contract looks clean, found by transaction analysis |
| 2. Contract-level detection | `TokenSafetyChecker` (this page) | Freeze authority presence, Token-2022 transfer hooks, empirical honeypot (no sells observed) | Technically enforced restrictions, from on-chain data (mint-account authorities and extensions, swap history), whatever the behavioral pattern |

## Detection vectors

| Check | Data source | Verdict |
| :-- | :-- | :-- |
| Freeze authority | Mint account `freezeAuthority` field | Block the trade if present |
| Token-2022 TransferHook | Mint account program and `extensions` array | Block the trade if Token-2022 and the TransferHook extension is present |
| Mint authority | Mint account `mintAuthority` field | Log a warning; do not block |
| Empirical honeypot | `swap_transactions` table (direction column: 1=sell, 2=buy) | Block the trade if 10+ buys and 0 sells in 30 min |
| Mint account unavailable | The mint-account fetch fails or finds no account | Block the trade (`mint_info_unavailable`), whatever the block toggles (see Pitfalls) |

In the trading worker the mint-account fields come from `MintInfoProvider`,
which fetches the mint account over RPC (jsonParsed) on first use and caches
it.

### Freeze authority

```python
has_freeze_authority = parsed.get("freezeAuthority") is not None
```

Freeze authority is the pubkey allowed to freeze individual token accounts,
and a frozen account cannot transfer tokens. It is an unambiguous risk: the
authority holder can freeze any buyer's token account at any time, which
makes the tokens permanently untransferable and so unsellable. Legitimate
memecoins renounce it (set it to null) because traders know to check.
False-positive risk is very low: a memecoin has no legitimate reason to keep
freeze authority.

### Token-2022 TransferHook

```python
is_token_2022 = program == "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
if is_token_2022:
    for ext in parsed.get("extensions", []):
        if ext.get("extension") == "transferHook":
            has_transfer_hook = True
```

TransferHook invokes a custom program on every token transfer, which can
reject, modify or log the transfer. It is the only mechanism on Solana that
allows custom transfer logic. It has legitimate uses (compliance, royalties),
but it also enables honeypot behavior. Given the memecoin context and risk
profile, Helios blocks every hook rather than attempt to analyze the hook
program. False-positive risk is low for memecoins, where Token-2022 with
hooks is rare and suspicious.

Token-2022 without a TransferHook is safe: the program itself is not the
risk, only the hook extension. If Token-2022 adoption grows, specific hook
programs may need analysis; for memecoin trading the block-all-hooks stance
stands.

### Mint authority (warning only)

```python
has_mint_authority = parsed.get("mintAuthority") is not None
```

Mint authority is the pubkey allowed to mint new tokens; if it is null,
supply is fixed. It allows supply inflation (dilution risk) but does not
prevent selling. The checks aim at "can't sell" scenarios, so a mintable
token is logged, not blocked: it is risky for long-term holding but tradeable
for short-term momentum plays. Many legitimate tokens also keep mint
authority for future utility, staking rewards or governance decisions, so
blocking would create excessive false positives.

### Empirical honeypot

```python
# Count sells in last 30 minutes
sell_count = SELECT COUNT(*) FROM swap_transactions 
             WHERE pool_id = $1 AND direction = 1 
             AND timestamp > NOW() - INTERVAL '30 minutes'

if sell_count == 0:
    # Check if there's meaningful buy activity
    buy_count = SELECT COUNT(*) FROM swap_transactions 
                WHERE pool_id = $1 AND direction = 2 
                AND timestamp > NOW() - INTERVAL '30 minutes'
    
    is_suspicious = buy_count >= 10  # Configurable threshold
```

The check needs live `swap_transactions` rows. The pipeline writes them only
when `PERSIST_INDIVIDUAL_SWAPS=true` (default `false`) and the pool's
`pipeline_state` key `swaps:persist_enabled:<pool_id>` is set; otherwise the
check counts no buys and never fires.

An empirical honeypot is a pool that shows buying but zero sells over an
observation window, which suggests holders cannot sell. The check is a
mechanism-agnostic catch-all. If a pool has significant buying but literally
zero sells over 30 minutes, something is preventing sells, whether freeze
authority, a transfer hook the contract checks missed, an unknown mechanism
or extreme market dynamics. It therefore still fires on a novel attack vector
that no check was coded for. False-positive risk is low: the 10-buy minimum
and the 30-minute window flag only pools with a genuine activity imbalance,
not merely illiquid pools.

An attacker can partly evade it by including some controlled sells to avoid
the zero-sells flag. That raises their operational complexity, and a
sell/buy ratio check can be added if needed.

## Data flow

```
Trading Signal (BUY)
    │
    ├─► Pool Labeller → Reaper (Layer 1: separate loops; labeller off by default)
    │       └─► Coordinated kill → pool INACTIVE → no further predictions
    │
    └─► TokenSafetyChecker.check_token_safety() (Layer 2)
            │
            ├─► check_contract_safety(token_mint)
            │       └─► MintInfoProvider.ensure_mint_info()  [cached; RPC fetch on a miss]
            │               ├─► Parse freezeAuthority
            │               ├─► Parse mintAuthority  
            │               ├─► Parse program (Token vs Token-2022)
            │               └─► Parse extensions (if Token-2022)
            │
            └─► check_empirical_honeypot(pool_address)
                    └─► Query swap_transactions [single indexed query]
                            └─► Count sells vs buys in window
```

| Operation | Latency | Cost |
| :-- | :-- | :-- |
| Contract safety check | <1ms | Zero (cache hit) |
| Empirical honeypot check | <5ms | Zero (DB query) |
| **Total** | **<10ms** | **Zero** |
| External provider (old) | 150-500ms | $0.01-0.02 |

The in-house checks are 15-50x faster than the external providers and cost
nothing per call.

## Configuration

| Flag | Default | Effect |
| :-- | :-- | :-- |
| `SECURITY_CHECK_ENABLED` | `true` | Master enable for all security checks |
| `BLOCK_ON_FREEZE_AUTHORITY` | `true` | Block if freeze authority present |
| `BLOCK_ON_TRANSFER_HOOK` | `true` | Block if Token-2022 has transfer hook |
| `WARN_ON_MINT_AUTHORITY` | `true` | Log warning (not block) if mint authority present |
| `EMPIRICAL_HONEYPOT_ENABLED` | `true` | Enable no-sells detection |
| `EMPIRICAL_MIN_BUYS` | `10` | Minimum buys before flagging zero-sells |
| `EMPIRICAL_WINDOW_MINUTES` | `30` | Lookback window for sell count |

## Examples

| Case | Observed | Result |
| :-- | :-- | :-- |
| Clean token, at T+15m when the Frontier model signals BUY | `freezeAuthority` null, `mintAuthority` null, program `TokenkegQ...` (standard SPL); 47 sells and 89 buys in the last 30 min | `safe=True`; the trade proceeds |
| Freeze authority (token `SKETCHY`) | `freezeAuthority` set | `safe=False`, `block_reasons=["freeze_authority_present"]`; the trade is skipped |
| Token-2022 with TransferHook | Token-2022 program; extensions `[{"extension": "transferHook", "state": {"authority": "...", "programId": "..."}}]` | `safe=False`, `block_reasons=["token2022_transfer_hook"]`; the trade is skipped |
| Token-2022 for metadata only | Token-2022 program; extensions `[{"extension": "metadataPointer", ...}]`; 23 sells, 41 buys | `safe=True`; Token-2022 alone does not block |
| Empirical honeypot (pool `MNO345`) | Clean contract; 0 sells and 47 buys in the last 30 min | `safe=False`, `block_reasons=["empirical_honeypot_no_sells"]`; the trade is skipped |
| Mint authority (pool `PQR678`) | `mintAuthority` set, otherwise clean; 12 sells, 28 buys | `safe=True`; the trade proceeds with a logged warning |

Log lines for the freeze-authority, empirical-honeypot and mint-authority
cases:

```
WARNING - Token SKETCHY blocked: freeze_authority_present
WARNING - Potential honeypot: MNO345 has 47 buys but 0 sells in 30m window
INFO - Token PQR678 has mint authority (warning only)
```

## Pitfalls

- **Mint-info dependency.** The contract check needs the mint account.
  `MintInfoProvider` fetches it over RPC on a cache miss. If the fetch fails
  or the account is not found, the check fails safe: it sets
  `mint_info_unavailable` and blocks the trade with `mint_info_unavailable`
  whatever `BLOCK_ON_FREEZE_AUTHORITY` and `BLOCK_ON_TRANSFER_HOOK` say. The
  authority and extension flags stay false, because they were not observed.
  These misses are logged as warnings; monitor their frequency.
- **Token-2022 extension format.** `MintInfoProvider` reads the mint with
  `jsonParsed` encoding. The validator's account decoder serialises every
  extension as an object tagged by `extension`, with its fields under
  `state` (Agave `UiExtension`: serde `tag = "extension"`,
  `content = "state"`):

  ```python
  extensions = [
      {"extension": "transferHook", "state": {"authority": "...", "programId": "..."}},
      {"extension": "nonTransferable"},  # extensions without fields carry no "state"
  ]
  ```

  The check matches `ext.get("extension") == "transferHook"` on these
  objects, as in the logic above.
- **Empirical check timing.** Too early, a pool may not have enough activity
  to show an imbalance; too late, the damage is done if Helios has already
  traded. The window is calibrated to the trading strategy: the Frontier
  model fires at T+15m, when organic pools show both buy and sell activity,
  so the 30-minute window with a 10-buy minimum has 15+ minutes of history
  before Helios trades and covers the post-creation activity pattern. Tune it
  with `EMPIRICAL_WINDOW_MINUTES`.
- **Direction values.** `swap_transactions.direction` is integer-coded.
  Confusing the values is a common mistake; always verify against the
  schema.

  | Value | Meaning | Context |
  | :-- | :-- | :-- |
  | 1 | BASE_TO_QUOTE | Sell (user sells base token for quote) |
  | 2 | QUOTE_TO_BASE | Buy (user buys base token with quote) |

## What the checks do not catch

Besides behavioral manipulation, which is layer 1's job:

- Rug pulls by liquidity removal: not a "can't sell" scenario; a different
  risk category.
- Extreme slippage: an economic issue, not a security block.
- Permanent delegate and other Token-2022 extensions besides TransferHook are
  not checked. A permanent delegate could transfer a holder's tokens without
  consent, but it is rare and obvious in the extensions list; a check can be
  added if prevalence increases.
- Novel attack vectors: the empirical check is the catch-all, but unknown
  unknowns exist.

## Code

```
helios/security/
├── token_safety_checker.py    # Main implementation
│   ├── TokenSafetyFlags       # Dataclass for detailed flags
│   ├── TokenSafetyResult      # Dataclass for verdict + flags
│   └── TokenSafetyChecker     # Main class
│       ├── check_token_safety()      # Orchestration
│       ├── check_contract_safety()   # Authority/extension checks
│       └── check_empirical_honeypot() # No-sells detection
│
└── providers/                 # REMOVED (deprecated)
    ├── token_sniffer.py       # Deleted
    ├── rugcheck.py            # Deleted
    └── security_analyzer.py   # Deleted
```

- Implementation: `helios/security/token_safety_checker.py`
- Integration: `helios/trading/worker.py`
  (`TradingWorker._initialize_security_checker`) and
  `helios/trading/entry/screening.py` (`TradeScreener.check_token_security`)
- Data source: `helios/security/mint_info_provider.py` (`MintInfoProvider`);
  the checker also accepts `DecimalsCache`
  (`helios/orchestrator/state/decimals_cache.py`)
- Swap data: `swap_transactions` table (`direction`, `pool_id`,
  `timestamp`)

## References

- Specification "In-House Security Checks: Replace External Providers" and
  analysis "Security Provider Architecture: External vs Internal" (not
  distributed).
- Coordinated launch patterns: @doc[f3477539f5de4630] — "Coordinated Launch
  Pattern Detection (Potemkin Pool)".
- Mint account layout, validated empirically in
  `token_schema_discovery_report.md`: fields `mintAuthority`,
  `freezeAuthority`, `supply`, `decimals`, `isInitialized`. Token-2022
  mint extension tags include `transferHook`, `transferFeeConfig`,
  `metadataPointer`.
