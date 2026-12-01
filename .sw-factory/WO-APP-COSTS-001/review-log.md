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
