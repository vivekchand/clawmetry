# Custom application accounting and Costs blueprint

## Feature Summary

Implement [application-costs.md](application-costs.md) as one connected
investigation: exact application identity, canonical model-operation evidence,
and reconciled local/hosted Costs. Preserve the completed history and native
filesystem ingestion paths.

## Component Blueprint Composition

Reuse the [OTel ingest composition](../blueprints/otel-sdk-and-ingest.md) and
[history composition](application-history-blueprint.md). The existing receiver,
daemon-owned LocalStore, strict durable acknowledgements, prepared history index,
sealed history query, shared date picker and browser key normalization remain the
transport and persistence foundations. Hosted Local Agent Observability remains
unavailable through Factory MCP; the available local mirrors are authoritative
for this execution and the checklist records that limitation.

## Feature-Specific Components

```component
name: CustomOperationParser
container: Customer receiver
responsibilities:
	- Capturing bounded typed evidence before flattening and minimization
	- Classifying each span once using structural compatibility profiles
	- Deriving exact application, storage span and parent identities
	- Producing validated model usage and reported-money field states
```

```component
name: CustomCostEstimator
container: Customer receiver
responsibilities:
	- Resolving an explicitly supported model, provider and rate basis
	- Normalizing inclusive cache semantics before existing pricing arithmetic
	- Retaining estimate provenance and withholding unsupported dimensions
```

```component
name: ApplicationAccountingStore
container: Customer sync daemon
responsibilities:
	- Validating the bounded companion through the existing batch proxy
	- Committing registry, facts, old/new rollups and revisions with spans
	- Confirming accounting contract acknowledgement only after commit
```

```component
name: ApplicationCostsQuery
container: Customer sync daemon
responsibilities:
	- Querying prepared scalar accounting by exact app and operation-time period
	- Producing reconciled totals, daily/model rows and immutable call pages
	- Declaring coverage, limits, revision, missing evidence and overlap
```

```component
name: ApplicationCostsView
container: Browser
responsibilities:
	- Rendering the existing Costs workspace for the selected custom application
	- Reusing date controls and sealed connected query transport
	- Showing usage, model evidence, money basis and call drill-down together
	- Cancelling stale selections and avoiding off-screen polling
```

`#CustomOperationParser` passes a strict `_cm_custom_operation_v1` companion to
`#ApplicationAccountingStore` through the existing batch proxy in `clawmetry/local_store.py`. `#CustomCostEstimator` supplies a separately versioned estimate; it does not
replace producer USD. The companion contains no prompt, output, authorization
header or arbitrary resource payload.

`#ApplicationCostsView` calls `#ApplicationCostsQuery` using additional strictly
validated views of the existing application-history protocol. The sealed MAC
already binds every normalized argument, including view and model filters. The
cloud continues to queue opaque requests and cannot compute model usage.

## System Contracts

### Identity and compatibility

- A new custom application uses `app_` plus a full SHA256 over versioned,
  length-framed UTF-8 effective service.name and service.namespace. Newly captured
  missing/empty namespace are equivalent. Case, punctuation and Unicode are not
  slug-normalized. Legacy groups remain independently addressable.
- Preserve bounded original/effective routing evidence. A routing override does
  not establish a native source. Profiles gain optional pure `span_matcher` and
  `span_matcher_version` fields; one classification result drives all span,
  session, tool, wait and accounting decisions. Matcher ambiguity or exception
  is unsupported compatibility, never a guess at native authority.
  A profile may omit its service-name filter when an original instrumentation
  scope plus structural attributes establish a supported configurable exporter.
  Routing metadata never supplies that scope or structural evidence.
  The free OpenClaw profile lives in `clawmetry/otel_openclaw.py`. Its official
  exporter uses original scope `openclaw`, configurable service names and no
  mandatory scope/service version. Session attributes are optional. Match the
  pinned recorder names and required typed shape rather than invent these fields.
