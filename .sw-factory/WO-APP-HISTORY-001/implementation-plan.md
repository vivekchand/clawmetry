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

## Archive storage implementation detail

The archive companion uses a dedicated private GCS bucket in the existing Cloud
Run region. `requests` and a cached metadata-server OAuth access token provide the
JSON API adapter; no new runtime dependency or static credential. Immutable PUT
first reserves a fixed content-free marker using `ifGenerationMatch=0`; every
ciphertext write uses its durably acknowledged nonzero generation. Generations stay strings. A create conflict is idempotent only
when stored ciphertext hash and length match. Provider errors return typed bounded
failures without logging response bodies or tokens.

Each object is bounded and stores opaque owner/node/epoch/object routing plus
lifecycle expiry. Content, application identity, dates, conversation IDs and index
contents remain encrypted. Metadata reads validate size/expiry before downloading
a generation-pinned object. No presigned/direct uploads bypass cloud ownership.

Ordinary logged PostgreSQL archive-scope rows fence mutations and revocation:
admission and ready phases revalidate the scope under its row lock; provider I/O
happens between committed phases. Deletion takes that scope lock,
revokes the epoch and records an independent durable cleanup job before removing
account/node rows. Cleanup jobs/tombstones survive generic account purge. A dedicated
bucket has public access prevention and uniform access; soft delete/versioning and
object lifecycle behavior must be explicitly tested before any live guarantee.

Publication is child pages first, encrypted head CAS last. Exact prepared ciphertext
and acknowledgements are persisted in the daemon-owned outbox. Discovery uses a
fixed catalog/application/UTC-day index layout, with bounded immutable continuation
pages and trace details. A writer-owned dirty trace sequence covers corrections,
clock changes, deletions/moves and old/new date partitions. Published reference state
is retained locally so index compaction can reuse acknowledged details without
rereading payloads or extending expiry. Publication checkpoints advance only after
verified head acknowledgement. Network work never holds a DuckDB transaction.

### Interrupted-upload deletion fence

A provider timeout is ambiguous and a grace period is not proof of cancellation.
Before network activity, commit each opaque admitted target in logged metadata.
Reserve its key using only a fixed content-free marker with generation precondition
zero. Persist the acknowledged reservation generation in a separate committed phase.
Reacquire/revalidate the scope lock before sending any ciphertext; every ciphertext
write, including initial heads, requires a nonzero generation precondition.

Revocation blocks further admissions/retries. Cleanup deletes the current generation
of every admitted target and retries generation conflicts. Deleting a generation
permanently invalidates all older admitted ciphertext CAS writes. A delayed zero-
precondition request can create only a content-free reservation under a new generation,
which cannot satisfy a stale ciphertext precondition. Report ciphertext removal and
marker cleanup separately; a single empty listing is not proof of future absence.

This design follows Google's unique-generation and conditional-write contracts:
https://docs.cloud.google.com/storage/docs/request-preconditions and
https://docs.cloud.google.com/storage/docs/metadata. Provider checksum validation is
transport integrity, distinct from authenticated archive encryption:
https://docs.cloud.google.com/storage/docs/data-validation.

### Durable catalog pointer refinement

Use immutable ciphertext objects for catalogs as well as child pages. The logged
scope row owns an opaque root object ID and monotonic publication revision.
Publishing checks that the referenced object is acknowledged ready, then performs
an expected-revision update under the same scope lock. This replaces a mutable
GCS head with PostgreSQL CAS; no plaintext index is introduced. An ambiguous
publication response can be reconciled against the exact opaque root ID/revision.
Provider generation fencing still applies to every ciphertext object.

### Publisher journal and bounded object preparation

Reuse the activity/security worker patterns, not `sync_dlq`: the latter retains
plaintext payloads, re-encrypts on retry and eventually drops failures. Archive
objects retain exact ciphertext and original expiry until acknowledgement.

A transactional counter plus store epoch records changed app/trace identities
inside `_refresh_history_traces_locked`. Coalesce to the latest revision per
identity; explicit disappearing identities remain tombstones. Bounded bootstrap
walks the prepared trace index by application/start/trace and never uses a wall
clock as the source checkpoint. One explicit publishing binding is resumed; a
revoked binding never auto-enables a new epoch.

Immutable discovery partitions are catalog -> application -> UTC day -> UTC
minute -> bounded chronological index pages -> bounded trace objects. Rebuilding
only affected minutes avoids repeatedly rewriting a high-cardinality day. Page
size, payload totals and trace operation counts remain bounded and coverage says
when content was omitted. A local published-reference table permits later index
rebuilds without extending object expiry or rereading old trace payloads.

