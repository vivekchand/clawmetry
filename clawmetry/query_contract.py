"""clawmetry/query_contract.py — the declared q/1 query contract registry.

Single source of truth for the node query surface (issue #2987, Query
Spine P1). ``routes/local_query.py`` derives its ``_SHAPES`` allowlist
from this registry; ``docs/QUERY_CONTRACT.md`` is generated from it by
``scripts/gen_query_contract_doc.py``; and
``tests/test_query_contract_drift.py`` fails CI when any of the three
drift apart.

Versioning rule (q/1): evolution inside q/1 is ADDITIVE ONLY. New
methods and new optional args may be added; renaming or removing a
method, an arg, or a response field requires bumping to q/2. A
"planned" entry is a declared target that is not served yet — flipping
it to "live" is the additive act that turns it on (the drift test
enforces that a shape cannot ship without its registry entry, and that
a planned entry cannot be served while still marked planned).

Trust classes:

* ``plaintext`` — aggregate counters / metadata the server may see in
  cleartext (e.g. the heartbeat piggyback). Never raw content.
* ``e2e`` — session/content-bearing payloads. These must only ever
  leave the machine AES-256-GCM encrypted (the sync daemon's snapshot
  path); they must never ride a plaintext push list. Grep-level guard
  in the drift test today; hard enforcement lands in P4.

Spec fields per method:

* ``status``  — "live" (served today via _SHAPES/_dispatch) or
                "planned" (declared target, not yet served).
* ``args``    — allowed arg names -> {"required": bool, plus optional
                "default"/"lo"/"hi" for ints}. For live methods this
                MUST mirror what ``_coerce_args`` actually allows.
* ``trust``   — "plaintext" or "e2e" (see above).
* ``backing`` — the LocalStore method serving it (live) or the planned
                rollup table / store method (planned).
* ``scope``   — the read scope an API key must carry to dispatch this
                method (see SCOPES below). Exactly one per method.
* ``doc``     — one-line description.

This module is intentionally dependency-free plain data so the doc
generator, the routes layer, firmware CIs, and the cloud repo can all
import (or vendor) it cheaply.
"""

from __future__ import annotations

CONTRACT_VERSION = "q/1"

STATUS_LIVE = "live"
STATUS_PLANNED = "planned"

TRUST_PLAINTEXT = "plaintext"
TRUST_E2E = "e2e"

# ── Read scopes: what an API key is allowed to ask for ──────────────────
#
# Every method declares exactly one scope. A key issued to a custom UI
# (``clawmetry key create --scope read:metrics``) can dispatch only the
# methods whose scope it carries, so the scope a user picks in the UI is
# the same fact the server enforces -- there is no second list to drift.
#
# The split is by what a row REVEALS, not by which table it came from:
#
# * ``read:metrics``  counters and rollups. Exactly the ``plaintext``
#                     trust class, and an invariant test pins that: a
#                     plaintext method is always metrics-scoped, and a
#                     metrics-scoped method is never ``e2e``. This is the
#                     scope a cost dashboard or a status board needs, and
#                     it can never return a prompt or a file path.
# * ``read:sessions`` one row per session: title, model, status, totals.
#                     Enough to build a session list or a search box.
# * ``read:content``  the turns themselves -- prompts, replies, tool
#                     calls, transcripts. The most sensitive scope, and
#                     the one the CLI refuses to grant unless asked for
#                     by name.
# * ``read:traces``   OTel spans/traces and outbound non-LLM calls.
SCOPE_METRICS = "read:metrics"
SCOPE_SESSIONS = "read:sessions"
SCOPE_CONTENT = "read:content"
SCOPE_TRACES = "read:traces"

#: Every scope a key may carry, in the order the UI should offer them
#: (least revealing first).
SCOPES: tuple = (SCOPE_METRICS, SCOPE_SESSIONS, SCOPE_TRACES, SCOPE_CONTENT)

#: One line per scope, written for someone who has never read this file.
#: The key-creation UI and ``clawmetry key create --help`` both render it.
SCOPE_DOC: dict = {
    SCOPE_METRICS: "Counts, tokens, cost and health. No prompts or replies.",
    SCOPE_SESSIONS: "One row per session: title, model, status, totals.",
    SCOPE_TRACES: "Spans, traces and outbound API calls.",
    SCOPE_CONTENT: "The turns themselves: prompts, replies, tool calls.",
}


def _arg(required: bool = False, **extra) -> dict:
    """Tiny spec-builder so the registry below reads as a table."""
    spec = {"required": bool(required)}
    spec.update(extra)
    return spec