- Pro constructs new optional fields only when the installed dataclass supports
  them. A credible Claude source matcher preserves the existing no-scope fixture:
  original service/version, native operation name, matching span.type and
  session.id. No scope or token requirement is invented. New OSS with an old
  service-only profile reports unsupported accounting compatibility.
- Stable producer domain is `custom-otlp-trace-v1`. Scope/version/schema URLs are
  provenance, not identity. Span and parent storage IDs frame application plus
  original wire trace/span IDs. Keep the original trace ID on storage rows.
  Trace list deduplication uses (application, trace), and detail reads require
  exact app scope or refuse ambiguous app-less lookup. Late/unobserved parents
  retain their deterministic edge and a visible boundary.
- Explicit-conversation and generated trace-fallback compatibility session IDs
  have different kind tags. A wire conversation ID cannot collide with fallback.

### Evidence and pricing

- Identify duplicate JSON object members before ordinary dictionary decoding
  loses them. Reject ambiguous structural input or retain typed invalid evidence;
  never select an arbitrary numeric/identity alias silently. Distinct repeated
  KeyValue attributes are validated separately. Preserve raw timestamp and scope
  schema provenance in the JSON shim without changing native numeric coercion.
- Qualifying v1 profiles are declared GenAI chat, generate_content,
  text_completion and input-only embeddings, plus declared OpenInference LLM.
  Model presence, tool, agent and workflow names are insufficient. Numeric usage
  and producer money come from span attributes; resource metadata is a bounded
  fallback only for declared identity/model/provider fields.
- Field cells retain state, source key, parser profile/version and exact accepted
  scalar representation. Counts have nonnegative int64 semantics; canonical
  start_ns has uint64 semantics and persists as HUGEINT. Compatibility INTEGER
  overflow yields a null mirror with a reason, never rejected canonical facts.
  Integer ProtoJSON exponent and zero-fraction forms are parsed exactly before
  range checks; fractional values, bool and nonfinite numbers are invalid.
- Input includes cache; output includes reasoning. Preserve reported total and
  separately derived total. Unsupported or conflicting cache conventions prevent
  a price estimate rather than being repaired by summing or choosing a maximum.
- Reported USD and estimate remain separate. Selected estimated totals include
  only operations without reported USD. Money is a reported amount or a published
  rate estimate, not allocated actual spend. Missing zero-cost evidence remains
  missing. Every priced operation records immutable catalog hash, basis date,
  selected model/provider, arithmetic version and assumptions.
- Reuse existing public provider arithmetic and optional pricing hooks only
  after a strict eligibility adapter validates all required dimensions. Normalize
  inclusive Anthropic input to uncached input for the legacy helper; OpenAI input
  remains inclusive. Unknown defaults, exceptions, unsupported pricing tiers,
  cache TTL, modalities and hosting withhold estimates. No provider/rate network
  calls occur during ingest. Current primary provider facts must be pinned for
  every catalog profile claimed, rather than assuming old context premiums.
- Distinct framework/provider spans are retained. Promised instrumenter recipes
  must verify suppression in sync/async/stream captures. No fuzzy deduplication
  or global provider-response-ID collapsing is introduced. Totals describe
  supported recorded operations and explicitly disclose unresolved overlap.

### Writer and query contracts

- The existing writer transaction owns span, registry, canonical fact, old/new
  aggregate and revision updates. Old contributions are removed even when an
  inference is corrected to a wrapper or its time/app metadata changes.
- Canonical digest point reads are bounded by the incoming batch. Fact-only
  corrections bypass a legacy span-hash no-op. No additional full-store hash map,
  raw payload scan, writer connection or request-side runtime file read is added.
- Companion validation and redaction use a structural allowlist, not a generic
  redaction bypass. Rollback and single-row fallback retain no orphan facts.
  Old daemon responses cannot acknowledge the new accounting contract.
- Rescrub, span deletion and retention pruning must also sanitize/remove canonical
  descriptive fields and reconcile old/new contributions in the writer boundary.
  Invalidate affected cached queries after commit. Never retain sensitive model
  or resource evidence in a companion simply because it passed a shape allowlist.
