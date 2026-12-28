# AGENTS.md — For AI Coding Agents

> **Before code: write and review the versioned product record** (FLYWHEEL.md section 0c and [docs/PRODUCT_RECORDS.md](./docs/PRODUCT_RECORDS.md)). Requirements and blueprints live in the private clawmetry-cloud records; independent review checks the exact candidate. The requirement is where a change is justified, the blueprint is where it is designed, the code is where it is built -- in that order.
>
> **Read [`FLYWHEEL.md`](./FLYWHEEL.md) first.** It is how you ship a change end to end in this repo (code → PR → green CI → `[RELEASE]` → PyPI → cloud → verified live) and the non-negotiable "done" bar. Then [`CLAUDE.md`](./CLAUDE.md) for the architecture deep-dive. This file is the short "what to do"; those two carry the detail.

## Quick context
ClawMetry is an open-source, real-time observability and governance layer for **33 AI agent runtimes** (OpenClaw, NemoClaw, Goose and Qwen Code free in OSS; Claude Code, Codex, Cursor and 26 more with the Pro plugin). The catalogue is `entitlements.FREE_RUNTIMES | PAID_RUNTIMES`, exported to [`SUPPORTED_RUNTIMES.txt`](./SUPPORTED_RUNTIMES.txt) — the single file every marketing surface and sibling repo reads. Never hardcode the list or the count; regenerate with `python3 scripts/sync_runtime_count.py`. `pip install clawmetry && clawmetry` — zero config, observation by default. It's a Flask app with an embedded, no-build vanilla-JS frontend; a sync daemon ingests filesystem/gateway/OTLP data into a local **DuckDB** store, and the app reads from DuckDB to serve the UI.

## Where new code goes (open-core split)

ClawMetry is open-core — there are **four repos**. Pick the right one *before* writing code; see `FLYWHEEL.md §1b` for the full decision tree.

- **clawmetry** (this repo, public OSS) — the FREE runtime adapters (OpenClaw, NemoClaw, Goose, Qwen Code) + NeMo governance + 24 chat channels + entitlement gate (`clawmetry/entitlements.py`) + license client (`clawmetry/license.py`) + Enterprise feature **endpoints** (entitlement-gated; impl may defer to clawmetry-pro). Examples: `routes/otel_export.py`, `routes/audit.py`.
- **clawmetry-pro** (private; not on public PyPI; shipped via the license-server wheel download) — the 29 gated runtime adapters (Claude Code, Codex, Cursor, …), Pro paid CLI capabilities, advanced-feature implementations. Plugs in via `clawmetry.extensions` entry point.
- **clawmetry-cloud** (private) — cloud SaaS app + license server (`clawmetry-cloud/routes/license.py`) + Stripe + admin + closed-wheel hosting (`wheels/`).
- **clawmetry-landing** (private, public site) — marketing + pricing page + Buy buttons. No gated code.

Quick chooser:
- New runtime adapter → **clawmetry-pro** if the runtime is a commercial vendor product, **this repo** (`clawmetry/adapters/`, `FREE_RUNTIMES`, `sync._FAMILY_ADAPTER_SPECS`) if it is open source. Either way it is inert until it is named in `sync._FAMILY_ADAPTER_SPECS`.
- New Enterprise feature (OTel export, SSO, audit, RBAC) → **OSS** route, gated by `entitlements.allows_feature(...)`.
- New billing/Stripe/license endpoint → **clawmetry-cloud**.
- New pricing/copy/Buy → **clawmetry-landing**.

## The rules that bite
- **Write and review the PRD BEFORE you write code.** Use versioned requirements and blueprints in private clawmetry-cloud, then independent review of the exact candidate against those records. Requirement (problem, who is hurt, non-goals, alternatives rejected, risk accepted) -> blueprint (components, contracts, ADRs) -> code, in that order. A PR that touches product code must link the record or say `No-PRD: <reason>`; CI checks that one of the two is there. Citation checks do not replace product review. Burned 2026-08-25: four changes built first and documented after produced accurate mechanism, zero product context, and three defects a reviewer would have caught -- including a one-click irreversible data delete with no confirmation. (FLYWHEEL.md section 0c and [docs/PRODUCT_RECORDS.md](./docs/PRODUCT_RECORDS.md).)
- **DuckDB-first.** Every feature persists to and reads from the local DuckDB store (`clawmetry/local_store.py`; the daemon owns the writer lock). Reading raw JSONL / logs / `sessions.json` / process stats *inside a request handler* works locally but silently returns empty in cloud — that's a bug, not a shortcut. (FLYWHEEL.md §1.)
- **Per-feature route modules.** New HTTP endpoints go in `routes/<feature>.py` on that feature's Blueprint, not in `dashboard.py`. The old "single file" rule is dead — it broke down at ~33K lines and caused constant PR conflicts. Shared helpers still in `dashboard.py` are reached via late `import dashboard as _d`.
- **No build step, no npm.** The live frontend is `clawmetry/static/css|js/*` + `clawmetry/templates/tabs/*.html`, vanilla JS only. (`dashboard.py` holds exactly one `DASHBOARD_HTML`, which only includes those files. The dead duplicate that used to sit above it was deleted 2026-09-08.) No React/Vue/webpack/vite.
- **Minimal dependencies.** Flask + waitress + cryptography + duckdb. Don't add heavy libraries.
- **Control plane that defaults to observation.** ClawMetry is NOT read-only: it already kills sessions on approval denial (`clawmetry/approvals.py`), signals whole descendant process trees (`clawmetry/process_control.py`), pauses via HITL → proxy `503` (`routes/hitl.py`), blocks and reroutes at the enforcement proxy (`clawmetry/proxy.py`), and does cron CRUD. Never reject a feature as "we're read-only". The live rule is **no surprise writes** — user-initiated or policy-declared, session-scoped, reversible, audited — plus **fail open on entitlement, closed on policy**: a licence error must never stop a customer's agent. (CLAUDE.md Conventions.)
- **Auto-detect everything.** Users should never have to configure anything manually.
- **Never crash on bad input.** Graceful fallbacks plus a logged warning, always.
- **Performance is a cost.** At $9/node/mo, every poller and fetch is money: cache + dedup shared fetches, scope pollers to the active tab. (FLYWHEEL.md ⚡.)