QUERY_CONTRACT: dict = {
    "quality_review": {
        "status": STATUS_LIVE,
        "args": {"owner_id":_arg(required=True),"node_id":_arg(required=True),"generation":_arg(required=True),
                 "app_id":_arg(required=True),"operation":_arg(default="capabilities"),"id":_arg(),
                 "cursor":_arg(),"version":_arg(),"format":_arg(),"limit":_arg(default=50,lo=1,hi=100)},
        "trust": TRUST_E2E,"scope":SCOPE_CONTENT,"backing":"query_quality_review",
        "doc":"quality_review/1: bounded owner-scoped feedback and dataset reads. No commands.",
    },
    "error_groups": {
        "status": STATUS_LIVE,
        "args": {"node_id": _arg(), "runtime": _arg(), "session_id": _arg(),
                 "days": _arg(default=7, lo=1, hi=90), "limit": _arg(default=500, lo=1, hi=1000)},
        "trust": TRUST_E2E, "scope": SCOPE_CONTENT, "backing": "query_error_groups",
        "doc": "Entitled, bounded recurring error groups with per-event resolution and explicit coverage.",
    },
    "session_catalog": {
        "status": STATUS_LIVE,
        "args": {"node_id": _arg(), "runtime": _arg(), "session_id": _arg(),
                 "limit": _arg(default=100, lo=1, hi=200)},
        "trust": TRUST_E2E, "scope": SCOPE_CONTENT, "backing": "query_session_catalog",
        "doc": "Bounded persisted session discovery, scoped before the limit.",
    },
    "activity": {
        "status": STATUS_LIVE,
        "args": {
            "node_id": _arg(), "runtime": _arg(), "session_id": _arg(),
            "cursor": _arg(), "limit": _arg(default=100, lo=1, hi=200),
        },
        "trust": TRUST_E2E, "scope": SCOPE_CONTENT,
        "backing": "query_activity",
        "doc": "Bounded persisted activity upserts, committed replay position and explicit resynchronization.",
    },
    "incidents": {
        "status": STATUS_LIVE,
        "args": {
            "runtime": _arg(), "node_id": _arg(), "session_id": _arg(),
            "state": _arg(), "incident_id": _arg(),
            "limit": _arg(default=100, lo=1, hi=500),
        },
        "trust": TRUST_E2E, "scope": SCOPE_CONTENT,
        "backing": "query_incidents",
        "doc": "Durable Guard episodes with stable evidence and independent acknowledgement.",
    },
    "investigation": {
        "status": STATUS_LIVE,
        "args": {
            "session_id": _arg(required=True), "runtime": _arg(required=True),
            "node_id": _arg(required=True), "incident_id": _arg(), "event_id": _arg(), "cursor": _arg(),
            "limit": _arg(default=100, lo=1, hi=200),
        },
        "trust": TRUST_E2E, "scope": SCOPE_CONTENT,
        "backing": "query_investigation",
        "doc": "Exact scoped evidence, bounded history continuation, execution state and explicit coverage.",
    },
    "physical_ai_runs": {
        "status": STATUS_LIVE,
        "arg_range_policy": "reject",
        "args": {"limit": _arg(default=20, lo=1, hi=100), "robot_id": _arg(),
                 "before_ns": _arg(), "before_run_id": _arg()},
        "trust": TRUST_E2E, "scope": SCOPE_TRACES,
        "backing": "query_physical_ai_runs",
        "doc": "Free stored physical agent runs and measured state with a stable page cursor.",
    },
    "physical_ai_events": {
        "status": STATUS_LIVE,
        "arg_range_policy": "reject",
        "args": {"run_id": _arg(required=True), "after": _arg(default=0, lo=0, hi=2**63 - 1),
                 "limit": _arg(default=200, lo=1, hi=500)},
        "trust": TRUST_E2E, "scope": SCOPE_TRACES,
        "backing": "query_physical_ai_events",
        "doc": "Free physical agent evidence ordered by immutable sequence with a continuation cursor.",
    },
    "robotics_runs": {
        "status": STATUS_LIVE,
        "args": {"limit": _arg(default=50, lo=1, hi=100), "before_ns": _arg(), "before_run_id": _arg()},
        "trust": TRUST_E2E,
        "scope": SCOPE_TRACES,
        "backing": "robotics_runs",
        "doc": "Paid robot run summaries and measured state, newest first with a stable page cursor.",
    },
    "robotics_events": {
        "status": STATUS_LIVE,
        "args": {"run_id": _arg(required=True), "after": _arg(default=0, lo=0, hi=1000000000),
                 "limit": _arg(default=500, lo=1, hi=1000), "before": _arg(), "tail": _arg(default=False)},
        "trust": TRUST_E2E,
        "scope": SCOPE_TRACES,
        "backing": "robotics_events",
        "doc": "Paid robot trace page, ordered by source sequence with a continuation cursor.",
    },
    "robotics_incidents": {
        "status": STATUS_LIVE,
        "args": {"run_id": _arg(required=True), "before_ns": _arg(), "before_id": _arg(),
                 "limit": _arg(default=64, lo=1, hi=64)},
        "trust": TRUST_E2E,
        "scope": SCOPE_TRACES,
        "backing": "robotics_incidents",
        "doc": "Durable paid robot Guard incident history with a stable page cursor.",
    },
    # ── live: served today by routes/local_query.py (_SHAPES/_dispatch) ──
    "events": {
        "status": STATUS_LIVE,
        "args": {
            "session_id": _arg(),
            "agent_id": _arg(),
            "event_type": _arg(),
            "since": _arg(),
            "until": _arg(),
            "limit": _arg(default=200, lo=1, hi=5000),
        },
        "trust": TRUST_E2E,
        "scope": SCOPE_CONTENT,
        "backing": "query_events",
        "doc": "Raw event rows (tool calls, messages, errors), newest first.",
    },
    "sessions": {
        "status": STATUS_LIVE,
        "args": {
            "agent_id": _arg(),
            "since": _arg(),
            "until": _arg(),
            "limit": _arg(default=100, lo=1, hi=2000),
        },
        "trust": TRUST_E2E,
        "scope": SCOPE_SESSIONS,
        "backing": "query_sessions",
        "doc": "One row per session_id with start/end, event count, cost.",
    },
    "aggregates": {
        "status": STATUS_LIVE,
        "args": {
            "agent_id": _arg(),
            "since": _arg(),
            "until": _arg(),
        },
        "trust": TRUST_PLAINTEXT,
        "scope": SCOPE_METRICS,
        "backing": "query_aggregates",
        "doc": "Per-day rollup of events/tokens/cost (aggregate counters only).",
    },
    "health": {
        "status": STATUS_LIVE,
        "args": {},
        "trust": TRUST_PLAINTEXT,
        "scope": SCOPE_METRICS,
        "backing": "health",
        "doc": "Store health snapshot (engine, size, ring depth, flush age).",
    },
    "transcript": {
        "status": STATUS_LIVE,
        "args": {
            "session_id": _arg(required=True),
            "limit": _arg(default=500, lo=1, hi=5000),
        },
        "trust": TRUST_E2E,
        "scope": SCOPE_CONTENT,
        "backing": "query_events",
        "doc": "Alias of events scoped to one required session_id.",
    },
    "transcript_page": {
        "status": STATUS_LIVE,
        "args": {
            "session_id": _arg(required=True),
            "before_ts": _arg(),
            "limit": _arg(default=150, lo=1, hi=250),
        },
        "trust": TRUST_E2E,
        "scope": SCOPE_CONTENT,
        "backing": "query_transcript_page",
        "doc": (
            "One older-history page of a session's events, newest-first. "
            "before_ts is an exclusive ms-epoch cursor (pass the previous "
            "page's next_before_ts to walk backward). Returns "
            "{rows, count, has_more, next_before_ts}."
        ),
    },
    "spans": {
        "status": STATUS_LIVE,
        "args": {
            "trace_id": _arg(),
            "session_id": _arg(),
            "agent_type": _arg(),
            "since": _arg(),
            "until": _arg(),
            "limit": _arg(default=200, lo=1, hi=2000),
        },
        "trust": TRUST_E2E,
        "scope": SCOPE_TRACES,
        "backing": "query_spans",
        "doc": "OTel span rows with full filters (trace/session/agent/time).",
    },
    "application_history": {
        "status": STATUS_LIVE,
        "args": {
            "agent_type": _arg(required=True),
            "since_ms": _arg(required=True),
            "until_ms": _arg(required=True),
            "view": _arg(default="traces"),
            "trace_id": _arg(),
            "span_id": _arg(),
            "conversation_id": _arg(),
            "model": _arg(),
            "provider": _arg(),
            "cursor": _arg(),
            "limit": _arg(default=50, lo=1, hi=100),
        },
        "trust": TRUST_E2E,
        "scope": SCOPE_TRACES,
        "backing": "query_application_history",
        "doc": "Versioned, immutable application history pages. Hosted arguments are sealed as well as results.",
    },
    "traces": {
        "status": STATUS_LIVE,
        "args": {
            "session_id": _arg(),
            "agent_type": _arg(),
            "since": _arg(),
            "until": _arg(),
            "limit": _arg(default=100, lo=1, hi=1000),
        },
        "trust": TRUST_E2E,
        "scope": SCOPE_TRACES,
        "backing": "query_traces",
        "doc": "One row per trace_id with aggregate span stats.",
    },
    "external_calls": {
        "status": STATUS_LIVE,
        "args": {
            "session_id": _arg(),
            "since": _arg(),
            "until": _arg(),
            "limit": _arg(default=200, lo=1, hi=2000),
        },
        "trust": TRUST_E2E,
        "scope": SCOPE_TRACES,
        "backing": "query_external_calls",
        "doc": "Outbound API calls captured by the interceptor, model calls included. A null cost_usd means no price is known, not zero.",
    },
    "search": {
        "status": STATUS_LIVE,
        "args": {
            "q": _arg(required=True),
            "model": _arg(),
            "status": _arg(),
            "since": _arg(),
            "until": _arg(),
            "limit": _arg(default=50, lo=1, hi=500),
        },
        "trust": TRUST_E2E,
        "scope": SCOPE_SESSIONS,
        "backing": "query_search",
        "doc": "Full-text search over session titles and eval reasons.",
    },
    # ── planned: declared q/1 targets from the Query Spine PRD ──────────
    # Not served yet. The drift test fails if any of these appear in
    # _SHAPES without this registry entry being flipped to "live".
    "glance": {
        "status": STATUS_PLANNED,
        "args": {},
        "trust": TRUST_PLAINTEXT,
        "scope": SCOPE_METRICS,
        "backing": "rollup_glance",
        "doc": ("Device-facing top-line counters (sessions, cost, alerts). "
                "Non-goal: no per-model data in glance."),
    },
    "runtimes": {
        # Live since #2988 (Query Spine P2): served from the materialized
        # rollup_runtime_daily table, written incrementally at ingest.
        "status": STATUS_LIVE,
        "args": {
            "since": _arg(),
            "until": _arg(),
            "limit": _arg(default=1000, lo=1, hi=10000),
        },
        "trust": TRUST_PLAINTEXT,
        "scope": SCOPE_METRICS,
        "backing": "query_rollup_runtime_daily",
        "doc": "Per-runtime daily activity/cost rollup (claude_code, openclaw, ...).",
    },
    "models": {
        # Live since #2988 (Query Spine P2): served from the materialized
        # rollup_model_daily table, written incrementally at ingest.
        "status": STATUS_LIVE,
        "args": {
            "runtime": _arg(),
            "since": _arg(),
            "until": _arg(),
            "limit": _arg(default=1000, lo=1, hi=10000),
        },
        "trust": TRUST_PLAINTEXT,
        "scope": SCOPE_METRICS,
        "backing": "query_rollup_model_daily",
        "doc": "Per-model daily token/cost rollup across runtimes.",
    },
    "rollup_sessions": {
        # #2988: per-session materialized rollup (rollup_session table).
        # Distinct from "sessions" (events-table GROUP BY) and "session"
        # (planned single-session detail): this is the typed one-row-per-
        # session summary the daemon maintains at ingest. Carries titles,
        # so it is e2e-classed like every session/content method.
        "status": STATUS_LIVE,
        "args": {
            "runtime": _arg(),
            "limit": _arg(default=200, lo=1, hi=2000),
        },
        "trust": TRUST_E2E,
        "scope": SCOPE_SESSIONS,
        "backing": "query_rollup_sessions",
        "doc": "Per-session materialized summary (title, status, totals, stuck flag).",
    },
    "usage": {
        "status": STATUS_PLANNED,
        "args": {
            "runtime": _arg(),
            "since": _arg(),
            "until": _arg(),
        },
        "trust": TRUST_PLAINTEXT,
        "scope": SCOPE_METRICS,
        "backing": "rollup_usage_daily",
        "doc": "Daily token/cost usage series (input/output/cache splits).",
    },
    "session": {
        "status": STATUS_PLANNED,
        "args": {
            "session_id": _arg(required=True),
        },
        "trust": TRUST_E2E,
        "scope": SCOPE_SESSIONS,
        "backing": "query_sessions_table",
        "doc": "Single-session detail row (title, status, outcome, totals).",
    },
    "brain": {
        "status": STATUS_PLANNED,
        "args": {
            "session_id": _arg(),
            "since": _arg(),
            "limit": _arg(default=200, lo=1, hi=2000),
        },
        "trust": TRUST_E2E,
        "scope": SCOPE_CONTENT,
        "backing": "query_events",
        "doc": "Reasoning/tool event slice powering the Brain feed.",
    },
    "approvals": {
        "status": STATUS_PLANNED,
        "args": {
            "status": _arg(),
            "limit": _arg(default=100, lo=1, hi=1000),
        },
        "trust": TRUST_PLAINTEXT,
        "scope": SCOPE_METRICS,
        "backing": "query_approvals",
        "doc": "Approval queue metadata (ids, states, timestamps; no content).",
    },
    "agent_graph": {
        "status": STATUS_LIVE,
        "args": {
            "runtime": _arg(),
            "since": _arg(),
            "until": _arg(),
            "limit": _arg(default=500, lo=1, hi=2000),
        },
        "trust": TRUST_PLAINTEXT,
        "scope": SCOPE_METRICS,
        "backing": "query_agent_graph",
        "doc": "Cross-session agent spawn graph: nodes (agent_type+id stats) + "
               "spawn edges. Optional runtime arg scopes to one runtime "
               "('openclaw' matches legacy NULL agent_type).",
    },
    "replay_events": {
        "status": STATUS_LIVE,
        "args": {
            "session_id": _arg(required=True),
            "limit": _arg(default=2000, lo=1, hi=10000),
            "after_ts": _arg(),
            "after_span_id": _arg(),
        },
        "trust": TRUST_E2E,
        "scope": SCOPE_CONTENT,
        "backing": "query_replay_page",
        "doc": "Canonical replay-event rows for one session (#4813). Rows in "
               "kind-agnostic order; the /api/replay-tree endpoint groups "
               "them into turns/delegations/workflows/approvals.",
    },
    "session_context": {
        "status": STATUS_LIVE,
        "args": {
            "session_id": _arg(required=True),
            "agent_type": _arg(),
            "limit": _arg(default=200, lo=1, hi=1000),
        },
        "trust": TRUST_E2E,
        "scope": SCOPE_CONTENT,
        "backing": "query_session_context",
        "doc": "Inputs & context rows for one session: system prompt, first "
               "user prompt, tool definitions, MCP servers, context files and "
               "runtime setup captured from context.compiled events. Content "
               "is redacted + capped; sha256/size describe the full text.",
    },
    "similar_sessions": {
        "status": STATUS_LIVE,
        "args": {
            "session_id": _arg(required=True),
            "window_days": _arg(default=30, lo=1, hi=365),
            "limit": _arg(default=10, lo=1, hi=50),
        },
        "trust": TRUST_E2E,
        "scope": SCOPE_SESSIONS,
        "backing": "query_similar_sessions",
        "doc": "Runs shaped like this one (WO-60): nearest sessions by "
               "tool-call n-gram similarity inside a window, same runtime "
               "first, with score, runtime, model, cost, outcome. Carries "
               "session titles, so content class.",
    },
}


