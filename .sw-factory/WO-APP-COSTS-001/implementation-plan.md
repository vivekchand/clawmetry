# Implementation plan: WO-APP-COSTS-001

## Summary

Implement exact custom identities and canonical recorded model-operation facts,
then expose a reconciled connected Costs investigation. Reuse the existing OTLP
receiver, daemon span transaction, pricing arithmetic, sealed history transport,
date picker and Costs navigation. No billing activation is part of this stage.

## Code reuse and package structure

- `clawmetry/custom_operations.py`: pure bounded evidence capture, exact identity
  framing, canonical cells and companion validation. No storage or network I/O.
- `clawmetry/custom_pricing.py`: strict eligibility around existing provider rates
  and optional pricing hooks; immutable catalog/basis metadata and assumptions.
- `clawmetry/otel_profiles.py`: optional structural matcher/version and a single
  classification result, preserving old constructor compatibility.
- `dashboard.py`: capture original resources and scope before routing, classify
  once before dedup/tiles, pass the same result to row/tool/wait/session paths and
  attach the validated companion before content minimization loses evidence.
- `clawmetry/otlp_json.py`: duplicate-member awareness, raw timestamp/type evidence
  and scope/schema provenance; retain existing permissive native projections.
- `clawmetry/application_accounting.py` with LocalStore integration: additive
  tables, bounded digest point reads, transactional facts/aggregates/revisions.
  Existing `ingest_spans_batch` and proxy JSON forwarding carry the companion.
- `clawmetry/application_costs.py`: bounded scalar query and immutable call pages.
  Extend existing history argument validation/dispatch for Costs views, preserving
  history-only argument normalization and key handling.
- `routes/tracing.py` and history summaries: exact app/trace detail/list scope,
  missing-parent boundaries and canonical financial evidence or withheld totals.
- `clawmetry/static/js/application-costs.js`, live Costs template, app.js/CSS:
  custom Costs panel using shared date picker and existing history query endpoint.
  Native Costs and the saved trace-only workspace retain explicit boundaries.
- Cloud `routes/application_history_bridge.js`: connected-only Costs dispatch,
  Costs active-consumer guard and complete view-aware filter/token parsing.
  Preserve the history archive-first path for existing history views only.
- Companion Pro change: structural Claude span matcher in its existing OTel
  profile, feature-detecting optional fields on older OSS. No native disk adapter
  changes. Cloud uses the paired wheels and its existing opaque query relay.
- Update the relevant recipes/guides and OTel blueprint identity contract rather
  than create another ingest endpoint reference.

## Components and flow

1. JSON/protobuf decoder preserves typed values and timestamps. The parser sees
   original and effective resource metadata plus scope/schema and one span. A
   structural profile matcher can select native compatibility; service/header
   names cannot do so alone. LiteLLM retains its separate bypass.
2. Valid custom resources derive `app_<fullSHA256>` from exact framed name and
   namespace. Scope/version is provenance. Storage span/parent IDs include app,
   wire trace and wire span; wire IDs remain inspectable. Compatibility sessions
   frame explicit versus trace-fallback kinds separately.
3. A supported inference gets canonical nonnegative int64 token cells, exact
   uint64 start_ns, model/provider evidence and separate producer USD. Missing or
   invalid evidence is retained with state/reason. Wrappers and tool/agent spans
   do not qualify merely because they carry a model or copied totals.
4. The estimator validates model, provider, pricing dimensions and cache semantics
   before existing arithmetic. Explicit unsupported fields withhold the estimate.
   Any permitted missing-dimension assumption is stored and shown visibly; it is
   not a measured zero. Catalog hash/date and selection basis are immutable.
5. `ingest_spans_batch` validates/sanitizes the structural companion. Canonical
   digest reads cover only incoming IDs, and fact-only changes bypass raw hash
   no-ops. The existing span transaction removes old contributions, inserts new
   facts, refreshes affected scalar aggregates/revisions and journals history.
   Batch rollback and single-row retry use the same path. A contract commit
   marker is returned only after success, including valid no-op replay.
   Rescrub/delete/prune paths sanitize/remove canonical facts and old/new
   contributions and invalidate affected caches after commit. Descriptive fields
   follow redaction policy; a structural allowlist is not a blanket exemption.
6. Costs uses exact operation-time membership. Existing UI millisecond bounds
   become nanoseconds by integer multiplication, not float conversions. Queries
   read scalar prepared data, with explicit caps, revision and coverage start.
   Include exact conversation filtering, nullable duration/reported-error fields
   and known measurement counts. Missing status/timing never becomes success/zero.
   Counts are decimal strings where JavaScript precision would be unsafe.
