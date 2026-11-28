---
id: cfbba66c6a9bfc68
alias: "soul tag only steel save cross"
kind: kb
title: "Operator Console Stripped-Back Textual TUI Primer"
created: 2026-04-30
updated: 2026-11-28
domain: technical
subsystem: observability_and_operations
doc_role: concept
canon_status: current
summary: "Primer and retrospective for the Helios operator console style: Textual provides layout, virtualized tables, and event routing while Helios owns the terminal-native surface."
tags: [console, observability, textual, tui, operations]
projects: [project_helios]
code_paths:
  - helios/monitoring/
links:
  - rel: see_also
    id: 85cc54d2832a496a
    note: "Prometheus metrics and observability vocabulary"
  - rel: see_also
    id: 928f0c0d66da12ab
    note: "Prometheus metrics register"
anchors:
  - id: 8ffcc39bc6fb4d79
    key: stripped-back-style
    heading: "The stripped-back Textual style"
  - id: 22b60f1ac8f84a71
    key: retrospective
    heading: "Retrospective"
---

# Operator console

The operator console is a local, read-only terminal UI for inspecting the
live operational state of Project Helios without opening Grafana, psql, ad
hoc scripts or model-lab notebooks for every question. Its design lesson is
the "stripped-back Textual" style: Textual is the chassis, not the cockpit.
It provides the hard terminal infrastructure, and Helios stays in charge of
the product surface.

> **In this distribution:** `deploy/` and `tests/observability/` are not included.

## What it is

The console is a Phase 1 observability and triage surface under
`deploy/observability/operator_console/`. It is not a trading control plane
and does not mutate runtime state. It reads bounded slices of the Helios
database through `AppConfig().DATABASE_URL` and presents five views:

| View | Shows |
| :-- | :-- |
| `[1 system]` | Bounded global counts, bankroll, pipeline write-rate and small table-size context |
| `[2 pools]` | Pool lifecycle and dense 15-second canary context |
| `[3 oracle]` | SOL/USD oracle committee rows, persisted pipeline oracle state and latest-row recompute context |
| `[4 predictions]` | Prediction outbox rows, claim state, buy set, liquidity and block reason |
| `[5 trading]` | Execution intents, open positions and executed trades |

It answers practical, immediate operator questions, from "is the system
writing and carrying the expected bounded state?" to "what exact pool
address or row should I paste into psql, an explorer or an LLM?". Grafana
remains the right place for trend lines, dashboards and alert review; the
console is the local cockpit for row-level inspection and quick orientation.

It deliberately avoids trade execution, mutation actions, backfills and
maintenance scripts; expensive unbounded global 24-hour scans; replacing
Grafana, Prometheus or the model observatory; becoming a general terminal
application shell with deep menus and framework-owned chrome; and relying on
mouse drag selection as the primary copy/paste workflow. That restraint is
the point: a local operations TUI should make the common inspection path
faster without gaining enough power to become dangerous.

## The stripped-back Textual style

Helios uses Textual as a layout and input engine, not as the authority on the
app's visual or interaction language:

- **Textual provides** the layout engine and event loop, key routing,
  virtualized `DataTable` rendering for large-ish tabular views, row cursor
  movement and mouse/trackpad row highlighting, asynchronous background
  tasks for slow detail reads, and terminal clipboard support through
  `copy_to_clipboard`.
- **Helios owns** which views exist and what they mean, how state
  transitions work, how selected identity is tracked, how the footer and
  detail panes explain current state, what copy actions export, what counts
  as an honest empty state, and all surface styling, through app-owned TCSS.

The early danger was letting the framework's personality become the
product's. Textual's default path can quietly turn a focused terminal
surface into a themed application shell: colored fills, widget-specific
styling, selection behavior, and abstractions that feel coherent for a demo
but less native inside an operator's real terminal. The console felt better
each time those opinions were stripped away, which left a terminal-native
surface with concise text and these rules:

- **Transparent by default.** App-owned background fills were removed. The
  app should sit on the terminal's existing background; avoid panel fills,
  theme gradients and decorative blocks that make the terminal feel like a
  web app pretending to be a terminal.
