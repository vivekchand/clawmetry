<!--lint disable strong-marker-->

# Review Log: WO-APP-HISTORY-001

**Work Order:** WO-APP-HISTORY-001 — Application sessions and historical tracing
**Initialized At (UTC):** 2026-12-01T10:10:18Z

This file records review and verification rounds. Append new rounds; do not overwrite prior rounds.

---

## Connected-history component review, round 1

Reviewer: independent `review_ai_apps` agent. This is not final work-order
acceptance; the archive milestone and release verification remain open.

Blocking findings and resolutions:

- Legacy redacted IDs such as `[email]` could merge conversations. Normalization
  now refuses known redaction/withholding placeholders; a collision regression
  covers two unrelated legacy addresses.
- Operator rescrubbing left an indexed pre-scrub title and cached pages. The
  existing writer transaction now refreshes affected summaries, then invalidates
  immutable pages after releasing the write lock. Tested with the actual rescrub.
- Selected-span async responses lacked full context guards. They now bind to
  trace object/generation, runtime, node and account, and validate returned custom
  application identity. Detail controllers cancel prior requests; payload reads
  deduplicate within a trace.
- Bootstrap originally depended on cloud snapshots. It now runs on the writer's
  own lifecycle and bounded maintenance, independently of cloud settings. Finished
  maintenance stops querying state every tick.
- Hosted cancellation ignored AbortSignal. The relay now tracks consumers of each
  shared job, stops network/wait when the final consumer leaves, and replaces
  aborted jobs. Delayed executing tests cover restart and a surviving consumer.
- Direct date/session controls bypassed detail cancellation. The shared list-load
  entry now aborts details and advances generation before showing the list.
- Old coverage persisted on errors/new ranges. Every list load clears it.

Independent checks before the final two minor fixes: 26 OSS and 35 cloud checks
passed. Fresh component review requested for the final cancellation entry change.

## Real development browser walk

An isolated store contains unchanged copies of two actual recorded chatbot
requests, not backdated demo data. Browser showed one explicit conversation,
its two requests, the two-operation trace tree and the recorded Haiku model
usage. A fresh page automatically discovers the custom workspace. Screenshot:
`output/custom-ai-apps-2026-12-01/application-history-sessions-preview.png`.
This is local development evidence; deployed history remains unverified.

## Connected-history component review, final round

Verdict: **APPROVED for the connected milestone**, independently by
`review_ai_apps`. Preparation flags are captured before rows and frozen with the
snapshot. Sessions and conversation-filtered trace counts remain incomplete until
legacy normalization finishes. The continuation regression verifies old pages
stay incomplete while a fresh query sees the completed third conversation.
Independent final focused result: 29 passed. No connected-component blockers remain.

Full WO status remains **in progress**: durable archive/lifecycle, full CI, release,
cloud promotion and deployed history evidence remain mandatory work.

## CI integration follow-up

Initial CI identified the generated module-map update and a separately pinned
query allowlist that needed the reviewed new shape. Both now match the source.
Bandit also flagged five new SQL string assemblies: each uses fixed column names
or a generated count of `?` placeholders, with request values bound separately.
Added precise inline explanations at the flagged expressions and an executing SQL
injection regression; no security baseline was raised. Focused contract/history
verification after these changes: 47 passed. Required remote CI is rerunning.

A delayed selected-span regression now executes the actual renderer with equal
span IDs across two application views. On `origin/main` it reproduces the leak
(cache contains the prior payload and renders twice); current source discards it
(empty next-view cache and one initial render). Date/UI behavior suite: 5 passed.


## Connected milestone delivery and archive component review

Connected feature PR6788 and separate release6789 merged. Published0.12.952
wheel inspected (SHA25604fd8c9e5cabbd34d851b7488d1fdf72b2d66fd14fd050db242fee4104ba8c60).
Installed daemon and dashboard restarted; actual two-request session verified in
native Chrome, including recorded model usage. Real Nov24native history also
verified through the daemon API. Cloud promotion PR2826 is still pending CI;
installed evidence is not hosted proof.

