# What Users Want — December 2026 Edition

*Auto-generated weekly by the roadmap synthesis bot. Last updated: 2026-12-18 09:00 UTC. Aggregates signal across both `vivekchand/clawmetry` (OSS) and `vivekchand/clawmetry-cloud` (cloud).*

> **Cloud data note:** Cloud repo inaccessible this run (GitHub session scope limited to OSS repo). This is the **8th consecutive week** with no cloud data. Cloud-side signal last measured 2026-10-02 and is not reflected below. If the maintainer intends this synthesis to remain cross-repo, the session scope needs to be widened.

---

## TL;DR (this week)

The daemon reliability story improved again: `#6492`, `#6595` and `#6597` all closed (Dec 11-13), leaving **2** open field-failures, both `daemon_ingest_stalled` on Linux (`#6517`, 46 comments; `#7058`, filed Dec 14). Two merged fixes this week target that exact path (`#7057`, `#7068`). Meanwhile Session Replay is **week 18**, OTLP P1 (`#5949`) is **week 14**, and the enterprise cluster is **week 14** without a PR. Shipping is fast (~141 PRs merged in 7 days, 93 of them `fix`) but almost entirely input-hardening, not the user-visible asks. OSS issues carry zero reactions and zero `intel-*` labels, so "demand" here is comment volume and maintainer-filed issues, not outside users.

---

## Hot themes (build these next)

### 1. Daemon Reliability — Two Linux `daemon_ingest_stalled` Reports Still Open

- **Demand**: 2 open `field-failure` bugs (down from 4 last week, 8 three weeks ago). `#6492` (Dec 11), `#6595` (Dec 13) and `#6597` (Dec 11) closed this week. Remaining: `#6517` (py 3.12, filed Oct 25, 46 comments, updated today) and `#7058` (py 3.13, filed Dec 14).
- **Representative quotes**:
  - *"[field-failure] daemon: daemon_ingest_stalled on Linux (py 3.12)"* — `clawmetry#6517` (8 weeks open, still receiving reports)
  - *"[field-failure] daemon: daemon_ingest_stalled on Linux (py 3.13)"* — `clawmetry#7058` (new Dec 14, i.e. after the Dec 11-13 fix batch)
- **Why it matters**: The daemon is the ingest layer. `#7058` was filed *after* most of last week's fixes shipped, so the stall class is not fully cured on Linux. Targeted work landed this week (`#7057` adds `stall_step` to the stall payload; `#7068` removes the `hb_age<60` guard from the stall-wedge check), which should make the next report diagnosable and may cure the wedge.
- **Linked issues**: `clawmetry#6517`, `clawmetry#7058`
- **Likely scope**: OSS — `clawmetry/sync.py` stall watchdog
- **Suggested first step**: Wait for the next release carrying `#7057`/`#7068`, then read `stall_step` from new reports; close `#6517` if no repro within a week of that release.
- **Weeks open (oldest)**: **8 weeks** (`#6517`) | Field-failure count: **2** ✅ improving

---

### 2. Session Replay — Runtime-Aware Transcript Viewer

- **Demand**: 2 open OSS issues (`clawmetry#4814`, `#4815`), first filed 2026-08-14. **Week 18** without a PR. The daemon correctness sprint this week shows the team's sustained execution capacity. Session Replay has not received a single PR in four months despite being the core UX promise for the most-used runtime.
- **Representative quotes**:
  - *"Claude Code is the highest-fanout runtime we support — sessions with 20+ Agent/Task calls. Today the transcript viewer shows the parent turn with a single collapsed 'Task' tool chip — the child's actual work is never inlined."* — `clawmetry#4815` (filed Aug 14)
  - *"Today the session UI shows nothing about how a session ran: Auto vs interactive vs plan vs `--dangerously-skip-permissions`. Approvals asked count is stored but the transcript viewer never fetches it."* — `clawmetry#4814` (filed Aug 14)