- **ANSI over product colors.** The app uses the `textual-ansi` theme and the
  terminal palette: `ansi_default`, `ansi_bright_black`, `ansi_white` and
  reverse-video text. `DataTable` styling is stripped down to ANSI text and
  subdued borders. Avoid local hex colors unless a specific future
  requirement justifies them.
- **Reverse-video selection.** The selected row and the active tab use
  reverse video. Orientation is fast, and the treatment works with the
  operator's terminal theme rather than fighting it.
- **Manual refresh.** Refresh is deliberately manual in Phase 1, so the
  screen stays predictable while someone is reading or copying rows.
- **Bounded truth over decorative completeness.** A small truthful count is
  better than implied broad live certainty from an expensive or stale query.

## Keys

The console is keyboard-first but mouse-compatible.

| Scope | Key | Action |
| :-- | :-- | :-- |
| Global | `1-5` | Switch directly to a top-level view |
| Global | `tab` | Cycle through top-level views |
| Global | `r` | Refresh the active view |
| Global | `n` / `p` | Page active list views |
| Global | `/` | Open pool address/prefix search in `[2 pools]` |
| Global | `q` | Quit |
| View | `f` | Cycle the active filter or scope |
| View | `t` | Cycle the trading section inside `[5 trading]` |
| View | `b` | Cycle buy-probability thresholds inside `[4 predictions]` |
| View | `Enter` | Open the selected pool's dense 15s timeseries from `[2 pools]` |
| View | `Esc` | Return from pool timeseries mode to the pool overview |
| View | `up` / `down` | Move the selected row |
| Copy | `c` | Copy the selected identity, usually the selected pool address |
| Copy | `C` | Copy the current detail pane as plain text |
| Copy | `y` | Copy the highlighted primary-table row as provenance-rich pretty JSON |

The `y` JSON includes the operator-console source, the redacted database
target, view, section, filter/scope, page, selected identity, row index,
named row fields, and absolute UTC timestamp companions for relative-time
columns.

`ALLOW_SELECT` stays `False` in the app, on purpose. Arbitrary in-app text
selection competes with row selection, mouse support and the terminal-native
feel. Copy and paste should be explicit and operator-shaped, not an accident
of drag selection inside a stateful TUI.

## Views

**System** is a bounded status snapshot. It answers "what is the current
shape of the system?" without trying to become a full metrics dashboard, and
still includes specific pipeline-write metrics where those are the truthful
underlying source.

**Pools** use the shared `DataTable` model: the table is the browse surface,
and the right pane is always the selected-pool detail.

- `f` changes the pool population rather than switching into a detail mode:
  `active_statuses` (pools in active operational statuses such as `ACTIVE`,
  `EARLY_COOLDOWN` and `LATE_COOLDOWN`) or `all_statuses` (no status-scope
  filter). Because the population changes, this can look like a reshuffle,
  so the UI should label it `scope`, not as a generic filter.
- Pool detail is selection-first and non-blocking. The selected pool address
  updates immediately; dense 15s canary rows load behind it with debounce and
  stale-response checks. Row navigation must not wait on detail reads.
- `Enter` opens pool timeseries mode, a table-first inspection mode over the
  canonical dense 15s frame rather than a raw table dump. The section strip
  should switch to a small magenta cue such as
  `pool timeseries: 58oQCh...YQo2    return via ESC to pool overview`, and
  `n` / `p` page bounded dense rows for that pool. The selected identity
  remains the pool address, so copy actions keep the same operator muscle
  memory.
- `/` takes a full pool address or unique prefix, and `Enter` resolves it
  directly into pool timeseries mode. Search is independent of the current
  overview page and status scope, because the use case is "I already have
  this pool address; show me its dense rows." An ambiguous prefix should keep
  the search field open and ask for more characters; an empty or no-match
  search should close or report plainly without changing the current table.
- A raw `pool_timeseries` source toggle or companion mode was kept out of the
  first dense-timeseries implementation and is a candidate for future work.
  Dense 15s better answers "what does the runtime and prediction path see?";
  raw rows answer a lower-level storage and debugging question.