7. Extend history `view` validation with `costs`/`cost_operations` and canonical
   model/provider filters. Their bound arguments reuse existing encrypted queue,
   node/query binding, cache and consumer cancellation. Extend the cloud bridge
   URL parser for exact model/provider/conversation filters and snapshot tokens.
   Costs always uses connected relay/cache, never archive-first or archive-on-error,
   and the active-consumer guard accepts only the Costs screen for Costs queries.
   Saved-only views explicitly refuse accounting. Old nodes return unavailable.
   Capture totals/daily/model rows and bounded scalar operation headers together
   under one writer read boundary. Issue one authenticated immutable snapshot
   token bound to the common app/period/filter basis and revision. Operation
   pages must reuse it; expiry requires refresh rather than recomputing one view.
   A link to current trace payload explicitly distinguishes newer trace detail
   from the snapshot's immutable canonical accounting evidence.
8. The existing custom app dropdown can open Costs only with the full connected
   path. Render recorded calls, usage/cache coverage, reported USD, estimates for
   other calls, unpriced counts, UTC daily buckets, models and trace links. State
   operation-time selection versus whole-trace history selection clearly.

## Steps

1. Freeze identity, typed cells, supported profiles and companion bounds in pure
   parser tests. Add exact framing and scalar validation before integration.
2. Add profile matching and JSON evidence preservation. Pair the Pro constructor
   compatibility and unchanged genuine no-scope fixture. Wire classification once.
3. Add canonical schema and transactional writer path, redaction allowlist,
   digest corrections, rollback/fallback and acknowledged contract tests.
4. Add strict per-operation pricing and coverage metadata, including explicit
   assumptions and unavailable outcomes. Verify primary provider rates/profiles.
5. Add bounded Costs query/views and exact trace/session financial reconciliation.
   Profile actual insertion and query plans on million-row fixtures with default
   DuckDB caps; preserve the released selective/heavy history correction.
6. Add complete local/hosted UI, archive refusal, date/model filters, responsive
   drill-down and active-view cancellation. Review with frontend-design skill.
7. Verify real newly instrumented model calls locally/hosted, replay/restart and
   old-period coverage. Run independent full source and acceptance reviews.
8. Feature PR and full CI, separate release, actual wheel/attestation inspection,
   paired Pro artifact and cloud promotion, actual production encrypted/browser
   acceptance. Update all execution records and retain broader remaining scope.

## Testing

- Pure vectors: `tests/test_custom_operations.py` and
  `tests/test_custom_application_identity.py`; exact Unicode/name/namespace,
  duplicates, typed alias conflicts, valid ProtoJSON exponent forms, zero,
  int64/uint64 boundaries, source profiles, unsupported/native lookalikes, reused
  wire IDs and explicit-versus-fallback sessions. No network or user config.
- Existing regressions: `tests/test_otlp_runtime_profiles.py`,
  `tests/test_otlp_json_no_protobuf.py`, `tests/test_otlp_traces_cost.py`,
  `tests/test_otlp_durable_ack.py`, redaction/Guard/session tests and private
  `tests/test_otel_profile_claude_code.py`. Real compatibility listener tests
  already prove4318; preserve it and verify no-endpoint SDK acceptance rather
  than assume the default endpoint is broken.
- Writer/query: new `tests/test_application_accounting.py` and
  `tests/test_application_costs.py`, temporary DuckDB only. Replay, metadata-only
  correction, inference-to-wrapper, old/new dates/models/apps, single-row retry,
  failed transactions, unknown-versus-zero and old daemon acknowledgements.
  Add rescrub/delete/prune tests for stale sensitive cells and contribution
  removal; conversation and nullable latency/error measurement coverage.
- History/crypto: rerun history protocol cross-language vectors, pagination,
  archive reader negatives and source binding tests. Revert each changed bug
  path to establish meaningful red/green regression evidence.
  Mutate facts between totals and operation continuation to prove one revision
  is retained. Reject cross-view/filter snapshot reuse and refresh expired tokens.
- Performance: execute real writer INSERTs with scalar facts and million-row
  retained span/fact fixtures; inspect visits/time/RSS separately. Test ordinary
  selective changes and skewed heavy traces; no payload BLOB or new hash scan.
- Browser: actual newly exported benign model calls, correctly scoped Costs and
  trace detail, desktop/mobile screenshots, no console errors, pending-switch
  cancellation and off-screen request accounting. Use the repository-owned
  acceptance if native desktop attachment remains unavailable, never customer
  profile/credentials as a workaround. Fixtures are unit/performance evidence,
  not live feature proof. Paired source/cloud served artifacts must match.

## Initial implementation bounds

Companion v1 is a fixed allowlist, at most32KiB encoded; descriptive fields are
at most1024UTF-8 bytes and identity inputs at most4096UTF-8 bytes each. Invalid or
oversized identity evidence remains unsupported, not a truncated valid identity.
Captured scope/schema provenance is bounded and does not change application keys.
Numeric source text is at most128characters before exact Decimal/range checks.
Canonical token counts exclude bool/nonintegral/nonfinite/negative values and
fit signed64bits. Canonical timestamps fit unsigned64bits; zero is unspecified.
Missing/invalid operation dates are excluded from dated sums and counted as such.
No additional prompt/output capture or paid inference occurs during ingest.
