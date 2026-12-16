# Review log: WO-PHX-002

## Requirement review

Independent reviewer: requirements_review.
Initial approved record SHA-256: d5179409e7482b5de9e21e35f76287a6a82edced8af3e9394c1a45d7a34f53f5.
Accounting/source-context addendum approved SHA-256: 4311516faff82d05cd874991e335aedc97a3f17c278719fd4386452159a5d0eb.

## Candidate round 1: changes requested

Reviewer identified malformed message sources suppressing valid lower-priority sources, invalid metadata alias values exposing content, source evidence bounded only after storage, silent document truncation, and omitted CI file-list coverage.
The implementation now validates supported message field types, preserves valid tool-only messages, validates metadata values across attributes/events/links/source context, bounds source context before per-span duplication and redaction, shows document limits, and includes the new guards in CI.
Four added regressions failed before those fixes, then passed.
Additional cases cover malformed field types, generic JSON message limits, sparse indices, integer underflow, source bounds before direct-store redaction, GenAI tool-only messages, and Anthropic tool blocks.

## Candidate round 2: code approved

Independent reviewer approved staged diff SHA-256 3659ebbe8ab7956e944af6910af8981851c730c6f06c7e13a99c66ba000b74b6.
No blocking code defects remain. Independent combined OI/content/storage/bot tests passed: 123 tests in 8.61 seconds.
This approval covers code and contracts, with runtime, hosted, CI and release evidence still required.

## Verification evidence

- 127 projection/accounting/content/tracing tests passed before review refinements.
- 218 history/archive/accounting/privacy tests passed during review fixes.
- Latest 71 focused projection/storage/content tests passed.
- Nine storage guards cover hashes, restart, legacy rows, bounds, scope and explicit rescrub; original six baseline storage guards failed before implementation.
- Node inspector behavioral checks and JavaScript syntax passed.
- Public acceptance manifest gate passed: 515/583 criteria covered, 68 unchanged legacy gaps.
- English mechanical check passed, 4,911 extracted messages and zero findings.
- Compilation and whitespace checks passed.
- A fresh environment installed the exact hash-pinned CI dependency closure successfully; the full explicit receiver CI test list is running.

## External verification ownership

The parent agent owns real support conversations, both collector databases, browser inspection, PR/release/cloud verification and final completion.
This code review cannot establish those outcomes. The parent goal remains active.

## Candidate round 3: full receiver-suite findings

The fresh pinned 43-file receiver run passed 700 tests, skipped one existing recipe, and exposed four failures.
One was a real compatibility regression: legacy flat prompt text lost priority over indexed messages. The projection now preserves its original precedence and has a dedicated regression.
Three tests used integer overflow to force a writer rejection. Reviewed numeric normalization intentionally makes that value unknown or selects a valid supplied alias. Their failure trigger now injects a real DuckDB ConversionException at the writer boundary; all refusal, retry, and clean-tile assertions remain.
The live scalar tile path now uses the same validated aliases, without normalizing content twice. Tests cover invalid counters, explicit zero usage, model identity and semantic-kind precedence.
Independent delta review required recognized semantic kind to outrank chat-like names and conflicting GenAI operations. This is corrected and tested.
Latest affected suite: 88 passed. A fresh exact full receiver run remains required after this delta.

## Candidate round 3 outcome

Independent reviewer approved staged code snapshot SHA-256 db66aef1acd716af9a278e4bee33e763b8bd88c9649234c0ae65c534a9600fc3.
Reviewer independently ran the latest fidelity and durable-ack delta: 87 passed.
The fresh exact receiver CI list ran in its hash-pinned environment: 708 passed, one skipped, one warning, in 106.69 seconds.
The skipped operator-run proof requires an explicit owned receiver and actual model receipt; the parent owns that evidence.
The warning is a Bad file descriptor during compatibility-listener test teardown, in an untouched listener test.
No test assertion was removed, skipped, or marked expected-failure to resolve the four failures.
Final English, AC traceability, Node syntax and whitespace gates pass.
Code verdict: APPROVED. Real rendered/deployed evidence remains a parent delivery gate.

## Responsive inspector verification

Independent review approved the mobile delta on base 575cb68a7e. Reviewer ran all three layout cases (390, 768, 1280 pixels); real persisted-model and retrieval operations exposed all eight tabs without page overflow or console errors. Approval tracked diff SHA-256 d1a01364a1b8a8aecf92a44786c40d4a2c2f0496d3c010c30cedc06f37fb3d43; responsive test SHA-256 eab3de2ad9ce16def2acfa761356b3015ebcfa0f7e2e60abf0a1e619ee4957e2. Shipped mobile delta is d8ff9352f8.

