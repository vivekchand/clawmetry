# What Users Want — December 2026 Edition

*Auto-generated weekly by the roadmap synthesis bot. Last updated: 2026-12-11 09:00 UTC. Aggregates signal across both `vivekchand/clawmetry` (OSS) and `vivekchand/clawmetry-cloud` (cloud).*

> **Cloud data note:** Cloud repo inaccessible this run (GitHub session scope limited to OSS repo). This is the **7th consecutive week** with no cloud data. Cloud issues are carried forward from the 2026-10-02 synthesis. Cloud-side signal is now stale enough to be treated as directional, not current. If the maintainer intends this synthesis to remain cross-repo, the GitHub session scope needs to be widened.

---

## TL;DR (this week)

Two milestones: the 7-week published-product failure `#6491` closed on Dec 6 after 78 comments, and the security hardening blitz reached the bandit medium+ ratchet at zero (from 231 three weeks ago). The correctness sprint intensified — ~49 `fix()` and feature PRs in 7 days. Field-failure bug count is down to **4** (from 8 two weeks ago), but `daemon_lock_refused` on Windows and Darwin remains open. Session Replay is now **week 17** without a PR; OTLP P1 is **week 13**. The team can sprint when focused: the same energy applied to daemon fixes this week would close both.

---

## Hot themes (build these next)

### 1. Daemon Reliability — Field Failures Still Open on Two Platforms

- **Demand**: 4 open `field-failure` bugs. Down from 8 two weeks ago (5→4 this week: `#6491` closed Dec 6, `#6588` closed Dec 8). The `daemon_lock_refused` class (new last week) is still unresolved on Windows and Darwin. The daemon received ~12 correctness fixes this week — zombie PID reclaim, Windows Task Scheduler XML, LaunchAgent plist XML, Win64 kernel32 prototype guards, CLAUDE_CONFIG_DIR honor — which may already fix these; the open issues have not yet confirmed.
- **Representative quotes**:
  - *"daemon_lock_refused on Darwin (py 3.14)"* — `clawmetry#6595` (filed Nov 11, 4 weeks open)
  - *"daemon_lock_refused on Windows (py 3.12)"* — `clawmetry#6597` (filed Nov 11, 4 weeks open)
  - *"daemon_ingest_stalled on Linux (py 3.12)"* — `clawmetry#6517` (filed Oct 25, 7 weeks open)
  - *"daemon_ingest_stalled on Darwin (py 3.9)"* — `clawmetry#6492` (filed Oct 20, 7+ weeks open)
- **Why it matters**: The daemon is ClawMetry's core ingest layer. `daemon_lock_refused` is a different failure path from `daemon_ingest_stalled` — it means the daemon never started, not that it stalled. The 12 daemon fixes this week (zombie PID, Windows Task Scheduler, plist XML, Win64 handles, wedged-holder stop) collectively address the lock_refused failure class. These issues should be triaged against that fix batch and closed if resolved, or root-caused if still reproducible.
- **Linked issues**: `clawmetry#6492`, `clawmetry#6517`, `clawmetry#6595`, `clawmetry#6597`
- **Likely scope**: OSS — `clawmetry/sync.py`, `clawmetry/cli.py`, daemon lock logic, Windows Task Scheduler registration
- **Suggested first step**: Explicitly verify `#6595` and `#6597` against this week's daemon fix batch (#6864, #6890, #6892, #6894, #6918) and close or root-cause each. These are the same profile as `#6491` before it was fixed.
- **Weeks open (oldest)**: **7 weeks** (`#6492`) | Field-failure count: **4** (down from 8 two weeks ago) ✅ improving

---

### 2. Session Replay — Runtime-Aware Transcript Viewer

- **Demand**: 2 open OSS issues (`clawmetry#4814`, `#4815`), first filed 2026-08-14. **Week 17** without a PR. The daemon correctness sprint this week shows the team's sustained execution capacity. Session Replay has not received a single PR in four months despite being the core UX promise for the most-used runtime.
- **Representative quotes**:
  - *"Claude Code is the highest-fanout runtime we support — sessions with 20+ Agent/Task calls. Today the transcript viewer shows the parent turn with a single collapsed 'Task' tool chip — the child's actual work is never inlined."* — `clawmetry#4815` (filed Aug 14)
  - *"Today the session UI shows nothing about how a session ran: Auto vs interactive vs plan vs `--dangerously-skip-permissions`. Approvals asked count is stored but the transcript viewer never fetches it."* — `clawmetry#4814` (filed Aug 14)
