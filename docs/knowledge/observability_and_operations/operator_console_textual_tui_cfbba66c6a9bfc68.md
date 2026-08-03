---
id: cfbba66c6a9bfc68
alias: "soul tag only steel save cross"
kind: kb
title: "Operator Console Stripped-Back Textual TUI Primer"
created: 2026-04-30
updated: 2026-05-04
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
    heading: "3. The Stripped-Back Textual Style"
  - id: 22b60f1ac8f84a71
    key: retrospective
    heading: "7. Retrospective"
---

# Knowledge Base - Operator Console Stripped-Back Textual TUI Primer

## 0. Overview

**Summary:**
The Project Helios operator console is a local, read-only terminal UI for inspecting the live operational state of Project Helios without opening Grafana, psql, ad hoc scripts, or model-lab notebooks for every question. Its useful design lesson is the "stripped-back Textual" style: use Textual for the hard terminal infrastructure, but keep Helios in charge of the product surface.

The relationship is intentionally narrow:

- take Textual's layout engine, event loop, `DataTable` virtualization, key routing, mouse row highlighting, and terminal clipboard bridge
- reject Textual's default visual personality as the source of truth for the app
- render a terminal-native surface with transparent backgrounds, ANSI colors, reverse-video selection, concise text, and Helios-owned state transitions

Put bluntly: Textual is the chassis, not the cockpit.

## 1. What The Operator Console Is

The operator console is a Phase 1 observability and triage surface under `deploy/observability/operator_console/`. It is not a trading control plane and it does not mutate runtime state. It reads bounded slices of the Helios database through `AppConfig().DATABASE_URL` and presents five operator views:

- `[1 system]`: bounded global counts, bankroll, pipeline write-rate, and small table-size context
- `[2 pools]`: pool lifecycle and dense 15-second canary context
- `[3 oracle]`: SOL/USD oracle committee rows, persisted pipeline oracle state, and latest-row recompute context
- `[4 predictions]`: prediction outbox rows, claim state, buy set, liquidity, and block reason
- `[5 trading]`: execution intents, open positions, and executed trades

The console exists for the operator moment when the question is practical and immediate:

- "Is the system writing and carrying the expected bounded state?"
- "Are the pool rows and dense 15s canary context fresh?"
- "Which oracle committee pools are contributing to SOL/USD right now?"
- "Is the prediction path producing candidates?"
- "Which pool is selected, and why is it blocked or actionable?"
- "Are execution intents accumulating?"
- "What exact pool address or row should I paste into psql, an explorer, or an LLM?"

Grafana remains the right place for trend lines, dashboards, and alert review. The operator console is the local cockpit for row-level inspection and quick orientation.

## 2. Non-Goals

The Phase 1 console deliberately avoids:

- trade execution, mutation actions, backfills, or maintenance scripts
- expensive unbounded global 24-hour scans
- replacing Grafana, Prometheus, or the model observatory
- becoming a general terminal application shell with deep menus and framework-owned chrome
- relying on mouse drag selection as the primary copy/paste workflow

That restraint is the point. A local operations TUI should make the common inspection path faster without gaining enough power to become dangerous.

## 3. The Stripped-Back Textual Style

The final style is: use Textual as a layout and input engine, not as the authority on the app's visual or interaction language.

In practice, that means Helios uses Textual for:

- composing a stable terminal layout
- routing keyboard actions such as `1-5`, `tab`, `f`, `t`, `n`, `p`, `r`, `c`, `C`, and `y`
- virtualized `DataTable` rendering for large-ish tabular views
- row cursor movement and mouse/trackpad row highlighting
- asynchronous background tasks for slow detail reads
- terminal clipboard support through `copy_to_clipboard`

Helios owns:

- which views exist and what they mean
- how state transitions work
- how selected identity is tracked
- how footer and detail panes explain current state
- what copy actions export
- what counts as an honest empty state
- all surface styling through app-owned TCSS

This is a clean framework relationship: take the hard parts, own the surface.

## 4. Surface Rules

The stripped-back style has a few concrete rules.

**Transparent by default.**
The app should sit on the terminal's existing background. Avoid panel fills, theme gradients, and decorative blocks that make the terminal feel like a web app pretending to be a terminal.

**ANSI over product colors.**
Use the terminal palette: `ansi_default`, `ansi_bright_black`, `ansi_white`, and reverse-video text. Avoid local hex colors unless a specific future requirement justifies them.

**Reverse-video selection.**
The selected row and active tab use reverse-video treatment. This makes orientation fast and works with the operator's terminal theme rather than fighting it.