## Numeric raw-evidence boundary

A strict JSON check proved that rejected nonfinite numeric counters remained bare NaN/Infinity in raw attributes and could break browser JSON parsing. Three failing cases (NaN, positive infinity, negative infinity), alongside two passing finite cases, preceded the narrow shared decoder fix. Nonfinite doubles now retain ProtoJSON spellings in an explicitly tagged ClawMetry diagnostic object, preserving wire-type evidence through persistence without treating them as valid usage or identity strings. This is a ClawMetry encoding, not canonical ProtoJSON. The complete projected span, event and link detail also has a strict-JSON regression. Source: https://protobuf.dev/programming-guides/json/. The first numeric candidate passed 54 fidelity tests and 714 exact receiver tests (one operator-only skip, separately exercised live). Independent review then found nonfinite parsed JSON and diagnostic strings being mistaken for identity. Shared parsing now rejects nonfinite constants and exponent overflow while retaining original input/output text; structured metadata stays strict. Those regressions failed 18 cases before the refinement. Tagged wire diagnostics plus typed-field filtering prevent invalid doubles from shadowing valid model/provider/tool/conversation aliases, while sender string Infinity remains valid. The wire delta had eight red cases before the tagged encoding; the final fidelity suite passes 59 tests. A persisted conversation-backfill regression is included. Independent review approved the seven product/test paths at diff SHA-256 e20036e369057387a379db2f12e203e9f82ec0b509b67ecbfd1eb7357d7042ba. Both root and reviewer independently ran the combined 157-test history/archive/fidelity/storage suite successfully. Final exact 43-file receiver rerun: 759 passed, one operator-only skip and two existing compatibility-listener teardown warnings, in 85.26 seconds. The operator proof was exercised separately with an actual model receipt. Older already-acknowledged archive objects whose source field was captured as null cannot be reconstructed by this decoder; historical availability remains honest.

## Fresh retrieval content proof

Fresh actual model trace d4abe0cb51b1f7291331cb07a825e1e1 retained its query/results at ingestion, but selected application history returned null because it assumed every blob contained JSON. The bounded shared decoder now accepts raw UTF8 input/output and valid JSON without relaxing structured metadata or invalid UTF8. The archive uses the same decoder. Original committed-reader regressions: eight failures, thirteen passes; fixed focused cases: twenty-one passed. After collector restart, the same persisted retrieval displays its question and results, with zero browser console errors and no requests during cached tab switches. Before/after browser records and screenshots are retained under the local evidence directory as retrieval-fresh-before/after.

## Remote CI generated contract checks

PR #7080 exposed two generated-artifact omissions: the module map did not include the new normalization module, and the spans golden lacked the two optional source/kind fields on three legacy rows. Both artifacts were regenerated with the existing generators. No expected values or assertions were removed. Independent metadata review approved exact two-path diff SHA-256 78fb1fd35d45890012c2f4e4b9682b936453c79410d4992b3ba0c8929ff5782b. Reviewer and root verified the two golden tests and module-map drift guard.

## CI audit coverage and advisory remediation

The dependency discovery guard caught the new support-bot requirements file outside the audit's range-file declarations. Added it to the existing transitive-resolve audit path; all 14 discovery guards pass. CodeQL flagged case-sensitive script extraction in the UI test harness; uppercase script tags now have a passing explicit regression. No rendering sanitizer was introduced or weakened.

The security gate also detected newly published GHSA-rfgr-cjwv-66j6 in pre-existing CI-only OpenClaw dependencies: semver 7.8.5. The same-major 7.8.6 patch was published November 2, outside the seven-day cooldown. A narrow override/lock update leaves the OpenClaw and Node pins unchanged. Existing artifact: two npm advisories and one OSV advisory; local post-fix npm audit: zero findings. Installed the exact lock in this isolated worktree, booted its real gateway on loopback18879 with a disposable state/config path, and verified HTTP200 from /ready. Native local Node26 smoke complements the existing remote Node22 boot gate. The disposable gateway was stopped by its verified PID.

Independent four-path CI/security delta approval: SHA-256 5329a7f427912663f1e704e4aa9db1ebabdac897491b25aa13df56b69aecd421. No audit baseline, assertion or gate was weakened.

## Main reconciliation

Upstream183bf6f8d6 independently shipped the same semver7.8.6 resolution. Retained the upstream manifest and exact unchanged lock, removing our redundant bare override and duplicate advisory note. Product and test code remain identical to independently approved de11f471db. Component handoff checklist now reflects already-recorded real model/browser and CI evidence. Release and cloud proof remain open.
