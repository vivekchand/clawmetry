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