Archive journal/outbox foundation: independent explore_app_costs APPROVED after
identity/source ticket, prior-ready leaf, original-expiry and atomic-retirement
regressions. Private provider/claim/lifecycle foundation: explore_app_evals_alerts
APPROVED,161focused checks passed including real disposable PostgreSQL races.
Neither approval covers unfinished publisher/controller/browser integration.

Protocol review by review_ai_apps requested changes for permissive legacy keys,
Unicode limits and a mutable input buffer across async verification. New tests
reproduced6failures before fixes. Further3.14testing found interpreter-dependent
base64 semantics. Adopt ADR-007without changing snapshot encryption. After fixes:
Python3.12focused archive store+protocol+history51passed; Python3.14protocols36passed.
Fresh independent review pending. Full work order remains in progress.


## Archive bounded preparation review, final foundation round

review_ai_apps APPROVED the crypto foundation with41hermetic protocol/dispatch
checks on each of Python3.12and3.14. Mutable-buffer regression uses stored gzip
blocks for deterministic equal lengths independently of generated UUIDs.

explore_app_costs APPROVED bounded source capture, persistent index and builder
foundation after51independent checks and1500randomized persisted tree mutations.
Independent probes caught a147MBtemporary expansion from43.5KiBstored CCR fields
and38neighbor-page loads for a single index correction. Running encoded budgets
reduce the same probe to2.64MBand3page loads. Wide Unicode operation headers now
truncate explicitly instead of permanently blocking encryption. These are isolated
fixtures/performance measurements, not user traffic or offline availability proof.

Controller acceptance still includes quiet expiry, no-op publication suppression,
expired pending-publication recovery and retention-change behavior. Private API
controller/restart/read/retire component is under fresh independent review.


## Archive recovery, index and transport foundation review

explore_app_costs APPROVED recovery increments after58checks and independent
probes. Re-enabling after a revoked gap resets bounded seed discovery. If an
expired pending root was already published, reconcile its complete acknowledged
reference graph and only its acknowledged cutoff before bounded follow-up work.
Never rebuild from a pre-publication baseline that can omit valid acknowledged
requests. Unpublished stale bytes retire without advancing a source checkpoint.

Skewed variable-width pages required recursive byte bounds in addition to entry
counts. Every resulting page fits512KiB, with root metadata headroom. Balanced
recursive splitting retains all child references; mixed-width regression passes.

review_ai_apps APPROVED bounded HTTP transport:14non-socket checks independently
passed, parent executed all15including real local redirect servers. Per-send
shared endpoint resolution, egress flags (including whitespace/case), exact key/
source binding and bounded canonical metadata prevent forwarding credentials to
a stale or redirected destination. Consent is never refreshed automatically.

Private controller foundation received independent APPROVED after68checks,
including real-PG stale-consent, canonical-shadow and retirement/upload races.
Full changed private claim/lifecycle/API/unit boundary suite:176passed. These
foundation approvals do not cover unfinished publisher, retention migration,
worker, configured provider or browser offline acceptance.

Synthetic adaptive-batch measurements support default4and maximum8traces;
preparation budget failures are typed separately from identity/source failures.
Current full public focused run after typed-budget/default4change:81passed.
Cloud connected-history PR2826merged with allrequiredchecks green; candidate
deploy46653052242is running. Hosted screenshots and real encrypted-relay proof
remain pending.


## Connected hosted post-deployment verification

Cloud PR2826mergedaa1811f1ad after everyrequiredcheckpassed; deploy46653052242
succeeded including candidate gates and traffic promotion. Actual served history
JavaScript byte-for-byte matches inspected0.12.952wheel. Live sealed query relay
returned the real one-session/two-request conversation with140868reported tokens
andcomplete coverage. Node/protocol/fingerprint responsebindings were verified
after decryption. Backendproof:output/custom-ai-apps-2026-12-01/hosted-application-history-proof-952.json.

