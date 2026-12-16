# WO-PHX-001 review log

## Requirement review, 2026-12-16

Independent reviewer: requirements_review.
First verdict: CHANGES_REQUESTED. Clarify failure behavior, local versus hosted isolation, browser ownership, and full parity scope.
All four findings were corrected before implementation.
Second verdict: APPROVED for initial bot/reference work only.
Requirements SHA-256: 9511d86368a45317938b8ac5fef1a4e366f49d10557742471d6881bc924eab1c.
Blueprint SHA-256: a3ca0624a935e0766fa45ab2257ab2b8987bdd74f000dd879c0326f1401ca8d5.

## Candidate review, round 1

Independent reviewer: requirements_review. Verdict: CHANGES_REQUESTED.

- Blocking, observability: invalid, empty, and tool-limit model responses did not mark their LLM span as failed. Corrected and covered by tests.
- Blocking, security: Flask minimum did not enforce TRUSTED_HOSTS. Raised to Flask 3.1 and added a Host rejection test.
- Blocking, robustness: socket inactivity timeout allowed a slow-drip response to exceed the call deadline. Reviewer reproduced 1.266 seconds with a 0.08-second timeout. Replaced with a monotonic timer that interrupts the captured socket; actual slow-drip regression passes.
- Blocking, interoperability: tool calls used a JSON attribute instead of indexed OpenInference fields. Corrected input/output messages and supplied call correlation; regression passes.
- Blocking, UI: source chips concealed D identifiers. Corrected and checked in the UI behavior harness.

## Candidate review, round 2

Verdict: CHANGES_REQUESTED.

- Blocking, malformed input: deeply nested model JSON escaped as RecursionError. Catch parser depth failures as useful model errors; real HTTP regression passes.
- Advisory, accounting: partial per-call token observations looked like complete totals. Return unknown for incomplete totals and record coverage counts. Regression passes.

## Current evidence

33 unit tests pass. Browser tests exercised a real model answer, source links, evidence disclosure, restoration, new conversation, mobile/desktop layout, and recoverable error behavior.
The small llama3.2 model invented APIs in an observed answer. That failure remains in Phoenix and screenshots; it is not presented as a passing support answer.
Improved retrieval plus qwen3:8b produced a documented helper/endpoint answer with trace beb81e67afde74e44caf0ff2b0fd08df and another cited answer ff99b7d4d6d56bc220b2c6394449d125.
Both products retain the same real identifiers. ClawMetry semantic fidelity gaps remain assigned to WO-PHX-002.
Final candidate review, collector-outage proof, and release are pending.

## Candidate review, final

Independent reviewer: requirements_review. Verdict: APPROVED.
The reviewer independently ran 123 combined product/example checks. The final bot suite has 52 passing checks in both the reference environment and a clean core-only environment.
Approved bot source SHA-256: 34c86e665dc29e06d15db4a2a2fd5edf555847e86cb0ebe77f4637bc6cbf106f.
Approved bot test SHA-256: 4224271a61a190fa93780ba76511a2394595879bdc956733d42912d3a2562a52.
The README now uses separate Phoenix and ClawMetry environments. No remaining blocking review findings.

## Real execution evidence

- Successful current helper-signature-checked model answer: de3e1f2c38178b361ced668aa0e0a166, qwen3:8b, 2701 input and 483 output tokens.
- Real conversation follow-up: b67563615ec35353402c7065b057d6f0, 5 matching spans in both collectors.
- Real catalogue tool request: 6b5a4c62bf3ca73b5b73bd930235a7d2, 8 matching spans in both collectors.
- Real credential refusal: dd1ad9a54d3b13d96bd41f526e35dfe8, 3 matching spans in both collectors, no model invocation.
- Model unavailable: 9d279c2bb9756cee775f076e0b53785c, useful HTTP 502, root and model ERROR, 4 matching spans in both collectors.
- Phoenix unavailable: 11723da3094e6ad54a7cfe496e03e87e, real model answer HTTP 200, 5 ClawMetry spans, no Phoenix delivery. The failed exporter did not block the healthy exporter or answer.
- Browser verified model, chat, source IDs, restoration, new conversation, error recovery, mobile layout, and evidence controls.
- Actual source-derived signature gate rejected unsupported helper arguments. Its indented-Markdown defect received a red regression test before the dedent fix; final test suite is green.

Evidence files remain in /private/tmp/clawmetry-phoenix-lab-20261215/evidence. Full goal and hosted release remain incomplete.
