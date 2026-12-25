# What Users Want — December 2026 Edition

*Auto-generated weekly by the roadmap synthesis bot. Last updated: 2026-12-25 09:00 UTC. Aggregates signal across both `vivekchand/clawmetry` (OSS) and `vivekchand/clawmetry-cloud` (cloud).*

> **Cloud data note:** the cloud repo is outside this session's GitHub scope (REST calls return "access not enabled"). This is the **9th consecutive week** with no cloud data, so nothing below reflects cloud issues or cloud PRs. Widen the session scope, or change this doc's claim to OSS-only.

---

## TL;DR (this week)

The loudest OSS signal is still daemon reliability: two Linux `daemon_ingest_stalled` reports (`#6517`, `#7058`) stay open and a new Darwin one (`#7137`, Dec 19) arrived after the stall-diagnostics fixes shipped, so the stall class is not cured. The one new cluster this week is **Epic A, trustworthy session counts and telemetry boundaries** (`#7173`–`#7176`, filed Dec 23), and two PRs already landed against it (`#7185`, `#7216`/`#7217`). Shipping volume is high (406 PRs merged in 30 days, 66 in the last 7), but most of it is CI hardening and dependency bumps. Session Replay (week 19) and OTLP durable acknowledgement (week 15) still have no PR. No OSS issue carries a reaction or an `intel-*` label, so "demand" here means maintainer and bot filings, not measured outside users.

---

## Hot themes (build these next)

### 1. Daemon reliability: `daemon_ingest_stalled` is not gone

- **Demand**: 3 open `field-failure` bugs (3 OSS + 0 cloud*), 0 reactions, last raised 2026-12-19. `#6517` (py 3.12 Linux, filed Oct 25, 52 comments), `#7058` (py 3.13 Linux, Dec 14, 10 comments), `#7137` (py 3.10 Darwin, Dec 19, 7 comments). Last week's count was 2; it is now 3.
- **Representative quotes**:
  - *"ingestion has stopped there, so that customer's dashboard is showing stale data right now."* — `clawmetry#7137`
  - `clawmetry#7137` reports 1 distinct install and 1 event in 30 days on version 0.12.971, i.e. the latest shell version at the time.
- **Why it matters**: The daemon is the ingest layer, so a stall means silently stale dashboards, and the issues are auto-filed from real installs. Merged fixes this period target the path (`#7154` names the active ingest call in stall reports, `#7155`/`#7156` test the watchdog, `#7207` limits reminders on closed field-failures). Whether they cure it is unproven: the new Darwin report is on a version that predates `#7154`.
- **Linked issues**: clawmetry#6517, clawmetry#7058, clawmetry#7137
- **Likely scope**: OSS — `clawmetry/sync.py` stall watchdog
- **Suggested first step**: After the release that carries `#7154`, read the named ingest call from the next stall report. If no new report appears within a week of that release, close `#6517` and `#7058`.
- **Weeks open (oldest)**: **9** (`#6517`)

### 2. Trustworthy session counts and outcome labelling (Epic A)

- **Demand**: 5 open OSS issues, 0 reactions, filed 2026-12-23: epic `#7173` plus `#7174` (label session outcomes accurately), `#7175` (preserve request/attempt/parent references), `#7176` (safe optional extension contract for Overview and MCP). All are P0.
- **Representative quotes**: issue titles only (no `intel-feedback` bodies exist): *"Make session counts and telemetry boundaries trustworthy"* — `clawmetry#7173`; *"Label session outcomes accurately in Overview"* — `clawmetry#7174`.
- **Why it matters**: Overview is the first screen. If it counts unclassified sessions as successes, every cost-per-outcome figure downstream is wrong. This is the one HOT theme with visible movement: `#7185` (unclassified sessions counted separately from successful ones), `#7216` (outcome details stay on the selected runtime) and `#7217` (unavailable outcome data no longer shown as empty) merged Dec 23–25.
- **Linked issues**: clawmetry#7173, clawmetry#7174, clawmetry#7175, clawmetry#7176
- **Likely scope**: OSS — `routes/overview.py` and the local-store telemetry fields
- **Suggested first step**: `#7175` (explicit request/attempt/parent references) has no merged PR yet; it is the data-model prerequisite for the rest.
- **Weeks open**: 0 (new). Partially shipped.