New hosted screenshot is blocked by computer-use infrastructure: native Chrome
returns cgWindowNotFound after reset/reacquisition/launch, while extension tab
attachment requires a Codexdesktop update. Do not relabel installed screenshots
as hosted proof. Resume browser walk once access returns; full WO remains open.

## Archive reader, activation and delivery component reviews

Independent reader/builder/index/publisher-progress review: APPROVED after100
focused checks,6actual isolated-store/crypto probes and4traversal-budget probes.
Resolved exact fractional-millisecond membership/order, maximum Unicode IDs,
immutable snapshot-specific cursors, scope-head capture, final async expiry,
coverage persistence across catalog splits and metadata-only completion updates.
Readers enforce the shortest verified path lease independently of source progress.

Independent activation review: APPROVED after40focused checks. Setup intent is
persisted before network and CAS activation; pause supersedes in-flight setup.
Per-send settings/intent/source/account/key/destination checks prevent stale sends.
Local pause preserves resumable binding, remote revocation remains paused, status
reads fail honestly and old workers cannot overwrite a newer setup status. Known
last binding survives pause for an explicit restart; no auto-consent retry exists.

Independent private integration review: auth/privacy blockers resolved after94
private and16public checks plus31deployment-policy checks. Existing trace
renderers now encode attributes and event arguments, including ampersand entities;
actual-renderer regression guards fail when either fix is reverted and pass when
restored. Prototype-looking span IDs use null-prototype maps. Fleet credential
handoff preserves the chosen actor in a same-origin POST body without URL/cookie
replacement. Candidate Origin exception admits only the actual tagged host.

Worker review approved durable retry/fairness and post-commit kicks. It now reuses
its elapsed request budget for multiple bounded cleanup batches rather than
leaving a large archive at one32-object batch perfive-minute invocation.22real-PG
worker/API checks passed. The private full changed boundary suite passed202checks;
the public full history/archive/SDK/workspace suite passed187checks. New delivery
harness fixtures are included in continuing local/requiredCI verification.

Actual dedicated-provider verification passed: private policy, encrypted finite
and unlimited roundtrips, idempotent reservation, original expiry, customTime
reset and deleted-generation fencing. All owned probe objects/versions were
removed. This storage contract check is not a trace/offline UI acceptance claim.

Deployed/source-offline acceptance remains open. The existing candidate browser
gate now runs an owned unbilled classifier application through actual SDK/OTLP,
writer and publisher, closes the source process, then checks saved conversations,
requests, operation content, mobile layout and raw-token fleet handoff. It uses
fresh test keys in memory and the exact published wheel. Customer keys stay local.
The current desktop browser control remains unavailable; do not manufacture a
hosted screenshot or mark overall WO acceptance complete from component tests.


## Follow-up recovery and required-gate fixes

The new fresh-resume regression failed twice before the journal fix: both warm
and reinitialized process caches omitted an updated trace and a deleted trace
after local revocation. ADR-011 retains coalesced local journal tracking after
first explicit opt-in and requires a fresh authorized active-scope receipt to
resume the exact baseline/pending head. Direct/conflicting resume stays rejected.
All195focused history/archive/custom-application/cold-boot checks now pass.

Initial PR6795required CI found an old boot harness without browser `window` and
two Bandit constant-identifier SQL annotations attached to closing rather than
opening source lines. The harness now declares its browser context; parameterized
SQL remains unchanged, with the fixed-column explanation on the analyzed lines.
CodeQL treated local SHA256API-token identity binding as password hashing. Use
a domain-separated HKDF-SHA256API-token fingerprint, separate from encryption or
remote account identity; invalid/missing credentials are rejected. Local Bandit
reports no medium/high findings in the three changed implementation files.
Fresh independent recovery-component review remains pending at this checkpoint.


## Recovery review approved; native compression-contract guard

Independent reviewer approved ADR-011and the domain-separated API-token identity,
with43focused checks and an additional exact pending-root probe: unready objects
reject resume, all-ready expected+1root reconciles without republishing. No
blocking finding in that component.