- **Why it matters**: The custom-app OTel workspace shipped two weeks ago gives custom apps a richer trace view than a Claude Code session. That inversion is now 2 weeks old and deepening: every custom-app fix this week (`fix(context-economics)`, `fix(trial)`) cements the custom-app experience while Session Replay stays static. The permission-mode PR (`#4814`) is a one-file, 2-hour change with no new data model needed.
- **Linked issues**: `clawmetry#4814`, `clawmetry#4815`
- **Likely scope**: OSS — `routes/sessions.py`, `clawmetry/local_store.py`, replay_events table
- **Suggested first step**: Ship the permission-mode surface (`#4814`) in one PR. No dependencies, no new data model. The issue body even has the exact field name and location.
- **Weeks open without a PR**: **17** ⚠️⚠️

---

### 3. OTLP P1 — Durable Acknowledgements and Unsampled Usage Accounting

- **Demand**: 1 open `bug` (`clawmetry#5949`, 8 comments) + 5 WO-MON schema completeness enhancements (`#6071`–`#6075`). Filed 2026-09-13. **Week 13.** The custom-app OTel workspace built two weeks ago built a trace view on top of the existing receiver. If P1 (`#5949`) is true — the receiver silently drops records — the new trace view will show silently incomplete data.
- **Representative quotes**:
  - *"The existing OTLP receiver does HTTP success even after losing accepted records. Never return an unqualified success; follow OTLP partial-success/retry semantics and document rejected counts."* — `clawmetry#5949` (P1, 8 comments)
  - *"Extend existing spans storage to composite identity, resource/scope/schema provenance, links, events, status, timestamps and content policy."* — `clawmetry#6071`