Commit each prepared publication's exact ciphertext, object hashes, expiry,
source cutoff and proposed reference/directory changes together. Upload children
before the root; validate every ready receipt. Only a matching committed remote
root revision permits the local reference/checkpoint transaction. A newer source
revision remains pending after an older publication acknowledges. Privacy
rewrites and superseded objects require durable retirement after replacement
publication; old ciphertext must not remain fetchable merely because its hash is
known. Every network operation honors the existing cloud/content egress gates.


Bounded directory trees refine the initial flat minute plan (ADR-006). Each page
has128leaf records or64ordered child references; changed paths split as needed.
This prevents a high-volume minute from making every subsequent publication
unpublishable. Protocol normalization is frozen across Python3.12/3.14 (ADR-007).


Retention follows ADR-008admission cohorts. Move current-cap enforcement inside
the authenticated new-admission transaction, after existing-target lookup. Rebuild
only unadmitted incompatible prepared graphs, keeping published reference baseline.
Expose current admission cap in scope metadata. Browser accumulates minimum
expiry across every opened directory/detail path. Reuse existing internal cron
authentication for one scheduled bounded cleanup drain; background kicks and the
existing six-hour thread are opportunistic because Cloud Run request-based CPU
does not guarantee background progress.


ADR-009fixes the reviewed cohort-discoverability issue: persist local parent
edges atomically with acknowledged directory changes, select two expiring paths
under the capture boundary, renew only those paths and ancestors, reuse immutable
detail receipts, and prune expired index entries. Trigger preparation on due
renewal even with no source changes. Add source head/cutoff coverage and actual
90-to7day clock-advance tests. No server plaintext graph or date index is added.


### Saved-view and delivery verification increment

- Reuse the existing tracer, OTLP mapper, writer and tree renderer in a separate
  private read-only saved-history page. Do not fabricate a live-node row or empty
  health snapshot for a TTL-removed source. App discovery decrypts the catalog.
- Preserve raw-token and cookie/session fleet flows with a same-origin POST body
  credential handoff; chosen actor and fresh view ACL must agree. Keep credentials
  out of navigation/referrer URLs and never replace another cookie account.
- Enforce exact floating timestamp membership/order, full Unicode ID bounds,
  decoded/result budgets, unique immutable cursors and final async lease checks.
  Carry omission/conversation preparation coverage honestly across root splits.
- Runtime setup has writer-owned intent CAS before network, per-send intent and
  source/account/key/endpoint checks, resumable local pause, explicit restart and
  strict status errors. Old workers cannot overwrite a newer setup status.
- Verify archive bytes/generation deletion on the actual private regional provider.
  Extend the existing owned candidate-account browser gate with an actual local
  classifier export and publication, source exit, saved sessions/requests/detail,
  responsive screenshots, no source subscription and raw-token fleet handoff.
  Use the published pinned wheel; transfer no customer key to CI.


ADR-011 adds explicit fresh-receipt resume after authentication-key rotation,
preserving the acknowledged head and exact pending graph. After first opt-in,
continue local coalesced identity journaling during revoked upload intervals so
updates and deletions cannot be skipped on resume. Never-configured installs
remain free of archive journaling. Regression checks cover warm and reinitialized
process caches, changed payloads, deleted traces, and conflicting remote receipts.


ADR-012 adds plan-neutral account-wide archive admission safety limits before
writes are activated. Reuse authoritative opaque target size/stage/admitted_at
metadata rather than introduce a second counter ledger. Serialize new admissions
under a canonical-account advisory lock across nodes and linked credentials. Indexed,
bounded retained and UTC-day sums/counts include pending and unconfirmed removals;
exact retries bypass new-admission checks. Confirmed removal automatically releases
retained capacity; daily intake is not refunded. Measure the bounded query at the
configured object ceiling before accepting the source cost. Capacity429preserves
local outbox, baseline, consent, reads and cleanup. No commercial-tier changes.


## Candidate acceptance follow-up, 2026-12-01

Public953 is published and private2833merged8f79589b. Deployment46697152879
held traffic after the final owned-account browser test timed out. Its retained
screens show the actual SDK source exited and saved request/session/output reads
worked; fleet/token handoff remains unaccepted. Reproduce the exact candidate
flow with a fresh unbilled account, preserve credential secrecy and mandatory
cleanup, then fix the cause without weakening assertions.