- **Why it matters**: The custom-app OTel workspace shipped two weeks ago gives custom apps a richer trace view than a Claude Code session. That inversion is now 2 weeks old and deepening: every custom-app fix this week (`fix(context-economics)`, `fix(trial)`) cements the custom-app experience while Session Replay stays static. The permission-mode PR (`#4814`) is a one-file, 2-hour change with no new data model needed.
- **Linked issues**: `clawmetry#4814`, `clawmetry#4815`
- **Likely scope**: OSS — `routes/sessions.py`, `clawmetry/local_store.py`, replay_events table
- **Suggested first step**: Ship the permission-mode surface (`#4814`) in one PR. No dependencies, no new data model. The issue body even has the exact field name and location.
- **Weeks open without a PR**: **18** ⚠️⚠️

---

### 3. OTLP P1 — Durable Acknowledgements and Unsampled Usage Accounting

- **Demand**: 1 open `bug` (`clawmetry#5949`, 8 comments) + 5 WO-MON schema completeness enhancements (`#6071`–`#6075`). Filed 2026-09-13. **Week 14.** The custom-app OTel workspace built two weeks ago built a trace view on top of the existing receiver. If P1 (`#5949`) is true — the receiver silently drops records — the new trace view will show silently incomplete data.
- **Representative quotes**:
  - *"The existing OTLP receiver does HTTP success even after losing accepted records. Never return an unqualified success; follow OTLP partial-success/retry semantics and document rejected counts."* — `clawmetry#5949` (P1, 8 comments)
  - *"Extend existing spans storage to composite identity, resource/scope/schema provenance, links, events, status, timestamps and content policy."* — `clawmetry#6071`
