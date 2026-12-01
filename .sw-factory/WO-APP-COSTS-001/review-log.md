# Review log: WO-APP-COSTS-001

## Round 1: Architecture and integration plan

Reviewer: /root/review_ai_apps, 2026-12-01. Read-only review before integration.

Verdict: **CHANGES_REQUESTED** for integration precision. Reusing the existing
sealed application-history protocol is approved; no new queue or crypto/key
normalization implementation is required.

Blocking findings:

1. Blueprint/integration alignment, cloud bridge: archive-first/fallback routing,
   tracing-only consumer guard and dropped model/provider arguments would break
   hosted Costs. Require connected-only Costs and full bound argument parsing.
2. Requirements/correctness: separate view fingerprints could combine totals from
   one revision with a call list from another. Require one consistent read and
   authenticated immutable snapshot token shared by continued operation pages.
3. Requirements alignment: include exact conversation filtering and nullable
   latency/error measurements with known counts from REQ-APP-OBS-002.
4. Security/lifecycle: rescrub/delete/prune must sanitize/remove canonical facts
   and reconcile contributions/caches, not bypass policy through an allowlist.

Root updated FRD, blueprint, Work Order E2E cases and implementation plan for all
four findings. A new review round is requested before integration. Pure parser
work is independently safe to continue:60focused identity/numeric cases pass.
No store, receiver, Pro, cloud or UI implementation has changed at this point.


## Round 2: Revised plan and initial numeric foundation

Reviewer: /root/review_ai_apps, 2026-12-01.

Plan verdict: **APPROVED**. The cloud bridge routing, shared immutable accounting
snapshot, conversation/nullable latency and status coverage, and lifecycle
redaction/deletion requirements are explicit. Existing sealed transport reuse
remains approved without a second queue or crypto/key implementation.

Foundation finding, correctness (blocking): a bare already-rounded float marked
as integer evidence could claim an exact count or timestamp. Root added a guard
requiring exact evidence or preserved validated lexical text, plus regressions.
A temporary module with only that guard removed fails the new regression; the
fixed focused suite passes. Receipt: cost-parser-integer-float-regression.json.

## Round 3: Numeric boundary follow-up

Reviewer found one residual malformed-evidence case: an empty preserved lexeme
could fall back to the rounded float body. Root distinguished absent metadata
from supplied text and rejects empty, None, nonstring and malformed text without
fallback. Exact integral exponent and uint64 timestamp strings remain supported.
Six malformed-lexeme variants are covered.

Independent final narrow verdict: **APPROVED** for the numeric/identity foundation
and revised integration plan. Reviewer independently ran68pure tests with plugin
autoload disabled and no conftest; all pass. Root's same68tests pass. No receiver,
profile, redaction, store, pricing, query, cloud or UI integration has changed.
This approval is a foundation checkpoint, not full Work Order acceptance.


## Round 4: First usable Costs increment and compatibility boundary

The user requested incremental shipping. Reviewer approved the narrowed
reported-USD/token view, one companion in the existing span transaction,
bounded metadata-only queries and the existing sealed connected transport.

Independent review found and root fixed: dropped fallback model/provider
filters, complete-zero claims before activation, long decimal sum rounding,
resource capture budget loss, ambiguous JSON keys hiding namespace/version,
and pending custom loads after native selection. Each has a regression.
The reviewer independently ran 117 focused tests with no network or user
configuration access: all passed, no skips. Final component verdict APPROVED.

Compatibility adjustment was reviewed before integration: resource string
`clawmetry.application.version=1` opts new instrumentation into validated
accounting and exact identities. Absent retains the existing legacy/native
log, trace and session path. Malformed/unknown explicit versions are refused.
No private runtime adapter or paid billing implementation changes in this release.

Actual local proof: one real provider model call, 70699 input and269 output
tokens, reported USD0.0142741, two trace operations, desktop/mobile inspection
and zero browser errors. Source receipt: application-costs-local-proof.json.
The public operator-run live acceptance also passed with an explicit owned
receiver and real work receipt; default CI explicitly skips that operator test.

Isolated volume evidence:500000 retained spans plus2500 model operations,
6490000 metadata bytes, cold query median0.361s, five runs; batch write2.644s.
Fixture only, never live usage proof. Receipt: application-costs-volume-profile.json.
Exact candidate/CI/published wheel/cloud acceptance remains pending.


## Round 5: Exact pre-release candidate

Reviewer APPROVED public601dd72a31 and cloud35a68fcd7. Independent131public
parser/identity/accounting/Costs/receiver checks and11executing cloud bridge
checks passed. The reviewer executed the candidate's actual tiny text model
and checked its measured tokenizer counts and absent reported USD.

A final presentation finding was fixed before acceptance: pre-activation
periods now keep a visible coverage warning above totals, even with details
collapsed. Four renderer cases passed independently. Refreshed desktop/mobile
and request images were inspected, and both actual browser gates require the
visible capture-start explanation. Root's explicit real-work operator test passed.

Initial CI failures were the generated module map and citation formatting.
The map is regenerated, and the PR now has the exact portable record citation.
Neither required changing runtime behavior or weakening a check.
CI, separate release, published artifact and production acceptance remain pending.
