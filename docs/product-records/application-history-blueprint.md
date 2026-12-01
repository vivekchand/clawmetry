# Application history feature blueprint

## Feature Summary

Implement [application-history.md](application-history.md) so an operator can
browse requests by date and follow a conversation across requests. Deliver
connected-node retrieval and durable encrypted retention as separate, explicit
sources within the same Sessions and Traces workspace.

## Component Blueprint Composition

Reuse the daemon-owned DuckDB store, the existing Tracing renderer, authenticated
heartbeat query transport, browser-side key storage and AES-GCM result decryption.
The recent system snapshot remains small; it is not expanded into a warehouse.
The cloud companion owns authenticated opaque archive storage, not plaintext
telemetry. No proprietary instrumentation SDK or automatic message capture is added.

## Feature-Specific Components

```component
name: ApplicationHistoryQuery
container: Customer sync daemon
responsibilities:
	- Validating application, period, filter and cursor arguments
	- Building bounded immutable query-page snapshots from complete scoped traces
	- Grouping explicit conversations independently of legacy bare session rows
	- Reporting coverage, retention and expired-cursor states
```

```component
name: HistoryQueryProtocol
container: Customer daemon, browser
responsibilities:
	- Encrypting request arguments and result envelopes
	- Deriving an opaque stable query fingerprint with a domain-separated MAC
	- Binding responses to node, query identity and protocol version
```

```component
name: ApplicationHistoryView
container: Browser
responsibilities:
	- Rendering Sessions and Traces with shared date controls and timezone labels
	- Opening conversation requests and the existing trace detail renderer
	- Deduplicating active queries and cancelling stale selections
	- Displaying availability and archive coverage without fabricated data
```

```component
name: HistoryArchivePublisher
container: Customer sync daemon
responsibilities:
	- Preparing encrypted immutable trace detail pages and index pages
	- Persisting an outbox and acknowledgement checkpoints on the writer
	- Publishing a new manifest only after every referenced page is durable
	- Retrying idempotently and revising late-updated traces
```

```component
name: HistoryArchiveStore
container: Cloud API, durable object storage
responsibilities:
	- Checking caller ownership and bounded opaque object requests
	- Storing ciphertext, opaque routing identifiers and lifecycle metadata only
	- Enforcing generation preconditions, retention and account deletion
```

`ApplicationHistoryView` requests `ApplicationHistoryQuery` through
`HistoryQueryProtocol` and the existing heartbeat transport. The cloud queues
sealed arguments, not application names, conversation IDs, filters or cursors.
The daemon validates decrypted arguments before accessing DuckDB; encrypted
responses echo the opaque fingerprint and source identity for browser verification.

`HistoryArchivePublisher` writes immutable ciphertext pages to
`HistoryArchiveStore`, then atomically publishes the encrypted manifest that
references them. The browser decrypts manifests and indexes and fetches only the
pages needed for an investigation. Offline access never falls back to the public
PR-trace publication service, which has a different privacy contract.

## System Contracts

### Key Contracts

- A receiver is the local store/connected-node identity, not an arbitrary
  exporter-supplied host attribute. Conversation identity is receiver + exact
  application identity + explicit conversation ID.
- Normalize explicit conversation ID and provenance into additive scalar span
  fields. Resource and span attributes can supply supported standard IDs. Never
  infer provenance from ID spelling or treat the generated trace fallback as a
  conversation. Legacy rows without recoverable provenance remain ungrouped.
- Trace start selects a trace using [since, until). Aggregation includes all its
  scoped spans. Sessions are included when they contain matching requests; list
  totals are period totals, with whole-conversation retrieval explicit.
- Query pages have a declared as-of point and bounded lifetime. Immutable query
  snapshots prevent concurrent inserts and late updates from reshuffling continued
  pages. Cursors bind to receiver, application, range, filters and protocol. An
  expired or evicted query returns a refresh instruction, never page one silently.
- Bound each query snapshot, memory use, detail page and result size. If a query
  exceeds a safety cap, label the cap and ask for a narrower period. No result may
  imply complete coverage after truncation.