Required CI found389receiver/integration checks pass and one browser protocol
check fail on Node20. This is upstream nodejs/node#58247: that runtime accepts
extra gzip members, contrary to WHATWG and Chrome/Firefox/Safari. Native Node26
already rejects them; official Node24.22.2webstreams passes rejectGarbageAfterEnd
explicitly. Pin the protocol harness to that fixed release, preserve every
rejection assertion, and add an actual Chromium decoder regression in the required
browser gate. No production decoder relaxation or custom decompressor is added.
Sources: https://compression.spec.whatwg.org/#supported-formats and
https://github.com/nodejs/node/issues/58247 .


Narrow CI/browser follow-up independently APPROVED:58protocol/reader/service
checks passed on the official checksum-verified isolated Node24.22.2binary;
one actual Chromium regression passed with all five cases. Root matched the
same results. No production decoder change or assertion weakening occurred.


## Account admission bounds and capacity waiting

The provider audit found no aggregate archive allowance. ADR-012adds shared
retained and UTC-day bytes/objects, indexed authoritative opaque metadata and a
canonical-account transaction mutex. Pending and unconfirmed removals count;
identical retries do not charge again. Verified claims transfer opaque charge
attribution so erased linked credentials cannot reset their surviving workspace.
The private deployment caps are operational ceilings, not new commercial terms.

Four independent limit dimensions fail when admission checking is removed in an
isolated one-process mutation probe; the claimed-source erasure guard fails when
charge transfer is disabled. Normal execution passes. The50k-object PostgreSQL
fixture measured both indexed aggregate checks at9.9–13.0ms. Initial212changed
private checks passed, followed by73focused checks after retention-before-quota
precedence correction. Schema-readiness follow-up remains under review.

Public transport/publisher capacity waiting independently APPROVED. Only429can
carry archive_capacity and only409can carry retention_reprepare; arbitrary error
text stays hidden. Backoff preserves the exact outbox, baseline and consent.
Root197focused public checks passed before the additional wrong-status pair;
root28transport/publisher checks now pass, and the reviewer independently passed
27non-socket checks plus both wrong-status cases. The source-offline candidate,
release and full WO acceptance remain pending.


A concurrent repository auto-fix added a gzip ISIZE check in8ac8b537and merged
our prior test harness commit at1699add2d4. The capacity work was rebased onto
that remote change, preserving it. ISIZE is an additional defense; an empty first
gzip member followed by a valid JSON member still needs the strict native stream
contract. Both Python/Node protocol and actual Chromium tests now cover that case.
Latest integrated public component independently APPROVED. Root70protocol/reader/
transport/publisher checks passed on Node24.22.2, plus one actual Chromium check
covering six compression cases. No assertion was weakened or remote work removed.


## Archive implementation merged; release acceptance remains open

Public PR6795merged atbf791ec15940e21afb810263d7d0315e8468d191 on
2026-12-01T15:59:41Z after every feature check passed, including the receiver,
actual Chromium, Java/Python recipe, real gateway, all API platforms and security
analysis. Final feature candidatef89a2b536e was rebased onto the current main,
preserving the independent URL hardening, version/Compose updates and repository
auto-fixes. Required CI46682135844and E2E gate46682135991passed before merge.

Private admission/migration source is independently APPROVED after NULL-only
bootstrap, preflight-before-claim locks, identity/scope-locked repair and whole-
workspace fail-closed attribution. Root256real-PG changed-boundary checks passed;
the child reviewer could not access local TCP and its failed connection attempt
is not independent PG evidence. The clean dependency probe separately passed all
67privacy-deletion cases with exactly the corrected CI dependencies and wheel952.
Private draft PR2833includes the retained source-offline acceptance gate and
scheduled cleanup but cannot promote before the matching wheel publishes.

