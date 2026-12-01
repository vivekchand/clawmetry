# Application sessions and historical tracing

## Summary

Deliver a shared application investigation workflow in two honest milestones: connected-node historical sessions/traces, followed by acknowledged encrypted offline archives. Retain the current snapshot experience during rollout. Costs, eval execution, alert configuration and pricing are subsequent work orders built on this identity and query contract.

## Code Reuse And Package Structure

Reuse `LocalStore` and its daemon JSON proxy, the canonical query registry, `routes/local_query.py`, the existing tracing renderer, and the cloud heartbeat relay. Reuse receiver redaction and AES-GCM key normalization. Do not query runtime files in handlers or add a new writer.

- Storage: additive conversation ID/provenance scalar fields in `spans`; new focused `clawmetry/application_history.py` owns bounded read projections, query snapshot cache and validation. `LocalStore.query_application_history` delegates using its existing read cursor. Preserve old row content hashes for unchanged native rows.
- Intake: `_otel_to_row` records explicit conversation evidence before session fallback; resource/span standard attributes are supported. Existing generated sessions remain unchanged for compatibility.
- Contract: `clawmetry/query_contract.py`, `routes/local_query.py`, daemon pending/fallback dispatch and generated contract docs gain the versioned history shape.
- Privacy: `clawmetry/history_protocol.py` plus a browser utility implement a shared sealed request/result envelope and canonical MAC fingerprint. Cloud relay accepts only opaque envelopes for the new shape.
- UI: extend the existing Tracing tab with Sessions/Traces, shared dates, pagination and explicit coverage. Add a dedicated vanilla JS module if this keeps `app.js` manageable. Reuse trace tree rendering.
- Archive: private cloud routes and a storage adapter persist only bounded ciphertext objects; daemon writer persists prepared outbox/checkpoint records; immutable manifests publish atomically. Select the storage adapter after inspecting deployed cloud storage and authoritative provider APIs. Archive access is unavailable until configured and verified; it never falls back to plaintext trace publishing.

## Components And Flow

`query_application_history(agent_type, since_ms, until_ms, view, conversation_id, cursor, limit)` returns a versioned envelope containing items, period, as_of, next_cursor, retention and truncation/coverage. Trace membership uses MIN(start_ts) over complete app-scoped spans, followed by [since,until) filtering. Session membership uses explicit conversation evidence and matching traces, independent of legacy `sessions` rows. Receiver isolation is inherent in the store and reinforced by transport node binding. A trace with no explicit conversation remains visible in Traces.

A bounded immutable cache holds result snapshots with TTL, byte/result caps and shared in-flight construction. Continued pages validate query fingerprint and return a refresh-required result after eviction/expiry. No silent page-one fallback. Full detail is separately labeled if newer than the list snapshot.

Browser seals arguments under the node key with a stable domain-separated HMAC fingerprint. Cloud routes ownership-bound opaque envelopes. Daemon decrypts, validates and calls the same store method; encrypted responses bind protocol/node/fingerprint. Browser verifies all bindings before rendering. New historical queries never use plaintext relay args.

Archive publisher prepares durable ciphertext before upload, acknowledges every referenced object, then publishes an encrypted manifest with compare-and-swap. Browser reads encrypted manifests/indexes by bounded partitions and fetches only needed detail pages. Coverage advances only after acknowledgement, and all objects follow retention/account deletion policy.

## Steps

1. Normalize explicit conversation evidence and add the shared history projection. Exercise complete trace boundaries, app separation, nullable usage and stable pagination. Profile a large isolated span fixture before choosing any new index pipeline.
2. Add the query registry/dispatch path and cross-language sealed protocol. Test tampering, scope binding and legacy-node unsupported behavior before UI wiring.
3. Add shared date controls and Sessions/Traces navigation to the existing custom-app workspace. Keep polling active-view only and deduplicate requests. Verify DST and stale-selection behavior in browser tests.
4. Wire encrypted hosted requests/results through cloud relay, with strict size/ownership checks and truthful online/cache coverage. Independently review and ship this connected milestone without offline promises.
5. Implement durable archive publisher/storage/lifecycle against the reviewed provider adapter. Test interrupted uploads, duplicate retries, late revisions, manifest conflicts, retention and deletion. Verify offline history using an acknowledged real trace with the source unavailable.
6. Run independent review, required CI, feature merge, separate release, inspect wheel, promote cloud, and verify actual recorded older work and a real multi-request session. Record exact coverage and screenshots.

## Testing

- Add isolated `tests/test_application_history.py` for migration, missing/resource/span conversation IDs, generated fallback exclusion, two apps sharing an ID, trace crossing boundaries, late updates, equal timestamps, immutable continuation and expired/forged cursors.
- Extend receiver tests through real OTLP/JSON mapping and DuckDB, and query registry drift/contract tests.
- Profile cold/cached queries on a million-span synthetic test database; record latency and memory, without treating fixture data as production proof.
- Add Python/JS crypto vectors for canonicalization, key derivation, encryption/tamper/scope and unknown protocol behavior; cloud tests prove no sensitive args enter queue/cache metadata.
- Exercise actual UI date presets/custom range, timezone boundaries, Sessions to request to tree navigation, pagination, stale fetch cancellation, and native navigation restoration.
- Archive tests use a provider-faithful fake for faults plus actual configured encrypted object roundtrips for delivery proof. Verify deletion and offline coverage, not just successful uploads.
- Run focused pytest suites and JS syntax checks while developing. Required repository/cloud CI and actual deployed browser evidence remain the release gates.

## Measured adjustment and UI decisions

A million-span/high-cardinality fixture used 609 MB of DuckDB memory for a one-day grouped query. Implement the blueprint's measured fallback: `application_history_traces` is updated inside span write transactions for old and new trace identities, bootstrapped once on the daemon writer. Reads use that prepared index. Existing IDs recoverable from redacted attributes are normalized in bounded checkpointed writer batches; missing legacy resource evidence remains ungrouped.

Reuse ClawMetry's existing dark surfaces, Inter/body typography and semantic text/border variables. A compact Sessions/Traces control sits beside the existing time picker; its opt-in Today/Yesterday choices use local calendar boundaries. One request row leads with its operation and time, with aligned duration/token/cost details. Mobile rows stack those details. No new top-level tab or background poller. Whole-conversation scope and partial results are visible next to dates. Trace trees load bounded headers first, then one selected operation's bounded payload.
