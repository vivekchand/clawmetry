# Local quality review API

ClawMetry exposes a typed quality API for annotation configurations, reviewed feedback, and versioned datasets. The advanced store requires ClawMetry Pro and the existing `eval_suite` entitlement. A missing collector or compatible plugin returns an unavailable response.

The local CLI creates an owner-only setup link with `clawmetry quality`. Its fragment contains a single-use nonce. The browser removes the fragment and exchanges the nonce for an HttpOnly, SameSite Strict session lasting at most 30 minutes. The recorded actor represents the local OS account. A gateway token, ingestion credential, observed agent identity, or loopback connection cannot replace this session.

All quality resources are scoped to installation ownership, node, ownership generation, and exact application identity. Historical sources need an explicit source preview and owner confirmation before binding. Bindings pin the exact stored spans. Anonymous telemetry receives no automatic ownership authority.

HTTP responses contain a `protocol`, `etag`, and operation-specific data. The protocol is `quality-review/1`. Successful representations also return an ETag header. Creates, previews, and commits require an opaque `Idempotency-Key` of at least 16 characters. Edits and confirmed changes use `If-Match`; missing and stale preconditions return 428 and 412. A changed body under a retained request key returns 409. Authorization is checked before replay.

Feedback targets an exact trace, span, explicit conversation, or indexed retrieval document. Document identity includes its captured revision digest. Configuration revisions define valid finite score ranges and labels; zero is valid, booleans and non-finite numbers are rejected. Feedback revisions preserve actor, reason, target digest and configuration revision. Retracted or source-revised feedback does not enter current-revision rollups. `GET /api/quality/feedback/<id>` and the corresponding annotation-configuration route return bounded revision history.

Datasets use stable example IDs and immutable snapshots of exact example revisions and split memberships. Manual examples separate authored reference output from observed output. Capture previews show selected retained fields and privacy omissions. A commit revalidates the actor, source, content policy, dataset revision and preview expiry inside the collector transaction. Import previews validate bounded JSONL or CSV rows before an atomic commit. Imported provenance is untrusted data; the server records new import provenance.

Exports select an explicit dataset version. JSONL preserves canonical JSON values. CSV stores structured values in JSON cells and prefixes formula-leading text with an apostrophe. Exports are paged with signed, version-bound continuations. Removing an example from the current snapshot preserves older snapshots. Permanent erasure requires a separate scope-bound preview and explicit confirmation, immediately fences reads, and remains pending while managed copies or read leases may remain. User downloads cannot be recalled.

Requests and pages are limited to 1 MiB. Imports contain at most 500 rows, input/output fields 64 KiB, explanations 8 KiB, and metadata 16 KiB with at most 256 keys per object. JSON nesting is limited to 20 levels. Lists contain at most 100 rows; datasets have at most 32 named splits. A node retains at most 100 distinct datasets, 10,000 dataset snapshots, 10,000 example revisions and 1,000,000 materialized membership and split references. Capacity includes historical revisions, staged imports, and pending erasure. Source-derived copies cannot extend source or dataset expiry.

Encrypted hosted reads use the separate `quality_review` shape and current `read:content` authorization. Scope IDs do not authorize a read. Responses carry verified expiry and a deadline for cache and browser use. Hosted mutations are unsupported until a separately reviewed mutation transport exists; the interface directs users to local authoring.

## Public acceptance criteria

- AC-PHX-FD-101.1: Quality mutations require a verified local OS-account session, exact ownership scope and `eval_suite`; shared credentials and caller-authored roles grant no mutation authority.
- AC-PHX-FD-101.2: Exact retained source targets and explicitly confirmed span bindings are required for feedback and capture; conversations need explicit provenance and documents need an index and revision digest.
- AC-PHX-FD-101.3: Configuration and feedback revisions preserve finite zero-valued scores, configured labels, provenance and correction history; revised or retracted verdicts are excluded from current rollups.
- AC-PHX-FD-101.4: Dataset snapshots pin stable example revisions and split membership; capture separates observed output from authored references and commits only the confirmed preview.
- AC-PHX-FD-101.5: Import validation is atomic and reports row errors; explicit-version exports preserve JSON values, make CSV cells inert, and use bounded signed continuations.
- AC-PHX-FD-101.6: ETags, scoped durable request receipts and one writer transaction prevent stale updates, duplicate creates and partial revisions across retry, restart and concurrent edits.
- AC-PHX-FD-101.7: Current privacy rules, exact source lineage and retention apply to staged and committed copies; erasure fences every retained version and waits for managed read leases.
- AC-PHX-FD-101.8: Request, nesting, field, row, split and retained-capacity limits fail atomically with useful responses; unavailable content remains explicitly unavailable.
- AC-PHX-FD-101.9: Encrypted quality reads use current trusted content authorization and verified expiry; serialized selectors cannot become read authority and generic read transports cannot invoke mutations.
- AC-PHX-FD-101.10: Served local and hosted interfaces show provenance, confirmation, conflicts and unavailable states safely; operator evidence includes real support failures, persistence and encrypted hosted reads.
