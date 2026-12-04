# What Users Want — December 2026 Edition

*Auto-generated weekly by the roadmap synthesis bot. Last updated: 2026-12-04 09:00 UTC. Aggregates signal across both `vivekchand/clawmetry` (OSS) and `vivekchand/clawmetry-cloud` (cloud).*

> **Cloud data note:** Cloud repo inaccessible this run (GitHub session scope limited to OSS repo). This is the **6th consecutive week** with no cloud data. Cloud issues are carried forward from the 2026-10-02 synthesis. Cloud-side signal is now stale enough to be treated as directional, not current.

---

## TL;DR (this week)

The week's biggest shipping news is the custom AI application OTel cluster — five feature PRs connecting custom apps with a focused trace workspace, browsable sessions, encrypted history, and usage inspection. That's a real product bet. The uncomfortable counter-signal: field-failure bug count went **up** (8 open, from 6 last week), with three new bugs opening this week including a new failure class (daemon_lock_refused). `#6491` (published product verification failure) is now **6 weeks open at 76+ comments**. The hardening blitz (20+ bandit PRs) is healthy hygiene but is not closing the user-facing reliability gap.

---

## Hot themes (build these next)

### 1. Daemon Reliability — Field Failures and Broken Published Artifact

- **Demand**: 8 open `bug` issues (up from 6 last week). `#6491` has been open **6 weeks** at 76+ comments. Three new bugs opened this week: `#6595` (daemon_lock_refused, Darwin, py3.14), `#6597` (daemon_lock_refused, Windows, py3.12), `#6588` (daemon_ingest_stalled, Linux, py3.14). Net: **the bug count is going in the wrong direction** this week.
- **Representative quotes**:
  - *"The conformance heartbeat failed against the PUBLISHED artifact. This is not a red PR check. It means the product a user installs right now is broken, independent of anything currently being worked on."* — `clawmetry#6491` (76+ comments, Oct 20, **still open**)
  - *"daemon_lock_refused on Darwin (py 3.14)"* — `clawmetry#6595` (new this week, Nov 27)
  - *"daemon_lock_refused on Windows (py 3.12)"* — `clawmetry#6597` (new this week, Nov 27)
  - *"daemon_ingest_stalled on Linux (py 3.14)"* — `clawmetry#6588` (new this week)
- **Why it matters**: Zero-config observation-by-default is ClawMetry's core UX promise. The field-failure rate was declining two weeks ago; it went back up this week with a new class (daemon_lock_refused, as distinct from ingest_stalled). `#6491` (published product conformance) has now been open six weeks — longer than any feature shipped this month. The team shipped five custom-app OTel feature PRs in one week; applying that same focus to `#6491` and the lock_refused class would close both within days.
- **Linked issues**: `clawmetry#6491`, `clawmetry#6492`, `clawmetry#6517`, `clawmetry#6538`, `clawmetry#6567`, `clawmetry#6588`, `clawmetry#6595`, `clawmetry#6597`
- **Likely scope**: OSS — `clawmetry/sync.py`, `clawmetry/local_store.py`, published artifact build pipeline, daemon lock logic
- **Suggested first step**: Explicitly answer on `#6491` whether `pip install clawmetry && clawmetry` works on the latest release. Then address the new daemon_lock_refused class — it's a different failure path than ingest_stalled and needs its own root-cause analysis.
- **Weeks open (oldest)**: **6 weeks** (`#6491`) ⚠️⚠️ — **field-failure count trending up**

---

### 2. Session Replay — Runtime-Aware Transcript Viewer

- **Demand**: 2 open OSS issues (`clawmetry#4814`, `#4815`), first filed 2026-08-14. **Week 16** without a PR. The custom-app OTel cluster shipped this week proves the team can land a focused new observability surface in one week when prioritized. Session Replay has not received that same focus in four months.
- **Representative quotes**:
  - *"Claude Code is the highest-fanout runtime we support — sessions with 20+ Agent/Task calls. Today the transcript viewer shows the parent turn with a single collapsed 'Task' tool chip — the child's actual work is never inlined."* — `clawmetry#4815` (4 comments)
  - *"Today the session UI shows nothing about how a session ran: Auto vs interactive vs plan vs `--dangerously-skip-permissions`. Approvals asked count is stored but the transcript viewer never fetches it."* — `clawmetry#4814` (4 comments)
