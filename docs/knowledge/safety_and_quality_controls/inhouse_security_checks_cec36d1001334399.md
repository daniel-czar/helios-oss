---
id: cec36d1001334399
kind: kb
title: "In-House Token Security Checks — Solana-Native Detection Architecture"
created: 2025-12-10
updated: 2026-05-04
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
    heading: "3.1 Why EVM Honeypots Don't Exist on Solana"
  - id: 5c6d7e8f9a0b1c2d
    key: detection-vectors
    heading: "4. Detection Vectors"
---

# Knowledge Base – In-House Token Security Checks

## 0. Overview

**Summary:**  
This KB documents Helios's in-house token security checking system, which replaces external providers (TokenSniffer, RugCheck) with native Solana-aware detection. The system leverages existing RPC data and swap transaction history to detect freeze authority abuse, Token-2022 transfer hooks, and empirical honeypot patterns — at zero marginal cost and with superior Solana-specific coverage.

**Scope:**  
Covers contract-level security checks (mint authority, freeze authority, Token-2022 extensions) and empirical honeypot detection. Does NOT cover behavioral scam detection (Potemkin Pool, Staircase Scheme) — see @doc[f3477539f5de4630] for those patterns.

**Non-goals:**  
- Wallet/holder forensics
- On-chain transaction simulation
- EVM/cross-chain security analysis

---

## 1. Definitions & Terminology

### Solana Token Programs
- **SPL Token Program** — The standard, shared, immutable token program (`TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA`). All standard Solana tokens use this single program for transfers, minting, and burning.
- **Token-2022 Program** — Extended token program (`TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb`) with optional extensions including transfer hooks, transfer fees, and metadata pointers.

### Authority Types
- **Mint Authority** — The pubkey authorized to mint (create) new tokens. If set, supply can be inflated. If null, supply is fixed.
- **Freeze Authority** — The pubkey authorized to freeze individual token accounts. A frozen account cannot transfer tokens. If set, the authority holder can prevent any holder from selling.

### Token-2022 Extensions
- **TransferHook** — An extension that invokes a custom program on every token transfer. This program can reject, modify, or log transfers — the only mechanism on Solana that allows custom transfer logic.
- **TransferFee** — An extension that deducts a fee on every transfer (not a security concern, but affects economics).

### Detection Terms
- **Empirical Honeypot** — A pool showing buying activity but zero sells over an observation window, suggesting holders cannot sell (regardless of mechanism).
- **Contract-Level Check** — Security analysis based on on-chain account data (authorities, extensions) rather than behavioral patterns.

---

## 2. Background & Context

### The External Provider Problem

Helios originally integrated external security providers (TokenSniffer, RugCheck) for pre-trade scam detection. Manual validation of ~170 pools revealed critical limitations:

| Issue | Impact |
|-------|--------|
| **EVM-centric analysis** | Providers are designed for Ethereum/BSC where custom token contracts are common. Their checks map poorly to Solana's shared program architecture. |
| **Missed sophisticated scams** | Behavioral manipulation (Potemkin Pool, Staircase Scheme) passed external checks while our internal labeller caught them. |
| **False positives** | Known good tokens flagged as risky based on heuristics that don't apply to Solana. |
| **Redundant data** | Contract-level checks (mint/freeze authority) are trivially extractable from RPC data we already fetch. |
| **Cost inefficiency** | $0.01-0.02 per API call for checks we can do better ourselves. |

### The Solana Security Landscape

Understanding why Solana's security model differs from EVM is crucial:

**EVM (Ethereum/BSC):**
```
Token Contract (custom code per token)
    └── transfer() function
        └── Can include ANY logic:
            - Blacklists
            - Hidden fees
            - Sell restrictions
            - Owner-only whitelists
```

**Solana (SPL Token):**
```
SPL Token Program (shared, immutable)
    └── transfer instruction
        └── SAME logic for ALL tokens:
            - Check account ownership
            - Check frozen status
            - Update balances
            └── NO custom logic possible
```

This architectural difference means EVM-style honeypots — where a `transfer()` function reverts on sells — are **impossible** on standard SPL tokens.

### Decision: Build In-House

Given that:
1. External providers miss the hard scams (behavioral)
2. External providers' contract checks are trivial to replicate
3. We already fetch the data needed for contract checks
4. Solana's attack surface is narrower and well-defined