- Dates use UTC half-open intervals. Calendar-day presets use the displayed local
  timezone; rolling presets declare their meaning. Test daylight-saving boundaries.
- Missing costs/tokens/content stay unknown. Root and child usage are not added a
  second time from derived session rows.
- The current retention policy governs new upload admissions. Existing admission
  receipts keep their original absolute expiry, including unlimited expiry, until
  explicit retirement/deletion. Retrying never extends an admitted expiry. Explain
  pruned data, key loss,
  unuploaded history and offline nodes separately. Do not recover deleted data by
  implication or change billing/retention policy in this feature.

### Integration Contracts

- Add a versioned history query shape to the query registry, local dispatcher,
  daemon pending-shape/fallback paths and cloud relay together. New cloud requests
  accept only a sealed envelope and a validated opaque fingerprint.
- Reuse existing AES-GCM key normalization and authenticated node ownership.
  Derive the query MAC under a separate protocol domain. Plain routing metadata
  is limited to owner/node, protocol, opaque fingerprint, bytes and lifecycle times.
- The local HTTP view may call the same query method through the daemon JSON proxy.
  HTTP handlers never open a writer or read runtime files.
- Archive data lives in durable private object storage. Objects and indexes remain
  encrypted. Opaque manifests identify immutable detail/index pages; manifest
  replacement uses a logged PostgreSQL expected-revision CAS over an acknowledged
  immutable encrypted root, and never exposes a half-published set.
- Partition archive indexes by encrypted application/date identity; encrypted
  manifests carry time ranges and page references so the browser can page by date
  without downloading every trace. The cloud does not perform plaintext search.
- Archive outbox state is persisted before upload and coverage advances only after
  acknowledgement. Retry identifiers and prepared ciphertext survive restarts.
- Expiry/deletion cover manifests, pages and orphaned generations. Lost keys cannot
  be repaired by the cloud. Key versions and archive format versions are explicit.

## Architecture Decision Records

### ADR-001: Reuse the trace product

Context: the current view already renders span trees, timing and attributes.
Decision: put Sessions and Traces inside that application workspace, reusing trace
inspection rather than exposing native filesystem/process screens.
Consequences: conversation grouping is new; capture, enforcement and evaluations
remain separate capabilities.

### ADR-002: Encrypt requests as well as results

Context: the existing relay encrypts results but keeps arguments in plaintext.
Decision: introduce a sealed history request and an opaque MAC fingerprint for
cache/deduplication; validate and bind at both ends.
Consequences: the cloud can route and cache requests without learning filters.
Older nodes report unsupported history rather than accepting a plaintext fallback.

### ADR-003: Separate durable history from query caching

Context: current query caches expire in hours and require an online node on a miss.
Decision: retain a separate acknowledged encrypted archive with immutable pages and
atomic encrypted manifests. First ship the connected query path with an honest
source label; offline guarantees require the archive milestone and actual proof.
Consequences: storage lifecycle, reconciliation and key-version behavior are part
of the feature, not promises made by a date dropdown.

### ADR-004: Measure before introducing another rollup pipeline

Context: a full span scan on every poll violates the daemon CPU budget.
Decision: profile bounded scoped queries with existing cache/deduplication first;
add a writer-maintained trace index only if those measurements require it. Query
snapshot memory and archive batches stay bounded and expose unfinished coverage.
Consequences: no speculative heavyweight dependency or unbounded background scan.

The prepared index refresh materializes independent selective trace-ID equality
lookups before app/pair filtering and aggregation. A combined IN expression or
OFFSET barrier does not guarantee index access for multi-span traces. Project
only scalar summary inputs, never payload BLOBs. Verify the executing writer
INSERT at fixed affected sets across growing stores and skewed trace sizes.
Reuse counts returned by the existing summary deletion plus incoming-row counts
as conservative planning hints. Group known large trace IDs into one IN branch
so high-fanout traces do not multiply retained-table scans. Unknown/stale sizes
never change membership or complete totals; no separate count query is added.
Retain DuckDB's default selectivity thresholds: a genuinely large affected trace
can use a sequential scan; complete summaries must include all its operations.


### ADR-005: Fence ciphertext writes and publish a logged root

