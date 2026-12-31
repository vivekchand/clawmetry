# ClawMetry module map

> GENERATED FILE, do not edit by hand. Regenerate with
> `python3 scripts/gen_module_map.py` (CI fails on drift via
> `tests/test_module_map_drift.py`).

411 modules, 98 Flask blueprints. `CLAUDE.md` carries a short curated table of the ones you reach for most often; this is the whole list.

Size bands are deliberately coarse so this file does not churn on every PR: **small** is under 200 lines, **medium** under 1k, **large** under 5k, **huge** is 5k and up.

The **Serves** column is the URL space a module owns, collapsed to two path segments. A blank one means the module registers no routes of its own (it is a library, or its rules are built dynamically).

## Top level

The Flask app itself plus the optional SQLite time-series companion.

| Module | Size | Purpose |
|---|---|---|
| `dashboard.py` | huge | ClawMetry - See your agent think. |
| `history.py` | medium | ClawMetry History - Time-series data collection and storage. |

## HTTP routes (`routes/`)

One module per feature, each owning one or more Flask blueprints. New endpoints go here, never in `dashboard.py`.

| Module | Size | Blueprints | Serves | Purpose |
|---|---|---|---|---|
| `routes/_dedupe.py` | small |  |  | sibling-dedupe helper for v3 event sums (issue #1451). |
| `routes/activity.py` | small | `bp_activity` | `/api/activity` | Persisted activity transports; source logs are only read by the daemon. |
| `routes/advisor.py` | medium | `bp_advisor` | `/api/advisor` | ClawMetry Advisor: natural-language Q&A over your agent. |
| `routes/agentops.py` | small | `bp_agentops` | `/api/agentops`, `/api/ground-truth` | the AgentOps scorecard and the ground-truth endpoint. |
| `routes/agents.py` | medium | `bp_agents` | `/api/agents` | Multi-agent adapter endpoints. |
| `routes/alerts.py` | large | `bp_alerts`, `bp_budget` | `/api/_harness`, `/api/agents`, `/api/alert-channels`, `/api/alerts`, `/api/budget`, `/api/emergency-stop` | Budget + Alerts endpoints. |
| `routes/apikeys_admin.py` | small | `bp_apikeys_admin` | `/api/apikeys` | create, list and revoke the node's API keys. |
| `routes/approval_routing.py` | small | `bp_approval_routing` | `/a`, `/a/decide`, `/api/approvals` | OSS stub after the impl moved to clawmetry-pro. |
| `routes/asimov.py` | small | `bp_asimov` | `/api/asimov`, `/asimov` | Free, persisted Asimov evidence. |
| `routes/assets.py` | small | `bp_assets` | `/api/assets` | OSS asset registry API. |
| `routes/assistant.py` | small | `bp_assistant` | `/api/assistant` | Local Assistant JSON/SSE interface backed by the single daemon executor. |
| `routes/attention.py` | medium | `bp_attention` | `/api/attention`, `/api/hooks` | "which of my agents needs me right now". |
| `routes/attribution.py` | small | `bp_attribution` | `/api/delivery` | the Delivery read API. |
| `routes/audit.py` | medium | `bp_audit` | `/api/audit-log` | Enterprise audit-log query and export endpoints. |
| `routes/autonomy.py` | medium | `bp_autonomy` | `/api/autonomy` | Autonomy Score endpoint. |
| `routes/bench.py` | medium | `bp_bench` | `/api/bench` | Harness Engineering tab endpoints (Blueprint: Harness Benchmarks & Comparison; REQ-HB-001..007). |
| `routes/bootstrap.py` | small | `bp_bootstrap` | `/api/bootstrap` | "First Contact" bootstrap artifact endpoints. |
| `routes/brain.py` | large | `bp_brain` | `/api/brain`, `/api/brain-history`, `/api/brain-stream`, `/api/llm-call-timeline` | Brain event feed endpoints. |
| `routes/capability_gaps.py` | small | `bp_capability_gaps` | `/api/capability-gaps` | Capability-gap read API (#5412). |
| `routes/channels.py` | large | `bp_channels` | `/api/channel`, `/api/channel-delivery-health`, `/api/channels` | Per-channel adapter endpoints. |
| `routes/cohort.py` | medium | `bp_cohort` | `/api/cohort-compare`, `/api/sessions` | Cohort compare and similar runs (WO-60; requirement "Cohort compare and similar runs", REQ-COH-001..004). |
| `routes/compliance.py` | small | `bp_compliance` | `/api/compliance` | OSS stub after the impl lives in clawmetry-pro. |
| `routes/components.py` | large | `bp_components` | `/api/component` | Per-panel component detail endpoints. |
| `routes/context_economics.py` | small | `bp_context_economics` | `/api/context-coverage`, `/api/context-economics` | context-window economics (PRD P1-2). |
| `routes/crons.py` | large | `bp_crons` | `/api/agent-intentions`, `/api/cron`, `/api/cron-health`, `/api/cron-run-log`, `/api/crons` | Cron CRUD + health + run-log endpoints. |
| `routes/dashboards.py` | small | `bp_dashboards` | `/api/dashboard` | Saved dashboard HTTP contracts using the node's shared Assistant service. |
| `routes/delegated.py` | small | `bp_delegated` | `/api/cursor`, `/api/delegated-usage` | Connect a Cursor account from the dashboard, and read delegated usage. |
| `routes/device.py` | medium | `bp_device` | `/api/device`, `/device-preview` | Device snapshot — a compact, screen-sized JSON for hardware companions. |
| `routes/dives.py` | medium | `bp_dives` | `/api/dives` | ClawMetry Dives: NL-to-SQL-to-chart over the local DuckDB store. |
| `routes/error_groups.py` | small | `bp_error_groups` | `/api/error-triage` | Entitled recurring-error reads over the shared encrypted query contract. |
| `routes/evals.py` | medium | `bp_evals` | `/api/evals`, `/api/evaluators` | Eval (LLM-as-judge) endpoints. |
| `routes/extensions.py` | small | `bp_extensions` | `/api/extensions` | diagnostic introspection for the entry-point plugin loader. |
| `routes/fleet_history.py` | medium | `bp_fleet` | `/api/nodes`, `/fleet` | Multi-node fleet endpoints. |
| `routes/govern.py` | medium | `bp_govern` | `/api/govern` | agent identity: a principal you can attach things to. |
| `routes/guard.py` | large | `bp_guard` | `/api/guard` | Guard — live session control and enforcement policies. |
| `routes/harness.py` | small | `bp_harness` | `/api/harness` | ``bp_harness`` — the per-harness custom-tab API. |
| `routes/health.py` | large | `bp_health` | `/api/_internal`, `/api/agent-presence`, `/api/authority-violations`, `/api/backups`, `/api/config-diagnostics`, `/api/diagnostics`, `/api/doctor-findings`, `/api/gateway-health`, `/api/handler-latency`, `/api/health`, `/api/health-stream`, `/api/heartbeat-ping`, `/api/heartbeat-status`, `/api/heatmap`, `/api/loop-detection`, `/api/loop-signals`, `/api/mcp-stats`, `/api/rate-limits`, `/api/reliability`, `/api/sandbox-status`, `/api/security-threats`, `/api/service-status`, `/api/system-health`, `/api/version-health`, `/healthz` | Health / reliability / diagnostics / rate-limits endpoints. |
| `routes/heartbeat.py` | medium | `bp_heartbeat` | `/api/heartbeat`, `/api/heartbeat-loops` | Heartbeat liveness panel API endpoint (#686). |
| `routes/hitl.py` | medium | `bp_hitl` | `/api/hitl` | Human-in-the-loop (HITL) pause API. |
| `routes/hooks.py` | large | `bp_hooks` | `/api/hooks`, `/api/lifecycle`, `/api/sessions` | local receiver for runtime pre-tool hooks. |
| `routes/improve.py` | small | `bp_improve` | `/api/improve` | Read-only guidance evidence, shared with the encrypted daemon snapshot. |
| `routes/infra.py` | large | `bp_config`, `bp_logs`, `bp_memory`, `bp_security` | `/api/automation-analysis`, `/api/context-anatomy`, `/api/cost-optimization`, `/api/cost-optimizer`, `/api/file`, `/api/flow`, `/api/flow-events`, `/api/llmfit`, `/api/logs`, `/api/logs-stream`, `/api/memory`, `/api/memory-access`, `/api/memory-analytics`, `/api/memory-files`, `/api/memory-rag`, `/api/numbat`, `/api/security` | Infrastructure / security / config / logs endpoints. |
| `routes/insights.py` | medium | `bp_insights` | `/api/insights`, `/insights` | Weekly Insights Digest endpoints. |
| `routes/inventory.py` | medium | `bp_inventory` | `/api/inventory` | Agent Inventory tab API. |
| `routes/investigations.py` | small | `bp_investigations` | `/api/guard`, `/api/investigation` | Guard investigations backed by the shared encrypted query contract. |
| `routes/local_query.py` | large | `bp_local_query` | `/__local_query__`, `/api/local` | coherent local query API over the DuckDB store. |
| `routes/meta.py` | large | `bp_auth`, `bp_cloud_relay`, `bp_gateway`, `bp_otel`, `bp_otlp_traces`, `bp_version`, `bp_version_impact` | `/.well-known/security.txt`, `/api/anon-auth-fail-ping`, `/api/auth`, `/api/cloud`, `/api/export`, `/api/gw`, `/api/install-age`, `/api/otel`, `/api/otel-status`, `/api/setup-prompt`, `/api/update`, `/api/version`, `/api/version-impact`, `/auth`, `/v1/logs`, `/v1/metrics`, `/v1/traces` | Auth / gateway / OTLP / version / version-impact. |
| `routes/nemoclaw.py` | small | `bp_nemoclaw` | `/api/nemoclaw` | OSS stub after the impl moved to clawmetry-pro. |
| `routes/node_activity.py` | small | `bp_node_activity` | `/api/node-activity` | Stored node observations and typed, local-origin governance operations. |
| `routes/onboarding.py` | medium | `bp_onboarding` | `/api/account`, `/api/onboarding` | the first-run onboarding gate state machine. |
| `routes/org_analytics.py` | small | `bp_org_analytics` | `/api/org-analytics` | OSS stub after the impl lives in clawmetry-pro. |
| `routes/otel_export.py` | medium | `bp_otel_export` | `/api/otel` | Pro+ OTel/OTLP export. |
| `routes/overview.py` | large | `bp_overview` | `/api/activity-heatmap`, `/api/channels`, `/api/cloud-cta`, `/api/cloud-proxy`, `/api/device`, `/api/health-timeline`, `/api/overview`, `/api/prompt-errors`, `/api/sync`, `/api/timeline` | Main-dashboard endpoints. |
| `routes/paywall_lifecycle.py` | small |  |  | the paywall beacons that reach the funnel. |
| `routes/physical_ai.py` | small | `bp_physical_ai` | `/api/physical-ai`, `/physical-ai` | Free, persisted Physical AI evidence. |
| `routes/plugins.py` | medium | `bp_plugins` | `/api/plugins` | Plugin registry: unified view of installed plugins (#692). |
| `routes/policy.py` | medium | `bp_policy` | `/api/approvals`, `/api/approvals-audit`, `/api/policy`, `/api/tool-policy` | tool-policy + sandbox + exec-approval audit (PRD P1-1). |
| `routes/pricing.py` | medium | `bp_pricing` | `/api/pricing` | the price book API (REQ-OBS-CEA-024, issue #5936). |
| `routes/projects.py` | medium | `bp_projects` | `/api/projects` | project attribution and per-project budgets (REQ-OBS-PRJ-001). |
| `routes/public_api.py` | medium | `bp_public_api` | `/api/q` | the keyed, cross-origin read API custom UIs use. |
| `routes/quality.py` | medium | `bp_quality` | `/api/quality` | the Quality tab endpoint. |
| `routes/readiness.py` | small | `bp_readiness` | `/api/repo-readiness` | ``bp_readiness`` — repo AI-readiness. |
| `routes/reasoning.py` | medium | `bp_reasoning` | `/api/reasoning` | Reasoning chain viewer endpoint. |
| `routes/reports.py` | medium | `bp_reports` | `/api/reports`, `/reports`, `/reports/export.csv` | ClawMetry Reports: markdown + embedded DuckDB SQL. |
| `routes/review.py` | medium | `bp_review` | `/api/review` | decision sampling review surface (issue #1615). |
| `routes/rules.py` | small | `bp_rules` | `/api/v2` | Rule Builder backend endpoints. |
| `routes/runtime_ingest.py` | small | `bp_runtime_ingest` | `/api/v1` | OSS stub after the impl moved to clawmetry-pro. |
| `routes/runtime_memory.py` | small | `bp_runtime_memory` | `/api/runtimes` | Per-runtime Memory & Skills browser API. |
| `routes/scheduler.py` | small | `bp_scheduler` | `/api/run-ledger` | OpenClaw run-ledger + queue-lane endpoints. |
| `routes/selfconfig.py` | medium | `bp_selfconfig` | `/api/selfconfig` | Self-configuration diff viewer endpoints. |
| `routes/selfdiag.py` | small | `bp_selfdiag` | `/api/self-reports` | Agent self-diagnostics read API (WO-59). |
| `routes/selfevolve.py` | small | `bp_selfevolve` | `/api/selfevolve` | OSS stub after the impl moved to clawmetry-pro. |
| `routes/selfhosted_ingest.py` | medium | `bp_selfhosted` | `/api/approvals`, `/api/cloud`, `/api/export`, `/api/ingest`, `/api/register`, `/api/selfhosted`, `/auth`, `/ingest/autonomy`, `/ingest/cache`, `/ingest/events`, `/ingest/heartbeat`, `/ingest/logs`, `/ingest/memory`, `/ingest/sessions`, `/ingest/stream`, `/ingest/system-snapshot`, `/selfhosted` | ClawMetry Enterprise self-hosted ingest API. |
| `routes/sessions.py` | huge | `bp_sessions` | `/api/agents`, `/api/authority`, `/api/compactions`, `/api/cost-split`, `/api/delegation-tree`, `/api/error-triage`, `/api/export`, `/api/fallbacks`, `/api/live-sessions`, `/api/orchestration`, `/api/orchestration-summary`, `/api/outcomes`, `/api/replay-tree`, `/api/run-compare`, `/api/session-errors`, `/api/session-governance`, `/api/session-insight`, `/api/session-lineage`, `/api/session-model-journey`, `/api/session-orchestration`, `/api/session-tools`, `/api/sessions`, `/api/spans`, `/api/subagents`, `/api/task-runs`, `/api/transcript`, `/api/transcript-events`, `/api/transcript-page`, `/api/transcripts`, `/api/waste-summary` | Session / transcript / sub-agent API endpoints. |
| `routes/signals.py` | medium | `bp_signals` | `/api/briefs`, `/api/signals` | Behaviour Signals read API (WO-58). |
| `routes/skills.py` | medium | `bp_skills` | `/api/skills` | Skills fidelity telemetry endpoints (GH #687). |
| `routes/sla.py` | medium | `bp_sla` | `/api/sla` | SLA policy CRUD, compliance status, and breach firing. |
| `routes/spend_flow.py` | small | `bp_spend_flow` | `/api/spend-flow` | node-wide AI spend flow (the "where does the money go" Sankey). |
| `routes/support.py` | medium | `bp_support` | `/api/bug-report` | "Report a bug" intake for the local dashboard. |
| `routes/tool_catalog.py` | medium | `bp_tool_catalog` | `/api/mcp-servers`, `/api/tool-catalog` | interactive tool catalog + provenance (PRD P1-3). |
| `routes/tracing.py` | large | `bp_tracing` | `/api/trace`, `/api/traces` | Phoenix/Arize-style tracing endpoints. |
| `routes/trail.py` | small | `bp_trail` | `/api/trail` | decision-trail coverage, declared per runtime. |
| `routes/trial.py` | medium | `bp_trial` | `/api/trial` | Local free-trial activation. |
| `routes/turn_anatomy.py` | medium | `bp_turn_anatomy` | `/api/turn-anatomy` | per-turn anatomy waterfall (PRD P0-3). |
| `routes/update_check.py` | large | `bp_update_check` | `/api/update-check` | Auto-update checker with changelog notification. |
| `routes/usage.py` | huge | `bp_usage` | `/api/activity-today`, `/api/anomalies`, `/api/efficiency`, `/api/forward-progress`, `/api/model-attribution`, `/api/nemo-cap-status`, `/api/runtime-summary`, `/api/sessions`, `/api/skill-attribution`, `/api/skills`, `/api/token-attribution`, `/api/token-velocity`, `/api/usage` | Usage / analytics / anomaly / attribution endpoints. |
| `routes/workspaces.py` | small | `bp_workspaces` | `/api/workspaces` | Multi-profile OpenClaw workspace discovery + switcher. |

## Entitlement route package (`routes/entitlement/`)

The entitlement API surface, split from a single 47k-line file into a package: a shared helpers module holds the blueprint and helpers; eight endpoint files hold the 434 route handlers.

| Module | Size | Blueprints | Serves | Purpose |
|---|---|---|---|---|
| `routes/entitlement/_endpoints_01.py` | large |  | `/api/entitlement` | endpoint handlers api_entitlement .. |
| `routes/entitlement/_endpoints_02.py` | large |  | `/api/entitlement` | endpoint handlers api_entitlement_missing_features_at_path .. |
| `routes/entitlement/_endpoints_03.py` | large |  | `/api/entitlement`, `/api/features`, `/api/license`, `/api/runtimes`, `/api/tiers` | endpoint handlers api_entitlement_min_tier .. |
| `routes/entitlement/_endpoints_04.py` | large |  | `/api/entitlement`, `/api/license`, `/api/paywall` | endpoint handlers api_license_state_at .. |
| `routes/entitlement/_endpoints_05.py` | large |  | `/api/entitlement` | endpoint handlers api_entitlement_next_tier_spec .. |
| `routes/entitlement/_endpoints_06.py` | large |  | `/api/entitlement` | endpoint handlers api_entitlement_feature_catalog_at_path_batch .. |
| `routes/entitlement/_endpoints_07.py` | large |  | `/api/entitlement` | endpoint handlers api_entitlement_lock_reason_at_path .. |
| `routes/entitlement/_endpoints_08.py` | large |  | `/api/entitlement` | endpoint handlers api_entitlement_min_tier_for_features_batch .. |
| `routes/entitlement/_endpoints_09.py` | medium |  | `/api/entitlement` | endpoint handlers api_entitlement_has_capacity_batch, api_entitlement_has_capacity_batch_at. |
| `routes/entitlement/_shared.py` | huge | `bp_entitlement` |  | imports, constants, the blueprint and every non-handler helper the endpoint modules call. |

## Shared helpers (`helpers/`)

Helpers extracted out of `dashboard.py`. Route modules still reach the ones that have not moved yet via a late `import dashboard as _d`.

| Module | Size | Blueprints | Serves | Purpose |
|---|---|---|---|---|
| `helpers/gateway.py` | medium |  |  | OpenClaw gateway WebSocket RPC + HTTP invoke client. |
| `helpers/hardware.py` | small |  |  | Real host hardware detection (CPU / cores / RAM / backend). |
| `helpers/logs.py` | medium |  |  | Filesystem helpers for OpenClaw log discovery + tail + grep. |
| `helpers/node_store.py` | small |  |  | Is the DuckDB this process can open actually *a node's* store? |
| `helpers/openapi.py` | medium | `bp_openapi` | `/api/docs`, `/openapi.json` | auto-generate an OpenAPI 3.1 spec from Flask routes. |
| `helpers/pricing.py` | small |  |  | Pure helpers for mapping model names to providers. |
| `helpers/server.py` | small |  |  | Server-startup helpers for dashboard.py. |
| `helpers/streams.py` | small |  |  | Bounded SSE client accounting. |
| `helpers/system.py` | medium |  |  | Portable system uptime helpers. |

## Package (`clawmetry/`)

The pip-installable package: CLI, sync daemon, DuckDB store, detectors, enforcement and the free runtime adapters.

| Module | Size | Purpose |
|---|---|---|
| `clawmetry/_gate.py` | medium | Shared 402 ``upgrade_required`` decorator for entitlement-gated routes. |
| `clawmetry/_paywall.py` | medium | Shared 402 ``upgrade_required`` body builder for OSS stub blueprints. |
| `clawmetry/_paywall_events.py` | large | In-process rolling store for ``POST /api/paywall/event`` client beacons. |
| `clawmetry/activity_store.py` | small | Bounded replay of committed event changes, independent of source clocks. |
| `clawmetry/agent_inventory.py` | large | Agent supply chain: what each agent runtime loads from disk, and what changed. |
| `clawmetry/agentops_metrics.py` | medium | AgentOps window metrics: latency, handoffs, guardrails, review, ground truth. |
| `clawmetry/aggregate_capacity.py` | small | Widen lifetime aggregate counters without changing per-request contracts. |
| `clawmetry/alert_evaluator.py` | large | Local alert-rule evaluator — pure logic, no I/O (PRD #779 PR-D part 2). |
| `clawmetry/apikeys.py` | medium | scoped, revocable read keys for custom UIs. |
| `clawmetry/apikeys_public.py` | small | read-side helpers for the keyed public API. |
| `clawmetry/application_accounting.py` | medium | Validated operation metadata retained atomically with an OTLP span. |
| `clawmetry/application_archive_builder.py` | small | Prepare immutable encrypted pages from one coherent writer capture. |
| `clawmetry/application_archive_capture.py` | small | Bounded raw capture on the daemon writer, decoding after its lock is released. |
| `clawmetry/application_archive_index.py` | small | Bounded copy-on-write ordered archive directories; no network or SQL here. |
| `clawmetry/application_archive_limits.py` | small | Archive preparation budgets, distinct from invalid identities or source races. |
| `clawmetry/application_archive_protocol.py` | small | Bounded encrypted archive pages shared with the browser reader. |
| `clawmetry/application_archive_publisher.py` | small | One bounded archive advance; the daemon worker owns scheduling and opt-in. |
| `clawmetry/application_archive_service.py` | small | Explicit archive setup and a bounded daemon publisher, using its one writer. |
| `clawmetry/application_archive_store.py` | medium | Writer-owned archive journal and exact-ciphertext publication outbox. |
| `clawmetry/application_archive_transport.py` | small | Bounded archive HTTP transport; explicit opt-in is enforced by its caller. |
| `clawmetry/application_costs.py` | small | Bounded connected Costs snapshots. |
| `clawmetry/application_history.py` | medium | Bounded application history projections, independent of legacy sessions. |
| `clawmetry/approval_binding.py` | small | Strict invocation identity shared by approval readers and writers. |
| `clawmetry/approval_events.py` | small | The public seam between approvals and whoever delivers them. |
| `clawmetry/approvals.py` | large | cloud-mediated approval policy engine. |
| `clawmetry/assessment_privacy.py` | medium | Mandatory, local-only masking for explicitly consented assessments. |
| `clawmetry/assistant_context.py` | small | Bounded, explicit evidence windows shared by planning and answering. |
| `clawmetry/assistant_evidence.py` | medium | Scoped, bounded, redacted session evidence on the daemon's own connection. |
| `clawmetry/assistant_executor.py` | medium | Single daemon-owned Assistant execution and persistence boundary. |
| `clawmetry/assistant_http.py` | small | Local HTTP adapters for typed daemon Assistant jobs; no inference here. |
| `clawmetry/assistant_managed.py` | medium | Optional bridge to ClawMetry's account-metered managed assistant. |
| `clawmetry/assistant_phase.py` | small | A cancellable planning phase that leaves time to explain retrieved evidence. |
| `clawmetry/assistant_providers.py` | medium | Assistant text-only CLI and Anthropic streaming transports (no SDK needed). |
| `clawmetry/assistant_receipts.py` | small | Durable at-most-once Assistant work on the daemon's existing DuckDB writer. |
| `clawmetry/assistant_relay.py` | medium | Authenticated encrypted Assistant adapter over the existing node relay. |
| `clawmetry/assistant_service.py` | medium | One Assistant implementation for local and encrypted remote adapters. |
| `clawmetry/assistant_stream.py` | medium | Bounded Assistant SSE lifecycle, cancellation and incremental redaction. |
| `clawmetry/attention_hook.py` | small | the `clawmetry hook attention` client. |
| `clawmetry/attribution.py` | large | link an agent session to what it DELIVERED. |
| `clawmetry/audit.py` | medium | append-only audit log. |
| `clawmetry/behaviour_signals.py` | large | Behaviour Signals: what people and agents *say* about a run (WO-58). |
| `clawmetry/billing_route_identity.py` | small | Bounded configured Qwen route evidence, without inspecting credentials. |
| `clawmetry/brain_dedupe.py` | medium | Shared collapse for duplicate Brain-feed events. |
| `clawmetry/briefs.py` | medium | Briefs (WO-62): a saved question, a schedule, and a destination channel. |
| `clawmetry/capability_gaps.py` | medium | Opt-in capability-gap export (#5412). |
| `clawmetry/ccr.py` | small | CCR — reversible event-payload compression for the DuckDB store (#2843). |
| `clawmetry/claude_code_gate.py` | medium | Claude Code pre-tool gate: policy-driven PreToolUse hook, local-first. |
| `clawmetry/cli.py` | huge |  |
| `clawmetry/cohort_compare.py` | medium | Cohort compare and similar runs: pure math, no I/O (WO-60). |
| `clawmetry/cohort_queries.py` | medium | Store reads behind cohort compare and similar runs (WO-60). |
| `clawmetry/config.py` | medium | ClawMetry configuration dataclass. |
| `clawmetry/connect_e2e.py` | small | First-connection encryption choices for the CLI. |
| `clawmetry/connector_health.py` | small | Connector liveness — turn the daemon's ``connector.health`` signal stream into a per-channel ok/degraded/down verdict. |
| `clawmetry/context_coverage.py` | medium | Which context-blowout signals we can actually see, per runtime. |
| `clawmetry/context_windows.py` | medium | Context-window sizing across every runtime ClawMetry ingests. |
| `clawmetry/core_identity.py` | small | Startup-pinned core compatibility, independent of newer disk metadata. |
| `clawmetry/cost_anomaly.py` | small | Current usage-value alerts from one cached, bounded daily-rollup read. |
| `clawmetry/cost_basis.py` | medium | What kind of money a cost figure is. |
| `clawmetry/cost_basis_surfaces.py` | medium | Financial-basis entries for the cost surfaces #5975 did not reach. |
| `clawmetry/cost_optimizer_advice.py` | medium | Cost Optimizer advice: observed provider routes, experiments, and cost basis. |
| `clawmetry/cost_optimizer_snapshot.py` | small | Cost Optimizer slice for the hosted dashboard (AC-OBS-CEA-023.9). |
| `clawmetry/cost_origin.py` | medium | Track cost and token sources independently of arithmetic and financial basis. |
| `clawmetry/cost_windows.py` | medium | One definition of "today", "this week" and "this month" for every cost surface. |
| `clawmetry/cursor_connector.py` | medium | Opt-in pull of Cursor cloud-agent usage, with the operator's own key. |
| `clawmetry/cursor_identity.py` | medium | Read-only evidence that a Cursor CLI process owns one native session. |
| `clawmetry/custom_operations.py` | medium | Pure, bounded identity and numeric evidence for custom OTLP operations. |
| `clawmetry/custom_runs.py` | medium | CustomRunsMixin for LocalStore. |
| `clawmetry/daemon_registration.py` | medium | one place that knows how to make the sync daemon survive a reboot/logoff/crash, on every OS. |
| `clawmetry/deepeval_bridge.py` | medium | optional DeepEval metric engine (local-first). |
| `clawmetry/delegated_usage.py` | medium | Usage for work a runtime handed to another vendor's agent. |
| `clawmetry/desktop_notify.py` | medium | a desktop notification you can click. |
| `clawmetry/detector_behaviour.py` | medium | Is this agent doing something it does not normally do? |
| `clawmetry/detector_benchmarks.py` | medium | Reproducible detector benchmarks (REQ-EVD-BENCH-001). |
| `clawmetry/detector_calibration.py` | medium | How a detector decides what "too many" means, for THIS runtime and THIS team. |
| `clawmetry/detector_decoding.py` | small | Bounded, inert text views for credential inspection (REQ-GOV-DET-001). |
| `clawmetry/detector_injection.py` | medium | the ``prompt_injection`` Guard detector. |
| `clawmetry/detector_money.py` | small | What a finding costs, and therefore what to look at first. |
| `clawmetry/detector_package_source.py` | medium | the ``untrusted_package_source`` Guard detector. |
| `clawmetry/detector_payload.py` | medium | What a tool call SENT, and what it CARRIED. |
| `clawmetry/detector_security.py` | medium | Action signatures which otherwise run only when the Security page opens. |
| `clawmetry/detector_surface.py` | medium | What a tool call actually touched, and what a finding may repeat back. |
| `clawmetry/detector_swarm.py` | medium | Are sessions that should be independent behaving as if they're coordinated? |
| `clawmetry/detectors.py` | large | research-backed, judge-free, CPU-cheap trajectory anomaly detectors over a session's recent event sequence (issue #2999). |
| `clawmetry/deterministic_evaluators.py` | medium | cheap, code-based checks on sessions. |
| `clawmetry/device_connect.py` | small | Owner-approved connection for a new, unattended cloud collector. |
| `clawmetry/distinfo_cleanup.py` | small | prune stale dist-info left by partial upgrades. |
| `clawmetry/dives_prompt.py` | medium | prompt template + schema descriptor for Dives. |
| `clawmetry/dives_sql_safety.py` | medium | SQL safety validator for ClawMetry Dives (AI SQL -> chart over local DuckDB). |
| `clawmetry/doctor.py` | medium | clawmetry doctor — enterprise network connectivity diagnostics. |
| `clawmetry/efficiency.py` | medium | Efficiency grade + measured savings (pure math). |
| `clawmetry/endpoints.py` | small | clawmetry.endpoints — single source of truth for cloud endpoint resolution. |
| `clawmetry/english.py` | medium | Offline checks for the ClawMetry English policy, not a STE certification. |
| `clawmetry/entitlements.py` | huge | open-core entitlement resolution. |
| `clawmetry/entitlements_capacity_batch.py` | small | has_capacity_batch + has_capacity_batch_at. |
| `clawmetry/error_signal.py` | small | OSS delegating shim after the impl moved to clawmetry-pro. |
| `clawmetry/eval_regression_replay.py` | medium | Phase 3 evals: regression-replay. |
| `clawmetry/eval_runner.py` | large | Local-first LLM-as-judge scoring of completed sessions. |
| `clawmetry/eval_suite_runner.py` | medium | Phase 2 evals: golden test sets + CLI runner. |
| `clawmetry/evaluators.py` | medium | the named evaluator CATALOGUE (single source of truth). |
| `clawmetry/event_shape.py` | small | ONE normalizer for every stored event shape. |
| `clawmetry/event_shape_classify.py` | medium | Event-shape classifier implementation (private to :mod:`clawmetry.event_shape`). |
| `clawmetry/evidence_pack.py` | medium | Signed evidence pack v1 for digital sessions (REQ-EVD-PACK-001). |
| `clawmetry/extensions.py` | medium | ClawMetry extension/plugin system. |
| `clawmetry/family_usage.py` | medium | Reconcile derived family-runtime usage without changing transcript identity. |
| `clawmetry/field_report.py` | medium | Field-failure reports from the sync daemon (Requirement: Daemon Field-Failure Reporting, AC-FFR-005). |
| `clawmetry/file_security.py` | small | Shared containment check for filesystem-backed HTTP responses. |
| `clawmetry/fleet_install.py` | medium | register the collector for shared and virtual desktops (multi-session Windows hosts, pooled images, shared Linux hosts). |
| `clawmetry/fleet_waste.py` | medium | Fleet loop and retry cost roll-up (REQ-EVD-WASTE-001). |
| `clawmetry/flow_trace.py` | medium | Flow trace assembly for the Harness Engineering tab (REQ-HB-006). |
| `clawmetry/framework_map.py` | medium | which published framework items a Guard finding is relevant to. |
| `clawmetry/gate_policy_cache.py` | small | Short-lived, runtime-scoped policy evidence for an initial hook outage. |
| `clawmetry/gateway_litellm.py` | medium | LiteLLM proxy telemetry: recognise it, and turn a proxied request into one gateway usage record (REQ-OBS-GWY-001, issue #5940). |
| `clawmetry/gateway_protocol.py` | small | the single source of the OpenClaw gateway WebSocket protocol range every connect frame must advertise. |
| `clawmetry/gateway_tap.py` | medium | live OpenClaw gateway WebSocket subscriber. |
| `clawmetry/git_config_exec.py` | small | Which git config settings make git execute a program. |
| `clawmetry/git_outcomes.py` | medium | Read a repository and say whether the agent's work shipped (REQ-OBS-CEA-022). |
| `clawmetry/guard_actuator.py` | medium | Guard actuator — the ONE path from a decision to a process. |
| `clawmetry/guard_checks.py` | small | Guard's operator-facing catalogue and durable, node-wide preferences. |
| `clawmetry/harness.py` | small | Resolve installed harnesses when a background service has a minimal PATH. |
| `clawmetry/harness_bench.py` | medium | Harness Engineering bench: pure scoring math, no I/O. |
| `clawmetry/harness_templates.py` | medium | Per-harness custom-tab template registry. |
| `clawmetry/history_archive.py` | medium | Preserve local session files independently of ingestion and cloud sync. |
| `clawmetry/history_protocol.py` | small | Sealed historical query arguments; the relay sees only opaque routing data. |
| `clawmetry/hook_ownership.py` | medium | Ownership-aware editing of a shared hooks array. |
| `clawmetry/hooks.py` | medium | Hook lifecycle manager — install manifest and atomic install/uninstall API. |
| `clawmetry/hooks_claude_code.py` | large | Claude Code hooks → ClawMetry: pre-execution approval gate + phone pushes. |
| `clawmetry/improve_candidates.py` | medium | Bounded, runtime-balanced guidance evidence for local and encrypted views. |
| `clawmetry/incident_actions.py` | small | Apply encrypted acknowledgement on the owning node and confirm its state. |
| `clawmetry/incident_alerts.py` | medium | deliver a detector incident to a human. |
| `clawmetry/incident_evidence.py` | medium | Stable detector evidence and conservative, positive recovery proofs. |
| `clawmetry/incident_store.py` | medium | Durable Guard episodes, owned by the daemon's existing DuckDB writer. |
| `clawmetry/ingest_auth.py` | medium | the gate in front of the ingest surfaces. |
| `clawmetry/ingest_contract.py` | medium | the declared ingest/1 contract registry. |
| `clawmetry/injected_context.py` | small | Tell what a human typed apart from context a harness injects as a user turn. |
| `clawmetry/insights.py` | medium | Weekly Insights Digest — LLM-over-DuckDB summary of the last 7 days. |
| `clawmetry/installs.py` | medium | Install census — find every clawmetry copy on this machine and flag stale ones. |
| `clawmetry/instant_report.py` | small | Read local transcripts without starting ClawMetry services. |
| `clawmetry/instrument.py` | medium | ``clawmetry instrument <runtime>`` — switch a runtime's own OpenTelemetry exporter on and point it at the local ClawMetry receiver (WO-57). |
| `clawmetry/interceptor.py` | medium | Zero-config HTTP interceptor for LLM API cost tracking. |
| `clawmetry/interceptor_endpoints.py` | small | Which hosts speak the OpenAI model API besides OpenAI itself. |
| `clawmetry/interceptor_stats.py` | small | In-process counters for what the HTTP interceptor captured. |
| `clawmetry/interceptor_stream.py` | medium | Pass-through taps that let the interceptor see a streamed reply. |
| `clawmetry/interceptor_usage.py` | medium | Token usage out of a provider reply, whole or streamed. |
| `clawmetry/investigation_catalog.py` | small | Bounded persisted session discovery and the entitled error-group seam. |
| `clawmetry/investigations.py` | medium | Scoped, bounded investigation reads shared by local and encrypted clients. |
| `clawmetry/latency_tracker.py` | small | Per-endpoint p50/p95 handler-latency tracker (in-memory rolling window). |
| `clawmetry/license.py` | huge | self-hosted Pro/Enterprise license client. |
| `clawmetry/lifecycle_coverage.py` | medium | Which lifecycle facts each runtime can put on a session's trail. |
| `clawmetry/local_server.py` | medium | HTTP query server hosted INSIDE the sync daemon process. |
| `clawmetry/local_store.py` | huge | Local DuckDB event store — Phase 1 of the local-first refactor (#964). |
| `clawmetry/local_store_agent_meta.py` | small | AgentMetaMixin for LocalStore. |
| `clawmetry/local_store_projects.py` | medium | ProjectsMixin for LocalStore (REQ-OBS-PRJ-001). |
| `clawmetry/mcp_install.py` | medium | Register the ClawMetry MCP server with each runtime's MCP configuration (WO-59, REQ-SELF-001). |
| `clawmetry/mcp_server.py` | medium | ClawMetry MCP server — exposes local telemetry as MCP tools (stdio transport). |
| `clawmetry/narrator.py` | small | LLM-narrated alert enrichment (issue #1412, Feature C). |
| `clawmetry/native_journal.py` | small | Bounded native-journal checkpoints and timestamp normalization. |
| `clawmetry/native_pages.py` | medium | Bounded, restartable reads of append-only native JSONL sources. |
| `clawmetry/net.py` | medium | clawmetry.net — outbound TLS + proxy bootstrap for enterprise networks. |
| `clawmetry/node_activity.py` | medium | Bounded polling observations. |
| `clawmetry/node_activity_service.py` | small | Independent, bounded daemon cadence for local and encrypted node views. |
| `clawmetry/node_activity_store.py` | medium | Daemon-owned node evidence, private comparison state and separate reviews. |
| `clawmetry/nonsecret_hash.py` | small | MD5/SHA-1 digests that are *not* being used as a security primitive. |
| `clawmetry/numbat_ingest.py` | medium | map Perplexity numbat NDJSON records into ClawMetry rows. |
| `clawmetry/ocsf_bridge.py` | medium | OCSF bridge for the evidence pack (REQ-EVD-OCSF-001). |
| `clawmetry/onboarding_state.py` | small | the ONE writer for the first-run gate's choice file, ``~/.clawmetry/onboarding.json``. |
| `clawmetry/openclaw_control_context.py` | small | Bind existing native control commands to the observed OpenClaw state. |
| `clawmetry/openclaw_mirror_privacy.py` | medium | Strict scrub at the native mirror persistence boundary. |
| `clawmetry/openclaw_replay_progress.py` | medium | Durable bounded native replay continuation; never read by request handlers. |
| `clawmetry/openclaw_schedule_identity.py` | small | One read-side schedule authority check for HTTP and daemon actions. |
| `clawmetry/openclaw_sources.py` | small | Native OpenClaw sources and reversible per-agent storage identities. |
| `clawmetry/openclaw_sqlite.py` | medium | OpenClaw 2026.9.x SQLite transcript store -> JSONL mirror. |
| `clawmetry/openinference.py` | medium | Bounded OpenInference/GenAI convenience projection without SDK dependencies. |
| `clawmetry/org_key.py` | small | The organisation key: one secret, shared by the people in one organisation. |
| `clawmetry/otel_discovery.py` | medium | Find applications on this machine that already emit OpenTelemetry (#4784). |
| `clawmetry/otel_export_cursor.py` | small | Durable position of the periodic OTLP exporter. |
| `clawmetry/otel_export_store.py` | small | OtelExportStoreMixin for LocalStore. |
| `clawmetry/otel_exporter.py` | medium | Outbound OTLP trace exporter for ClawMetry. |
| `clawmetry/otel_openclaw.py` | small | Free OpenClaw exporter compatibility, independent of configured service name. |
| `clawmetry/otel_profiles.py` | medium | OTel runtime profiles — the seam between the generic OTLP receiver and runtime-specific knowledge (WO-57). |
| `clawmetry/otel_push.py` | small | OSS delegating shim after the impl moved to clawmetry-pro. |
| `clawmetry/otlp_content.py` | medium | How much content received telemetry keeps (REQ-OBS-OTG-001, AC-OBS-OTG-001.9). |
| `clawmetry/otlp_guard.py` | medium | OTLP intake, before it is stored or judged (REQ-OBS-OTG-001). |
| `clawmetry/otlp_intake.py` | medium | what the OTLP receiver kept, and how it answers. |
| `clawmetry/otlp_json.py` | medium | stdlib OTLP/JSON decoder (issue #4781). |
| `clawmetry/otlp_sources.py` | medium | Which source records a tool call reported over OTLP (REQ-OBS-OTG-001). |
| `clawmetry/otlp_time.py` | small | Convert a stored timestamp to OTLP ``timeUnixNano``, exactly. |
| `clawmetry/outcome_classifier.py` | large | Auto-label every session with an outcome. |
| `clawmetry/parser_coverage.py` | small | Keep the latest parser counts for each runtime in the daemon's DuckDB store. |
| `clawmetry/policy_checks.py` | medium | Policy blast radius and the audited auto-approval tier (REQ-GOV-PCHK-001). |
| `clawmetry/policy_engine.py` | medium | Guard policies — turn a detector incident into an enforcement decision. |
| `clawmetry/policy_intent.py` | small | Intent conditions for approval policies. |
| `clawmetry/pr_provenance.py` | large | Pull-request provenance: which agent sessions wrote which changed files. |
| `clawmetry/pr_provenance_cli.py` | medium | ``clawmetry trace report``: agent-session provenance for a change. |
| `clawmetry/price_book.py` | medium | Price book contract: negotiated rates, Azure OpenAI aliases, effective dates. |
| `clawmetry/price_book_edit.py` | medium | Editing the price book, and when each version came into effect. |
| `clawmetry/price_book_usage.py` | medium | Usage valued from the price book, when it is read. |
| `clawmetry/process_control.py` | large | host-side process control for runaway agents. |
| `clawmetry/project_attribution.py` | medium | Project attribution and per-project budget arithmetic (REQ-OBS-PRJ-001). |
| `clawmetry/prompt_injection.py` | medium | injection signatures and the untrusted-content signal. |
| `clawmetry/protection_capture.py` | small | Daemon-only, bounded observations of native hook configuration. |
| `clawmetry/protection_evidence.py` | medium | Protection evidence for Guard, with no inference from agent self-reports. |
| `clawmetry/provenance.py` | medium | Every number says how it was obtained. |
| `clawmetry/providers_pricing.py` | medium | ClawMetry provider detection and pricing table. |
| `clawmetry/proxy.py` | large | ClawMetry Proxy — opt-in enforcement layer between OpenClaw and LLM providers. |
| `clawmetry/published_benchmarks.py` | small | Published (harness, model) benchmark pairs for the Harness Engineering tab. |
| `clawmetry/quality.py` | medium | the Quality tab's plain-English layer. |
| `clawmetry/quality_auth.py` | medium | Verified local OS-owner authority for quality commands. |
| `clawmetry/quality_bridge.py` | medium | Typed quality transport. |
| `clawmetry/quality_protocol.py` | medium | Sealed quality reads and process-local authority; never a mutation token. |
| `clawmetry/quality_signals.py` | large | evidence-bearing quality signals. |
| `clawmetry/quality_thresholds.py` | small | per-runtime threshold calibration. |
| `clawmetry/query_contract.py` | medium | the declared q/1 query contract registry. |
| `clawmetry/question_sets.py` | medium | Question-set approvals — decisions beyond yes/no (WO-52, phase 1). |
| `clawmetry/rbac.py` | small | minimal role checks for dashboard principals. |
| `clawmetry/redaction.py` | medium | Defense-in-depth secret redaction for the daemon ingest path. |
| `clawmetry/relay.py` | small | DEPRECATED stub. |
| `clawmetry/replay_mode_context.py` | small | Bounded temporal mode context from the replay page's own read transaction. |
| `clawmetry/replay_schema.py` | small | Canonical replay-event schema. |
| `clawmetry/replay_store.py` | medium | Bounded derived replay storage, redaction and read continuation. |
| `clawmetry/replay_tree.py` | medium | Pure replay-tree builder — no Flask dependency. |
| `clawmetry/repo_readiness.py` | medium | how legible is this repo to an agent? |
| `clawmetry/repo_scan.py` | medium | Workspace scanner: executable content shipped inside a checkout. |
| `clawmetry/request_security.py` | small | Trust only direct requests addressed to a loopback host. |
| `clawmetry/resume_hints.py` | medium | How a human restarts a session ClawMetry can no longer control. |
| `clawmetry/retention.py` | small | How long this node keeps event data — one answer, with its reason. |
| `clawmetry/risk.py` | medium | Hallucination Risk Indicator (issue #567). |
| `clawmetry/robotics.py` | small | OSS CLI seam. |
| `clawmetry/run_ingest_gate.py` | small | Credentials for the custom run endpoints (``/api/v1/runs/*``). |
| `clawmetry/runtime_gates.py` | medium | Pre-tool gates for Cursor and GitHub Copilot CLI — "block before it runs". |
| `clawmetry/runtime_memory.py` | large | Per-runtime Memory & Skills file browser. |
| `clawmetry/runtime_presence.py` | small | Bounded process evidence, separate from recorded session activity. |
| `clawmetry/runtime_probe.py` | medium | zero-dependency presence probes for every supported agent runtime (#3917, founder request 2026-07-22). |
| `clawmetry/runtime_records.py` | medium | What each runtime actually records — so a surface can say "not recorded" instead of rendering a zero. |
| `clawmetry/sample_data.py` | medium | Synthetic sample sessions, so a fresh install is never an empty product. |
| `clawmetry/secure.py` | medium | clawmetry secure — one-command numbat (Perplexity agent-EDR) setup. |
| `clawmetry/security_ingest.py` | medium | Bounded security evaluation of committed events, independent of session age. |
| `clawmetry/security_ingest_store.py` | small | Indexed exact-scope reads for the daemon's incremental security service. |
| `clawmetry/security_posture.py` | large | Runtime-aware security posture registry. |
| `clawmetry/security_signatures.py` | medium | Pure legacy action signatures shared by the daemon and dashboard. |
| `clawmetry/self_diagnostics.py` | medium | Agent self-diagnostics: reports an agent files about its own trouble, and the independent check on whether the tool stream agrees (WO-59, REQ-SELF). |
| `clawmetry/selfhosted.py` | medium | clawmetry.selfhosted — ClawMetry Enterprise single-tenant server mode. |
| `clawmetry/session_content.py` | medium | Bounded repair of session content written before session redaction. |
| `clawmetry/session_context.py` | medium | Inputs & context: what the agent was actually given, per session. |
| `clawmetry/session_manifest.py` | medium | Pin a frozen digital session directory and compare it with a trusted receipt. |
| `clawmetry/session_titles.py` | medium | ChatGPT-style session titles from the first real user prompt. |
| `clawmetry/setup_prompt.py` | small | the copy-paste prompt you hand your agent. |
| `clawmetry/siem.py` | small | OSS delegating shim after the impl moved to clawmetry-pro. |
| `clawmetry/signal_shifts.py` | medium | Signal shifts (WO-62): notice when a behaviour-signal rate moves, explain what moved it, and open an issue the operator can resolve or ignore. |
| `clawmetry/span_reconstruct.py` | medium | Runtime-agnostic span reconstruction for family runtimes (Agent Graph WS-A). |
| `clawmetry/span_rescrub.py` | medium | Operator-run rescrub of stored spans (REQ-OBS-OTG-001, AC-OBS-OTG-001.10). |
| `clawmetry/spend_flow.py` | medium | node-wide AI spend flow (pure math). |
| `clawmetry/startup.py` | small | Durable first-install readiness, written only by the ingest daemon. |
| `clawmetry/store_errors.py` | small | Tell a value the store cannot hold from a store that failed (REQ-OBS-OIA-001). |
| `clawmetry/sync.py` | huge | Cloud sync daemon for clawmetry connect. |
| `clawmetry/telemetry.py` | medium | anonymous, opt-out, install-lifecycle pings. |
| `clawmetry/token_confidence.py` | medium | Token Probability Visualizer (issue #563). |
| `clawmetry/tool_risk.py` | medium | deterministic call-level risk classification. |
| `clawmetry/trace.py` | medium | clawmetry.trace — Dependency-free Python tracing SDK for AI applications. |
| `clawmetry/trace_auto.py` | medium | Automatic PR tracing: capture, publish and comment, with no command. |
| `clawmetry/trace_capture.py` | medium | Build a PR trace bundle from local session data (PRD-pr-trace.md §4b). |
| `clawmetry/trace_stamp.py` | medium | Stamp agent-authored commits with the ClawMetry session that produced them. |
| `clawmetry/trace_viewer.py` | medium | Render a trace bundle to a self-contained HTML page (PRD-pr-trace.md §4g). |
| `clawmetry/track.py` | small | clawmetry.track — Zero-config HTTP interceptor for LLM cost tracking. |
| `clawmetry/trail_store.py` | medium | Trail store methods: session intent, typed-event back-fill, per-session git join. |
| `clawmetry/trial_enforcement.py` | medium | Trial-end hard-block layer. |
| `clawmetry/update_guard.py` | small | Crash-loop rollback guard for daemon self-update (firmware-OTA style). |
| `clawmetry/update_respawn.py` | medium | Windows out-of-process updater. |
| `clawmetry/url_guard.py` | small | Scheme guard for outbound, user-configured URLs. |
| `clawmetry/usage_snapshot.py` | small | Calendar-period usage for hosted runtime filters, from one rollup read. |
| `clawmetry/waste_flags.py` | medium | OSS delegating shim after the impl moved to clawmetry-pro. |
| `clawmetry/watchdog.py` | medium | macOS "app-vanished" watchdog. |
| `clawmetry/winconsole.py` | small | clawmetry.winconsole — stop Windows console windows flashing. |
| `clawmetry/workload_profiles.py` | small | Workload profiling for the Harness Engineering tab (REQ-HB-004). |
| `clawmetry/workspace_scope.py` | small | Bounded lexical workspace checks over declared mutation destinations. |

## Free runtime adapters (`clawmetry/adapters/`)

The runtime adapters that ship in open source. The paid ones live in `clawmetry-pro` and register over the `clawmetry.extensions` entry point; see `sync._FAMILY_ADAPTER_SPECS` for the load order.

| Module | Size | Purpose |
|---|---|---|
| `clawmetry/adapters/base.py` | medium | Adapter base class + unified schemas. |
| `clawmetry/adapters/cost.py` | small | Shared cost-derivation helper for the bundled runtime adapters. |
| `clawmetry/adapters/goose.py` | medium | GooseAdapter — read Goose (Block / block/goose) sessions from its SQLite store. |
| `clawmetry/adapters/goose_replay.py` | medium | Replay-event mapper for Goose (#4813, clawmetry-pro#134). |
| `clawmetry/adapters/inputs.py` | small | Inputs & context emit helper shared by the runtime adapters. |
| `clawmetry/adapters/nemo.py` | large | NeMoAdapter — push-mode telemetry exporter for NVIDIA's NeMo Agent Toolkit. |
| `clawmetry/adapters/openclaw.py` | large | This adapter does NOT re-implement OpenClaw session parsing. |
| `clawmetry/adapters/openclaw_replay.py` | medium | Replay-event mapper for OpenClaw (#4816, schema in #4813). |
| `clawmetry/adapters/openclaw_reply_recovery.py` | small | Reply-recovery event scanner for the OpenClaw adapter. |
| `clawmetry/adapters/openclaw_share.py` | medium | OpenClaw public-share state (issue #5746). |
| `clawmetry/adapters/openclaw_update_pipeline.py` | small | Update-pipeline state scanner for the OpenClaw adapter. |
| `clawmetry/adapters/phase.py` | medium | The session phase model: one state machine, every runtime. |
| `clawmetry/adapters/qwen_code.py` | large | QwenCodeAdapter — read Qwen Code chat-recording history from disk. |
| `clawmetry/adapters/registry.py` | small | Process-wide adapter registry. |

## Data providers (`clawmetry/providers/`)

The pluggable data-provider layer behind `CLAWMETRY_PROVIDER`.

| Module | Size | Purpose |
|---|---|---|
| `clawmetry/providers/base.py` | small | Abstract data provider interface for ClawMetry. |
| `clawmetry/providers/local.py` | medium | Local filesystem data provider — reads directly from ~/.openclaw files. |
| `clawmetry/providers/turso.py` | small | Turso cloud data provider for ClawMetry cloud dashboard. |

## CLI subcommands (`clawmetry/cli_cmds/`)

Subcommands dispatched by `clawmetry/cli.py`.

| Module | Size | Purpose |
|---|---|---|
| `clawmetry/cli_cmds/_common.py` | medium | Shared plumbing for the agent-facing read CLI. |
| `clawmetry/cli_cmds/activity.py` | small | `clawmetry activity` — the Brain event feed from the terminal. |
| `clawmetry/cli_cmds/archive_history.py` | small | Copy local session history or show archive coverage. |
| `clawmetry/cli_cmds/progress.py` | small | `clawmetry progress` — is the agent actually getting anywhere? |
| `clawmetry/cli_cmds/report.py` | small | Show local Claude Code and Codex usage without a store. |
| `clawmetry/cli_cmds/selfevolve.py` | small | `clawmetry selfevolve` — OSS 402 stub for the Pro self-improvement engine. |
| `clawmetry/cli_cmds/session_manifest.py` | small | CLI for frozen digital session directories. |
| `clawmetry/cli_cmds/sessions.py` | medium | `clawmetry sessions` — list sessions; drill into one with facets. |
| `clawmetry/cli_cmds/usage.py` | small | `clawmetry usage` — token/cost analytics from the terminal. |
| `clawmetry/cli_cmds/waste.py` | small | `clawmetry waste` — the re-read tax, from the terminal. |

## v2 API (`clawmetry/v2/`)

The versioned public API surface.

| Module | Size | Blueprints | Serves | Purpose |
|---|---|---|---|---|
| `clawmetry/v2/route_map.py` | small |  |  | Canonical tab-name mapping between v1 and v2 URL schemes. |
| `clawmetry/v2/routes.py` | medium | `bp_v2` | `/api/v2` | ClawMetry v2 Flask blueprint. |
