# Custom application model usage and Costs

## Overview

An application operator needs to see which model calls consumed tokens and
reported money yesterday, today or during an investigation. The Costs view must
reconcile with the selected application's requests, explain missing information,
and work through the encrypted hosted dashboard. A model name alone is not usage
evidence, and telemetry amounts are not an invoice.

This feature implements the accounting and Costs portion of
[application observability](application-observability.md). Evaluation, model
experiments, alert delivery and product subscription metering follow separately.

### Alternatives and risks

Existing span/session cost sums were considered. They mix reported amounts and
estimates and cannot reliably account for wrappers, corrections or missing fields.
A separate trace viewer was rejected because operators need one investigation.
The selected approach preserves the existing request view and adds typed facts.

New exact identities can place earlier and new recordings in separate groups.
Legacy namespace evidence cannot safely be reconstructed. Labels and compatibility
states must explain this. Pair profile and receiver releases to reduce mixed
version gaps. Existing native filesystem ingestion remains unchanged.

Rollback disables the new Costs capability and retains raw spans and legacy
records. It must not delete earlier groups or claim that old recordings satisfy
the new accounting contract. New tables are additive. Rescrub and deletion tests
must cover the new descriptive evidence before release.

## Terminology

- Application: exact effective resource service name and namespace, scoped to the
  receiving node. Display names do not establish native runtime provenance.
- Recorded model operation: one supported instrumented inference operation with
  its wire trace/span identity. Distinct attempts remain distinct operations.
- Reported cost: USD explicitly supplied by the producer, including explicit zero.
- Estimate: a separately identified amount computed using a versioned rate basis.
- Coverage: eligible records, known/missing/invalid fields, source overlap and the
  period for which this accounting contract has retained facts.

## Requirements

### REQ-APP-COSTS-001: Exact application and operation scope

As an application operator, I want my application kept separate from other
applications and native runtimes so that I can trust its traces and usage.

- AC-APP-COSTS-001.1: When exact service names or namespaces differ, the system
  shall retain distinct application identities even if their display slugs match.
- AC-APP-COSTS-001.2: When different applications reuse wire trace/span or
  conversation identifiers, the system shall keep their operations and sessions
  separate and preserve original wire identifiers for inspection.
- AC-APP-COSTS-001.3: When a child arrives before its parent, its deterministic
  scoped parent edge shall resolve on arrival. An unrecorded parent shall remain
  visible as an external or unrecorded boundary without inventing an ancestor.
- AC-APP-COSTS-001.4: When a custom service resembles a native runtime, service
  name, routing header or agent.type alone shall not enable native interpretation.
  A supported structural source profile shall preserve its native compatibility.
- AC-APP-COSTS-001.5: When legacy identity evidence cannot be recovered, the system
  shall preserve its earlier group rather than silently merging it with a new one.

### REQ-APP-COSTS-002: Typed usage and model evidence

As an application operator, I want usage and model evidence preserved so that
missing or ambiguous telemetry cannot become a plausible but incorrect total.

- AC-APP-COSTS-002.1: When a supported inference operation is received, the system
  shall distinguish known, missing, invalid, conflicting and inapplicable fields.
  Explicit zero shall remain known zero. Boolean, fractional and overflowing
  counts shall not become zero or a truncated valid count.
- AC-APP-COSTS-002.2: When input includes cache or output includes reasoning, the
  system shall show those subsets without adding them again. Reported total and
  a separately derived input-plus-output total shall retain their provenance.
- AC-APP-COSTS-002.3: When a wrapper, tool or agent span carries a model name or
  copied totals, it shall not qualify as another inference merely for that reason.
  Distinct supported framework/provider operations shall not be fuzzily collapsed;
  unresolved overlap shall remain visible.
- AC-APP-COSTS-002.4: When requested and response model/provider evidence differs,
  the system shall preserve both and declare its display and pricing basis. A
  reported response model shall not be described as verified execution.
- AC-APP-COSTS-002.5: When operation time is valid, dated accounting shall use its
  exact start instant with half-open boundaries. Missing or invalid time shall be
  inspectable as excluded evidence, never assigned the current time.
- AC-APP-COSTS-002.6: When duration or status evidence is present, the system shall
  retain nullable latency and reported-error measurements with their known counts.
  Missing timing/status shall not imply zero latency or a successful call.

