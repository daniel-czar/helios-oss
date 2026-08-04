# Security Policy

## Reporting a Vulnerability

Please report suspected vulnerabilities privately via **GitHub's private
vulnerability reporting** ("Report a vulnerability" under the repository's
Security tab). Do not open public issues for security reports.

Repository owners must enable private vulnerability reporting before the first
public release. If the button is unexpectedly unavailable, open a
content-free issue asking the maintainer to provide a private contact route;
do not include vulnerability details, credentials, or proof-of-concept
material.

You should receive an acknowledgement within a reasonable time frame; this
project is published as a **reference release** (see the maintenance-status
note in the README), so response times are best-effort.

## Scope and threat-model notes

- This repository ships **no private keys, seed phrases, operator-wallet
  credentials, secrets, or API keys**. Neutral public-mainnet transaction
  fixtures necessarily contain public on-chain account addresses. Runtime
  credentials are supplied via environment variables (see `.env.example`).
- Do not start the trading service merely to inspect this reference release.
  `TRADING_ENABLED=false` disables new entries only; it is not a global process
  kill switch, and exit monitoring can remain active. If you intentionally
  operate the service, treat `TRADING_WALLET_PRIVATE_KEY` with
  hardware-wallet-grade care: use a dedicated wallet with bounded funds,
  never commit `.env` files, and review the complete execution and monitoring
  paths first.
- The pre-trade security screening integrations (TokenSniffer, RugCheck)
  are advisory inputs, not guarantees. Solana token markets are adversarial;
  assume any external token contract may be malicious.
- Beware of forks or packages impersonating this repository. The canonical
  source is this repository; releases are published only here.

## Supported versions

This is a reference architecture, not a supported product. Security fixes
are applied to `main` on a best-effort basis; there are no maintained
release branches.
