# WO-APP-COSTS-001: Custom application model usage and connected Costs

## Summary

Give custom application builders a reconciled view of recorded model usage and
reported/estimated money, locally and in the encrypted hosted dashboard. Fix
identity, typed evidence and transactional accounting before exposing Costs.

## In Scope

- Exact custom application, operation, parent and conversation compatibility keys.
- One per-span structural classification, with a compatible paired Pro matcher.
- Bounded typed usage/model/money evidence, strict eligible pricing and provenance.
- Atomic canonical facts, old/new aggregates, revisions and commit acknowledgement.
- Existing Costs workspace with shared dates, model rows and request drill-down.
- Existing sealed investigation transport extended with strict connected Costs
  views; explicit unavailability through saved trace-only archives.
- Updated integration recipes, compatibility docs and local/hosted acceptance.

## Out of Scope

Native filesystem/log accounting replacement, LiteLLM ledger changes, predictive
operation money extensions, accounting archives, cross-receiver trace federation,
invoice imports, model-judge evaluations, automated model experiments, alert
delivery, process control and product subscription metering. These remain in the
broader requested sequence, with separate contracts and verification.

## Requirements

- [Custom application model usage and Costs](../application-costs.md): all
  REQ-APP-COSTS-001 through REQ-APP-COSTS-005 acceptance criteria.
- [Application observability](../application-observability.md): accounting and
  Costs portions of REQ-APP-OBS-001 and REQ-APP-OBS-002. This stage does not claim
  complete unsampled provider consumption or the later evaluation/alert work.

## Blueprints

- [Application Costs](../application-costs-blueprint.md): identity, parser,
  canonical writer, pricing and connected query/view composition.
- [Application history](../application-history-blueprint.md): sealed transport,
  date controls, immutable pagination and explicit saved-source boundary.
- [OTel ingest](../../blueprints/otel-sdk-and-ingest.md): receiver, compatibility
  listener, JSON/protobuf decoding and standard SDK integration.

## E2E Acceptance Tests

### COV_APP_COSTS_001: Application and request identity

File: `tests/test_custom_application_identity.py` and the real-receiver acceptance.
Tags: OTLP, identity, persistence. Priority: P0.

**@COV_APP_COSTS_001.1: Exact scope** maps AC-APP-COSTS-001.1 through .5.

1. Export different actual application operations with names that share a slug,
   distinct namespaces and reused wire IDs.
2. Assert distinct application entries and correctly scoped request details.
3. Export child before parent, then parent; inspect edge resolution. An absent
   external parent remains inspectable with a boundary label.
4. Restart receiver/daemon and confirm stored wire IDs and attribution persist.
5. Assert native-like custom names do not gain native capabilities; independently
   preserve the existing no-scope Claude compatibility fixture.

### COV_APP_COSTS_002: Usage and money evidence

File: `tests/test_custom_operations.py`, `tests/test_application_accounting.py`
and `tests/e2e/test_application_costs.py`. Tags: accounting, corrections. Priority: P0.

**@COV_APP_COSTS_002.1: Reconciliation** maps REQ-APP-COSTS-002 through -004.

1. Execute real newly instrumented benign model calls, with explicit conversation
   and operation IDs, then export their returned model/usage/reported money.
2. Assert canonical operation facts, original timestamps, model evidence, cache
   subsets and reported amounts reconcile without adding wrappers twice.
3. Re-export the same IDs and restart; assert unchanged contributions. Send a
   correction and assert old/new periods and model rows reconcile atomically.
   Continue a pre-correction Costs operation page and assert its original
   snapshot/revision remains consistent with its totals. Explicit refresh may
   select the new revision. Expired snapshots must require refresh.
4. Use isolated fixtures for invalid/conflicting/overflow/rollback and unsupported
   pricing cases; prove the new regression guards fail on the old behavior.
5. Open a period preceding accounting activation and confirm explicit incomplete
   coverage rather than complete zero.

### COV_APP_COSTS_003: Local and encrypted hosted Costs

File: `tests/e2e/test_application_costs.py` and the cloud repository's owned
application acceptance. Tags: browser, encrypted, responsive. Priority: P0.

**@COV_APP_COSTS_003.1: Connected investigation** maps REQ-APP-COSTS-005.

1. Select the actual instrumented application and open Costs locally, then hosted.
2. Select Today, Yesterday and a custom range; inspect timezone, model/provider
   rows, daily series, token/cache counts and separate reported/estimated money.
   Apply an explicit conversation filter and inspect nullable latency/error
   coverage. Confirm the cloud uses connected queries for older ranges and
   never substitutes trace-archive results for accounting.
3. Open a call's trace and compare its canonical accounting evidence.
4. Change app/date while a query is pending; assert no stale cross-scope result.
5. Pause the source and verify availability labels. The saved trace workspace
   exposes no fabricated complete Costs view.
6. Inspect desktop/mobile screenshots, console and network. Assert no off-screen
   polling or duplicated per-model fetches. Keep telemetry encrypted server-side.
7. Ship feature and separate release PRs, inspect the published wheel, pair Pro
   compatibility, promote the cloud pin after gates and repeat on the served app.