### 3. Session Replay, runtime-aware transcript viewer

- **Demand**: 2 open OSS issues (`#4814`, `#4815`), 0 reactions, filed 2026-08-14, 4 comments each. **Week 19** without a merged PR.
- **Representative quotes**:
  - *"sessions with 20+ Agent/Task calls. Today the transcript viewer shows the parent turn with a single collapsed 'Task' tool chip"* — `clawmetry#4815`
  - *"Today the session UI shows nothing about how a session ran: Auto vs interactive vs plan vs `--dangerously-skip-permissions`."* — `clawmetry#4814`
- **Why it matters**: Claude Code is the highest-fanout runtime, and its sessions are the least legible in the UI. Meanwhile custom-app traces got a richer view (`#7150` shows message blocks in Chat, several `fix(trace)` PRs landed). `#4814` carries `bot-pr-opened` but no PR is linked; check whether a bot PR is stuck.
- **Linked issues**: clawmetry#4814, clawmetry#4815
- **Likely scope**: OSS — `routes/sessions.py`, transcript viewer
- **Suggested first step**: Ship the permission-mode surface from `#4814` as one small PR.
- **Weeks open without a PR**: **19**

### 4. OTLP intake correctness (`#5949`)

- **Demand**: 1 bug + 6 WO-MON enhancements (`#6071`–`#6075`, `#6077`), 0 reactions. `#5949` filed 2026-09-13, 8 comments. **Week 15.**
- **Representative quotes**: *"durable acknowledgements, recovery and unsampled usage accounting"* — `clawmetry#5949` (title); the WO-MON issues ask for preserved trace identity, logs/trace correlation and generic metrics (`#6071`, `#6072`, `#6073`).
- **Why it matters**: Adjacent OTLP fixes keep merging (`#7177` equal-time usage logs, `#7153` non-finite attributes, `#7135`/`#7132` exporter backfill, `#7130` nanosecond timestamps), which shows the area is active, but none is documented as the durable-acknowledgement work in `#5949`. Accounting for usage correctly is not the same as acknowledging records durably.
- **Linked issues**: clawmetry#5949, clawmetry#6071, clawmetry#6072, clawmetry#6073, clawmetry#6074, clawmetry#6075, clawmetry#6077
- **Likely scope**: OSS — OTLP receiver and `clawmetry/local_store.py`
- **Suggested first step**: Comment on `#5949` with which acknowledgement guarantees the recent fixes now cover, so the remaining gap is explicit.
- **Weeks open**: **15**

---

## Warm themes (worth tracking)

