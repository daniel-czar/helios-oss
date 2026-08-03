---
id: d190b03eb2fbf194
kind: kb
title: "Toxic Cluster Terminology"
created: 2026-05-14
updated: 2026-05-14
domain: technical
alias: "spice machine autumn grass sample skate"
summary: "Standard terminology for toxic pool, creator-funding, blacklist, and graph-gallery evidence surfaces."
tags: [scam, blacklist, terminology, manipulation, toxic, graph]
projects: [project_helios]
subsystem: safety_and_quality_controls
doc_role: glossary
canon_status: current
code_paths:
  - helios/scam_gate/
  - helios/labeller/
links:
  - rel: see_also
    id: d329860db6560006
    note: "Scam Blacklist Builder and CEX Snapshot Runbook"
  - rel: see_also
    id: f3477539f5de4630
    note: "Potemkin Pool & Staircase Scheme"
  - rel: see_also
    id: c8a9b2d4e6f74521
    note: "Coordinated Launch Detection"
---

# Knowledge Base - Toxic Cluster Terminology

## 0. Overview

**Summary:**
This KB defines the standard language for scam-gate evidence, creator-funding graphs, blacklist artifacts, and future blacklist-gallery visualizations. The preferred public vocabulary is blunt and readable: **toxic**. The precision layer is **manipulation behavior**, which should appear in explanatory copy, tooltips, data dictionaries, and audit notes.

**Scope:**
Use these terms for price-manipulation, rug-behavior, creator-funding, blacklist, and graph-provenance surfaces. The terms describe evidence and graph position; they do not by themselves prove real-world identity, intent, or common control.

**Non-goals:**
This page does not change canonical label schema, blacklist membership rules, risk thresholds, or serving behavior. It only standardizes wording.

---

## 1. Terminology

- **Toxic Pool** - A pool associated with price manipulation, rug behavior, or related abusive launch patterns.
- **Toxic Seed** - A confirmed manipulation creator used as a source anchor for graph expansion.
- **Toxic-Adjacent Wallet** - A hop-1 counterparty from a toxic seed. Adjacent does not mean independently confirmed.
- **Toxic-Linked Wallet** - A wallet reached deeper in the funding trail from a toxic seed or toxic cluster.
- **Reached Toxic Creator** - A red or manipulation-labelled creator that was not an original seed but appears inside the toxic trail.
- **Toxic Money Lane** - A SOL funding path connecting wallets in the manipulation graph.
- **Toxic Cluster** - A related group of toxic seeds, reached toxic creators, toxic-adjacent wallets, toxic-linked wallets, terminal wallets, and toxic money lanes.
- **Terminal Wallet** - An apparent endpoint, exchange stop, or off-ramp boundary.
- **Blacklist Wallet** - A wallet included in the serving blacklist artifact.
- **Toxic Cluster Card** - A curated evidence card summarizing one toxic cluster: pools created, wallets reached, SOL deployed, toxic money lanes, reached toxic creators, terminal endpoints, and relevant blacklist status.

---

## 2. Tooltip Contract

The UI may use the short toxic wording as the visible label. Hover or help text should translate it into the more precise manipulation/evidence language:

| Visible term | Tooltip / precise meaning |
|---|---|
| Toxic Pool | Pool associated with price manipulation, rug behavior, or related abusive launch patterns. |
| Toxic Seed | Confirmed manipulation creator used as a source anchor for graph expansion. |
| Toxic-Adjacent Wallet | Hop-1 counterparty from a toxic seed; not independently confirmed by adjacency alone. |
| Toxic-Linked Wallet | Wallet reached deeper in the funding trail from a toxic seed or toxic cluster. |
| Reached Toxic Creator | Red or manipulation-labelled creator that was not an original seed but appears inside the trail. |
| Toxic Money Lane | SOL funding path connecting wallets in the manipulation graph. |
| Toxic Cluster | Related group of wallets, creators, pools, terminal endpoints, and SOL funding lanes. |
| Terminal Wallet | Apparent endpoint, exchange stop, or off-ramp boundary. |
| Blacklist Wallet | Wallet included in the serving blacklist artifact. |
| Toxic Cluster Card | Evidence card summarizing one cluster and its associated graph, pool, and blacklist metrics. |

---

## 3. Hop Bands

Use hop-distance labels to make distance from the confirmed source visible without overclaiming actor identity:

| Hop band | Display label | Meaning |
|---|---|---|
| H0 | Toxic Seed | Confirmed source anchor for the graph expansion. |
| H1 | Toxic-Adjacent Wallet | Direct counterparty of a toxic seed. |
| H2-H5 | Near Toxic Trail | Early downstream or upstream trail from a toxic seed. |
| H6-H15 | Mid Toxic Trail | Middle-distance trail; still useful for structure, weaker as standalone evidence. |
| H16-H30 | Deep Toxic Trail | Deep path evidence; needs corroboration before strong claims. |
| H31-H45 | Far Toxic Trail | Far path evidence near the traversal cap; useful for graph shape and terminal discovery. |
| H45 cap | Trail Limit | Builder cap reached; absence beyond this point is unknown, not proof of termination. |

Node labels can combine role and hop band, for example: `Toxic-linked wallet - Deep Toxic Trail - h22`.

---

## 4. Naming Rules

- Prefer **toxic** in visual surfaces, gallery cards, short labels, and operator-facing summaries.
- Prefer **manipulation** in tooltips, audit notes, schemas, evidence definitions, and technical prose.
- Use **cluster**, not **family**, for grouped graph entities. Cluster is neutral, graph-native, and avoids positive connotations.
- Use **trail** for hop-distance language. It is easier to understand than lineage and maps naturally to toxic money movement.
- Use **blacklist wallet** only for wallets actually included in the serving blacklist artifact. Do not use it for seeds, adjacent wallets, or reached wallets unless they are present in the serving artifact.
- Use **adjacent** and **linked** as evidence-position terms, not guilt terms.

---

## 5. Practical Examples

- A manual-reviewed creator wallet at H0 is a **Toxic Seed**.
- A wallet that directly funded or received SOL from a Toxic Seed is a **Toxic-Adjacent Wallet**.
- A red creator discovered at H12 is a **Reached Toxic Creator** in the **Mid Toxic Trail**.
- A wallet found at H34 is a **Toxic-Linked Wallet** in the **Far Toxic Trail** unless it is also independently labelled.
- A graph card showing one large connected wallet structure is a **Toxic Cluster Card**.
- A wallet in `scam_blacklist_serving.csv` is a **Blacklist Wallet**.

---

## 6. Pitfalls & Gotchas

- **Do not flatten graph evidence into identity evidence.** A wallet can be toxic-adjacent without being proven to belong to the same actor.
- **Do not treat seeds as blacklist membership by default.** Seeds are graph inputs unless they also appear in the serving blacklist artifact.
- **Do not use "scam" for every surface.** Keep `scam` as the broad canonical label bucket where it already exists, but prefer toxic/manipulation terms in gallery and graph evidence surfaces.
- **Do not hide hop distance.** The distance from a toxic seed is part of the evidence strength and should remain visible.
- **Do not overread terminal wallets.** Terminal means apparent endpoint, exchange stop, or off-ramp boundary, not necessarily the final real-world beneficiary.

---

## 7. References

- Runbook: @doc[d329860db6560006]
- Related concept: @doc[f3477539f5de4630]
- Related labeller KB: @doc[c8a9b2d4e6f74521]