## Common tasks
- **Add an API endpoint:** add it to `routes/<feature>.py` on the feature Blueprint; reach shared helpers via late `import dashboard as _d`.
- **Change the UI:** edit `clawmetry/static/css/dashboard.css`, `clawmetry/static/js/app.js`, or `clawmetry/templates/tabs/*.html` — never the dead inline HTML in `dashboard.py`.
- **Light up a cloud surface:** the OSS daemon adds the data to `sync_system_snapshot`; the cloud renders it with a client-side `cm-cloud-*` interceptor (the cloud server can't decrypt — data is E2E-encrypted). See the cloud repo's `FLYWHEEL.md`.

## Releasing
- **Never hand-edit `__version__` or push a `v*` tag.** Publishing is triggered by merging a separate PR whose title starts with `[RELEASE]`; the workflow then bumps the patch version and uploads to PyPI. Full procedure in FLYWHEEL.md §5.

## Conventions
- Follow [`docs/STE100_WRITING.md`](./docs/STE100_WRITING.md) for all English explanations that ClawMetry writes. Run `python3 scripts/check_english.py`. Preserve source evidence and technical meaning. A passing mechanical check is not full ASD-STE100 compliance; track remaining work in `docs/STE100_COVERAGE.md`.
- `snake_case` functions, `PascalCase` classes, `SCREAMING_SNAKE_CASE` constants.
- No em-dashes / double-dashes in user-facing copy (banners, marketing). Code comments + PR text are fine.
- Don't store user data outside the local machine; cloud sync is E2E-encrypted and the cloud only ever holds opaque blobs.
- Keep business/revenue/funnel/pricing docs out of this public repo — they go in the private `clawmetry-cloud` repo. (FLYWHEEL.md §2.)

## Refactor guardrails (Phase 0, Dec 2026)

- **File-size budget.** No hand-written source file over **100 KB or 2,500 lines**. Check locally with `python3 scripts/check_file_sizes.py`. Files already over budget are listed in `scripts/file_size_exemptions.txt` and may shrink but never grow (the ratchet). No new code goes into an over-budget file; new endpoints go in `routes/<feature>.py`, not in `dashboard.py`.
- **Route map is a contract.** `tests/test_route_map_snapshot.py` diffs the live `app.url_map` (default config) against `tests/route_map_golden.txt`. A refactor PR must leave it unchanged; a PR that intentionally changes routes regenerates it (`python3 tests/gen_route_map.py`) and says so in the PR description.
- **Import boundaries.** Route modules reach `dashboard.py` helpers only via the documented late-import bridge list in `scripts/import_boundary_allowlist.txt`; the list shrinks as the monolith split lands. Check with `python3 scripts/check_import_boundaries.py`.
- **PR norms for refactor work.** Target 400 changed lines or fewer; hard cap 800, except `[MOVE]` PRs (moves only, may be larger). A move and a fix are two PRs, in that order. Every refactor PR description states what moved, what did not, the route-map diff (or "route map unchanged"), and the tests run.
- **Definition of done for a refactor PR.** Diff is moves/deletions only; route map unchanged or its diff is the stated purpose; full suite green in CI; size lint shows the monolith smaller and no new over-budget file; coverage on the moved module no lower than the recorded baseline; a second reviewer checked specifically for accidental behaviour change.
- **Verifying CI from the agent VM.** Check-run endpoints can be restricted on the private sibling repos; poll the PR's `mergeable_state` (`unstable` = running, `clean` = required checks passed, `blocked`/`dirty` = stop). Never merge on `unstable` and never force-merge a PR whose checks could not be observed; for security fixes and releases a human confirms on the Checks tab.