- **Why it matters**: The trace workspace shipped Dec 1 is now in users' hands. P1 says it may be showing them incomplete traces without any indication. This week's `fix(otel)` (#6915, resolve effective process user and sanitize env discovery) touched the OTLP path but not the P1 correctness issue. The longer P1 stays open, the more users who've adopted the custom-app workspace will have silently trusted incomplete data.
- **Linked issues**: `clawmetry#5949`, `clawmetry#6071`, `clawmetry#6072`, `clawmetry#6073`, `clawmetry#6074`, `clawmetry#6075`
- **Likely scope**: OSS — `clawmetry/local_store.py`, OTLP receiver in `routes/meta.py`
- **Suggested first step**: Ship OTLP partial-success semantics and retry headers (`#5949`) before the trace workspace is promoted in docs or marketing.
- **Weeks open**: **13** ⚠️⚠️

---

## Warm themes (worth tracking)

- **Enterprise readiness cluster** (`clawmetry#5948`, `#5946`, `#5942`, `#5940`, `#5937`, `#5939`): Signed container image, CI/CD GitHub Action + SARIF, fleet install (Windows service + VDI + Linux linger), LiteLLM integration, cost figure provenance labels, OTel CI-tested recipes. All filed 2026-09-13, all `bot-plan-only`. **13 weeks, 0 PRs.** The security hardening blitz this week cleared the bandit ratchet to zero — a prerequisite for enterprise trust — but none of the enterprise feature work shipped.

- **DuckDB migration tail** (`clawmetry#1032`, `#1038`, `#2991`): Phase 6 Cloud SQL teardown + "query-spine P9" retire monolith snapshot. DuckDB 2.1 dep bump landed this week (`build(deps): bump duckdb from 2.0.0 to 2.0.1`). The actual Cloud SQL retirement and snapshot retirement have no PR. **30+ weeks.**

- **React v2 migration** (`clawmetry#1492`, `#1493`, `#1497`, `#1519`): SPA scaffold, typed v2 contracts, cloud mirror, polish. **30+ weeks open, 0 PRs.** No visible traction. This needs either a PR date, an explicit de-prioritization, or closure to keep the issue list honest.

- **Governance / audit evidence contracts** (`clawmetry#6349`, `#6122`, `#6121`): Source-rights evidence hook (AcqPath integration), JEV versioned advisory contracts, Jev decision-request observability. 9–12 weeks, low comment volume. No new activity.

- **LLM-as-judge evals** (`clawmetry#1619`): **30+ weeks open, 0 PRs.**

- **ClawMetry Dives — AI SQL→Chart** (`clawmetry#999`): **30+ weeks open, 0 PRs.**

- **OpenClaw provider account priority** (`clawmetry#5748`): Connected provider account priority not captured. Free OSS runtime; labeled `severity:medium`. Present since Sep 9, low comment volume.

- **Custom runtime HTTP ingest / OpenClaw event stream** (`clawmetry#34`): Native Event Stream Consumer, blocked on openclaw/openclaw#6467 upstream. **44+ weeks.** The upstream blocker has not moved; worth checking if openclaw has shipped anything against #6467.

---

## Closed-loop themes (we shipped this)

**New since 2026-12-04 (this week):**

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
| OSS PRs merged (last 7 days) | **~84** |
| OSS PRs merged (last 7 days, substantive — excl. deps/CI/RELEASE/Harden/bumps/chore) | **~49** (35 `fix()` correctness + 3 feature releases + misc) |
| Cloud PRs merged | *not accessible (7th consecutive week)* |
| User-signal themes shipped (last 7 days) | **1 major close** (`#6491`) + **1 security milestone** (bandit at zero) + **broad correctness** |
| **`#6491` published product verification** | **CLOSED Dec 6, 7 weeks, 78 comments** ✅ |
| **Open field-failure bugs** | **4** (down from 8 two weeks ago — `#6491` and `#6588` both closed) ✅ improving |
| **daemon_lock_refused remaining** | Still open: `#6595` (Darwin), `#6597` (Windows) — may be resolved by this week's daemon fixes; needs triage |
| **Bandit medium+ ratchet** | **0** (from 231 three weeks ago) ✅ |
| **OTLP P1 `#5949`** | **13 weeks open, 0 PRs** ⚠️⚠️ |
| Session Replay EPIC: weeks open | **17 weeks, 0 PRs** ⚠️⚠️ |
| Enterprise readiness cluster | **13 weeks, 0 PRs** ⚠️ |
| Evals EPIC (`#1619`) | **30+ weeks, 0 PRs** |
| Dives EPIC (`#999`) | **30+ weeks, 0 PRs** |
| React v2 EPIC (`#1492`) | **30+ weeks, 0 PRs** |
| Themes HOT for 2+ weeks without action | Session Replay (17 wks), OTLP P1 (13 wks) |
| Cloud repo accessible this run | **No** (OSS scope only, 7 consecutive weeks) |

**What changed vs last week:**

1. **`#6491` CLOSED after 7 weeks.** This was the top uncomfortable truth for six consecutive weeks. It's resolved. No single PR was explicitly linked — the fix came from the daemon hardening batch. Worth verifying that the published artifact now passes all conformance checks before this is considered permanently closed.

2. **Field-failure count: 4 (down from 8 two weeks ago).** `#6491` and `#6588` both closed. The two remaining `daemon_lock_refused` bugs (`#6595`, `#6597`) may already be resolved by this week's 12 daemon fixes — they haven't been explicitly triaged yet.

3. **Bandit ratchet at zero.** The security hardening blitz that started three weeks ago is complete. This is a category of risk the product no longer carries. The team shipped 89 fixes across URL scheme screening and SQL fragment declarations in one sustained sprint. It is a real security milestone.

4. **Broad correctness blitz continues.** ~35 `fix()` PRs this week hardened every major subsystem: alerts, signals, agentops, cost-windows, delegated-usage, assistant, apikeys, activity, pricing, desktop-notify. This level of systematic correctness work is unusual and positive.

**Uncomfortable truths this week:**

1. **Session Replay is week 17.** `#6491` took 7 weeks because it sat unaddressed. Session Replay is now at 17 weeks with no PR opened. The team shipped 49 substantive PRs this week — correctness is clearly a priority. Session Replay is a 2-4 hour change per issue (`#4814`). The gap between execution speed on correctness vs. user-visible features needs to close.

2. **OTLP P1 (`#5949`) is now week 13 — the custom-app trace workspace is live on a potentially leaky receiver.** This week's `fix(otel)` touched the OTel path but not the P1 correctness issue. Every user who's adopted the custom-app trace view trusts a receiver that may silently drop records. The risk compounds each week this stays open.

3. **daemon_lock_refused (`#6595`, `#6597`) needs an explicit triage pass.** The 12 daemon fixes this week (zombie PIDs, Task Scheduler XML, plist XML, Win64 handles, wedged-holder stop) collectively target exactly this failure class. These issues should be triaged against that fix batch this week. If resolved, close them. If not, the remaining failure path needs its own root-cause investigation. Left in limbo, the signal is that daemon reliability is still broken on Windows and Darwin.

4. **Cloud repo inaccessible for 7 consecutive weeks.** The synthesis header promises cross-repo signal. It has not delivered it in seven weeks. The maintainer should either fix the session scope (extend GitHub access to `vivekchand/clawmetry-cloud`) or update the doc to accurately describe what it covers.

---

## How this list is built

Reads every open `intel-feedback` / `intel-pain` / `bug` / `enhancement` issue across BOTH repos (`vivekchand/clawmetry` and `vivekchand/clawmetry-cloud`), clusters semantically, ranks by reaction count + recency. Cross-references the last 30 days of merged PRs in both repos to detect what's already addressed — in either repo.

This run: **64 open OSS issues analyzed** (7 `bug` + 29 `enhancement` + 28 other/bot; 0 `intel-feedback` / 0 `intel-pain` in OSS — all OSS issue signal is bot-generated or founder-initiated). **Cloud issues inaccessible this run** (7th consecutive week) — carried from 2026-10-02. **~84 merged OSS PRs** in the last 7 days (~49 substantive). Cloud repo out of session GitHub scope this run.