### REQ-APP-COSTS-003: Reported and estimated money

As an application operator, I want each money figure to state its basis so that
I can distinguish what the application reported from a pricing approximation.

- AC-APP-COSTS-003.1: When producer USD is supplied, the system shall retain it
  separately from estimates. An estimate shall not be added to reported cost for
  the same operation. Neither is described as an invoiced bill.
- AC-APP-COSTS-003.2: When an estimate is available, the system shall retain the
  catalog identity, basis date, selected model/provider and explicit assumptions.
  Each operation shall be priced before aggregation.
- AC-APP-COSTS-003.3: When required token categories, cache conventions, model,
  hosting, service tier, modality or rate evidence is unsupported or ambiguous,
  the estimate shall be withheld with a reason rather than using a generic rate.
- AC-APP-COSTS-003.4: When period, model, trace or session totals are shown for
  this contract, they shall use the same canonical facts or explicitly withhold
  competing financial totals. Partial source coverage shall remain visible.

### REQ-APP-COSTS-004: Durable corrections and compatibility

As an application operator, I want retries and corrections to reconcile so that
restarting or receiving late metadata cannot silently alter accounting twice.

- AC-APP-COSTS-004.1: When a source retries the same operation, its contribution
  shall remain idempotent. A separate provider attempt with its own operation ID
  shall remain separate.
- AC-APP-COSTS-004.2: When usage, metadata, classification or operation time is
  corrected, old contributions shall be removed and new contributions committed
  atomically with the span on the existing writer, including fact-only changes.
- AC-APP-COSTS-004.3: When a transaction or single-row fallback fails, no orphan
  accounting contribution shall survive. Accounting acknowledgement shall require
  the supported contract and a confirmed commit.
- AC-APP-COSTS-004.4: When receiver, daemon or profile versions cannot support the
  contract, the system shall report unavailable accounting rather than zero.
- AC-APP-COSTS-004.5: When older periods precede activation or retained facts,
  the system shall show that coverage limit instead of complete zero usage.
- AC-APP-COSTS-004.6: When data is rescrubbed, deleted or pruned, descriptive
  accounting evidence shall follow the same policy and affected contributions
  and caches shall reconcile without leaving stale sensitive facts.

### REQ-APP-COSTS-005: Connected Costs investigation

As an application operator, I want one Costs investigation locally and hosted so
that I can identify expensive calls without exporting telemetry to a cloud server.

- AC-APP-COSTS-005.1: When an application is selected, Costs shall use that exact
  application and node, with shared date presets, explicit timezone/boundaries,
  daily series, model/provider/conversation filters and operation drill-down.
- AC-APP-COSTS-005.2: When Costs loads, it shall show recorded calls, token/cache
  coverage, reported USD, estimates for other calls and missing/unpriced counts.
  A generic prediction without model usage shall remain traceable without tokens.
- AC-APP-COSTS-005.3: When a hosted query runs, arguments and results shall remain
  encrypted and bound to node, application, query and revision. Stale selections
  shall not render into a newly selected workspace.
- AC-APP-COSTS-005.4: When results exceed a safety limit or the source is offline,
  the view shall state its coverage or availability. Saved trace archives shall
  not pretend to contain complete model accounting indexes.
- AC-APP-COSTS-005.6: When a Costs snapshot opens, its totals, daily/model rows
  and continued operation pages shall share one accounting revision. Expired
  snapshots shall require refresh; a correction shall not silently replace only
  the call list beneath unchanged totals.
- AC-APP-COSTS-005.5: When Costs is inactive or hidden, it shall not poll. Queries
  shall use prepared bounded scalar data and shared cache/deduplication rather
  than copy arbitrary operation history into recurring snapshots.

## Primary reference contracts

- [OTel GenAI attributes](https://opentelemetry.io/docs/specs/semconv/registry/attributes/gen-ai/)
- [OTLP transport and JSON encoding](https://opentelemetry.io/docs/specs/otlp/)
- [ProtoJSON numeric and duplicate-field rules](https://protobuf.dev/programming-guides/json/)

Source conventions remain versioned development contracts. Supported recipes and
limitations must be pinned and tested, rather than inferred from a library name.