- **Why it matters**: The custom-app OTel feature shipped this week gives ClawMetry a trace workspace for new custom apps. That's genuinely useful. But the core Session Replay experience for Claude Code — the most-used runtime — has been untouched for 16 weeks. A user who installs ClawMetry to understand what their Claude Code agent did will find a richer trace view for a custom app than for Claude Code itself. That gap is now difficult to explain.
- **Linked issues**: `clawmetry#4814`, `clawmetry#4815`
- **Likely scope**: OSS — `routes/sessions.py`, `clawmetry/local_store.py`, replay_events table
- **Suggested first step**: Ship the permission-mode surface (`#4814`) as a one-PR, two-to-four-hour change. No new data model needed. The custom-app OTel sprint shows the team's execution speed when focused; apply it here.
- **Weeks open without a PR**: **16** ⚠️⚠️

---

### 3. OTLP P1 — Durable Acknowledgements and Unsampled Usage Accounting

- **Demand**: 1 open `bug` (`clawmetry#5949`, 8 comments) + 5 WO-MON schema completeness enhancements (`#6071`–`#6075`). Filed 2026-09-13. **Week 12.** The custom-app OTel cluster shipped this week (connecting apps, browsable sessions, trace history) — but the P1 correctness bug in the existing OTLP receiver is still open. These are not the same surface, but the team now has two OTLP-adjacent tracks active simultaneously while P1 goes unanswered.
- **Representative quotes**:
  - *"Never return an unqualified success after silently losing accepted records; follow OTLP partial-success/retry semantics and document rejected counts."* — `clawmetry#5949` (P1, 8 comments)
  - *"Extend existing spans storage to composite identity, resource/scope/schema provenance, links, events, status, timestamps and content policy; migrate existing rows safely."* — `clawmetry#6071`
- **Why it matters**: The custom-app OTel workspace built this week assumes the receiver works correctly. P1 (`#5949`) says the existing receiver silently loses records. Building a new trace view on top of a leaky ingest layer means the new feature will silently show incomplete traces. The correctness bug should precede or accompany new OTLP UI surface.
- **Linked issues**: `clawmetry#5949`, `clawmetry#6071`, `clawmetry#6072`, `clawmetry#6073`, `clawmetry#6074`, `clawmetry#6075`
- **Likely scope**: OSS — `clawmetry/local_store.py`, OTLP receiver in `routes/meta.py`
- **Suggested first step**: Ship OTLP partial-success semantics (`#5949`) before the trace workspace feature is promoted. OTLP P0 shipped at week 11; P1 is now week 12. The inflection point is now.
- **Weeks open**: **12** — past the P0 inflection point. ⚠️⚠️

---

## Warm themes (worth tracking)

- **Enterprise readiness cluster** (`clawmetry#5948`, `#5946`, `#5942`, `#5940`, `#5937`): Signed container image, CI/CD GitHub Action, fleet install (Windows service + VDI + Linux linger), LiteLLM proxy callback, cost figure provenance labels. All filed 2026-09-13, all `bot-plan-only`. **12 weeks, 0 PRs.** The security hardening blitz this week covered URL scheme screening but not the feature work itself.

- **DuckDB migration tail** (`clawmetry#1032`, `#1038`): Phase 6 Cloud SQL teardown + "query-spine P9" retire monolith snapshot. DuckDB 2.0 compatibility fix shipped this week (`#6767`, handle InvalidInputException). The actual Cloud SQL retirement and snapshot retirement have no PR. **29+ weeks.**