We replaced external providers entirely with in-house detection.

---

## 3. Core Concepts & Model

### 3.1 Why EVM Honeypots Don't Exist on Solana

On EVM chains, each token deploys its own contract with a custom `transfer()` function. Malicious developers can insert arbitrary logic:

```solidity
// EVM honeypot example
function transfer(address to, uint256 amount) public {
    require(whitelist[msg.sender], "Not whitelisted");  // Only creator can sell
    _transfer(msg.sender, to, amount);
}
```

On Solana, **there is no per-token transfer function**. All SPL tokens use the same Transfer instruction in the shared Token Program:

```rust
// Simplified SPL Token transfer (shared by ALL tokens)
pub fn process_transfer(accounts: &[AccountInfo], amount: u64) -> ProgramResult {
    // 1. Verify signers
    // 2. Check accounts not frozen
    // 3. Debit source, credit destination
    // NO CUSTOM LOGIC INJECTION POINT
}
```

Token creators cannot modify this code. They can only configure the token's metadata and authorities at creation time.

### 3.2 Solana's Actual Attack Surface

Given the shared program model, only three vectors can block a sell:

| Vector | Mechanism | Prevalence | Detection |
|--------|-----------|------------|-----------|
| **Freeze Authority** | Authority holder freezes buyer's token account | Rare (obvious red flag) | Check `freezeAuthority` field |
| **Token-2022 TransferHook** | Custom program invoked on every transfer can reject | ~5% of memecoins | Check for TransferHook extension |
| **AMM Manipulation** | Rogue AMM program rejects sells | 0% (we only use known AMMs) | N/A |

That's it. There's no equivalent to EVM's "hidden logic in transfer function."

### 3.3 The Two-Layer Security Model

Helios security operates in two complementary layers:

```
┌─────────────────────────────────────────────────────────────┐
│           LAYER 1: Behavioral Detection                     │
│              (Pool Labeller — existing)                     │
│                                                             │
│  • Potemkin Pool (same-block coordination)                  │
│  • Staircase Scheme (post-inception LP adds)                │
│  • Volume manipulation patterns                             │
│  • Trader clustering anomalies                              │
│                                                             │
│  ➜ Catches SOPHISTICATED scams via transaction analysis     │
└─────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────┐
│           LAYER 2: Contract-Level Detection                 │
│              (TokenSafetyChecker — this system)             │
│                                                             │
│  • Freeze authority presence                                │
│  • Token-2022 transfer hooks                                │
│  • Empirical honeypot (no sells observed)                   │
│                                                             │
│  ➜ Catches MECHANISM-BASED blocks via on-chain data         │
└─────────────────────────────────────────────────────────────┘
```

Layer 1 (behavioral) catches economically sophisticated manipulation where contracts look clean.  
Layer 2 (contract) catches technically enforced restrictions regardless of behavioral patterns.

A token must pass BOTH layers to be tradeable.

---

## 4. Detection Vectors

### 4.1 Freeze Authority Check

**What it detects:** Tokens where the creator retains the ability to freeze any holder's token account, preventing them from transferring or selling.

**Data source:** Mint account `freezeAuthority` field (via DecimalsCache, already fetched for decimals resolution).

**Logic:**
```python
has_freeze_authority = parsed.get("freezeAuthority") is not None
```

**Verdict:** If present → **BLOCK TRADE**

**Rationale:** Freeze authority is an unambiguous risk. The authority holder can freeze your specific token account at any time, making your tokens permanently untransferable. Legitimate memecoins renounce this authority (set to null) because traders know to check.

**False positive risk:** Very low. No legitimate reason to retain freeze authority on a memecoin.

### 4.2 Token-2022 TransferHook Check

**What it detects:** Token-2022 tokens with the TransferHook extension, which invokes a custom program on every transfer.

**Data source:** Mint account `extensions` array (via DecimalsCache).

**Logic:**
```python
is_token_2022 = program == "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
if is_token_2022:
    for ext in parsed.get("extensions", []):
        if ext.get("extension") == "transferHook":
            has_transfer_hook = True
```

**Verdict:** If Token-2022 AND has TransferHook → **BLOCK TRADE**

