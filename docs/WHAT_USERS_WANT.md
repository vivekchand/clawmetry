# What Users Want — January 2027 Edition

*Auto-generated weekly by the roadmap synthesis bot. Last updated: 2027-01-01 09:00 UTC. Aggregates signal across both `vivekchand/clawmetry` (OSS) and `vivekchand/clawmetry-cloud` (cloud), but see the note below: only OSS was readable.*

> **Cloud data note:** the cloud repo is outside this session's GitHub scope (REST calls return "access not enabled"). This is the **10th consecutive week** with no cloud data, so nothing below reflects cloud issues or cloud PRs. Widen the session scope, or change this doc's claim to OSS-only.

---

## TL;DR (this week)

The stall class that led last week's edition has mostly gone quiet: `#6517` and `#7058` were closed on Dec 25–26, leaving only the Darwin report `#7137` open (2 installs, 6 events, last seen Dec 23, no new event since). Epic A (trustworthy session counts) is the only HOT theme with real movement: seven merged PRs reference `#7174`, but `#7175` still has none. The largest shipping this week, a "competitive programme" (instant report, history protection, evidence pack, detector benchmark, intent-gated approvals), maps to **no open issue**: it is driven by product records, not by filed user signal. Session Replay (week 20) and OTLP durable acknowledgement (week 16) still have no PR. No OSS issue carries a reaction or an `intel-*` label, so "demand" means maintainer and bot filings, not measured outside users.

---

## Hot themes (build these next)

### 1. Trustworthy session counts and outcome labelling (Epic A)

- **Demand**: 5 open OSS issues (0 cloud*), 0 reactions, filed 2026-12-23: epic `#7173`, `#7174`, `#7175`, `#7176`. All P0.
- **Representative quotes**: issue titles only (no `intel-feedback` bodies exist): *"Make session counts and telemetry boundaries trustworthy"* — `clawmetry#7173`; *"Preserve explicit request, attempt and parent references in local telemetry"* — `clawmetry#7175`.
- **Why it matters**: Overview is the first screen. If it counts unclassified sessions as successes, every cost-per-outcome figure downstream is wrong. Progress: `#7185`, `#7216`, `#7217`, `#7218`, `#7220`, `#7222`, `#7225`, `#7226` (merged Dec 23–26) reference `#7174`, and `#7227`–`#7230` scoped outcomes/transcripts to the selected runtime (Dec 26–27).
- **Linked issues**: clawmetry#7173, clawmetry#7174, clawmetry#7175, clawmetry#7176
- **Likely scope**: OSS — `routes/overview.py` and local-store telemetry fields
- **Suggested first step**: `#7175` (request/attempt/parent references) still has no merged PR and is the data-model prerequisite for the rest. `#7176` (extension contract) has none either. Consider closing `#7174` if the remaining work is only `#7175`.
- **Weeks open**: 1. Partially shipped.

### 2. Session Replay, runtime-aware transcript viewer

- **Demand**: 2 open OSS issues (`#4814`, `#4815`), 0 reactions, filed 2026-08-14, 4 comments each. **Week 20** without a merged PR.
- **Representative quotes**:
  - *"sessions with 20+ Agent/Task calls. Today the transcript viewer shows the parent turn with a single collapsed 'Task' tool chip"* — `clawmetry#4815`
  - *"Today the session UI shows nothing about how a session ran: Auto vs interactive vs plan vs `--dangerously-skip-permissions`."* — `clawmetry#4814`
- **Why it matters**: Claude Code is the highest-fanout runtime and its sessions are the least legible in the UI. Adjacent work merged (`#7266` compacts transcript tool pairs and slims the session header), which improves density but does not add fanout or permission-mode visibility. `#4814` carries `bot-pr-opened` but no PR is linked; check whether a bot PR is stuck.
- **Linked issues**: clawmetry#4814, clawmetry#4815
- **Likely scope**: OSS — `routes/sessions.py`, transcript viewer
- **Suggested first step**: Ship the permission-mode surface from `#4814` as one small PR.
- **Weeks open without a PR**: **20**

### 3. OTLP intake correctness (`#5949`)

- **Demand**: 1 bug + 6 WO-MON enhancements (`#6071`–`#6075`, `#6077`), 0 reactions. `#5949` filed 2026-09-13, 8 comments. **Week 16.**
- **Representative quotes**: *"durable acknowledgements, recovery and unsampled usage accounting"* — `clawmetry#5949` (title); the WO-MON issues ask for preserved trace identity, log/trace correlation and generic metrics (`#6071`, `#6072`, `#6073`).
- **Why it matters**: The only OTLP-adjacent merge this month is `#7297` (parser coverage heartbeat), which is not acknowledgement work. Usage accounting keeps being fixed around the edges while the durability guarantee is unaddressed.
- **Linked issues**: clawmetry#5949, clawmetry#6071, clawmetry#6072, clawmetry#6073, clawmetry#6074, clawmetry#6075, clawmetry#6077
- **Likely scope**: OSS — OTLP receiver and `clawmetry/local_store.py`
- **Suggested first step**: Comment on `#5949` with which acknowledgement guarantees are covered today, so the remaining gap is explicit.
- **Weeks open**: **16**

### 4. Daemon `daemon_ingest_stalled` (downgraded from HOT to watch)

- **Demand**: 1 open `field-failure` bug (`#7137`, py 3.10 Darwin), 0 reactions. Latest bot note: 2 installs, 6 events in 30 days, last seen 2026-12-23. `#6517` and `#7058` were closed Dec 25–26.
- **Why it matters**: A stall means silently stale dashboards. No event in 9 days is encouraging but not proof: the stall fixes shipped Dec 20 and installs update on their own cadence.
- **Linked issues**: clawmetry#7137 (closed: clawmetry#6517, clawmetry#7058)
- **Likely scope**: OSS — `clawmetry/sync.py` stall watchdog
- **Suggested first step**: If `#7137` sees no new event by the next edition, close it and move this to Closed-loop.

