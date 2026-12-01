# Security policy

## Reporting a vulnerability

Report suspected vulnerabilities privately through GitHub's private
vulnerability reporting: open the repository's **Security** tab and choose
**Report a vulnerability**. Please do not open a public issue.

If that button is missing, open an issue that only asks for a private contact
route. Leave out vulnerability details, credentials and proof-of-concept
material.

Helios is a reference release, so acknowledgement and fixes are best-effort.

## Secrets and credentials

The repository contains no private keys, seed phrases, operator-wallet
credentials, secrets or API keys. The neutral public-mainnet transaction
fixtures contain public on-chain account addresses. Runtime
credentials come from environment variables; see [`.env.example`](.env.example).

## Running the trading service

Do not start the trading service just to inspect the code.
`TRADING_ENABLED=false` stops new entries only: it is no global kill switch,
and exit monitoring can keep running.

If you operate the service on purpose:

- treat `TRADING_WALLET_PRIVATE_KEY` with hardware-wallet care, and use a
  dedicated wallet with bounded funds;
- never commit `.env` files;
- review the complete execution and monitoring paths first.

## Token screening

The in-house pre-trade token checks (`helios/security/token_safety_checker.py`)
catch only the mechanisms they test for: a freeze authority, a Token-2022
transfer hook and, with per-swap persistence on, a pool with buys and no
sells. If the checker cannot be initialised, screening is bypassed
(`not_initialized`) and buys proceed. Solana token markets are adversarial:
assume any external token contract may be malicious.

## Impersonation

This repository is the canonical source, and releases are published only
here. Be wary of forks or packages that impersonate it.

## Supported versions

Security fixes land on `main` on a best-effort basis. There are no maintained
release branches.
