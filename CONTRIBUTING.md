---
id: acb8f8c24ae6d7ce
alias: protect sick correct noise hope train
kind: instructions
title: Contributing to Helios
created: '2026-08-03'
updated: '2026-11-28'
doc_status: final
summary: Contribution guidance and release-boundary expectations for the Helios reference
  release.
tags:
- helios
- open-source
- contributing
---

# Contributing to Helios

Helios is published as a reference release of a suspended trading system.
Issues and pull requests are welcome. Review is best-effort, and there is no
committed roadmap or response time.

## Before you open an issue

- **Security findings** go through GitHub's private vulnerability reporting;
  see [`SECURITY.md`](SECURITY.md). If that route is unavailable, open a
  content-free issue that asks for a private contact. Never post credentials,
  wallet material, vulnerability details or proof-of-concept material in
  public.
- **Running Helios:** read "Running the services" in the
  [README](README.md#running-the-services). The public migrations are
  incremental production history and expect an existing base schema. The
  trained models and research data are withheld.
- **The research verdict:** start from the README's
  [Research result](README.md#research-result). It separates the structural
  classification results, which worked, from the deployable profitable policy,
  which the research did not find.

## Pull requests

Keep each change narrow. In the description, say:

1. what behaviour or documentation changes;
2. why the change belongs in a reference architecture;
3. what stays unchanged;
4. which checks you ran.

For Python changes, run:

```bash
export DATABASE_URL=postgresql://helios:placeholder@localhost:5432/helios_test
pytest -q
./scripts/check_maintained_quality_gates.sh
```

Never add real credentials, wallet keys, private datasets, trained models,
research registries or row-level manual-review material.
