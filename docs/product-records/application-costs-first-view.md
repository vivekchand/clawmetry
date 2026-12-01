# First custom application Costs view

## Overview

Application builders need a usable view of recorded model usage before the full
accounting and optimization roadmap is complete. The user requested incremental
shipping on 2026-12-01. This increment shows validated new model operations,
their token/model breakdown and producer-reported USD, locally and hosted.

New application instrumentation opts into the versioned format with resource
`clawmetry.application.version=1` (string value). The runnable integration
examples set it. Unversioned intake keeps its existing runtime/session/log
behavior. Costs for that older format is unavailable, rather than zero.
An operator migrates deliberately; earlier application groups remain reachable.
This avoids splitting established generic log/trace tool ownership as a side
effect of adding Costs. A later migration can unify those legacy sources.

Estimates, model recommendations, evals, alerts, offline accounting archives and
subscription usage metering remain separate increments. The broader
[Costs requirements](application-costs.md) remain the target, not a completion claim.

## Requirements

### REQ-APP-COSTS-CORE-001: Retained typed operation evidence

As an application operator, I want new model measurements retained with their
source so that malformed input cannot become a plausible zero.

- AC-APP-COSTS-CORE-001.1: New supported custom operations shall retain typed
  usage, requested/reported models, provider and explicit reported USD. Missing,
  invalid, conflicting and zero values shall remain distinct.
- AC-APP-COSTS-CORE-001.2: Exact resource identities and scoped wire operation IDs
  shall keep different applications separate. Retries/corrections shall replace
  evidence atomically with the span. Native compatibility shall use source shapes.
  These identities apply to versioned application telemetry only. Existing
  unversioned emitters retain their compatibility path.
- AC-APP-COSTS-CORE-001.3: The writer shall acknowledge the supported evidence
  contract after commit. Older or unsupported evidence shall not count as zero.
- AC-APP-COSTS-CORE-001.4: Descriptive evidence shall follow redaction/rescrub
  policy. Exact numeric strings and structural IDs shall not be scrubbed as PII.

### REQ-APP-COSTS-CORE-002: A usable connected Costs screen

As an application operator, I want to inspect recorded model usage by date and
model so that I can find expensive or high-usage calls.

- AC-APP-COSTS-CORE-002.1: The selected application/node and date range shall scope
  all displayed totals, UTC daily series, model/provider rows and operation pages.
  Conversation/model/provider filters shall remain consistent.
- AC-APP-COSTS-CORE-002.2: The view shall show recorded model calls, known input,
  output/cache tokens, reported USD and missing-usage/money counts. No estimate or
  invoice claim shall be fabricated when the producer supplies no cost.
- AC-APP-COSTS-CORE-002.3: Totals and continued operation pages shall share one
  immutable bounded snapshot. Trace links shall explain that current trace detail
  may contain newer updates. Unknown duration/status shall remain unknown.
- AC-APP-COSTS-CORE-002.4: Hosted arguments/results shall remain encrypted and
  query-bound. Costs shall use the connected path for every date range and shall
  never substitute trace-only archives. Inactive/stale consumers shall cancel.

### REQ-APP-COSTS-CORE-003: Honest limits and delivery

- AC-APP-COSTS-CORE-003.1: The first view may cap matching operations/metadata bytes.
  It shall state partial coverage and ask for a narrower period. It shall exclude
  invalid times and explain missing legacy evidence before activation.
- AC-APP-COSTS-CORE-003.2: Real newly instrumented work shall be verified through
  receiver, writer, local and encrypted hosted Costs and trace drill-down. The
  published wheel and production browser must pass before this increment is done.

## Initial architecture and rollback

Reuse the [Costs blueprint](application-costs-blueprint.md) and sealed history
transport. This first increment stores the validated metadata companion in an
additive `spans.custom_operation` column, inside the existing span transaction.
A small application state table carries activation, friendly labels and revision.
There is no second accounting writer or full history in recurring snapshots.

Queries select bounded scalar span headers before fetching only the companion
metadata. They never decode prompt/output BLOBs. The initial limits are 10,000
candidate operations and 8 MiB metadata per snapshot, with visible partial coverage.
Prepared large-volume accounting rollups and price estimation follow separately.

This changes new application identity, so earlier groups remain addressable.
No lost namespace/type evidence is backfilled by guesswork. Rollback hides the
new Costs capability and retains raw spans and additive evidence. A failed or
unsupported accounting path must remain unavailable rather than complete zero.
