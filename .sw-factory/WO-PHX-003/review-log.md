<!--lint disable strong-marker-->

# Review Log: WO-PHX-003

**Work Order:** WO-PHX-003 — Trace feedback and versioned datasets
**Initialized At (UTC):** 2026-12-15T23:38:21Z

This file records review and verification rounds. Append new rounds; do not overwrite prior rounds.

---

## Round 1

### Requirements Alignment

**Blocking:**

- Initial independent engine audit reproduced stale preview disclosure after policy tightening/source deletion, trace-only lineage, sibling-document capture, CSV row-error gaps and unbounded dataset snapshot accounting. Candidate was not approved.

**Advisory:**

### Blueprint Alignment

**Blocking:**

**Advisory:**

### Architecture And Conventions

**Blocking:**

**Advisory:**

### Tests And Build

**Commands run:**

- Independent OSS authority and query contracts: 66 passed, one native-Windows ACL test skipped on macOS, 9.69 seconds.
- Private engine integration and lifecycle suite: 43 passed, 10.08 seconds, against isolated real DuckDB and new OSS/Pro paths.
- Public installed-Pro consumer API suite: three passed, 3.06 seconds, using actual daemon HTTP and plugin persistence. Ordinary OSS without the optional package explicitly skips these consumer tests; private wheel CI must assert plugin and entitlement readiness first.
- Public AC traceability: 525/593 covered, 68 legacy uncovered, ratchet unchanged.

**Blocking:**

**Advisory:**

### User-Facing Verification

**Skipped:** no. Separate UI agent is exercising served local forms; hosted/operator/release evidence remains a delivery gate.

**Evidence:**

**Blocking:**

- Candidate fixes add full-policy preview invalidation, exact span references, selected-document capture, row-specific CSV validation, 100 distinct datasets, 10,000 dataset snapshots, 10,000 example revisions and 1,000,000 materialized membership references. Independent recheck pending.
- Accepted erasure remains pending through the server-owned managed-read quarantine. Native Windows execution, encrypted hosted reads, exact candidate CI and served artifact evidence remain required.

**Advisory:**

### Security, Privacy, And Data Safety

**Skipped:** no. Security and privacy were independently reviewed; findings and gates are recorded below.

**Blocking:**

**Advisory:**

### Round 1 Verdict

- Total blocking: initial audit findings fixed with regression guards; independent recheck pending.
- Total advisory: delivery evidence incomplete.
- Files reviewed: OSS quality authority/transport partition and private quality engine, with separate UI/remote read review.
- **Verdict:** CHANGES_REQUESTED (not an exact-candidate approval).

---

<!-- Subsequent rounds: copy the structure above and increment the round number. -->

## Round 2: private implementation review

Independent review approved the seven-file private engine candidate at staged binary diff SHA-256 `9448a8f60a825c224b912a25426c639e370e56d8e4bc754aec39fbfd700468df`. The independent run passed 54 tests in 13.84 seconds, including the same public installed-plugin consumer suite. All initial findings and the subsequently reproduced cross-generation document-cache bypass have regression guards and were independently rechecked.

The engine reuses the bounded shared span decoder. A real retained support request was captured through the authenticated served API after collector restart; its explicit version-two JSONL export preserved the exact original question, observed retrieval result and documents with no omissions. This is API persistence evidence; browser evidence is separately reviewed.

Verdict: **APPROVED for private implementation code only**. Dedicated private CI must still pin the exact OSS candidate and assert the installed plugin and entitlement before running the public consumer suite. Native Windows authority execution, hosted read/lease verification, exact integrated CI, package/release checks and parent parity completion remain open.

## Frontend candidate verification

The frontend partition uses the existing Evals and trace-inspector surfaces. The browser component test uses explicit API unit fixtures. At 390px and 1280px it physically submits bootstrap, scoped dataset and example forms, checks stable retry keys after an interrupted response, keeps the failed draft, reviews permanent erasure, refuses unchecked confirmation, submits exactly once, renders hostile HTML as text, checks page width, and clears content on the expiry hook. Two parametrized tests pass. JavaScript syntax and diff checks pass. The English checker reports 4920 extracted messages and zero findings; this is its mechanical subset.

Actual operator evidence is separate at `/private/tmp/clawmetry-quality-lab-20261216/evidence/`. It uses a real owner bootstrap, installed Pro, private daemon transport, DuckDB, and support trace `26902df840f517391d723a1d7e60b455`. Real UI actions bind the selected source, create configurations and finite scored/labelled feedback, preview and capture retrieval evidence, preview and import an operator-authored example, and export dataset version 4 with regression and safety splits. Browser page errors and page overflow are zero. Earlier retries left two operator test datasets and duplicate configuration/verdict records in this isolated lab. They are test actions, not product seed data.