- Store scalar facts and prepared app/time/model aggregates with explicit known
  counts, invalid/missing counts, reported/estimated money, overlap and coverage.
  Exact nanoseconds determine membership; UI millisecond bounds multiply by one
  million using integer arithmetic. Daily buckets are explicitly labeled UTC.
  Carry exact conversation identity, nullable duration/status and their known
  counts through facts, projections and filters. Missing status is not success.
- A Costs period selects operation start time. A trace history period selects
  whole traces by trace start; explain this distinction. Custom trace/session
  financial summaries use canonical facts or withhold competing totals.
- Add `costs` and `cost_operations` views to strict application-history argument
  validation and existing local query dispatch. Model/provider filters become
  canonical bound arguments. Reuse sealed requests, node binding, immutable
  bounded pagination and active-consumer cancellation. Old nodes reject unknown
  views visibly. History views and their existing argument normalization remain
  unchanged. Do not introduce a second plaintext query queue.
- Capture Costs totals, daily/model projections and bounded scalar operation
  headers under one consistent writer read boundary and revision. The first
  Costs response issues an opaque authenticated snapshot token; cost_operations
  may only continue that snapshot with matching application/period/filters.
  A missing/expired token requires refresh, never a new independent projection.
  Stable basis identity excludes the view/cursor but includes exact model,
  provider and conversation filters. Sealed transport still binds every complete
  request. A separate link to current trace payload states that it may be newer;
  immutable accounting detail remains attached to its original Costs snapshot.
- Cloud `routes/application_history_bridge.js` must dispatch Costs as connected
  queries for all ranges, including Yesterday and Last 7 days. Bypass archive-first
  and archive-on-error fallback entirely; saved-only views return unavailable.
  Permit only the active Costs consumer, retain refcount/cancellation, and include
  all Costs filters/snapshot tokens when canonicalizing URL arguments before
  sealing. Never relax the existing fresh node/account/team authorization.
- Saved archives support their existing trace/session views only. Reject Costs
  explicitly there until accounting archives exist. A capped trace detail blob
  cannot reconstruct complete all-model accounting.
- Expose Costs for custom applications only when the complete local and hosted
  path is present. Retain one application dropdown and the existing runtime
  selector rules. Native filesystem/log accounting and LiteLLM's ledger remain
  unchanged; custom spans still provide no process control authority.

## Architecture Decision Records

### ADR-001: Exact identities before financial totals

Context: display slugs and globally keyed wire span IDs permit collisions.
Decision: reserve exact hashed custom app IDs and scope storage/parent IDs while
preserving wire trace IDs and independently addressable legacy groups.
Consequences: new and earlier recordings may appear separately; explicit labels
are preferable to manufacturing missing namespace evidence during migration.

### ADR-002: Canonical facts in the existing span transaction

Context: deriving costs from raw, session and parent aggregates produces competing
figures and ignores metadata-only revisions.
Decision: commit typed facts and prepared contributions with the existing writer
and acknowledge the accounting contract after commit.
Consequences: the parser, redaction, dedup and fallback paths require coordinated
tests; no new writer, event-store mirror or arbitrary history snapshot is added.

### ADR-003: Extend the existing sealed investigation transport

Context: Costs uses the same node/application/date investigation and privacy
boundary as history. Its normalized view argument is already MAC-bound.
Decision: add strict Costs views to that protocol and reuse ownership, encrypted
queueing, result binding and cancellation. Keep accounting storage/query logic in
its own modules. Explicitly refuse Costs through the saved-archive reader.
Consequences: no extra relay or key normalization implementation is needed;
backward nodes report unsupported views, and existing history vectors must pass.

### ADR-004: Evidence before automatic savings claims

Context: cheaper token rates do not establish equal application quality.
Decision: this stage supplies recorded model/cost evidence and experiment entry
points only when an actual evaluation/comparison path is delivered separately.
Consequences: no invented savings, provider invoice claims or model substitution
is shipped from telemetry alone.