- **Enterprise readiness** (`clawmetry#5937`, `#5940`, `#5942`, `#5946`, `#5948`): cost provenance labels, LiteLLM, VDI/Windows service install, CI/CD action with SARIF, signed container image. Filed 2026-09-13, `bot-plan-only`, **15 weeks, no feature PR**. Adjacent: self-hosted Compose pinned to verified image v0.12.974 (`#7184`).
- **DuckDB-everywhere / Cloud SQL teardown** (`clawmetry#1032`, `#1038`): 33 weeks, no PR visible in OSS (the work may sit in the cloud repo, which this run cannot see).
- **React v2 migration** (`clawmetry#1492`, `#1493`, `#1497`, `#1519`): 33 weeks open. Needs a date, an explicit de-prioritisation, or closure.
- **Evals** (`#1619`), **Dives** (`#999`, `bot-pr-opened`), **Tracing epic** (`#1006`): all 33–34 weeks, no merged PR linked.
- **Governance and audit contracts** (`#6349`, `#6122`, `#6121`): 9–14 weeks, low activity.
- **OpenClaw provider account priority** (`#5748`), **OpenSpans preset** (`#7149`), **key rotation** (`#1524`), **OpenClaw event stream consumer** (`#34`, blocked upstream on openclaw/openclaw#6467).

---

## Closed-loop themes (we shipped this)

- **Browser approval for unattended collectors**: `clawmetry#7179` / `#7182` (merged 2026-12-23). Watching for follow-up reports.
- **OTLP and VM usage accounting**: `#7172`, `#7177` via `#7178`; VM activity/usage ordering `#7159`, `#7161` (merged Dec 21–23).
- **Muse Pro runtime wiring, audit export, RBAC gate**: `#7142` / `#7145` (merged Dec 19).
- **Budget and cost windows**: `#7139` (full calendar week in OTLP budget/cost totals), `#7140` (local offset at budget midnight), merged Dec 19.
- **Trace and OTel export correctness**: `#7141`, `#7143`, `#7148`, `#7151`, `#7152`, `#7130` (merged Dec 18–20).
- **Overview outcome honesty**: `#7185`, `#7216`, `#7217` (partial closure of Epic A, see Hot #2).
- **Stall diagnostics**: `#7154` (names the active ingest call), `#7155`, `#7156` (merged Dec 20). Not yet confirmed as a cure.

---

## Quiet noise (likely not signal)

- `#6538` "[CM-GBQF40N3] not working": single report, `needs-info`, no reproduction since Oct 26.
- Weekly-digest and good-first-issue-scan issues: bot-generated operational noise.
- Roughly 30 of the 34 open `enhancement` issues are `bot-plan-only`: Claude-generated plans waiting for a PR, not validated outside asks.
- Open `bug` label in OSS holds only 6 issues, 3 of them auto-filed field-failures.

---

## Velocity check

| Metric | Value |
|--------|-------|
| OSS PRs merged, last 30 days | **406** (about 175 `fix`, 100 `Harden`, 50 `build(deps)` by title match) |
| OSS PRs merged, last 7 days | **66** (down from ~141 last week) |
| Cloud PRs merged | *not accessible (9th consecutive week)* |
| Open OSS issues | **69** (62 last week; +5 from Epic A, +1 field-failure) |
| Open field-failure bugs | **3** (2 last week) |
| Themes shipped to in last 30d | 4 of 4 hot themes had adjacent merges; only Epic A has PRs mapped to its issues. Split: all OSS, cloud unknown |
| Issue→PR latency | Epic A: 0–2 days for `#7185`, `#7216`, `#7217`. Elsewhere not computable: issues are mostly bot-filed and not linked to PRs |
| HOT for 2+ weeks without action | Session Replay (19 wks), OTLP durable acknowledgement (15 wks), daemon stall (9 wks, regressing) |

**What changed vs last week:**

1. A new Darwin stall report (`#7137`) raises open field-failures from 2 to 3.
2. Epic A (`#7173`–`#7176`) was filed Dec 23 and already has three merged PRs.
3. Merge volume halved (~141 to 66), and most of it is dependency bumps and CI hardening.

**Uncomfortable truths this week:**

1. **Session Replay is week 19 and OTLP `#5949` is week 15.** The one theme that moved this week was filed this week; the long-standing asks did not.
2. **Stall fixes have not closed the stall class.** `#7137` was reported after `#7154`'s predecessors shipped. Do not close `#6517` yet.
3. **No outside-user signal in OSS.** 0 reactions and 0 `intel-feedback`/`intel-pain` issues, so this ranking reflects maintainer and bot judgment.
4. **Cloud is invisible for the 9th week.** This doc claims cross-repo coverage it does not have.

---

## How this list is built

Reads every open `intel-feedback` / `intel-pain` / `bug` / `enhancement` issue across BOTH repos (`vivekchand/clawmetry` and `vivekchand/clawmetry-cloud`), clusters semantically, ranks by reaction count + recency. Cross-references the last 30 days of merged PRs in both repos to detect what's already addressed — in either repo.

This run: **40 open OSS issues carrying a target label analysed (69 open in total)**, **406 merged OSS PRs** in 30 days (66 in the last 7); 0 `intel-feedback` / 0 `intel-pain` in OSS. **Cloud issues and PRs inaccessible this run** (session scope limited to the OSS repo); the cloud figures above are not measured. PR-title categories come from a title substring search, so they overlap.
