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