**Textual widgets, Helios semantics.**
The primary table is a Textual `DataTable`, but the meaning of filters, sections, selection, copy, empty states, and detail panes is explicit Helios behavior.

**Manual refresh.**
The console is deliberately manual-refresh in Phase 1. It should be predictable while someone is reading or copying rows.

**Bounded truth over decorative completeness.**
It is better to show a small truthful count than to imply broad live certainty from an expensive or stale query.

## 5. Interaction Model

The console is keyboard-first but mouse-compatible.

Global keys:

- `1-5`: switch directly to top-level views
- `tab`: cycle through top-level views
- `r`: refresh the active view
- `n` / `p`: page active list views
- `/`: open pool address/prefix search in `[2 pools]`
- `q`: quit

View-specific keys:

- `f`: cycle the active filter or scope
- `t`: cycle trading section inside `[5 trading]`
- `b`: cycle buy-probability thresholds inside `[4 predictions]`
- `Enter`: open the selected pool's dense 15s timeseries from `[2 pools]`
- `Esc`: return from pool timeseries mode to the pool overview
- `up` / `down`: move selected row

Copy keys:

- `c`: copy the selected identity, usually the selected pool address
- `C`: copy the current detail pane as plain text
- `y`: copy the highlighted primary-table row as provenance-rich pretty JSON, including the operator-console source, redacted database target, view, section, filter/scope, page, selected identity, row index, named row fields, and absolute UTC timestamp companions for relative-time columns

`ALLOW_SELECT` stays `False` in the app. That is intentional. Arbitrary in-app text selection competes with row selection, mouse support, and the terminal-native feel. Copy/paste should be explicit and operator-shaped, not an accident of drag selection inside a stateful TUI.

## 6. View Semantics

### System

The system view is a bounded status snapshot. It answers "what is the current shape of the system?" without trying to become a full metrics dashboard. It still includes specific pipeline-write metrics where those are the truthful underlying source.

### Pools

Pools are intentionally back on the shared `DataTable` model. The table stays the browse surface. The right pane is always selected-pool detail.

The `f` key on `[2 pools]` is not a "switch into detail mode" key. It changes the pool population:

- `active_statuses`: pools in active operational statuses such as `ACTIVE`, `EARLY_COOLDOWN`, and `LATE_COOLDOWN`
- `all_statuses`: no status-scope filter

That can look like a reshuffle because the population changes. The UI should label it as `scope`, not as a mysterious generic filter.

Pool detail is selection-first and non-blocking. The selected pool address updates immediately; dense 15s canary rows load behind it with debounce and stale-response checks. Row navigation must not wait on detail reads.

`Enter` on a pool overview row opens pool timeseries mode. This is a table-first inspection mode over the canonical dense 15s frame, not a raw table dump. The section strip should switch to a small magenta cue such as `pool timeseries: 58oQCh...YQo2    return via ESC to pool overview`. `n` / `p` page bounded dense rows for that pool, and `Esc` restores the pool overview. The selected identity remains the pool address so copy actions keep the same operator muscle memory.

`/` opens a pool address search field from `[2 pools]`. The operator can type a full pool address or unique prefix; `Enter` resolves it directly into pool timeseries mode. Search is intentionally independent of the current pool overview page and status scope, because the operational use case is "I already have this pool address; show me its dense rows." Ambiguous prefixes should keep the search field open and ask for more characters. Empty or no-match searches should close or report plainly without changing the current table.

### Oracle

The oracle view is a read-only SOL/USD committee visibility surface. It does not certify market truth by itself; it exposes the bounded evidence the pipeline and trading runtime already depend on.

The primary table shows one row per `ORACLE_COMMITTEE_POOLS` member:

- AMM/program label and expected pair
- full pool address for copy/paste
- the pool's own SOL/USD price implied by the latest `pool_timeseries` row
- latest-row freshness
- liquidity, `tx_count_15s` as a transaction-activity proxy, and 15-second volume when already present in the DB row
- whether persisted `pipeline_state` says the pool was used
- whether a local latest-row recompute used or excluded the pool

The meta pane shows the common derived oracle pricing in two layers. Pool lists are rendered in committee order as AMM-labelled short addresses, for example `Raydium V4 [58oQCh...YQo2]`, rather than as bare shortened addresses.

- persisted pipeline state from `sol_usd_oracle_price`, `sol_usd_oracle_timestamp`, `sol_usd_oracle_confidence`, and `sol_usd_oracle_pools_used`
- local recompute from latest committee rows using the shared `compute_sol_usd_oracle` contract