The capture export exposed an input fidelity gap in the current Pro source decoder: raw retrieval input was omitted while observed JSON output and documents survived. The backend owner has the exact export evidence and is correcting this before any full-fidelity claim. The first OSS increment's decoder and mobile split fixes still require root integration into this worktree. The desktop-to-mobile resize screenshot also showed existing global navigation occlusion, so a fresh mobile context check remains required. Hosted read integration, independent implementation review, release and live verification remain open.

Fresh mobile-context follow-up passed at width 390: the actual served UI opened the selected application dataset and physically selected retained version 2. The sidebar stayed closed, controls were usable, document width equaled viewport width (390), and page errors were empty. Screenshot: `quality-real-fresh-mobile-v2-viewport.png` in the same evidence directory. The earlier resized desktop sidebar occlusion does not occur in a fresh mobile context.

## UI review correction candidate

The four requested UI blockers are corrected. Full context includes global runtime, local/hosted mode, node, account, and the scoped encryption key. Context changes clear drafts and rendered content, invalidate captured controls, cancel pending consumers, and suppress old completions. Runtime visibility and Evals entry notify the context hook. Hosted node/account/key transitions must also call `CMQualityContextChanged`; focus, storage, change, and visibility notifications check the same boundary. Every request revalidates the full captured context before rendering. Local fetch and JSON decoding have a 15-second deadline. Hosted reads receive the same AbortSignal so timeout and context reset cancel their consumers. Uncertain mutations retain the draft and idempotency key.

Conversation handoff uses the ordered explicit aliases and valid scalar provenance. Malformed, withheld, empty, oversized and derived compatibility values cannot shadow valid explicit evidence. Dataset, configuration, feedback, example, and revision continuations remove consumed controls and advance cursors. Configuration continuation also updates verdict choices.

The component browser suite now passes 23 cases in 6.53 seconds. It includes twelve scope-switch cases across pending GET, preview, and mutation requests; local timeout with a stable retry key; hosted timeout/context cancellation with actual aborted signals; three-page datasets/configurations/feedback; and five conversation evidence cases. The original desktop/mobile form tests remain green. JavaScript syntax, diff checks, and the English checker pass.

Localized regression mutation proofs independently removed context invalidation (one failure), bounded requests (one failure), explicit conversation selection (four failures, one pass), and pagination advancement (one failure). These process-local source substitutions did not modify the working tree. They are focused guard proofs, not a replay of the unretained f36655d reviewer snapshot. Logs are `/private/tmp/quality-ui-{scope,deadline,identity,pagination}-mutation.txt`; the green log is `/private/tmp/quality-ui-review-regressions.txt`.

The backend owner supplied actual follow-up evidence in `quality-real-decoder-proof.json` and `quality-real-decoder-version2.jsonl`. Reading that evidence confirms the exact retrieval question, observed output, and documents survived source capture and export on trace `26902df840f517391d723a1d7e60b455`, with no preview omissions. This resolves the recorded backend decoder gap. It does not replace independent UI review or hosted/release verification.

## Independent component approvals

The local authority partition was independently approved at 810f0a7840a0311779d13a4821420f49af78eae2507101625a9dcc048e991b10. The private implementation and subsequent explicit-zero expiry correction were approved separately; the actual installed-wheel run passed 58 engine/consumer tests without checkout shadowing.

Independent corrected UI review approved frozen main JS 945cbc7ba1448283a35babf1446aa1c998ad3d0bd43dae366ac91d405612176a and all six component files, with 23 independently passing browser cases. A subsequent timing-only correction gives hosted reads the reviewed 75-second transport deadline while local requests remain 15 seconds; the independently reviewed final JS is 90bfe4033fa08533add920fb5586b4f11479d0e28370099128666359f2b7c233. Context cancellation remains immediate.

The portable encrypted-read foundation has separate independent approval recorded in WO-PHX-004. Public record/AC/module-map/CI annotation scope approval is 53830358959f7fc1ca647e264efecc54ff88745e3ef74e10223506b5acc2a3fe. The quality generic-dispatch golden remains a denial with HTTP403; independent golden metadata approval is ac3f209e99f9a504dc17641d85e5b029f9077137ae90d1200e277f172fd41e64.

Verdict: APPROVED for these component candidates. Integrated exact-candidate CI, native Windows, hosted bridge, publishing and served verification remain open. No parent parity completion is implied.

## Integrated local candidate and managed rendering