**Rationale:** TransferHook is the ONLY way to get custom transfer logic on Solana. While it has legitimate uses (compliance, royalties), it also enables honeypot behavior. Given the memecoin context and risk profile, we block rather than attempt to analyze the hook program.

**False positive risk:** Low for memecoins. Token-2022 with hooks is rare (~5% prevalence) and suspicious in the memecoin context.

**Note:** Token-2022 WITHOUT TransferHook is safe — the program itself isn't the risk, only the hook extension.

### 4.3 Mint Authority Check (Warning Only)

**What it detects:** Tokens where the creator retains the ability to mint new tokens, inflating supply.

**Data source:** Mint account `mintAuthority` field (via DecimalsCache).

**Logic:**
```python
has_mint_authority = parsed.get("mintAuthority") is not None
```

**Verdict:** If present → **LOG WARNING** (do not block)

**Rationale:** Mint authority enables supply inflation (dilution risk) but does NOT prevent selling. Since our goal is detecting "can't sell" scenarios, mint authority is a softer risk. We log for awareness but don't block trades.

**Why not block:** Many legitimate tokens retain mint authority for future utility, staking rewards, or governance decisions. Blocking would create excessive false positives.

### 4.4 Empirical Honeypot Detection

**What it detects:** Pools showing active buying but zero successful sells, regardless of the underlying mechanism.

**Data source:** `swap_transactions` table (direction column: 1=sell, 2=buy).

**Logic:**
```python
# Count sells in last 30 minutes
sell_count = SELECT COUNT(*) FROM swap_transactions 
             WHERE pool_address = $1 AND direction = 1 
             AND created_at > NOW() - INTERVAL '30 minutes'

if sell_count == 0:
    # Check if there's meaningful buy activity
    buy_count = SELECT COUNT(*) FROM swap_transactions 
                WHERE pool_address = $1 AND direction = 2 
                AND created_at > NOW() - INTERVAL '30 minutes'
    
    is_suspicious = buy_count >= 10  # Configurable threshold
```

**Verdict:** If 10+ buys AND 0 sells in 30 min → **BLOCK TRADE**

**Rationale:** This is a catch-all that works regardless of HOW selling is blocked. If a pool has significant buy activity but literally zero sells over 30 minutes, something is preventing sells — whether it's freeze authority, a transfer hook we missed, an unknown mechanism, or extreme market dynamics.

**False positive risk:** Low. The threshold (10 buys, 30 min window) ensures we only flag pools with genuine activity imbalance, not just illiquid pools.

**Why this works:** Empirical detection is mechanism-agnostic. Even if a novel attack vector emerges that we haven't explicitly coded for, zero sells with active buys is inherently suspicious.

---

## 5. Implementation Details

### 5.1 Data Flow

```
Trading Signal (BUY)
    │
    ├─► Pool Labeller Check (Layer 1)
    │       └─► If SCAM label → Skip trade
    │
    └─► TokenSafetyChecker.check_token_safety() (Layer 2)
            │
            ├─► check_contract_safety(token_mint)
            │       └─► DecimalsCache.get_mint_info()  [CACHED - no RPC call]
            │               ├─► Parse freezeAuthority
            │               ├─► Parse mintAuthority  
            │               ├─► Parse program (Token vs Token-2022)
            │               └─► Parse extensions (if Token-2022)
            │
            └─► check_empirical_honeypot(pool_address)
                    └─► Query swap_transactions [single indexed query]
                            └─► Count sells vs buys in window
```

### 5.2 Performance Characteristics

| Operation | Latency | Cost |
|-----------|---------|------|
| Contract safety check | <1ms | Zero (cache hit) |
| Empirical honeypot check | <5ms | Zero (DB query) |
| **Total** | **<10ms** | **Zero** |
| External provider (old) | 150-500ms | $0.01-0.02 |

The new system is 15-50x faster and infinitely cheaper.

### 5.3 Configuration Flags

