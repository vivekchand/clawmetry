# Fleet loop and retry cost roll-up (REQ-EVD-WASTE-001)

## Requirement

Every team running agents in production eventually gets asked one
question: what do loops and retries cost us? ClawMetry's detectors
already answer it one session at a time (a stuck loop here, a
repeated failure there, each with its session cost attached), and
competitors in the agent-analytics market sell the aggregate view
as their headline: patterns across many runs, and what each pattern
costs. There is no fleet-level answer in ClawMetry today: no single
number, per node or per runtime, for what looping, retrying and
no-progress sessions burned over a period.

This build adds that roll-up as pure reporting over data the product
already records. It runs the three trajectory detectors
(`stuck_loop`, `no_progress`, `repeated_tool_failure`) over recorded
sessions, attributes a wasted-call count to each incident by a
stated rule, apportions the session's recorded cost by the wasted
share of its tool calls, and aggregates by fleet, node and runtime
over a caller-chosen window.

Non-goals: no new detection (the detectors are unchanged), no new
collection, no per-call pricing invention. Where a session's cost is
not recorded, the session contributes its wasted-call counts and is
counted as unpriced; its money figure is absent, never zero.

## Blueprint

`clawmetry/fleet_waste.py`, stdlib plus `clawmetry.detectors` and
`clawmetry.provenance`.

- Input is a list of session bundles: session id, runtime, node id,
  start time, the session's recorded cost and its basis when known,
  and either the session's events (in the store's `query_events`
  shape, newest first) or incidents the caller already computed.
  With events, the module runs the three trajectory detectors with
  the same plumbing `detectors.run_all` uses (one shared
  normalisation, cohort thresholds), restricted to those three.
- Wasted-call rules, one per kind, each stated in the output's
  provenance formula:
  - `stuck_loop`, identical pattern: repeats minus one (the first
    call was work; the repeats were not). Cycle pattern: cycle
    length times (repeats minus one).
  - `repeated_tool_failure`: failures minus one, the same rule.
  - `no_progress`: every tool call in the flagged tail, because the
    detector's claim is that the whole tail advanced nothing.
- Money: a session's waste is its recorded cost times wasted calls
  over total tool calls. Per-kind counts can overlap on the same
  calls (the detectors are independent by design); the money share
  is capped at the session's whole cost, so money never
  double-counts. Apportioning a session cost by call share
  assumes spend is spread evenly across calls, so per
  `clawmetry.provenance` the figure is stamped `estimated` with that
  formula written out, even when the session cost itself is
  measured. Counts (sessions flagged, wasted calls) are `measured`.
  A bucket whose sessions are all unpriced reports the money figure
  as `unknown` and the value as absent.
- Output: fleet totals plus `by_node`, `by_runtime` and `by_kind`
  buckets, window-filtered on session start time, stamped with
  `clawmetry.provenance.stamp` so every figure carries its basis.
- Store glue: `sessions_from_store` builds the bundles from a local
  store (`query_sessions_table` for the session rows and their
  recorded costs, `query_events` per session), so the CLI and any
  future surface share one path.
- CLI: `clawmetry report --waste [--since ...] [--until ...]
  [--json]` prints the roll-up (fleet line, then per-runtime and
  per-node tables) from the local store. Without `--waste` the
  report is exactly what it was: the zero-install transcript scan.

## Tests

`tests/test_fleet_waste.py`: a fixture fleet with a known looping
session (five identical calls in a five-call session at a known
cost, so the expected waste is exact), a repeated-failure session, a
no-progress session and a clean session; the roll-up's totals,
per-node and per-runtime splits and per-kind counts match hand
arithmetic; an unpriced session contributes counts and no money; a
window filter excludes sessions outside it; the store glue builds
the same bundles from a fake store; the CLI flag prints the roll-up
and the JSON shape carries the provenance stamps.