Rebased onto the independently reviewed support-bot/OpenInference candidate and regenerated only the module map conflict. Root verification:535passed4platform/plugin skips; actual installed Pro wheel with the same public consumer suite58passed. A fresh exact46-file receiver run passed837 with one separately exercised operator skip and two existing compatibility-listener teardown warnings. The final UI verifies managed leases before DOM creation, after parallel read completion, before remote data return and before download. Exact approved UI SHA-256 d1ecdc449290a1016ae68b4fd667fca881cfd352099aaf57af0ac24721d3886a; expired-export guard fails on previously committed UI bytes and passes after correction. The latest101case protocol/UI group passes. Actual hosted release and parent full parity remain open.

## Actual full-dashboard responsive closure

Fresh actual1280pixel dataset inspection exposed global trial/profile header overflow: document1468pixels wide. The Quality workspace itself fit; the populated header widened the page. A focused header wrap and44pixel runtime/Upgrade/profile targets preserve every action. Independent two-path presentation approval SHA-256 2e522f72ec4168110d05a32dd6ae788e1a8a2d52dc32a97443ed17e9cc2e8cb1. Source-extracted real header/trial renderers with full dashboard CSS fail four cases against committed old CSS and pass after the change at390/768/1280/1920. Full browser UI group27passes.

Actual served local dataset95ebe66acb28416bb92a24fc278ea070 version2 and example2a13eb4dc15b400d83af943449ff259a retain the exact real question, observed output and documents. Fresh browser measurements:1280/1280 and390/390, zero page errors, physical Upgrade/profile/runtime controls work. Evidence: quality-real-layout-verified.json and header-responsive-candidate under the isolated quality lab. CSS SHA-256 05c78c5c5af81787f2e1bb4e27e24dc33529b947ce521801d697a4b387b74b0a. This closes local full-page layout verification, not hosted deployment.

## Remote security and entitlement-message corrections

PR7083's security ratchet reported one B310finding at the generic URL opener used by the private daemon client. Controlled owned-loopback regressions demonstrated the actual behavior:301/302/303redirects forwarded the test daemon bearer to a second server, and environment proxy configuration received the test owner-proof request. Replacing the opener with a fixed127.0.0.1 HTTPConnection and fixed command path removes redirects/proxy discovery; strict non-bool port and bounded header-safe token checks run after owner/DB verification and before any connection. The connection always closes, rejects non200transport status and retains bounded response/typed-envelope checks. No suppression or audit baseline changes.

Baseline transport suite24failed/12passed, with the credential forwarding reproduced separately. Corrected authority/public-consumer group:67passed and one native-Windows-only skip on this host. Root independently repeated67passed/1skip in13.54seconds and verified Bandit medium/high0.

Actual endpoint inspection also found entitlement402responses carry an internal error key without a human message. The UI now uses a Settings plan/license action for402, safe collector/setup fallback for malformed messages and preserves valid human messages. A failed post-exchange scope check cannot claim a ready session. New UX cases failed against the exact prior UI bytes; the browser group now39passes. Root protocol/UI group117passes in10.26seconds. Existing lifecycle/context/lease guards remain.

Independent root APPROVED exact four-path code/test diff SHA-256 94c9c8f22ea8fb80acf2295448bb7b5a1ea8f0acb919cd1101f266bbfbd97612. Remote full CI must rerun on this correction; publication, final cloud pin and actual hosted proof remain open.

## Typed public errors and escaped header fixture

CodeQL found raw exception strings on the new quality response paths and implicit unescaped rendering in the isolated header fixture. Typed authority/request errors now select finite server-authored public messages. Unknown exception details get a fixed message and bounded type-only logging; paths, stack text and credentials are not serialized. Existing canonical domain messages and private-plugin business envelopes remain compatible. The generic query edit is limited to the quality branch. Controlled actual Flask/dispatch guards failed16cases before the change, while six known-domain cases passed. Root independently ran148authority/public-consumer/private-engine cases successfully, with one Windows-only skip on this host.

The header fixture now uses explicit Jinja autoescape. An unsafe supplied version previously created an image element; the corrected fixture keeps version and quoted URL values inert. The complete browser group40passes. Root protocol/UI group118passes in10.37seconds. Independent root APPROVED six-path code/test diff SHA-256 4f26f4e0ef5095176deb7a4319bebf5bfc0b3db8e36e8d04c0b3bc051466a90b. The staged backend-only approval scope is6c36c996bc2d5b56d1cb709d81754f27e4c8ec5af0a4d3afa884b3325d3461db.

The native Windows job exposed a separate private-object owner/DACL validation failure at initialization. The actual owner SID has not yet been measured. A creation-time explicit TokenUser owner/protected DACL design is independently approved for implementation; native owner diagnostics, positive creation and negative foreign/Admin-owned database proof remain pending. Existing paths remain strict verification-only. These local passes do not certify Windows support or final integrated CI.

## MOAT render context, command registration and CLI errors