Visual review additionally found a version badge showingundefined, a live-sync
CTA and unrelated physical-AI announcement on the saved-only page, plus cookie
consent covering screenshots. Keep existing dark palette (#09090B canvas,
#F1F5F9 text, #9CA3AF muted, #E5443A actions, #282B33 borders) and inheritedInter
typography. Remove unrelated live controls/promotion from this read-only context
and keep the existing trace renderer. The owned acceptance test should explicitly
reject optional cookies through its real button before inspection. Recheck desktop
and390px screenshots, saved-fleet handoff, zero browser errors and GET-only archive
reads. Preserve scopes/keys/ACLs and source-offline assertions. Private follow-up
uses branchfix/application-history-saved-workspace in the existing isolatedWT.
Ship its own green PR/candidate gate; do not activate Scheduler or production
archive uploads until promotion succeeds. Live artifact/evidence remain pending.


## Installed publisher startup follow-up

Cloud follow-up2837 merged, deployment46706928340 passed every gate and promoted
revision04172-juq. Actual production browser requests/session/output and fleet
handoff passed with zero console errors. The real Scheduler worker removed an
expired owned ciphertext whose independent lifecycle clock was deferred; its
completed attempt returnedHTTP200 and provider metadata returned404.

Installed953 explicit enable succeeded but status never advances. Investigation
found startup warms `_startup_store` before `local_server.start()` marks writer
ownership. A stale discovery file from the previous process makes get_store
return `_ProxyStore`; local server then opens the real writer, but background
archive work keeps the earlier proxy. Its private writer methods are intentionally
not RPC-allowlisted. Do not expand that allowlist or open another writer.

Mark this daemon as writer owner immediately before its writer warm-up, inside
the already-held daemon PID lock. Test the actual startup blocks against a
throwaway DuckDB and simulated previous-process discovery: the warm-up object,
local-query writer and archive worker must be the same real LocalStore. Add an
ordering guard that ownership is not acquired before the daemon PID lock.
Prove old source fails and fixed source passes. Re-review, green feature PR,
separate release and exact wheel inspection, cloud pin/promotion, installed
restart and acknowledged actual application archive are still required.
No additional content, credentials, capabilities or archive consent are added.


## Final saved-workspace scope check

Inspected production screenshots reveal the inherited bottom-right runtime chip
still shows a green indicator and a menu with native/all-runtime choices. A saved
archive has no live health verdict. Hide #cm-runtime-chip and its menu only under
cm-archive-only; retain the existing header application selector and all normal
live dashboards. Keep the existing dark palette, Inter type and spacing. Add
both selectors to the actual source-offline browser gate, prove the old style
leaves the dynamically inserted chip visible in Chromium, then verify the scoped
style hides it without hiding the application selector. Ship this narrow private
view correction with the inspected writer-release wheel pin, not a new public
frontend release. Recheck actual candidate/production desktop and mobile images.


## Final writer maintenance performance correction

Published954 functional delivery is verified on production revision04174-mel,
deploy46723741819, including actual source-offline desktop/mobile/fleet browser
reads with zero errors and matching served assets. A larger published-wheel
benchmark invalidates the earlier assumption that OFFSET0 plus64trace-ID chunks
forces ART lookup: actual aggregate refresh scans the entire million-row span
table even for one affected trace. Independent review requests changes for
AC004.1/ADR004. Keep this work order open.

Before changing code, measure candidate physically separated indexed extraction
and aggregation on the same writer connection/transaction. Do not fetch payload
BLOBs or cap a trace and silently lose completeness. Preserve exact app/trace
pairs, old/new identity replacement, null usage, and archive journal atomicity.
Choose the smallest query shape whose actual plan/cardinality avoids unrelated
rows across growing tables and realistic multi-span/skewed traces. No global
optimizer settings or new writer handles. Add an executing regression which
fails on the shipped aggregate; profile the real INSERT path and compare bounded
affected sets at growing retained sizes. Require independent source and profile
review, green feature CI, separate release, exact wheel inspection, cloud roll
and real installed/production proof before acceptance.

Heavy-batch adaptation, if the interleaved profile requires it: reuse the existing
summary DELETE with RETURNING agent_type,trace_id,span_count. This adds no count
query or prepared-index scan. Combine large known trace IDs into one materialized
IN branch; retain selective equality branches for small traces. Include incoming
row counts for first large batches, deduplicate trace IDs across app pairs, and
never use this performance hint to exclude operations. Unknown/stale sizes must
retain complete results. Cover first ingestion, corrections/moves, mixed apps and
multiple high-fanout traces with the executing physical-INSERT regression.


## Delivered correction and final verification

The implemented writer reuses DELETE RETURNING span counts and incoming row
counts as conservative hints. Small trace IDs use independent materialized
equality arms; known large traces share one materialized IN arm. All data values
are bound and only scalar aggregate columns are extracted. Old/new app and trace
pairs, null usage, late updates and archive journal atomicity remain intact.
No new count query, writer handle, optimizer configuration or payload scan was
introduced. Unknown or stale hints preserve complete totals.

Published 955 contains the independently reviewed source. Required feature and
separate release CI passed, the actual wheel and attestation were inspected,
installed new writes and retained/new encrypted archives passed, cloud 2842
merged and deploy 46744456630 promoted after all gates. Actual production browser
proof passed on revision clawmetry-cloud-04180-zik with two classifier requests,
one session, four operations and source-offline reads. All six candidate and
production desktop/mobile/handoff images were inspected. No additional product
code is introduced by this execution-record closeout.