This is implementation-component approval, not full-WO completion. Separate
release, actual wheel inspection, cloud pin/candidate acceptance/traffic promotion,
scheduled removal and installed/deployed archive evidence remain required.
Costs, evaluations, alerts and usage billing remain subsequent work orders.


## Published archive and candidate follow-up checkpoint

Separate release PR6797 merged at871cc1e71c35405cfce634233873adb726c63bfb.
Publish46689173804 succeeded. The actual0.12.953 wheel matches19 reviewed
source/assets; SHA25615d8dedb9ceabb7ecf4c3ef710344b67867742124f3d5c7d9a7a9c124c8053c3.
GitHub build attestation was verified. Both installed processes now run953;
actual custom and older native connected queries passed after restart. The
hosted encrypted relay again returned the actual two-request conversation.

Private feature PR2833 merged after all16 required checks succeeded. Its first
candidate held production traffic: actual source-offline request/session/tree/
output checks passed, but the fleet form handoff returned403. A fresh owned
unbilled account reproduced the failure and was removed. Cloud Run terminates
TLS before WSGI; the exact candidate host now admits its HTTPS browser origin
without trusting forwarding headers. Foreign candidates, HTTP browser origins
and cross-site requests remain rejected. The new regression fails against the
previous guard and passes after the fix.

Private follow-up PR2837 atc984838617dc4d86d68ee0dc666c192df057bcd2 preserves
human main5c37dce566ca682eb9a00b688f9de3b1315f7fae. Root185 focused route,
real-PostgreSQL, relay, inline-JS and deploy-policy checks passed after rebase.
Independent follow-up source review is APPROVED. The saved workspace removes
irrelevant live controls/undefined version and empty navigation. Actual browser
acceptance now chooses Reject all, requires the fleet POST response to be200,
and retains its three screenshots before promotion. No gate was bypassed.

Full Work Order acceptance remains OPEN: new-head CI, complete candidate gate,
production traffic promotion, inspected production screenshots, authenticated
scheduled removal, and the installed application's acknowledged archive still
need verification. Costs/evaluations/alerts/billing implementation has not begun.


## Production archive accepted; installed writer-startup source approved

Cloud PR2837 merged atab81278219dfab3a701645c936c4fe712751b4c1 after15 successful
checks plus the existing intentional visual-diff skip. Deployment46706928340
passed all candidate gates and promoted100% traffic to04172-juq. Three actual
candidate screenshots and three production screenshots were inspected. The
production classifier exported2 requests,1 conversation and4 operations; its
source exited before archive reads. Output inspection and safe fleet POST passed
with zero browser console/page errors. The test account was verified unbilled
and removed. Four served production assets match the inspected953 wheel.

The authenticated production drain rejected unauthenticated requests. The
reviewed private bucket and enabled five-minute Scheduler configuration were
verified. A separate63-byte owned ciphertext existed after its application
expiry with independent lifecycle deferred; actual Scheduler completed its
attempt with targetHTTP200, then provider metadata returned404. Its verified
unbilled probe account was removed. The first probe omitted a normal source
heartbeat and correctly failed admission; only the corrected execution counts.

Installed explicit enable retained30-day admission and existing consent. Status
stalled because a previous process's discovery file made daemon writer warm-up
retain a self-proxy before local-server ownership setup. The new isolated real-
DuckDB regression fails against old source; after a narrow pre-warm-up writer
claim, root65 archive/startup and58 history/relay/reader/plugin checks pass.
Independent reviewer approved all dimensions and ran33 focused checks. No new
RPC methods or writer handles were introduced. A recorded local development
patch on installed953, followed by daemon restart, now publishes acknowledged
heads. This is local development evidence, not a released patch claim.

Source review verdict: APPROVED. Complete-WO acceptance remains open pending
this follow-up's green feature PR, separate release, actual wheel verification,
cloud promotion and installed released-source acknowledgement of the real
custom application requests. Short classifier timings round to0ms and the
inherited narrow Gantt axis has overlapping ticks; this presentation issue is
recorded for the next shared tracing UI change, without inventing timing data.