- **Why it matters**: The trace workspace shipped Dec 1 is now in users' hands. P1 says it may be showing them incomplete traces without any indication. This week's `fix(otel)` (#6915, resolve effective process user and sanitize env discovery) touched the OTLP path but not the P1 correctness issue. The longer P1 stays open, the more users who've adopted the custom-app workspace will have silently trusted incomplete data.
- **Linked issues**: `clawmetry#5949`, `clawmetry#6071`, `clawmetry#6072`, `clawmetry#6073`, `clawmetry#6074`, `clawmetry#6075`
- **Likely scope**: OSS — `clawmetry/local_store.py`, OTLP receiver in `routes/meta.py`
- **Suggested first step**: Ship OTLP partial-success semantics and retry headers (`#5949`) before the trace workspace is promoted in docs or marketing.
- **Weeks open**: **14** ⚠️⚠️

---

## Warm themes (worth tracking)

- **Enterprise readiness cluster** (`clawmetry#5948`, `#5946`, `#5942`, `#5940`, `#5937`, `#5939`): Signed container image, CI/CD GitHub Action + SARIF, fleet install (Windows service + VDI + Linux linger), LiteLLM integration, cost figure provenance labels, OTel CI-tested recipes. All filed 2026-09-13, all `bot-plan-only`. **14 weeks, 0 PRs.** The security hardening blitz this week cleared the bandit ratchet to zero — a prerequisite for enterprise trust — but none of the enterprise feature work shipped.

- **DuckDB migration tail** (`clawmetry#1032`, `#1038`, `#2991`): Phase 6 Cloud SQL teardown + "query-spine P9" retire monolith snapshot. DuckDB 2.1 dep bump landed this week (`build(deps): bump duckdb from 2.0.0 to 2.0.1`). The actual Cloud SQL retirement and snapshot retirement have no PR. **30+ weeks.**

- **React v2 migration** (`clawmetry#1492`, `#1493`, `#1497`, `#1519`): SPA scaffold, typed v2 contracts, cloud mirror, polish. **30+ weeks open, 0 PRs.** No visible traction. This needs either a PR date, an explicit de-prioritization, or closure to keep the issue list honest.

- **Governance / audit evidence contracts** (`clawmetry#6349`, `#6122`, `#6121`): Source-rights evidence hook (AcqPath integration), JEV versioned advisory contracts, Jev decision-request observability. 9–12 weeks, low comment volume. No new activity.

- **LLM-as-judge evals** (`clawmetry#1619`): **30+ weeks open, 0 PRs.**

- **ClawMetry Dives — AI SQL→Chart** (`clawmetry#999`): **30+ weeks open, 0 PRs.**

- **OpenClaw provider account priority** (`clawmetry#5748`): Connected provider account priority not captured. Free OSS runtime; labeled `severity:medium`. Present since Sep 9, low comment volume.

- **Custom runtime HTTP ingest / OpenClaw event stream** (`clawmetry#34`): Native Event Stream Consumer, blocked on openclaw/openclaw#6467 upstream. **44+ weeks.** The upstream blocker has not moved; worth checking if openclaw has shipped anything against #6467.

---

## Closed-loop themes (we shipped this)

**New since 2026-12-11 (this week):**

- **`#6492`, `#6595`, `#6597` field-failures closed** (Dec 11-13).
- **Stall diagnostics** (`#7057`, `#7068`, merged Dec 11-17): `stall_step` in the payload; wedge check no longer gated on heartbeat age.
- **Custom run ingest** (`#6998`, `#7005`, `#7006`, `#7007`, merged Dec 13-17): token/key reach the run endpoints; docs match released routes.
- **SDK capture** (`#7016`, `#7023`, merged Dec 13): counts OpenAI-compatible endpoint calls, leaves unidentified models unpriced.
- **Governed trace feedback and dataset contracts** (`#7086`, merged Dec 16) and **standalone OTel inspection** (`#7082`).

**Earlier (week of 2026-12-04):**

- **`#6491` Published product verification failure** — CLOSED Dec 6, 78 comments, **7 weeks**. The longest-running reputational issue in the tracker is resolved. No PR was explicitly linked in OSS — the fix likely came from the daemon hardening batch (zombie PIDs, Windows Task Scheduler, plist XML) rather than a single targeted change. This was the top uncomfortable truth for six consecutive weeks.

- **`#6588` daemon_ingest_stalled on Linux (py 3.14)** — CLOSED Dec 8. Part of the daemon hardening batch.

- **Security hardening blitz: bandit ratchet reached zero** (Harden PRs Dec 4–8): Started at 231 findings three weeks ago. The ratchet reached zero on Dec 4. 89 Bandit B608 SQL-fragment and B310 URL-scheme findings swept across every module. This is a category of risk fully closed in one sprint — a genuine security milestone.

- **Win64 kernel32 prototype guards** (`#6871`, `#6872`, `#6873`, merged Dec 5): Declared ctypes `argtypes`/`restype` on Win32 calls that were silently truncating 64-bit HANDLEs. ARCHITECTURE.md lists this as a known hazard class; now fixed across `process_control`, `update_respawn`, and `helpers/system.py`.

- **Runtime processes separated from saved session history** (`#6881`/`#6882`, merged Dec 6): Distinct runtime process observations vs. saved session history in the local Agents roster. Addresses a correctness issue in live-session display.

- **Persisted collector observations in Agents roster** (`#6885`/`#6886`, merged Dec 6): Use persisted runtime observations locally. Companion to the process/history separation.

- **Robot cloud sharing scoped to uploader** (`#6875`/`#6876`, merged Dec 6): Bind robot cloud sharing to uploader and recover aborted collector writes.

- **Broad correctness blitz** (~35 `fix()` PRs, Dec 5–11): alerts, signals, agentops, cohort, cost-windows, delegated-usage, assistant, apikeys, delegated, activity, node-activity, assistant-http, runtime-memory, context-economics, trial, support, pricing, desktop-notify, price-book, trace-stamp, daemon, otel, fleet, mcp-install, egress, mcp, update, process, cli, ram, sync, hooks, phase. This is systematic input-validation and correctness hardening across the entire codebase.

**Carried from prior periods:**

- Custom AI application OTel + trace workspace (`#6777`–`#6815`, merged Dec 1) — 5 feature PRs connecting custom apps with trace workspace, browsable sessions, encrypted history, usage inspection.
- DuckDB 2.0 compatibility (`#6767`, merged Nov 30).
- Archive publishing after daemon restarts (`#6801`, merged Dec 1).
- Windows stall watchdog fix, ChatGPT/Codex support, path traversal containment — all prior weeks.

---

## Quiet noise (likely not signal)

- **Weekly-digest and good-first-issue-scan issues**: Bot-generated operational noise. Not user signal.

- **WO-MON OTLP schema completeness series** (`clawmetry#6071`–`#6075`): The P1 bug (`#5949`) is signal; the five work-order enhancement trackers are internal scope backlog.

- **Bot-plan-only tracking issues** (~22 of the 64 open issues carry `bot-plan-only` or similar): Claude-generated architectural plans waiting for a PR. Real features, not validated external user asks.

- **`#6538` "not working"** — Single user report with no reproduction steps, labeled `needs-info`. Unlikely to yield a targeted fix without follow-up.

---

## Velocity check

| Metric | Value |
|--------|-------|
| OSS PRs merged (last 7 days) | **~141** (93 `fix`, 4 `feat`, 12 `chore`, 10 `build`, 3 `docs`) |
| OSS PRs merged (last 30 days) | **374** (147 `fix`, 36 `Harden`, 8 `feat`) |
| Cloud PRs merged | *not accessible (8th consecutive week)* |
| Open OSS issues | **62** (64 last week) |
| Open field-failure bugs | **2** (4 last week; `#6492`, `#6595`, `#6597` closed) |
| OTLP P1 `#5949` | **14 weeks open, 0 PRs** ⚠️⚠️ |
| Session Replay (`#4814`, `#4815`) | **18 weeks, 0 PRs** ⚠️⚠️ |
| Enterprise readiness cluster | **14 weeks, 0 PRs** ⚠️ |
| Evals (`#1619`), Dives (`#999`), React v2 (`#1492`) | **30+ weeks, 0 PRs** |
| Themes HOT for 2+ weeks without action | Session Replay (18 wks), OTLP P1 (14 wks) |
| Issue→PR latency | Not computable: OSS issues are mostly bot-filed and closed without a linked PR |

**What changed vs last week:**

1. **Three field-failures closed** (`#6492`, `#6595`, `#6597`), but a new Linux stall report (`#7058`) arrived Dec 14.
2. **Stall diagnostics shipped** (`#7057`, `#7068`), aimed at `#6517`/`#7058`.
3. **Custom run ingest documented and fixed** (`#7005`, `#7006`, `#7007`, `#6998`): the documented token/key now reach the run endpoints.
4. **Volume rose** from ~84 to ~141 merged PRs, still dominated by input-guard `fix()` PRs.

**Uncomfortable truths this week:**

1. **Session Replay is week 18.** The 141-PR week shows capacity; none of it went to `#4814`/`#4815`. Note `#4814` carries the `bot-pr-opened` label but no PR is merged or linked — worth checking whether a bot PR is stuck.
2. **OTLP P1 (`#5949`) is week 14.** Merged OTel PRs this week (`#7061`, `#7109`) harden number handling; none address durable acknowledgement or partial-success semantics.
3. **No outside-user signal in OSS.** 0 reactions and 0 `intel-feedback`/`intel-pain` issues across 33 labelled open issues. Prioritisation here reflects maintainer and bot judgment, not measured demand.
4. **Cloud repo inaccessible for 8 consecutive weeks.** Fix the session scope or change the doc's header.

---

## How this list is built

Reads every open `intel-feedback` / `intel-pain` / `bug` / `enhancement` issue across BOTH repos (`vivekchand/clawmetry` and `vivekchand/clawmetry-cloud`), clusters semantically, ranks by reaction count + recency. Cross-references the last 30 days of merged PRs in both repos to detect what's already addressed — in either repo.

This run: **33 open OSS issues carrying a target label analyzed (62 open in total)**, **374 merged OSS PRs** in 30 days (~141 in the last 7); 0 `intel-feedback` / 0 `intel-pain` in OSS — all OSS issue signal is bot-generated or founder-initiated). **Cloud issues inaccessible this run** (7th consecutive week) — carried from 2026-10-02. Cloud repo out of session GitHub scope this run.