| Flag | Default | Effect |
|------|---------|--------|
| `SECURITY_CHECK_ENABLED` | `true` | Master enable for all security checks |
| `BLOCK_ON_FREEZE_AUTHORITY` | `true` | Block if freeze authority present |
| `BLOCK_ON_TRANSFER_HOOK` | `true` | Block if Token-2022 has transfer hook |
| `WARN_ON_MINT_AUTHORITY` | `true` | Log warning (not block) if mint authority present |
| `EMPIRICAL_HONEYPOT_ENABLED` | `true` | Enable no-sells detection |
| `EMPIRICAL_MIN_BUYS` | `10` | Minimum buys before flagging zero-sells |
| `EMPIRICAL_WINDOW_MINUTES` | `30` | Lookback window for sell count |

### 5.4 Module Structure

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

---

## 6. Examples & Use Cases

### Example A: Clean Token (All Checks Pass)

**Scenario:** Pool `ABC123` with token `XYZ` reaches T+15m, Frontier model signals BUY.

**Check sequence:**
1. `freezeAuthority`: null ✓
2. `mintAuthority`: null ✓ (no warning needed)
3. Program: `TokenkegQ...` (standard SPL) ✓
4. Swap transactions: 47 sells, 89 buys in last 30 min ✓

**Result:** `safe=True`, trade proceeds.

### Example B: Freeze Authority Present

**Scenario:** Pool `DEF456` with token `SKETCHY`.

**Check sequence:**
1. `freezeAuthority`: `<freeze-authority-address>` ✗

**Result:** `safe=False`, `block_reasons=["freeze_authority_present"]`, trade skipped.

**Log output:**
```
WARNING - Trade blocked for SKETCHY: freeze_authority_present
```

### Example C: Token-2022 with TransferHook

**Scenario:** Pool `GHI789` with token `HOOK2022`.

**Check sequence:**
1. `freezeAuthority`: null ✓
2. Program: `TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb` (Token-2022)
3. Extensions: `[{"extension": "transferHook", "hookProgramId": "..."}]` ✗

**Result:** `safe=False`, `block_reasons=["token2022_transfer_hook"]`, trade skipped.

### Example D: Token-2022 WITHOUT TransferHook (Safe)

**Scenario:** Pool `JKL012` with token `SAFE2022` using Token-2022 for metadata only.

**Check sequence:**
1. `freezeAuthority`: null ✓
2. Program: `TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb` (Token-2022)
3. Extensions: `[{"extension": "metadataPointer", ...}]` ✓ (no transferHook)
4. Swap transactions: 23 sells, 41 buys ✓

**Result:** `safe=True`, trade proceeds. Token-2022 alone is not blocking.

### Example E: Empirical Honeypot

**Scenario:** Pool `MNO345` with token `TRAPPED`. Contract looks clean but nobody can sell.

**Check sequence:**
1. `freezeAuthority`: null ✓
2. `mintAuthority`: null ✓
3. Program: standard SPL ✓
4. Swap transactions: 0 sells, 47 buys in last 30 min ✗

**Result:** `safe=False`, `block_reasons=["empirical_honeypot_no_sells"]`, trade skipped.

**Log output:**
```
WARNING - Potential honeypot: MNO345 has 47 buys but 0 sells in 30m window
```

### Example F: Mint Authority (Warning Only)

**Scenario:** Pool `PQR678` with token `INFLATABLE`. Has mint authority but otherwise clean.

**Check sequence:**
1. `freezeAuthority`: null ✓
2. `mintAuthority`: `9yZ...` (present) — log warning
3. Program: standard SPL ✓
4. Swap transactions: 12 sells, 28 buys ✓

**Result:** `safe=True`, trade proceeds with logged warning.

**Log output:**
```
INFO - Token PQR678 has mint authority (warning only)
```

---

## 7. Pitfalls & Gotchas

### DecimalsCache Dependency

The contract safety check relies entirely on DecimalsCache having fetched the mint account. This should always be true in normal flow (decimals are fetched during pool processing), but edge cases exist:

- **New pool before decimals fetch:** If trading signal arrives before pipeline processes the pool, cache may miss. System fails safe (blocks trade).
- **Cache eviction:** If DecimalsCache has TTL-based eviction and mint was evicted, check fails safe.

**Mitigation:** Log warnings on cache miss; monitor for frequency.

### Token-2022 Extension Parsing

Token-2022 extensions can be returned in different formats depending on RPC provider and encoding:

```python
# Format A: List of dicts with "extension" key
extensions = [{"extension": "transferHook", "hookProgramId": "..."}]

# Format B: List of extension names (less common)
extensions = ["transferHook", "metadataPointer"]
```