## Published954 functional acceptance and performance changes requested

Actual PyPI954 inspected/attested; installed publisher and older/native/custom
archives passed with published source equality and caught_up=true. Cloud2838
merged, deploy46723741819 passed and promoted production04174-mel. Candidate
and production classifier source-offline browser requests/session/output and
fleet handoff passed with zero errors; all6desktop/mobile images inspected.
The saved runtime chip/menu is hidden; app selector retained. Four served
JavaScript assets match954 wheel. Scheduler remains enabled and private bucket
policy unchanged. Prior actual scheduled expiry proof remains valid.

Blocking performance finding (architecture/performance verification): the
published954 affected-trace INSERT aggregation scans the entire raw table for
selective1–64trace changes on the wide1M-span fixture, despite existing ART.
The earlier narrow-fixture bounded-maintenance assessment is superseded.
Independent review CHANGES_REQUESTED forAC004.1/ADR004. No functional history
correctness or privacy gap identified. KeepWOopen.

Root correction plan precedes code in application-history-refresh. Executing
250k-row physical-INSERT regression is red on954 (250000raw rows scanned) and
green with materialized independent equality lookups (6464visits including
replacedMVCCslots for6400live members).44 focused history/archive/startup checks
pass onDuckDB2.0.1. Large/skewed and independent final source review pending.
Natural sequential fallback for genuinely large affected traces is acceptable;
never claim constant cost independent of affected span volume. No optimizer
threshold/configuration changes, additional DB handles or payload expansion.

Current full-WO verdict: CHANGES_REQUESTED.


## Heavy trace refinement and verification

An adversarial committed/interleaved1.3M-row fixture exposed64independent heavy
lookups taking846–1075ms and1.67–2.14CPU-seconds versus one grouped read49–90ms.
Root reused DELETE RETURNING span_count (no extra lookup) plus incoming-row hints
to combine known large traces. Planning hints never exclude operations.
Executing regressions cover selective ordinary updates,64high-fanout traces
and a first large batch without summaries. Small old query fails full-table
cardinality; disabling grouping fails32.8Mversus512kvisit bound. Fixed tests pass.

Root116focused history/archive/startup/protobuf cases passDuckDB2.0.1 with no
skips. Published-wheel baseline usedDuckDB1.5.5; actual installed/testvenv2.0.1
was separately measured. With prepared summaries seeded before mutations,
normal64×100ingest91/90/86ms across100k/1M/2Mretained spans,6464raw visits.
Known64×4096fanout: one scan262144members,33msINSERT/88mswholeingest;
cumulative process peak335MiBincluding fixture bootstrap, no per-query memory
claim. One100kand mixedhuge+small also retain complete totals. Full profiles
and reproduction are in output/history-refresh-grouped-2x.
Independent final source/high-fanout review remains pending.


## Independent final correction review: APPROVED

Reviewer approved exacte4afce4ca3 across correctness, architecture, privacy,
concurrency, performance, test health and records. Independent46focused2.0.1
cases and mixed-app shared-trace/move/replay oracle passed. Cost delegate
independently ran25history cases on1.5.5 and executed unchanged candidate writer
on committed/interleaved1,300,500rows. Known64×4096/10000each usesONESEQ,
1,300,500visits and74.55/106.40msaggregate. Firstlarge2048rows usesoneIN
indexedlookup, explicitzero preserved. Exact replay0writes. No payload BLOBs,
newquery/index/handle, altered optimizer settings or weakened transaction scope.

Wholefirst-ingest timings927/951ms include initializing1.3Mdedupentries; the
2048rowfirstbatch~902ms includes insertion, versus~2msaggregate. Fullprocess
RSS1.5–1.6GiBincludesfixture seed/index/hashmap/buffers, not perquery memory.
Unknown/underestimatedsize or cross-app trace-ID reuse may still cause
lessselective extraction; completeness remains intact. No universal ART claim.

