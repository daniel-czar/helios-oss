---
id: e24486da7c8e3e9c
alias: "time category repair weekend token evoke"
kind: adr
title: "ADR-164: Repo-Declared XGB Promotion Contract"
created: 2026-05-04
updated: 2026-05-11
domain: technical
subsystem: project_and_strategy
doc_role: reference
canon_status: superseded
doc_status: final
decision_number: 164
decision_status: accepted
summary: "ADR-164 — Repo-Declared XGB Promotion Contract. Superseded for active posture by the decision_funnel_v1 scaffold closeout."
tags: [adr]
projects: [project_helios]
links:
  - rel: superseded_by
    id: cb98a884e28b374d
    note: "Decision funnel v1 current posture"
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-164: Repo-Declared XGB Promotion Contract

**Status:** Accepted

**Posture note (2026-05-11):** This ADR is now superseded for active/current trading posture. It remains the historical record for the XGB promotion lane, but trading is currently suspended, old deployed XGB artifacts are inactive/to be superseded, and `decision_funnel_v1` is the intended next production architecture scaffold. Production activation still requires promoted funnel artifacts, registry/MODEL_DIR verifier proof, final scoring/threshold/tie-break/route-exit policy, and deployment proof.

**Context:** ADR-146 through ADR-149 reconciled the earlier LGBM/conformal canon, but the repo-side XGB promotion lane needed one honest replacement contract. Without a new ADR-level statement, the code, artifacts, verifier, and docs could drift into a misleading mixed posture: raw-threshold XGB bytes described as conformal, or XGB entry selection paired with the older `2x + 6h` defaults.

**Decision:** Define the current repo-declared canonical promotion contract as:

1. **Canonical runtime pair:** Use `frontier_model_xgb_buy_v1` plus `frontier_threshold_gate_xgb_raw_balanced_040_v1` as the active repo-default frontier bundle.
2. **Entry semantics:** Keep the trading interface unchanged at `buy_prediction_set` plus `entry_liquidity_usd`, with buy eligibility requiring `prediction_set == [1]` and `entry_liquidity_usd >= 5000`.
3. **Companion semantics:** The canonical XGB companion is a raw-threshold singleton gate; it does not preserve the earlier conformal middle band `[0, 1]`.
4. **Exit semantics:** New canonical S1 positions default to direct rules-only `4x + 6h`.
5. **Staged sibling boundary:** `frontier_threshold_gate_xgb_raw_default_050_v1` may exist on disk as a staged alternate, but it must remain absent from canonical verifier keys, canonical registration SQL, and canonical manifest/doc truth until a later deliberate promotion changes canon.

**Consequences:**

- **Positive:** The repo now has one internally consistent XGB promotion target across runtime code, artifacts, config defaults, verifier/registration helpers, and current-truth docs. The hard `entry_liquidity_usd >= 5000` lesson stays intact.
- **Negative:** Earlier ADRs and tracked decision docs that describe the LGBM/conformal/`2x + 6h` canon now require explicit historical framing. The codebase still supports compatibility conformal paths, so docs must remain precise about canonical versus compatibility behavior.