# ``_dispatch`` special-cases that don't follow the plain
# "getattr(store, backing)(**args)" call shape. health calls
# ``store.health()`` directly, signalled by a None method name in _SHAPES.
_DISPATCH_OVERRIDES: dict = {"health": None}


def live_shapes() -> dict:
    """The shape -> LocalStore-method allowlist served by
    ``routes/local_query.py``. Byte-identical to the historical hand
    written ``_SHAPES`` dict (health maps to None: special-cased in
    ``_dispatch``)."""
    out = {}
    for name, spec in QUERY_CONTRACT.items():
        if spec["status"] != STATUS_LIVE:
            continue
        out[name] = _DISPATCH_OVERRIDES.get(name, spec["backing"])
    return out


def methods_by_status(status: str) -> list:
    return sorted(n for n, s in QUERY_CONTRACT.items() if s["status"] == status)


def methods_by_trust(trust: str) -> list:
    return sorted(n for n, s in QUERY_CONTRACT.items() if s["trust"] == trust)


def methods_by_scope(scope: str) -> list:
    """Live + planned method names carrying ``scope``."""
    return sorted(n for n, sp in QUERY_CONTRACT.items() if sp["scope"] == scope)


def live_methods_by_scope(scope: str) -> list:
    """Method names carrying ``scope`` that are actually served today."""
    return sorted(
        n for n, sp in QUERY_CONTRACT.items()
        if sp["scope"] == scope and sp["status"] == STATUS_LIVE
    )


def scope_for(method: str) -> str:
    """The scope ``method`` requires. Raises KeyError for an unknown method,
    which is the right answer: an undeclared method is not servable."""
    return QUERY_CONTRACT[method]["scope"]


def shapes_for_scopes(scopes) -> set:
    """Every live shape reachable by a key holding ``scopes``."""
    granted = set(scopes or ())
    return {
        n for n, sp in QUERY_CONTRACT.items()
        if sp["status"] == STATUS_LIVE and sp["scope"] in granted
    }