- **React v2 migration** (`clawmetry#1492`, `#1493`, `#1497`, `#1519`): SPA scaffold, typed v2 contracts, cloud mirror, polish. **29+ weeks open, 0 PRs.** At this age it needs either a PR date, explicit de-prioritization, or closure.

- **Governance / audit evidence contracts** (`clawmetry#6349`, `#6122`, `#6121`): Source-rights evidence hook (AcqPath integration), JEV versioned advisory contracts, Jev decision-request observability. 8–11 weeks, low comment volume.

- **LLM-as-judge evals** (`clawmetry#1619`): **29+ weeks open, 0 PRs.**

- **ClawMetry Dives — AI SQL→Chart** (`clawmetry#999`): **29+ weeks open, 0 PRs.**

- **OpenClaw provider account priority** (`clawmetry#5748`): Connected provider account priority not captured. Free OSS runtime; real user signal.

---

## Closed-loop themes (we shipped this)

**New since 2026-11-27 (this week):**

- **Custom AI application OTel + trace workspace** (`#6777`, `#6788`, `#6795`, `#6806`, `#6815`, merged Dec 1): Five feature PRs connecting custom AI applications with a focused OTel trace workspace, browsable application sessions, retained encrypted trace history, and custom application token usage inspection. This is a major new capability area. No open issue was explicitly linked in OSS (the demand likely lives in cloud issues not visible this run), but the sustained five-PR sprint signals high internal priority.

- **DuckDB 2.0 compatibility** (`#6767`, merged Nov 30): Handle `InvalidInputException` as a data error in the DuckDB 2.0 upgrade path. Addresses a compatibility gap from the 2.0 dep bump.

- **Archive publishing after daemon restarts** (`#6801`/`#6802`, merged Dec 1): Retain the daemon writer for archive publishing. Fixes a regression in archival stability after daemon restart.

- **Custom application discovery fix** (`#6784`/`#6785`, merged Dec 1): Discover custom applications in installed dashboards. First-run setup reliability.

- **Security hardening blitz** (20+ Harden PRs, Nov 30–Dec 4): Systematic URL scheme screening (B310) and SQL injection declaration (B608) across all fetches and query builders. Bandit medium+ ratchet moved from 231 to 42 in one week. This is healthy; the product is now measurably safer.

- **Channels regex fix** (`#6829`, merged Dec 2): Use Python regex alternation in log-grep patterns. Correctness fix for channel log matching.

**Carried from prior periods:**

- Windows stall watchdog fix (`#6719`, merged Nov 25)
- ChatGPT Work on Codex (`#6671`, merged Nov 21)
- Path traversal containment — `/api/reasoning`, `/api/logs`, `/api/skills`, Nov 20.
- Robotics / physical AI control-plane query seam — Nov 20.
- OTLP P0 (`#5938`) — span normalization, Guard bypass, unredacted storage, shipped Nov 2026.
- Daemon reliability blitz — 5 root causes fixed, Nov 14–15.

---

## Quiet noise (likely not signal)

- **Weekly-digest and good-first-issue-scan issues**: Bot-generated operational noise. Not user signal.

- **WO-MON OTLP schema completeness series** (`clawmetry#6071`–`#6075`): The P1 bug (`#5949`) in this cluster is signal; the five work-order enhancement trackers are internal scope backlog.

- **Bot-plan-only tracking issues** (~22 of 38+ open issues carry `bot-plan-only` or `enhancement`): Claude-generated architectural plans waiting for a PR. Real features, not validated external user asks.

- **Security hardening PRs** (~20 of ~24 merged PRs this period): Bandit ratchet reductions, URL scheme screening, B608 declarations. Healthy hygiene; not user feature signal.

---

## Velocity check