A static scanner identified three literal-SQL construction sites (static column
names and placeholder counts; all data bound). Scoped B608 annotations explain
those exact sites, as with the existing query, without blanket suppression or
changing security gates. Executable source unchanged by these comments.

Source/performance verdict: APPROVED. RequiredCI and full release/roll remain
open. Current implementationPR: https://github.com/vivekchand/clawmetry/pull/6806.


## Feature and separate release CI accepted

Feature6806mergedaa5cd0cef8 at20:05:09Z after51SUCCESSchecks andtheexisting
OpenSSFScorecardPRskip. An initialJavaMaven180stimeout didnotrecur onunchanged
source. ExternalClaudeautomationaddedempty34aa44e946to retriggerCI, cancelling
theobsoleteattempt;rootpreservedandfast-forwardedthatcommit. TheactualJava
recipe separatelypassed candidateClawMetryreceiver/DuckDB/traceAPI/history
in17.81s,correctapp/parentrelationshipsandnullusage. No gate/timeoutchange.

Release6807isCHANGELOGonly,merged123b665cf82ceb8eebed0834a2b079cc2e930a8b
at20:24:32Z withverifiedRELEASEsubject,45SUCCESSchecks andexistingScorecard
skip. Thelongentitlementsuitecompleted11025tests in780.21s;notaflakeorhang.
Publish46737378472isrunning. Noactualnewwheel/cloudpin/liveproof isclaimedyet.
Source/performanceapprovalstands;wholeWOremainsopenforreleasedelivery.


## Final complete Work Order acceptance: APPROVED

Independent reviewer: /root/review_ai_apps. Date: 2026-12-01.
Changed paths for this closeout are the four execution records only; product
changes remain the reviewed history, archive, startup and refresh PR chain.

- Requirements alignment: dated investigations, explicit sessions, full scoped
  traces, immutable pagination, truthful coverage and real older/new work pass.
- Blueprint alignment: daemon-owned writer, sealed connected relay, acknowledged
  encrypted archive, bounded browser readers and source-offline retrieval match
  the documented components. No plaintext telemetry entered the cloud server.
- Architecture and performance: the 954 wide-table issue is resolved by the 955
  selective equality and grouped large-trace correction, not waived. Independent
  1.5.5 and 2.0.1 executing profiles, replay/move/mixed-app oracles and null handling
  pass. Affected volume and stale hints remain honest limits; no constant-cost
  or universal ART claim is made.
- Build and delivery: feature6806 and separate release6807 merged with required
  CI green; publish46737378472 succeeded. The actual 955 wheel matches23reviewed
  files and root verified its attestation. Cloud2842 merged after16successful
  checks. Deploy46744456630 succeeded; production100% revision04180-zik verified.
- User-facing verification: reviewer independently inspected all six final
  candidate and production images. Session, requests, tree, outputs, mobile and
  safe fleet handoff are readable. The application selector remains; native
  runtime controls are hidden. Unknown usage stays Not reported. Root's actual
  production browser run exited0 with zero errors and removed its fresh owned
  unbilled account. Reviewer reviewed evidence, not a second live browser run.
- Security/privacy/lifecycle: fresh and retained installed receipts bind released
  writer hashes and authenticated ciphertext reads without source queries. Prior
  sealed relay, fresh ownership, revocation, strict key/binding, generation and
  deletion proofs remain accepted. Real SchedulerHTTP200/provider404 evidence
  plus final enabled-job reinspection closes expiry operations.
- Artifact reconciliation: reviewer independently recomputed the four served
  asset hashes against the955wheel and reconciled traffic, deploy and artifact
  receipts. Source-offline actual classifier work is2requests/1session/4operations.
  It is not represented as a model inference or complete provider accounting.

No blocking findings remain. The inherited submillisecond rounding and dense
Gantt ticks are nonblocking presentation advisories already recorded for the
next shared renderer change. Costs, evals, model experiments, alerts and billing
are subsequent requested work; this approval does not claim those are shipped.

**Final verdict: APPROVED. WO-APP-HISTORY-001 is complete and in_review locally.**