Commit opaque upload admission before provider I/O. Reserve each immutable key
with a fixed content-free marker under generation-zero precondition, persist the
reservation generation, then permit ciphertext only with that nonzero generation.
Revocation blocks further admissions and durably queues generation-conditional
cleanup. A delayed reservation can recreate only the fixed marker. Immutable
ciphertext catalogs publish through a logged PostgreSQL revision CAS after ready
acknowledgement; there is no mutable GCS catalog head. Account claim, rotation and
removal share primary-account lock order and preserve cleanup jobs after erasure.

### ADR-006: Bounded persistent directory pages

A single minute can contain more requests than a small flat manifest can hold.
Use copy-on-write ordered trees for catalog applications, application UTC days,
day UTC minutes, and minute request indexes. Leaves carry at most128entries;
internal pages carry at most64child references and an ordered upper bound.
Insertion/splitting rewrites only the affected path. Empty pages are retired only
after a replacement root is acknowledged. Browser traversal follows relevant
ranges with explicit page/read limits and continuation. Local directory bodies
are already-redacted product data inside DuckDB, while every remote page and
its names, ranges and references remain encrypted.

Capture at most2changed traces on the writer handle under the same lock as its
source ticket. Each trace captures128operation headers and at most512KiBstored
payload with32KiBper field; decode only after releasing the writer lock. Omitted
operations/content are labeled. Exact prepared ciphertext and original expiry
survive retries and checkpoints advance only after matching committed root receipt.

### ADR-007: Stable protocol key normalization

History/archive use explicit legacy-base64-v1 normalization matching established
CPython3.12 permissive base64 semantics. CPython3.14 changed padding behavior, so
interpreter defaults cannot define key identity. Browser and Python use the same
versioned rules and pinned vectors. History results pass canonical base64 of the
normalized key to the existing encryption helper. Existing snapshot encryption
and persisted user keys are unchanged. Archive secret/index limits count Unicode
code points; ciphertext readers copy bounded bytes before asynchronous verification.


### ADR-008: Immutable admission cohorts and chain availability

Apply the current cap atomically only to new object admissions. Previously
admitted ready/reserved pages reconcile at their saved expiry after a downgrade;
an upgrade cannot extend an existing object. Unadmitted prepared pages outside
a new cap are rebuilt locally with new immutable identities; published baseline
references remain unchanged until replacement acknowledgement. Explicit source/
account deletion overrides every cohort, including unlimited-expiry objects.

Offline availability is the earliest expiry of the catalog, directory, index and
detail pages required for that view. An older ninety-day child under a new
seven-day catalog does not promise ninety days of discoverability. The browser
tracks this minimum chain horizon and reports expired/unavailable pages rather
than turning them into an empty healthy result. Physical expiry and discoverable
coverage are distinct facts. No retrospective shortening promise is made.

Cloud Run uses request-based CPU allocation. Immediate background cleanup and the
six-hour TTL thread are opportunistic. A bounded authenticated scheduled HTTP
drain is the independent backstop; its database jobs/conditional deletes tolerate
duplicate invocations and interrupted requests. Verify a real scheduled drain
with the source unavailable before claiming the offline lifecycle complete.


### ADR-009: Renew directory availability without rewriting admitted details

A narrowed cap can make a directory expire before an older admitted child.
While the source is online, bounded lookahead maintenance renews expiring
reachable directory paths, reusing acknowledged trace detail and its original
expiry. It must not fake source changes or silently re-admit old content.
Writer-owned parent edges are committed with directory reference changes so a
selected internal/leaf page can renew only its path to the stable tree root.
The builder then propagates its changed pointer through minute/day/application/
catalog parents. Removed page intents remain gated by replacement acknowledgement.

Renew before expiry using a bounded fraction of the current admission lifetime,
capped at six hours. At most two paths join a preparation batch; ordinary source
work and renewal remain bounded and fair. Root coverage includes captured source
head/cutoff and bootstrap completion. An online renew backlog remains explicit;
an offline source cannot promise renewal beyond the current manifest-chain horizon.
When rewriting an index leaf, remove entries past their own admitted expiry, even
if the separately bounded source-expiry queue has not yet drained.