---

## Warm themes (worth tracking)

- **Enterprise readiness** (`clawmetry#5937`, `#5940`, `#5942`, `#5946`, `#5948`): cost provenance, LiteLLM, VDI/Windows service install, CI/CD action with SARIF, signed container image. Filed 2026-09-13, `bot-plan-only`, **16 weeks, no feature PR**. Two adjacent merges: `#7284` (Official / Estimated provenance labels, which covers part of `#5937`; contract pricing is not covered) and `#7292` (Compose pinned to a verified image, which is not a *signed* image).
- **DuckDB-everywhere / Cloud SQL teardown** (`clawmetry#1032`, `#1038`): 34 weeks, no PR visible in OSS (the work may sit in the cloud repo, which this run cannot see).
- **React v2 migration** (`clawmetry#1492`, `#1493`, `#1497`, `#1519`): 34 weeks open. Needs a date, an explicit de-prioritisation, or closure.
- **Evals** (`#1619`), **Dives** (`#999`, `bot-pr-opened`), **Tracing epic** (`#1006`): 34–35 weeks, no merged PR linked.
- **Governance and audit contracts** (`#6349`, `#6122`, `#6121`): 11–15 weeks, low activity. Note `#7303` / `#7304` (signed evidence pack, OCSF bridge) overlap in spirit but cite product records, not these issues.
- **OpenClaw provider account priority** (`#5748`), **OpenSpans preset** (`#7149`), **key rotation** (`#1524`), **OpenClaw event stream consumer** (`#34`, blocked upstream on openclaw/openclaw#6467).

---

## Closed-loop themes (we shipped this)

- **Overview outcome honesty** (partial): `#7185`, `#7216`–`#7218`, `#7220`, `#7222`, `#7225`–`#7230` (merged Dec 23–27). See Hot #1.
- **Stall class** (`#6517`, `#7058` closed): diagnostics `#7154`–`#7156` (merged Dec 20). Watching `#7137`.
- **Fleet/proxy security fixes**: `#7238`, `#7240` (fleet endpoints require auth), `#7241` (`/__local_query__`, `/reports` gated), `#7242`, `#7244`, `#7247` (proxy auth), merged Dec 28. No open issue tracked these; they came from internal review.
- **Cost provenance labels**: `#7284` (merged 2026-12-30), partial close of `#5937`.
- **Node encryption toggle**: `#7270`, `#7274` (merged Dec 29–30).
- **Transcript and dashboard density**: `#7263`, `#7266` (merged Dec 29).
- **Zero-install report**: `#7280` (`clawmetry report`), `#7305` (`--waste`), released as 0.12.981 (Dec 30). No open issue asked for it.

---

## Quiet noise (likely not signal)

- `#6538` "[CM-GBQF40N3] not working": single report, `needs-info`, no reproduction since Oct 26.
- Weekly-digest and good-first-issue-scan issues: bot-generated operational noise.
- Roughly 30 of the 34 open `enhancement` issues are `bot-plan-only`: Claude-generated plans waiting for a PR, not validated outside asks.
- Open `bug` label in OSS holds only 4 issues (`#7137`, `#6538`, `#5949`, `#5748`).

---

## Velocity check

| Metric | Value |
|--------|-------|
| OSS PRs merged, last 30 days | **399** (about 173 `fix`, 72 title-matching `harden`, 62 `build(deps)`, 26 `[RELEASE]`) |
| OSS PRs merged, last 7 days | **72** (66 last week) |
| Cloud PRs merged | *not accessible (10th consecutive week)* |
| Open OSS issues (excl. PRs) | **68** (69 last week) |
| Open field-failure bugs | **1** (3 last week) |
| Themes shipped to in last 30d | 2 of 4 hot themes have mapped merges (Epic A, stall class). Split: all OSS, cloud unknown |
| Issue→PR latency | Epic A: 0–3 days for `#7185`, `#7216`, `#7217`. Elsewhere not computable: issues are mostly bot-filed and not linked to PRs |
| HOT for 2+ weeks without action | Session Replay (20 wks), OTLP durable acknowledgement (16 wks) |

**What changed vs last week:**

1. `#6517` and `#7058` closed; open field-failures fell from 3 to 1.
2. Epic A gained more merged PRs (outcome scoping across runtimes), but `#7175` and `#7176` are untouched.
3. A batch of security fixes and the competitive-programme features shipped (Dec 28–31), none tied to an open issue.

**Uncomfortable truths this week:**

1. **Session Replay is week 20 and OTLP `#5949` is week 16.** Meanwhile the week's biggest features (evidence pack, detector benchmark, instant report) were not requested in any open issue. That is founder/product-record direction, which is fine if intended, but this doc cannot show it is user-shaped.
2. **No outside-user signal in OSS.** 0 reactions and 0 `intel-feedback` / `intel-pain` issues, so this ranking reflects maintainer and bot judgment.
3. **Cloud is invisible for the 10th week.** This doc claims cross-repo coverage it does not have.

---

## How this list is built

Reads every open `intel-feedback` / `intel-pain` / `bug` / `enhancement` issue across `vivekchand/clawmetry` and `vivekchand/clawmetry-cloud` (only the OSS repo was readable this run), clusters semantically, ranks by reaction count + recency. Cross-references the last 30 days of merged PRs to detect what is already addressed.
