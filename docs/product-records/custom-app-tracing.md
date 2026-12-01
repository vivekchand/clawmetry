# Custom application tracing

## Problem and requirement

Developers of chatbots, predictive assistants and custom agents need a supported
way to inspect their requests. The existing OTLP receiver, span store, session
materialization and Tracing routes provide the foundation. The lightweight
Python tracer has incorrect async nesting, ends decorated async work too early,
reports failures as successful, and cannot explicitly flush before process exit.
Plain Java applications also lack a runnable starter beside the Python recipes.

As an application developer, I want to export request operations using a standard
SDK or HTTP and inspect their timing, errors and relationships in ClawMetry.

## Acceptance criteria

- APP-1: Concurrent Python requests keep independent roots, child tasks inherit
  parent context, async decorators await work, and failures retain their original
  exception while reporting ERROR without collecting its message.
- APP-2: Python, Java and HTTP starters execute application work and export nested
  spans with service identity. Generic predictions need no chat label, fabricated
  tokens, inference cost, prompt body or provider credential.
- APP-3: The lightweight helper offers a caller-bounded flush that reports timeout
  or export failure. Queue bounds and its best-effort, no-retry behavior are clear.
- APP-4: Integration checks follow the starters through the receiver, DuckDB,
  session materialization and trace detail, including parent and runtime scope.
- APP-5: Documentation specifies binary SDK dependencies, complete versus base
  endpoints, remote ingest authentication and the observation-only boundary.

## Blueprint and alternatives

Extend clawmetry.trace with ContextVar and immutable tuples, an async decorator,
error status and one background sender coordinated by sequence counters. Flush
waits on the sender with a deadline rather than doing network work in its caller.
Reuse bp_otel, daemon-owned LocalStore and routes/tracing without a new schema or
endpoint. Standard Python and Java SDKs remain the recommended integration for
applications with existing OTel. The lightweight helper remains optional.

A proprietary Java SDK adds maintenance without improving interoperability.
A new dashboard duplicates a view that already reads spans. A schema migration
or generic logs/metrics explorer would expand the scope beyond these defects.
Broader project/environment filtering and full signal coverage remain separate.

## Risk and rollback

Context propagation changes nesting: a child task inherits its creator's active
parent but cannot mutate a sibling's stack. Flush can finish after its caller
stops waiting. The bounded queue can drop spans; failed lightweight exports are
not retried. Revert the SDK and additive recipes/docs to roll back. No stored
rows or schema need to change.

## Review and verification

Independent requirement review took place before implementation on 2026-12-01.
Clarifications accepted: caller deadline includes contention and in-flight work;
tool errors also report ERROR; exception messages are omitted; remote senders
use the scoped ingest-key path; predictive spans do not invent chat metadata.
Candidate review and test evidence belong to the implementation PR. Socket and
Java checks must pass in CI before either integration is called verified.


## Hosted scope and application workspace

APP-6: Hosted trace lists and explicitly scoped details obey application identity.
A recent snapshot is labeled as a bounded sync window, not complete history.
The shared snapshot cache is reused without a new poller. Same-origin GET
requests alone are intercepted; turn-anatomy behavior is retained.

APP-7: A custom application appears in Your applications, with a focused Tracing
and Agent Inventory workspace. Native navigation restores on switching back.
Unsupported deep links open Tracing. Unknown usage is not reported as zero, and
late responses cannot overwrite another application's screen. Request traces
retain optional model/tool/usage metadata; generic spans imply no filesystem,
process controls or complete conversation transcript.

These additions were reviewed independently before their implementation, after
the founder clarified the custom-application display. They reuse the existing
views, sidebar and dropdown without another polling or storage model.


Installed-dashboard verification of APP-7 also crosses the daemon JSON transport.
Native-runtime exclusions must serialize without losing a custom application's
OTLP marker, display name, trace count or recorded-usage flags. The proxy-boundary
regression fails before the transport correction and passes after it; independent
review approved the correction on 2026-12-01.


APP-7 also excludes node-wide native-runtime alerts from a selected custom
application workspace. Those alerts do not establish the application's health,
and their links lead to views outside its capability set. Restore them when
returning to a native selection; late asynchronous banner updates must not
resurrect them inside the custom workspace. Account and connection notices stay
available.
