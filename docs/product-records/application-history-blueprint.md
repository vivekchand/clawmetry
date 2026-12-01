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
- The current retention policy is authoritative. Explain pruned data, key loss,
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
  replacement uses a generation precondition and never exposes a half-published set.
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
