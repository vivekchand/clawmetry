<!--lint disable strong-marker-->

# Work Order Entity Index: WO-APP-HISTORY-001

**Initialized At (UTC):** 2026-12-01T10:10:18Z
**Current Status:** in_progress

## Work Order

- WO-APP-HISTORY-001: Application sessions and historical tracing (`391bff5e-2bc0-45b7-9316-d4a68ded7e01`)

## Requirements

- Application history (`docs/product-records/application-history.md`)

## Blueprints

- Application history blueprint (`docs/product-records/application-history-blueprint.md`)

## Referenced Blueprints

Blueprints reached through `@…` mentions and links while reading linked blueprints.

- OTel SDK and ingest (`docs/blueprints/otel-sdk-and-ingest.md`)

## Delivery

- Branch: feat/application-history
- Pull Request URL:

## Related requested work

The broader costs/evaluations/alerts acceptance criteria are recorded in
`docs/product-records/application-observability.md`. They are subsequent work
orders, not silent scope additions to this history execution. Independent review
confirmed the dependency order and evidence requirements.

## Component evidence so far

Local native-browser preview at port 8974 uses unchanged copies of our two real
chatbot requests in an isolated local store. Sessions shows one explicit
conversation and two requests; opening the newer request shows its two-operation
trace and recorded model usage. This is development evidence, not deployed
history proof. The actual installed 0.12.951 daemon separately persisted and
synced both requests through the encrypted production snapshot.

Performance fixtures and profiles: `/private/tmp/clawmetry-app-history-bench/`.
Synthetic only. Raw-span grouping peaked at 609 MB on the million-trace fixture;
prepared index reads measured 35–62 ms. Writer point refresh requires a scalar
trace-ID ART index and an OFFSET optimization barrier; 64-trace chunks measured
12–14 ms for 640 affected spans.
