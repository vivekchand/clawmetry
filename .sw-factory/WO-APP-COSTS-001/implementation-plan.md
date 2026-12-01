# Implementation plan: first connected Costs increment

## Summary

Ship the first-view requirement, not the full accounting roadmap. The user
explicitly requested incremental delivery after the history milestone was live.
Show new validated token/model usage and reported USD with honest coverage.
Keep estimates, experiments, evals, alerts, accounting archives and billing out
of this release. The broader Costs FRD remains an uncompleted target.

## Reuse and package structure

Compatibility boundary approved before integration changes: only resource
`clawmetry.application.version=1` opts into canonical identities and typed Costs.
Unversioned input retains the existing log/trace/session path. The examples and
guide set this string attribute. A versioned unsupported source is refused;
it must never fall back to name-based native identity. Generic log identity
migration is deferred because doing it here breaks existing tool ownership.

- Keep the existing pure custom_operations.py identity/numeric/evidence work,
  otlp_json.py source preservation, otel_profiles.py single classification and
  source-backed free OpenClaw compatibility matcher. The private Claude matcher
  remains preparation for a later native-profile increment; no Pro rollout is required here.
- application_accounting.py owns the fixed companion schema, descriptor-only
  redaction, app state and transaction helpers. Add one nullable companion column
  to spans, not a second fact pipeline or writer.
- dashboard.py captures typed resource/scope/span evidence before flattening and
  passes one classification through mapping, live dedup, sessions and tools.
- local_store.py retains the companion with each span in the same transaction,
  hashes its pre-redaction digest for metadata-only corrections and confirms the
  evidence contract after commit. Native replay hashes remain unchanged.
- span_rescrub.py sanitizes current descriptors under the writer lock, retains
  raw capture digests and invalidates query snapshots after commit. No existing
  span-retention prune exists; event pruning must not be mistaken for it.
- application_costs.py reads bounded scalar headers and companion metadata only.
  The existing application-history protocol gets one strict costs view, with
  model/provider/conversation filters and immutable cursor continuation. Summary,
  daily/model rows and call pages share one frozen result/revision.
- application-costs.js and the live Costs template share the existing date picker,
  app selector and trace renderer. Scope/cancel loads to the selected Costs tab.
- Private routes/application_history_bridge.js preserves complete normalized
  arguments, permits the active Costs consumer and always uses connected queries
  for Costs. No archive-first or archive-on-error fallback for this view.

## Components and flow

1. Typed capture retains source values before permissive projections. Source
   compatibility is not authentication. Exact app and operation identities keep
   reused wire IDs separate. Preserve wire IDs for inspection.
2. A fixed32KiB companion contains declared operation eligibility, exact start/end
   evidence, numeric field states, requested/reported model/provider, conversation,
   nullable timing/status and producer-reported USD. No prompts or output bodies.
3. The span writer validates the companion. Scrub only descriptive fields. Protect
   accepted decimal strings, enums and structural IDs. Hash original validated
   evidence before scrub so unchanged replay cannot restore scrubbed descriptors.
4. Store the companion in the raw-span transaction. Metadata-only changes alter
   the custom content hash. Maintain small app activation/revision/label state in
   that transaction. Batch rollback and single-row retry use the same path.
5. Costs selects at most10,001 matching scalar headers before loading at most8MiB
   companion data. At most10,000 operations contribute to a snapshot. A limit is
   explicit partial coverage, not a full-period spend figure. No prompt BLOB reads.
6. Aggregate accepted counts and reported USD only. Cache/reasoning are subsets,
   not extra tokens. Unknown fields and excluded/undated evidence stay visible.
   Older rows without this contract are not retroactively made complete zero.
7. Capture totals, UTC series, models and bounded operation headers together under
   the writer read boundary. Existing immutable snapshot/cursor machinery freezes
   the revision. Current trace payload is separately labeled when opened.
8. Enable the custom Costs entry only after local/hosted paths work. Saved-only
   trace archives keep Costs unavailable. No pricing or subscription changes.

## Steps and verification

- Finish typed capture and source-classification wiring. Preserve genuine no-scope
  Claude and original-scope OpenClaw exports with configurable service names.
- Add companion persistence, strict acknowledgement and descriptor rescrub with
  rollback, replay, correction and large-numeric regression tests.
- Add bounded query and one frozen summary/page result. Prove partial byte/row
  limits, boundary dates, missing legacy evidence and correction between pages.
- Implement the local and connected hosted view together. Inspect desktop/mobile,
  scope switches, trace drill-down, console and off-screen request behavior.
- Run actual new benign model work through the complete path. Fixtures remain
  unit/performance evidence only. Obtain independent candidate review.
- Ship feature PR, required CI, separate release, inspect actual wheel, retain unchanged native plugin compatibility, promote cloud after candidate gates and verify production.
- Close this increment with its own acceptance evidence. Continue the broader
  roadmap in subsequent work orders; do not claim those features complete.