| Metric | Value |
|--------|-------|
| OSS PRs merged (last 7 days) | **~24** |
| OSS PRs merged (last 7 days, substantive — excl. deps/CI/RELEASE/Harden/bumps) | **~7** (custom-app OTel x5, DuckDB 2.0 fix, channels regex fix) |
| Cloud PRs merged | *not accessible (6th consecutive week)* |
| User-signal themes shipped (last 7 days) | **1 new feature area** (custom app OTel) + **2 bug fixes** (DuckDB 2.0, archive publishing) |
| **Largest PR cluster (last 7d)** | Security hardening (~20 PRs) |
| **`#6491` published product verification** | **6 weeks open, 76+ comments** ⚠️⚠️ |
| **Open field-failure bugs** | **8** (up from 6 last week — 3 new this week) ⚠️ |
| **New failure class this week** | daemon_lock_refused (Darwin py3.14, Windows py3.12) |
| **OTLP P1 `#5949`** | **12 weeks open, 0 PRs** ⚠️⚠️ |
| Session Replay EPIC: weeks open | **16 weeks, 0 PRs** ⚠️⚠️ |
| Enterprise readiness cluster | **12 weeks, 0 PRs** ⚠️ |
| Evals EPIC (`#1619`) | **29+ weeks, 0 PRs** |
| Dives EPIC (`#999`) | **29+ weeks, 0 PRs** |
| React v2 EPIC (`#1492`) | **29+ weeks, 0 PRs** |
| Themes HOT for 2+ weeks without action | `#6491` (6 wks), Session Replay (16 wks), OTLP P1 (12 wks) |
| Cloud repo accessible this run | **No** (OSS scope only, 6 consecutive weeks) |

**Uncomfortable truths this week:**

1. **Field-failure count went up this week.** Three new daemon bugs opened (including a new class: daemon_lock_refused on Darwin and Windows). The count moved from 6 to 8. The hardening blitz cleared 20+ bandit findings — real security hygiene — but security hardening and daemon reliability are orthogonal. The team can clearly sprint when it chooses: five custom-app OTel PRs in one week. The question is why daemon reliability isn't getting the same sprint treatment.

2. **`#6491` is now 6 weeks old.** It was the number-one uncomfortable truth last week at 5 weeks. This week five feature PRs shipped for a new capability area (custom app OTel) while `#6491` is still unanswered. At 76+ comments, this is no longer a triage issue; it's a reputational event. A single comment on the issue stating "pip install clawmetry works / does not work right now" would cost ten minutes and answer the community's most urgent question.

3. **OTLP P1 (`#5949`) is now week 12 — past the P0 inflection point.** The custom-app OTel trace workspace shipped this week assumes a correct OTLP receiver. P1 says the receiver silently loses records. The new trace view will show incomplete data until P1 is fixed. Shipping the view first creates a wrong-impression risk: users will see their custom app traces and trust them, without knowing records were dropped.

4. **Session Replay is week 16.** The custom-app OTel sprint took one week. Session Replay has been waiting 16 weeks. These two observability surfaces are now inverting: a brand-new custom app will have a richer trace view than a Claude Code session that's been running for months. That inversion is hard to explain to a Claude Code user.

5. **Cloud repo inaccessible for 6 consecutive weeks.** This synthesis is now purely OSS-based. If the cloud repo is out of scope permanently, the "aggregates signal across both repos" header should be updated to reflect reality. The synthesis continues to note it; the maintainer should decide whether to fix the session scope or update the doc's scope claim.

---

## How this list is built

Reads every open `intel-feedback` / `intel-pain` / `bug` / `enhancement` issue across BOTH repos (`vivekchand/clawmetry` and `vivekchand/clawmetry-cloud`), clusters semantically, ranks by reaction count + recency. Cross-references the last 30 days of merged PRs in both repos to detect what's already addressed — in either repo.

This run: **38+ open OSS issues analyzed** (10 `bug` + 24 `enhancement` + 4 other; 0 `intel-feedback` / 0 `intel-pain` in OSS — all OSS issue signal is bot-generated or founder-initiated). **Cloud issues inaccessible this run** (6th consecutive week) — carried from 2026-10-02. **~24 merged OSS PRs** in the last 7 days (~7 substantive). Cloud repo out of session GitHub scope this run.