**Implementation handles both:**
```python
for ext in extensions:
    if isinstance(ext, dict) and ext.get("extension") == "transferHook":
        has_transfer_hook = True
    elif isinstance(ext, str) and ext == "transferHook":
        has_transfer_hook = True
```

### Empirical Check Timing

The empirical honeypot check has a timing dependency:

- **Too early:** Pool may not have enough activity to detect imbalance
- **Too late:** Damage already done if we traded earlier

**Current approach:** 30-minute window with 10-buy minimum ensures sufficient data while catching problems before we trade (since Frontier model fires at T+15m, we have 15+ minutes of history).

### Direction Column Values

The `swap_transactions.direction` column uses integer encoding:

| Value | Meaning | Context |
|-------|---------|---------|
| 1 | BASE_TO_QUOTE | Sell (user sells base token for quote) |
| 2 | QUOTE_TO_BASE | Buy (user buys base token with quote) |

**Common mistake:** Confusing direction values. Always verify against schema.

### What This System Does NOT Catch

- **Behavioral manipulation** (Potemkin Pool, Staircase) — handled by Pool Labeller
- **Rug pulls via liquidity removal** — not a "can't sell" scenario; different risk category
- **Extreme slippage** — economic issue, not security block
- **Novel attack vectors** — empirical check is catch-all, but unknown unknowns exist

---

## 8. FAQ

**Q: Why not keep external providers as a backup?**  
A: They provide no unique value. Everything they check (authorities, basic flags) we can check ourselves from data we already have. Their behavioral analysis is EVM-focused and misses Solana patterns. Keeping them adds cost, latency, and dependency risk for zero benefit.

**Q: What if Token-2022 adoption increases?**  
A: The TransferHook detection handles this. Token-2022 itself isn't dangerous — only the TransferHook extension enables custom transfer logic. As Token-2022 adoption grows, we may need to analyze specific hook programs, but the current "block all hooks" stance is appropriate for memecoin trading.

**Q: Could a sophisticated attacker evade empirical detection?**  
A: Partially. They could include some controlled "sell" transactions to avoid the zero-sells flag. However:
1. This increases their operational complexity
2. We can enhance with sell/buy ratio analysis if needed
3. Behavioral detection (Layer 1) catches most sophisticated attacks anyway

**Q: Why is mint authority warning-only?**  
A: Mint authority enables supply inflation (dilution) but doesn't prevent selling. Our primary goal is avoiding "can't exit" scenarios. A mintable token is risky for long-term holding but tradeable for short-term momentum plays. We log for awareness without blocking.

**Q: What about permanent delegate or other Token-2022 extensions?**  
A: Currently not explicitly checked. Permanent delegate could allow the delegate to transfer your tokens without consent, but it's rare and obvious in the extensions list. Can be added if prevalence increases.

**Q: How do we know the empirical check window (30 min) is right?**  
A: It's calibrated to our trading strategy:
- Frontier model fires at T+15m
- By T+15m, organic pools have buy AND sell activity
- 30-min window ensures we see post-creation activity pattern
- Can tune via `EMPIRICAL_WINDOW_MINUTES` config

---

## 9. References

### Internal Documentation
- Spec: not distributed — "In-House Security Checks: Replace External Providers"
- Analysis: not distributed — "Security Provider Architecture: External vs Internal"
- KB: @doc[f3477539f5de4630] — "Coordinated Launch Pattern Detection (Potemkin Pool)"

### Solana Programs
- SPL Token Program: `TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA`
- Token-2022 Program: `TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb`

### Token Schema Evidence
- `token_schema_discovery_report.md` — Empirical validation of mint account layout
- Mint account fields: `mintAuthority`, `freezeAuthority`, `supply`, `decimals`, `isInitialized`
- Token-2022 extensions: `transferHook`, `transferFee`, `metadataPointer`, etc.

### Code Locations
- Implementation: `helios/security/token_safety_checker.py`
- Integration: `helios/trading/worker.py` (TradingWorker pre-trade check)
- Data source: `helios/orchestrator/caches/decimals_cache.py`
- Swap data: `swap_transactions` table (`direction`, `pool_address`, `created_at`)