**Oracle** is a read-only SOL/USD committee visibility surface. It does not
certify market truth by itself; it exposes the bounded evidence the pipeline
and trading runtime already depend on, which makes oracle stalls and
committee drift visible without mutation actions or broader production
probes. The primary table has one row per `ORACLE_COMMITTEE_POOLS` member:
AMM/program label and expected pair; full pool address for copy/paste; the
pool's own SOL/USD price implied by its latest `pool_timeseries` row;
latest-row freshness; liquidity, `tx_count_15s` as a transaction-activity
proxy, and 15-second volume when already present in the DB row; whether
persisted `pipeline_state` says the pool was used; and whether a local
latest-row recompute used or excluded the pool. The meta pane shows the
common derived oracle pricing in two layers:

- persisted pipeline state from `sol_usd_oracle_price`,
  `sol_usd_oracle_timestamp`, `sol_usd_oracle_confidence` and
  `sol_usd_oracle_pools_used`;
- a local recompute from the latest committee rows using the shared
  `compute_sol_usd_oracle` contract.

Pool lists appear in committee order as AMM-labelled short addresses, for
example `Raydium V4 [58oQCh...YQo2]`, rather than as bare shortened
addresses.

**Predictions** use one shared table/detail pattern. The table shows pool
address, probability, buy set, liquidity, claim state and block state; the
detail pane tracks the highlighted row. `f` cycles the prediction population
(`pending`, `all`, `in_flight`, `blocked`). `b` is a separate analytical
filter on buy probability: all, `>=0.5`, `>=0.6`, `>=0.7`, `>=0.8` and
`>=0.9`. Keep the two separate: one answers "which operational
population?" and the other "what probability band does the model like?"

**Trading** has two axes: `t` changes the dataset family (intents,
positions, trades), and `f` narrows inside the current family where a
meaningful filter exists. The visible `section:` strip is the canonical
orientation surface for these sub-sections and should show the active
trading section with the same reverse-video treatment as the top-level
tabs. An empty filter is not a placeholder row: if the current trading
dataset has zero rows, the table should be empty, the selected identity
cleared, and the detail pane should say so plainly.

## Retrospective

Besides the surface rules above, the key iteration points were:

- `[2 pools]` went back to the shared `DataTable` model after an `OptionList`
  spike proved that consistency mattered more than a lighter-looking widget.
- A second `section:` strip made sub-view navigation visible near the top
  instead of hidden in metadata.
- Textual mouse support was re-enabled for row interaction.
- `ALLOW_SELECT = False` was kept, and explicit copy actions were added for
  the operator workflows that drag selection was trying to satisfy.
- Row copy moved from positional TSV to contextual JSON, so pasted rows
  explain that they came from the Project Helios operator console read-only
  DB projection, not one physical table, while hostnames stay out of pasted
  artifacts.
- Pool-detail lag was fixed at its real source, blocking detail reads, not
  Textual itself.

Textual is useful because it owns difficult terminal mechanics; the trick is
to stop before it owns the operational voice of the tool.

For future Helios TUIs: start with the operator question, not the widget
library, and keep the first screen functional, not explanatory. Prefer one
shared browse/detail model until a real workflow requires a second one. Let
the terminal provide atmosphere, and use TCSS only to clarify structure and
selection. Keep slow detail work asynchronous, debounced, cached where useful, and
discardable when selection changes. Treat empty states as state truth, not
visual gaps to be filled by stale detail.

## Code

- `deploy/observability/operator_console/app.py`: app shell, bindings, TCSS,
  view rendering, detail panes, copy actions, non-blocking pool detail
  loading, pool timeseries mode.
- `deploy/observability/operator_console/main.py`: interactive TTY guard, DB
  preflight, app startup.
- `deploy/observability/operator_console/repository.py`: read-only DB query
  layer.
- `deploy/observability/operator_console/ui_state.py`: view, filter, scope,
  section and page state transitions.
- `tests/observability/operator_console/test_app.py`: Textual app behavior
  tests for view switching, row selection, copy actions, empty states and
  pool scope semantics.

The app depends on the shared Helios virtualenv workflow. Validate it with:

```text
.venv/bin/ruff check deploy/observability/operator_console tests/observability/operator_console
.venv/bin/black --check deploy/observability/operator_console tests/observability/operator_console
.venv/bin/mypy deploy/observability/operator_console
.venv/bin/pytest -q tests/observability/operator_console
```

Related: @doc[85cc54d2832a496a] (Prometheus metrics) and
@doc[928f0c0d66da12ab] (Prometheus metrics register).
