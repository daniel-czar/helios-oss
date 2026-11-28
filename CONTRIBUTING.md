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

Helios is a reference release of a suspended research system, not a maintained
product. Issues and pull requests are welcome, but review is best-effort and
there is no committed roadmap or response time.

## Before opening an issue

- Use GitHub's private vulnerability-reporting flow for security findings. If
  it is unavailable, open only a content-free issue requesting a private
  contact route; do not post credentials, wallet material, vulnerability
  details, or proof-of-concept material publicly.
- Read "Running the services" in the repository README. The public migrations are
  incremental production history, not a clean-database bootstrap, and the
  trained models and research data are deliberately withheld.
- For questions about the negative research verdict, distinguish structural
  classification results from the absence of a deployable profitable policy.

## Pull requests

Keep changes narrow and explain:

- what behavior or documentation changes;
- why the change belongs in a reference architecture;
- what should remain unchanged; and
- which checks were run.

For Python changes, run:

```bash
export DATABASE_URL=postgresql://helios:placeholder@localhost:5432/helios_test
pytest -q
./scripts/check_maintained_quality_gates.sh
```

Never add real credentials, wallet keys, private datasets, trained models,
research registries, or row-level manual-review material.