### ADR-010: Exact boundary selection, immutable readers and saved-only context

Index keys carry a corrected integer millisecond selection prefix, the exact
positive source double in sortable big-endian IEEE754 hex, then UTF-8 trace ID
hex. Integer selection compares candidate divided boundaries against the original
double, matching connected SQL even when multiplication lands just below an
integer. Display time remains rounded as in the connected view. This preserves
half-open period membership, submillisecond ordering and session title selection
across minute/day rollover. Encoded keys admit the full 256-codepoint trace ID
contract; page-byte budgets still apply.

Readers enforce independent ciphertext, decoded-byte, summary-byte, row, page,
depth and time budgets. The shortest verified catalog/directory/index/detail
expiry limits the response and its cached pages. Recheck that lease after every
final asynchronous step, including cursor MAC generation. Cursor identity binds
a unique immutable snapshot, query fingerprint and exact acknowledged head; an
expired cursor cannot attach to a replacement snapshot under the same head.
Captured source progress, conversation preparation and timestamp omissions remain
separate coverage facts. Sticky omission coverage is read before catalog splits;
conversation preparation completion publishes even without a new trace.

The private saved-history workspace authorizes the retained scope directly and
uses the shared tracing renderer without inventing a live node or health snapshot.
Its bootstrap decrypts the application catalog, chooses one application and owns
one initial tracing load. Runtime identity maps and span caches tolerate arbitrary
Unicode/prototype-looking IDs. All trace text remains inert in HTML attributes and
event arguments. Downloads and selected-operation payloads share the same exact
machine/account/key context and cancellation checks.

A deliberate fleet action loads saved-scope metadata once. Raw-token fleet views
handoff the chosen credential through a bounded same-origin POST body, with no
credential URL or cookie-account replacement. Archive page API access remains GET
only and fresh ACLs govern each object fetch. A repeatable candidate acceptance
check uses an owned unbilled account and a real classifier/OTLP receiver, then
closes the actual source before browser reads. Customer keys stay on their machine.


### ADR-011: Fresh authorized resume preserves the source journal

Authentication-key rotation can stop uploads without changing the encryption key
or remote archive epoch. Resume requires a new explicit setup intent and a fresh
authorized active-scope receipt. The acknowledged head must match the local
baseline or the exact fully uploaded pending publication. Direct binding calls,
stale intents, revoked remote scopes and conflicting heads cannot resume it.
An explicit replacement remains a separate destructive restart action.

Once an installation explicitly enables history, retain the coalesced local
identity journal while uploads are paused or revoked, including across process
restarts. Updates and disappearing identities stay transactional with source
changes. This prevents a resumed baseline from overlooking updates or deletions
during the upload gap. Never-configured installations do no journal maintenance.
This local bookkeeping neither grants upload consent nor creates network traffic;
every send still checks current intent, account, node, key and destination.


### ADR-012: Shared archive admission safety limits

Before activating provider writes, bound both retained ciphertext bytes/objects
and newly admitted UTC-day bytes/objects across the canonical publishing account,
its linked credentials, nodes and epochs. Serialize first admissions under a
canonical-account advisory lock. Use indexed authoritative opaque target metadata, with
explicit object ceilings and a measured query cost, rather than a second mutable
accounting ledger. Pending/reserved/retiring and expired-but-unremoved targets
still occupy capacity. Exact ciphertext retries charge nothing again. Retained
capacity releases only when generation-fenced deletion has committed; daily
admissions remain charged after deletion. The deployment sets technical safety
limits independently of billing. A capacity response pauses new uploads without
revoking consent, replacing an epoch, deleting the baseline or blocking reads and
cleanup. The durable local outbox remains available for a later retry.


A scope carries opaque charge attribution independent of its live credential row.
Verified claims transfer that attribution in the existing claim transaction, so
erasing a linked source credential cannot reset the surviving account allowance
while provider removal is pending. This UUID grants no access and preserves no
erased credential hash. Initial owned legacy scopes are migrated before admission;
missing or stale attribution cannot be used to bypass a shared allowance.