This makes oracle stalls and committee drift visible without adding mutation actions or broader production probes to the console.

### Predictions

Predictions use one shared table/detail pattern. The table shows pool address, probability, buy set, liquidity, claim state, and block state. The detail pane tracks the highlighted row. Filters narrow the prediction population.

`f` keeps cycling the prediction population (`pending`, `all`, `in_flight`, `blocked`). `b` is a separate analytical filter for buy probability thresholds: all, `>=0.5`, `>=0.6`, `>=0.7`, `>=0.8`, and `>=0.9`. Keep those controls separate because one answers "which operational population?" and the other answers "what probability band does the model like?"

### Trading

Trading has two axes:

- `t` changes dataset family: intents, positions, trades
- `f` narrows inside the current family where a meaningful filter exists

The visible `section:` strip is the canonical orientation surface for these sub-sections. It should show the active trading section with the same reverse-video treatment used for top-level tabs.

The important empty-state rule is that an empty filter is not a placeholder row. If the current trading dataset has zero rows, the table should be empty, selected identity should be cleared, and the detail pane should say so plainly.

## 7. Retrospective

The early danger was letting the framework's personality become the product's personality.

Textual is powerful enough that the default path can quietly turn a focused terminal surface into a themed application shell: colored fills, widget-specific styling, selection behavior, and abstractions that feel coherent for a demo but less native inside an operator's real terminal. The console felt better each time those opinions were stripped away.

The key iteration points were:

- remove app-owned background fills and let the terminal background show through
- move to the `textual-ansi` theme
- strip `DataTable` styling down to ANSI text, subdued borders, and reverse-video selection
- restore the shared `DataTable` model for `[2 pools]` after an `OptionList` spike proved that consistency mattered more than a lighter-looking widget
- add a second `section:` strip so sub-view navigation is visible near the top instead of hidden in metadata
- re-enable Textual mouse support for row interaction
- keep `ALLOW_SELECT = False`, then add explicit copy actions for the operator workflows that drag selection was trying to satisfy
- switch row copy from positional TSV to contextual JSON so pasted rows explain that they came from the Project Helios operator console read-only DB projection, not one physical table, while keeping hostnames out of pasted artifacts
- fix pool-detail lag at the real source: blocking detail reads, not Textual itself

The conclusion is not "Textual is bad" or "avoid frameworks." It is the opposite: Textual is useful because it owns difficult terminal mechanics. The trick is to stop before it owns the operational voice of the tool.

## 8. Implementation Anchors

Current implementation anchors:

- `deploy/observability/operator_console/app.py`: app shell, bindings, TCSS, view rendering, detail panes, copy actions, non-blocking pool detail loading, pool timeseries mode
- `deploy/observability/operator_console/main.py`: interactive TTY guard, DB preflight, app startup
- `deploy/observability/operator_console/repository.py`: read-only DB query layer
- `deploy/observability/operator_console/ui_state.py`: view, filter, scope, section, and page state transitions
- `tests/observability/operator_console/test_app.py`: Textual app behavior tests for view switching, row selection, copy actions, empty states, and pool scope semantics

The app currently depends on the shared Helios virtualenv workflow and should be validated with:

```text
.venv/bin/ruff check deploy/observability/operator_console tests/observability/operator_console
.venv/bin/black --check deploy/observability/operator_console tests/observability/operator_console
.venv/bin/mypy deploy/observability/operator_console
.venv/bin/pytest -q tests/observability/operator_console
```

## 9. Roadmap

Future pool inspection work should consider a raw `pool_timeseries` source toggle or companion mode. That should stay out of the first dense-timeseries implementation because dense 15s better answers "what does the runtime and prediction path see?" while raw rows answer a lower-level storage/debugging question.

## 10. Durable Lessons

For future Helios TUIs:

- Start with the operator question, not the widget library.
- Keep the first screen functional, not explanatory.
- Prefer one shared browse/detail model until a real workflow requires a second one.
- Let the terminal provide atmosphere; use TCSS only to clarify structure and selection.
- Make copy/paste explicit with operator actions.
- Keep slow detail work asynchronous, debounced, cached where useful, and discardable when selection changes.
- Treat empty states as state truth, not visual gaps to be filled by stale detail.
- Use the framework for mechanics. Keep Helios responsible for meaning.

## 10. References

- `deploy/observability/operator_console/`
- `tests/observability/operator_console/`
- `docs/knowledge/85cc54d2832a496a_kb_prometheus_metrics.md`
- `docs/knowledge/928f0c0d66da12ab_kb_prometheus_metrics_register.md`