The fourth failed remote check was the MOAT verifier, with three failures among 5635 passes and 42 skips. Its existing review-template fixture rendered the new stylesheet/script references without Flask's URL helper. It now renders the actual template through a Flask request context and verifies the resulting static asset URLs. The static CLI registration guard did not recognize the compact quality fast-path formatting; the existing fast path worked. Quality is now in the standard subcommand help registry, with the explicit owner-link fast path retained before any dashboard import.

Auditing the related quality CLI failure path found another raw exception string. Exact canonical authority errors retain their useful action, while OS/value failures and spoofed exception subclasses cannot expose private fixture paths, tokens or stack text. The focused before run failed six cases and passed twelve. Corrected CLI/review/setup/help suites passed 44 cases, also independently repeated. The new CLI suite is explicitly wired into the existing native authority CI step; the coverage ratchet remains 535 listed and 889 unlisted, below the unchanged 900 cap.

Independent four-path approval digest: `c8332eb974fe23aeff355aa7b3689b832b2a33515436d63c32480722e9c050dd`. This approves the CLI, Flask fixture, new CLI tests and CI wiring only. Windows native proof, the next exact integrated remote run, publication and hosted quality verification remain open. Local red/green receipts: `/private/tmp/quality-moat-correction-{red,green}.log`.

## Explicit Windows private creation

Independent review approved the Windows authority, native regressions and diagnostic CI addition at combined three-path diff SHA-256 `5b8cf88458a59d96dd045c1d0462103c7452a8507380ad90f26036d2583b134a`. The two-file authority/test scope is `eb9d05d0ecb120df167bfa8d2ba25cc739cceb7c4530faf98b71726ec1442ac9`. New directories/files receive explicit TokenUser ownership and a protected user-only DACL during native creation. Files use CREATE_NEW, retained handles, non-inheritable security attributes and CRT descriptors, handle-relative replacement, verified parent/destination identity and foreign-writable namespace refusal. Existing paths and database ownership remain verification-only, with no ownership repair or privilege changes.

The independent installed-Pro/current-core authority, CLI, public consumer and private-engine group passed 155 cases; 15 Windows-native cases are skipped on macOS and remain mandatory in the Windows CI job. The additional Windows-only diagnostic emits five safe booleans about default owner, elevation and actual newly created ownership. This is implementation approval, not Windows runtime certification. Native CI, fresh integrated scans, publication and actual hosted quality proof remain open.

## Native Windows rename failure and focused diagnosis

The actual Windows job at head `23e4049c0285f52cf625ad67b9fbdb26e78ffb6c` reached the retained-handle rename and failed `SetFileInformationByHandle`. It also exposed seven CLI fixture failures: in-memory capture lacks a file descriptor, which the existing Windows console guard correctly classifies as detached. Descriptor-level capture retains every output/security assertion and exercises real console handling. The focused CLI/review/setup/help group remains 44 passed locally; native rerun is mandatory.

Independent review approved the three-path diagnostic/capture/early-CI scope `cd88ef994227755c3068ffd3766afdc7f73d8b63b546d4005cf0c5aacb7dbc10`. The native failure now records only the immediate numeric Windows error before the same canonical public denial. A separate Windows authority job uses the same pinned actions and hash-locked dependencies before the long general lint job; the full matrix and all existing gates remain mandatory. No rename arguments, authority policy, baselines, assertions or skips are relaxed. This candidate intentionally diagnoses the still-open native failure and cannot approve a merge or release.

## Native diagnostic and pinned-parent rename correction

The focused Windows job at `d09e9c9f45675b068ff7d168ca78db800830a99b` reported immediate error 87 on the rename call. All seven corrected CLI capture cases passed natively. This identifies the failing boundary, not a particular invalid field: Microsoft's Win32 documentation still permits a relative name and non-null root.

The new candidate derives a bounded normalized absolute destination from the still-open verified parent handle, verifies its UTF-16 length and reopened identity/security, accepts only a safe basename and calls the same class-three retained-source rename with a null root. Existing creation-time owner/DACL, non-inheritable handles/descriptors, DELETE access, destination checks, no-repair database boundary and numeric diagnostics remain. Local ABI guards fail three cases before the correction and pass after it. Native guards now cover initial/replacement/Unicode buffers, ancestor/grandparent substitution attempts before commit with unrelated data preserved and successful rename after release, and failed/oversized/malformed/wrong-parent/reparse path resolution.

Independent two-path code approval SHA-256: `4bf27a16f6dbc6eea98927267dcc919029f35a288739ba324c2a94f003d12dce`. The independent installed-Pro/current-core group passed 171 cases with 26 native Windows skips on macOS. Actual Windows execution remains mandatory; this code review does not certify resolution of error 87 or platform support.
