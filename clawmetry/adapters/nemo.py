"""NeMoAdapter — push-mode telemetry exporter for NVIDIA's NeMo Agent Toolkit.

Issue #234. NVIDIA's NeMo Agent Toolkit (a.k.a. "NAT") emits OpenTelemetry-
style spans/events through its ``nemo_toolkit.observability`` module. Many
ClawMetry users run NeMo agents alongside or instead of OpenClaw; this
adapter lets ClawMetry ingest those events without requiring NeMo to be
installed in the dashboard process.

Design — different from the other adapters in this package
----------------------------------------------------------
The :class:`~clawmetry.adapters.base.AgentAdapter` subclasses (Hermes,
OpenClaw) are *pull*-mode: they own a filesystem location and the dashboard
periodically asks them for sessions/events. NeMo, by contrast, is *push*-
mode: it emits events into a callback bus and we have to subscribe. So
:class:`NeMoAdapter` does not subclass ``AgentAdapter`` — it is a thin
callback receiver that maps NeMo event dicts onto the same dot.separated
``event_type`` taxonomy that ``clawmetry/sync.py::_parse_v3_event`` uses
for OpenClaw v3 and writes them to the local DuckDB via
``LocalStore.ingest``. The dashboard's existing brain feed, transcript
view, and analytics queries all read from that table, so NeMo data is
surfaced everywhere OpenClaw data is, with zero new read paths.

Assumed NeMo event shape
------------------------
NeMo's plugin SDK is still evolving and there is no stable Python-side
contract we can pin. We duck-type the OpenTelemetry-span-flavoured shape
that the toolkit currently emits — and that NeMo's own bundled exporters
(Phoenix, Langfuse, W&B Weave) consume — so the adapter works against
multiple NeMo versions without a hard ``import nemo_toolkit``::

    {
        "event_type": "LLM_START" | "LLM_END" | "TOOL_START" | "TOOL_END"
                      | "WORKFLOW_START" | "WORKFLOW_END",
        # OTel-flavoured span fields:
        "name": "claude-3.5-sonnet" | "tavily_search" | "research_workflow",
        "span_id": "…",            # stable across START/END
        "trace_id": "…",           # = ClawMetry session_id
        "start_time": <epoch_ms> | <iso8601>,
        "end_time":   <epoch_ms> | <iso8601>,   # END events only
        "attributes": {
            # LLM:
            "model": "claude-3.5-sonnet",
            "prompt": "…",                  # LLM_START
            "completion": "…",              # LLM_END
            "input_tokens": 512,            # LLM_END (also "prompt_tokens")
            "output_tokens": 128,           # LLM_END (also "completion_tokens")
            "cost_usd": 0.0032,             # LLM_END (optional)
            # TOOL:
            "tool_name": "tavily_search",
            "tool_input": {…},              # TOOL_START
            "tool_output": "…",             # TOOL_END
            "error": "…",                   # any (optional)
            # WORKFLOW:
            "workflow_name": "research",
        },
    }

Every field is optional. Unknown ``event_type`` values are logged at
``WARNING`` and dropped; malformed dicts never raise out of
:meth:`NeMoAdapter.on_event`. NeMo's native ``IntermediateStep`` objects
are also accepted — :meth:`on_event` reads attributes by name and falls
back to dict access, so the same code path handles both shapes.

Event-type mapping
------------------

================  ===========================
NeMo event_type    ClawMetry event_type
================  ===========================
WORKFLOW_START     ``session.started``
WORKFLOW_END       ``session.ended``
LLM_START          ``prompt.submitted``
LLM_END            ``model.completed``
TOOL_START         ``tool.call``
TOOL_END           ``tool.result``
================  ===========================

These match the values produced by ``_parse_v3_event`` for OpenClaw,
so the dashboard renders NeMo sessions identically to OpenClaw sessions.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from datetime import date
from typing import Any, Optional

logger = logging.getLogger("clawmetry.adapters.nemo")


# ── Free-tier daily ingest cap (issue #1170) ───────────────────────────────
#
# NeMo Agent Toolkit users are the highest-value paid-conversion segment
# we observe (enterprise GPU buyers). Shipping the adapter under OSS gave
# the whole NeMo experience away for free, undercutting the sibling
# ``integrations/nat/`` Cloud-bound variant. The product-P0 fix caps free
# ingest at ``NEMO_FREE_DAILY_CAP`` events per UTC day; Pro users ingest
# unlimited. Counter resets at the UTC date boundary.
#
# State lives at module scope (not per-adapter) so that two independent
# NeMoAdapter instances pointing at the same local store share one cap —
# the cap is a tenant-level economic gate, not a per-instance throttle.
NEMO_FREE_DAILY_CAP = 1000

# Internal: lock + counter + date-key for the per-day budget.
_CAP_LOCK = threading.Lock()
_CAP_STATE: dict[str, Any] = {
    "date": "",          # UTC YYYY-MM-DD currently being counted
    "count": 0,          # events ingested today (Pro + Free both count for telemetry)
    "dropped": 0,        # events dropped today because cap was hit
    "warned": False,     # only log the cap-hit WARNING once per day
    "last_drop_ts": "",  # ISO timestamp of most recent drop (for banner staleness)
}


def _today_key() -> str:
    """UTC date key used to slice the cap counter."""
    return date.today().isoformat()


def _rollover_locked() -> None:
    """Reset counters when a new UTC day begins. Caller must hold ``_CAP_LOCK``."""
    today = _today_key()
    if _CAP_STATE["date"] != today:
        _CAP_STATE["date"] = today
        _CAP_STATE["count"] = 0
        _CAP_STATE["dropped"] = 0
        _CAP_STATE["warned"] = False
        _CAP_STATE["last_drop_ts"] = ""


def _is_pro() -> bool:
    """Best-effort Pro check that fails closed (treats unknown as Free).

    Reuses ``dashboard._is_pro_user()`` — the same helper PR #1553 added
    for auto-pause gating (#1169) and that #1168 uses for Telegram
    dispatch. Imported lazily so the adapter never hard-requires
    ``dashboard`` at module load (the adapter ships in the same wheel but
    standalone usage shouldn't crash if a downstream user vendored only
    the package directory).
    """
    try:
        import dashboard as _d  # noqa: WPS433
        return bool(_d._is_pro_user())
    except Exception:
        return False


def get_nemo_cap_state() -> dict:
    """Return a snapshot of the daily cap state for the dashboard banner.

    Shape (stable contract used by ``/api/nemo-cap-status`` and the
    Brain / Tokens-tab upsell banner)::

        {
            "cap": 1000,                # int — free-tier daily limit
            "used": 137,                # int — events ingested today
            "dropped": 0,               # int — events dropped today (free-tier only)
            "is_pro": False,            # bool — caller is on Cloud-Pro
            "cap_hit": False,           # bool — free-tier cap reached today
            "date": "2026-05-17",       # UTC date key for the current bucket
        }
    """
    with _CAP_LOCK:
        _rollover_locked()
        return {
            "cap": NEMO_FREE_DAILY_CAP,
            "used": int(_CAP_STATE["count"]),
            "dropped": int(_CAP_STATE["dropped"]),
            "is_pro": _is_pro(),
            "cap_hit": (not _is_pro()) and int(_CAP_STATE["count"]) >= NEMO_FREE_DAILY_CAP,
            "date": _CAP_STATE["date"] or _today_key(),
        }


def _reset_cap_state_for_tests() -> None:
    """Test-only hook — wipe cap counters between cases."""
    with _CAP_LOCK:
        _CAP_STATE["date"] = ""
        _CAP_STATE["count"] = 0
        _CAP_STATE["dropped"] = 0
        _CAP_STATE["warned"] = False
        _CAP_STATE["last_drop_ts"] = ""


# NeMo event-type → ClawMetry dot.separated event_type.
#
# Both the SCREAMING_SNAKE form emitted by NeMo's IntermediateStepType
# enum *and* the lowercase form NeMo's tracing exporters sometimes emit
# are accepted, so we don't accidentally drop events on a version that
# normalises one but not the other. Mirrors NATEventMapper in the
# standalone ``integrations/nat`` PyPI package.
_EVENT_TYPE_MAP: dict[str, str] = {
    # Workflow lifecycle
    "WORKFLOW_START": "session.started",
    "workflow_start": "session.started",
    "TASK_START":     "session.started",
    "task_start":     "session.started",
    "WORKFLOW_END":   "session.ended",
    "workflow_end":   "session.ended",
    "TASK_END":       "session.ended",
    "task_end":       "session.ended",
    # LLM calls
    "LLM_START":   "prompt.submitted",
    "llm_start":   "prompt.submitted",
    "llm_call":    "prompt.submitted",
    "LLM_END":     "model.completed",
    "llm_end":     "model.completed",
    "llm_response": "model.completed",
    # Tool calls
    "TOOL_START":  "tool.call",
    "tool_start":  "tool.call",
    "tool_call":   "tool.call",
    "TOOL_END":    "tool.result",
    "tool_end":    "tool.result",
    "tool_result": "tool.result",
    # Advisor/session-runner tool execution (pi-coding-agent SDK, #3720)
    "TOOL_EXECUTION_START": "tool.call",
    "tool_execution_start": "tool.call",
    "TOOL_EXECUTION_END":   "tool.result",
    "tool_execution_end":   "tool.result",
}

# Stable ordered list of unique ClawMetry event_types this adapter can emit.
# Tests + docs reference this — keep deduplicated.
MAPPED_EVENT_TYPES: tuple[str, ...] = (
    "session.started",
    "session.ended",
    "prompt.submitted",
    "model.completed",
    "tool.call",
    "tool.result",
)


def _now_iso() -> str:
    # Lazy import — keep top of module lean.
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()


def _coerce_ts(value: Any) -> str:
    """Return an ISO-8601 timestamp string.

    Accepts:
      * ISO-8601 strings (passed through verbatim)
      * epoch seconds (int/float) — converted
      * epoch milliseconds (int/float, ``>= 1e11``) — converted
      * None / unparseable — falls back to "now"
    """
    if value is None or value == "":
        return _now_iso()
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        from datetime import datetime, timezone
        # Heuristic: anything past year ~5138 in seconds is almost
        # certainly milliseconds. NeMo's IntermediateStep currently uses
        # seconds (float), but some OTel SDKs emit nanoseconds — we
        # don't try to handle ns to avoid mis-classifying microsecond
        # epochs; callers can pre-normalise.
        v = float(value)
        if v >= 1e11:
            v /= 1000.0
        try:
            return datetime.fromtimestamp(v, tz=timezone.utc).isoformat()
        except (OverflowError, OSError, ValueError):
            return _now_iso()
    return _now_iso()


def _get(obj: Any, key: str, default: Any = None) -> Any:
    """Duck-typed attribute/key lookup — works for dicts and namespace-ish
    objects (e.g. NeMo's ``IntermediateStep``)."""
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _get_event_type(event: Any) -> Optional[str]:
    """Pull the raw event_type string out of a NeMo event.

    Handles ``event_type``, ``type``, and the case where the value is an
    enum (``IntermediateStepType.LLM_END``) by reading ``.value`` /
    ``.name``.
    """
    raw = _get(event, "event_type") or _get(event, "type")
    if raw is None:
        return None
    if hasattr(raw, "value"):
        try:
            return str(raw.value)
        except Exception:
            pass
    if hasattr(raw, "name"):
        try:
            return str(raw.name)
        except Exception:
            pass
    return str(raw)


def _attrs(event: Any) -> dict:
    """Best-effort extraction of the OTel-style ``attributes`` dict.

    NeMo's plugin SDK has gone through three names for this field in
    recent versions — ``attributes`` (OTel-standard), ``metadata``
    (IntermediateStep), and ``payload`` (raw bus events) — so we try all
    three. Returns ``{}`` if none are present.
    """
    for key in ("attributes", "metadata", "payload", "data"):
        val = _get(event, key)
        if isinstance(val, dict):
            return val
    return {}


def _first(d: dict, *keys: str, default: Any = None) -> Any:
    """Return the first non-None value among ``d[keys[0]]``, ``d[keys[1]]``,
    … falling back to ``default``. Lets us accept multiple field names
    for the same concept (NeMo's evolved naming, OTel synonyms, etc.)
    without nested ``or`` chains that drop falsy-but-valid 0s."""
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    return default


# ---------------------------------------------------------------------------
# Adapter
# ---------------------------------------------------------------------------


class NeMoAdapter:
    """Receives NeMo Agent Toolkit events and writes them to ClawMetry's
    local DuckDB.

    Construct one of these in your NeMo bootstrap and pass
    :meth:`on_event` as the callback to whatever event source the
    toolkit exposes (e.g. ``IntermediateStepManager.subscribe`` or a
    custom ``TracingExporter``)::

        from clawmetry import local_store
        from clawmetry.adapters.nemo import NeMoAdapter

        adapter = NeMoAdapter(local_store.get_store())
        nat_manager.subscribe(adapter.on_event)

    The adapter holds no state across events except short-lived span
    timing bookkeeping; it is safe to share one instance across threads
    (``LocalStore.ingest`` is thread-safe via its internal ring buffer).
    """

    AGENT_TYPE = "nemo"

    def __init__(
        self,
        local_store: Any,
        *,
        node_id: str = "local",
        agent_id: str = "main",
        default_session_id: Optional[str] = None,
        default_model: str = "nemo-agent",
    ) -> None:
        """
        Args:
            local_store: a ``LocalStore`` (or any object exposing
                ``.ingest(event_dict)``). Pass ``clawmetry.local_store.get_store()``.
            node_id: ClawMetry node identifier — appears in the multi-node
                fleet view. Defaults to ``"local"``.
            agent_id: ClawMetry agent identifier (within the node). Defaults
                to ``"main"``.
            default_session_id: Session UUID used when an inbound event
                carries no ``trace_id`` / ``session_id``. Auto-generated.
            default_model: Model label used when an LLM event omits one.
        """
        self._store = local_store
        self._node_id = node_id
        self._agent_id = agent_id
        self._default_session_id = default_session_id or str(uuid.uuid4())
        self._default_model = default_model
        # span_id → start_time_iso, for stamping the START timestamp on
        # the matching END event (so duration analytics work even when
        # NeMo's exporter only stamps end_time on the END side).
        self._open_spans: dict[str, str] = {}

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def on_event(self, event: Any) -> Optional[dict]:
        """Map ``event`` onto a ClawMetry row and ingest it.

        Returns the ingested row dict (handy for tests / inspection),
        or ``None`` if the event was skipped (unknown type, missing
        required fields, …). Never raises — internal errors are logged
        at ``WARNING`` and swallowed, because losing one telemetry event
        should never crash the host agent.

        Issue #1170: free-tier callers are capped at ``NEMO_FREE_DAILY_CAP``
        events per UTC day. Once the cap is hit we drop subsequent events
        and surface a banner via ``/api/nemo-cap-status``. Pro users
        bypass the cap entirely.
        """
        try:
            row = self.map_event(event)
        except Exception as exc:
            logger.warning("nemo adapter: map_event raised %r - dropping", exc)
            return None
        if row is None:
            return None
        # Free-tier daily cap (#1170). Performed AFTER map_event so we
        # don't even map events that will be dropped, but BEFORE ingest
        # so we don't pollute DuckDB beyond the cap.
        with _CAP_LOCK:
            _rollover_locked()
            if not _is_pro() and _CAP_STATE["count"] >= NEMO_FREE_DAILY_CAP:
                _CAP_STATE["dropped"] = int(_CAP_STATE["dropped"]) + 1
                _CAP_STATE["last_drop_ts"] = _now_iso()
                if not _CAP_STATE["warned"]:
                    _CAP_STATE["warned"] = True
                    logger.warning(
                        "nemo adapter: free-tier daily cap reached "
                        "(%d/%d events today). Further NeMo events are "
                        "dropped until UTC midnight. Upgrade to Cloud-Pro "
                        "for unlimited ingest: "
                        "https://app.clawmetry.com/upgrade?source=nemo_cap",
                        NEMO_FREE_DAILY_CAP,
                        NEMO_FREE_DAILY_CAP,
                    )
                return None
            _CAP_STATE["count"] = int(_CAP_STATE["count"]) + 1
        try:
            self._store.ingest(row)
        except Exception as exc:
            logger.warning("nemo adapter: local_store.ingest raised %r", exc)
            return None
        return row

    def map_event(self, event: Any) -> Optional[dict]:
        """Pure mapping: NeMo event → ClawMetry row, no side-effects.

        Exposed for tests and for callers who want to inspect or
        post-process before ingest. ``on_event`` is just
        ``map_event`` + ``ingest``.
        """
        raw_type = _get_event_type(event)
        if not raw_type:
            return None
        mapped = _EVENT_TYPE_MAP.get(raw_type)
        if mapped is None:
            logger.warning(
                "nemo adapter: unknown event_type %r — dropping (known: %s)",
                raw_type,
                sorted(set(_EVENT_TYPE_MAP)),
            )
            return None

        attrs = _attrs(event)
        # session_id resolution — prefer the NeMo trace_id (groups all
        # events from one workflow run), then any session-id key the
        # caller set, then our adapter-wide default.
        session_id = (
            _get(event, "trace_id")
            or _first(attrs, "trace_id", "session_id", "workflow_id")
            or _get(event, "session_id")
            or self._default_session_id
        )
        span_id = _get(event, "span_id") or _first(attrs, "span_id") or str(uuid.uuid4())

        # Pick a timestamp. END events prefer end_time; START events
        # prefer start_time. Falls back to wall-clock now.
        if mapped in ("session.ended", "model.completed", "tool.result"):
            ts = _coerce_ts(_get(event, "end_time") or _get(event, "timestamp"))
        else:
            ts = _coerce_ts(_get(event, "start_time") or _get(event, "timestamp"))

        # Build the dot.separated row in the same shape sync.py's v3
        # parser produces (see _parse_v3_event). The dashboard's read
        # path treats agent_type="nemo" rows identically to OpenClaw
        # rows because they share this schema.
        row: dict = {
            "id": f"{session_id}:{span_id}:{mapped}:{ts}",
            "agent_type": self.AGENT_TYPE,
            "node_id": self._node_id,
            "agent_id": self._agent_id,
            "session_id": str(session_id),
            "workspace_id": None,
            "event_type": mapped,
            "ts": ts,
            "data": {},
            "cost_usd": None,
            "token_count": None,
            "model": None,
        }

        # Per-type enrichment. Mirrors sync.py::_parse_v3_event's
        # ``data`` shape (top-level discriminator + nested ``data``
        # payload) so routes/sessions.py reads the same key paths.
        inner: dict = {}

        if mapped == "session.started":
            self._open_spans[span_id] = ts
            label = (
                _first(attrs, "workflow_name", "task_name", "name")
                or _get(event, "name")
                or "nemo-workflow"
            )
            row["data"].update({"label": label, "timestamp": ts})
            inner.update({"label": label})

        elif mapped == "session.ended":
            row["data"].update({
                "label": _first(attrs, "workflow_name", "task_name") or _get(event, "name") or "",
                "status": _first(attrs, "status", default="completed"),
                "error": _first(attrs, "error"),
                "timestamp": ts,
            })
            inner.update({
                "status": row["data"]["status"],
                "error": row["data"]["error"],
            })

        elif mapped == "prompt.submitted":
            self._open_spans[span_id] = ts
            prompt = _first(attrs, "prompt", "input", "text", default="")
            model = _first(attrs, "model", "model_name") or self._default_model
            row["model"] = model
            row["data"].update({
                "finalPromptText": str(prompt),
                "modelId": model,
                "timestamp": ts,
            })
            inner.update({
                "finalPromptText": str(prompt),
                "modelId": model,
            })

        elif mapped == "model.completed":
            completion = _first(attrs, "completion", "output", "response", "text", default="")
            model = _first(attrs, "model", "model_name") or self._default_model
            in_tok = _first(attrs, "input_tokens", "prompt_tokens", "tokens_input", default=0)
            out_tok = _first(attrs, "output_tokens", "completion_tokens", "tokens_output", default=0)
            cost = _first(attrs, "cost_usd", "cost", "total_cost")
            # cost may be a dict {total, input, output} — flatten.
            if isinstance(cost, dict):
                cost = cost.get("total")
            try:
                in_tok = int(in_tok or 0)
                out_tok = int(out_tok or 0)
            except (TypeError, ValueError):
                in_tok, out_tok = 0, 0
            try:
                cost_f: Optional[float] = float(cost) if cost is not None else None
            except (TypeError, ValueError):
                cost_f = None
            total_tok = in_tok + out_tok
            last_call_usage = {
                "input": in_tok,
                "output": out_tok,
                "total": total_tok,
            }
            row["model"] = model
            row["token_count"] = total_tok
            row["cost_usd"] = cost_f
            row["data"].update({
                "completionText": str(completion),
                "assistantTexts": [str(completion)] if completion else [],
                "modelId": model,
                "promptCache": {"lastCallUsage": last_call_usage},
                "timestamp": ts,
            })
            inner.update({
                "completionText": str(completion),
                "assistantTexts": [str(completion)] if completion else [],
                "modelId": model,
                "promptCache": {"lastCallUsage": last_call_usage},
            })

        elif mapped == "tool.call":
            self._open_spans[span_id] = ts
            tool_name = (
                _first(attrs, "tool_name", "name")
                or _get(event, "name")
                or "unknown_tool"
            )
            tool_input = _first(attrs, "tool_input", "input", "args", "arguments", default={})
            row["data"].update({
                "name": tool_name,
                "input": tool_input,
                "id": span_id,
                "timestamp": ts,
            })
            inner.update({
                "name": tool_name,
                "input": tool_input,
                "id": span_id,
            })

        elif mapped == "tool.result":
            tool_name = (
                _first(attrs, "tool_name", "name")
                or _get(event, "name")
                or "unknown_tool"
            )
            output = _first(attrs, "tool_output", "output", "result", default="")
            error = _first(attrs, "error")
            row["data"].update({
                "name": tool_name,
                "tool_use_id": span_id,
                "output": output if isinstance(output, str) else str(output),
                "result": output if isinstance(output, str) else str(output),
                "is_error": bool(error),
                "error": error,
                "timestamp": ts,
            })
            inner.update({
                "name": tool_name,
                "tool_use_id": span_id,
                "output": row["data"]["output"],
                "result": row["data"]["result"],
                "is_error": row["data"]["is_error"],
                "error": error,
            })
            # Advisor retry-outcome fields (#3720): isError is an explicit bool
            # (False is meaningful — not equivalent to absent error text), so
            # _first's is-not-None guard correctly preserves it.
            _is_err_explicit = _first(attrs, "isError", "is_error")
            if _is_err_explicit is not None:
                inner["is_error"] = bool(_is_err_explicit)
                row["data"]["is_error"] = inner["is_error"]
            _outcome = _first(attrs, "retryOutcome", "retry_outcome")
            if _outcome:
                inner["retry_outcome"] = str(_outcome)
            _attempt = _first(attrs, "attemptNumber", "attempt_number")
            if _attempt is not None:
                try:
                    inner["attempt_number"] = int(_attempt)
                except (TypeError, ValueError):
                    pass

        # Stamp the discriminator the dashboard's read path looks for
        # (routes/sessions.py::_is_openclaw_event), and nest the
        # type-specific payload under ``data.data`` — mirrors
        # sync.py::_parse_v3_event.
        row["data"]["type"] = mapped
        row["data"]["data"] = inner
        return row


# ── NemoClaw RUNTIME read-side AgentAdapter ─────────────────────────────────────────
#
# NemoClaw is a Free runtime alongside OpenClaw (FREE_RUNTIMES in
# clawmetry/entitlements.py contains {"openclaw", "nemoclaw"}). It is the
# NVIDIA-flavored wrapper of OpenClaw that ingests events tagged with
# ``agent_type='nemoclaw'`` (filesystem source or in-process). This facade
# exposes those events through the standard :class:`AgentAdapter` shape so
# the multi-agent UI chip bar + /api/agents + the runtime switcher all see
# NemoClaw alongside OpenClaw.
#
# Distinct from the push-mode ``NeMoAdapter`` above, which receives NeMo
# Guardrails (governance) callback events tagged ``agent_type='nemo'``.
# Guardrails is a Free *feature* (``nemo_governance``), not a runtime.
#
# Renamed from ``NeMoReaderAdapter`` (PR #2339, OSS 0.12.370) which
# incorrectly used ``name='nemo'`` and queried governance events. The
# canonical runtime id per /api/runtimes + FREE_RUNTIMES is ``nemoclaw``;
# this rename aligns /api/agents with the rest of the runtime catalogue.
from .base import AgentAdapter, Capability, DetectResult, Event, Session


def _extract_skill_names(raw: dict) -> list:
    names = []
    for entry in raw.get("skills", []):
        if isinstance(entry, str):
            names.append(entry)
        elif isinstance(entry, dict):
            name = entry.get("name") or entry.get("id") or entry.get("skillName", "")
            if name:
                names.append(name)
    return names


def _read_nemoclaw_skill_catalog() -> dict:
    """Read catalog-metadata.json from the nemoclaw skills directory.

    Checks two candidate locations (blueprint dir first, then a flat
    ~/.nemoclaw/skills/ fallback). Returns a dict of skill_catalog_*
    keys if the file is found; empty dict otherwise — never raises.
    """
    import json
    from pathlib import Path

    home = Path.home()
    candidates = [
        home / ".nemoclaw" / "source" / "nemoclaw-blueprint" / "skills" / "catalog-metadata.json",
        home / ".nemoclaw" / "skills" / "catalog-metadata.json",
    ]
    for path in candidates:
        if not path.exists():
            continue
        try:
            raw = json.loads(path.read_text())
            meta = raw.get("metadata", {})
            return {
                "skill_catalog_min_version": meta.get("minNemoClawVersion", ""),
                "skill_catalog_tested_version": meta.get("testedNemoClawVersion", ""),
                "skill_catalog_schema_version": meta.get("schemaVersion", ""),
                "skill_catalog_export_sha256": raw.get("exportContentSha256", ""),
                "skill_catalog_source_commit": raw.get("sourceCommit", meta.get("sourceCommit", "")),
                "skill_catalog_source_sha256": raw.get("sourceContentSha256", meta.get("sourceContentSha256", "")),
                "skill_catalog_skill_names": _extract_skill_names(raw),
            }
        except Exception as exc:
            logger.debug("nemoclaw skill catalog read failed (%s): %s", path, exc)
    return {}


_OLLAMA_HOST_DOCKER_INTERNAL = "http://host.docker.internal:11434"
_OLLAMA_LOCALHOST = "http://127.0.0.1:11434"


def _resolve_ollama_host() -> tuple:
    """Resolve the Ollama base URL and how it was chosen.

    Priority order:
    1. ``OLLAMA_HOST`` env var (with http:// prefix added if missing)
    2. Docker internal host when running inside a container
    3. Loopback (127.0.0.1)

    Returns (url, mode) where mode is "explicit", "docker-internal", or
    "loopback".  Never raises.
    """
    import os

    explicit = (os.environ.get("OLLAMA_HOST") or "").strip()
    if explicit:
        if "://" not in explicit:
            explicit = "http://" + explicit
        return explicit, "explicit"
    in_docker = False
    try:
        in_docker = os.path.exists("/.dockerenv") or bool(
            (os.environ.get("OLLAMA_IN_DOCKER") or "").strip()
        )
    except Exception:
        in_docker = False
    if in_docker:
        return _OLLAMA_HOST_DOCKER_INTERNAL, "docker-internal"
    return _OLLAMA_LOCALHOST, "loopback"


def _read_nemoclaw_ollama_inference() -> dict:
    """Surface the local Ollama inference host + available model roster.

    Hits ``<host>/api/tags`` (Ollama's list-models endpoint) with a tight
    0.6 s timeout so the adapter stays fast when Ollama is absent.  Returns a
    dict with ``ollama_host``, ``ollama_host_mode``, and (when reachable)
    ``ollama_local_models`` (sorted list of model-name strings).  Never raises.
    """
    import json
    import urllib.request

    from clawmetry import url_guard as _url_guard

    host, mode = _resolve_ollama_host()
    out: dict = {"ollama_host": host, "ollama_host_mode": mode}
    # OLLAMA_HOST is configuration, not a literal: `_resolve_ollama_host`
    # prefixes `http://` only when the value carries no `://` at all, so a
    # value that already names a scheme is handed through as given. urlopen
    # also speaks file:// and ftp://, so the scheme is screened before the
    # request is built. A refused host takes the same shape an unreachable
    # one already takes -- the host and its mode are still reported, and
    # `ollama_local_models` is simply absent. See clawmetry/url_guard.py.
    if not _url_guard.is_http_url(host):
        logger.debug(
            "nemoclaw ollama model roster query skipped: host is not an "
            "http(s) URL (%s)", mode,
        )
        return out
    try:
        url = host.rstrip("/") + "/api/tags"
        with urllib.request.urlopen(url, timeout=0.6) as resp:  # nosec B310 - url_guard.is_http_url
            payload = json.loads(resp.read().decode("utf-8"))
        models = payload.get("models") if isinstance(payload, dict) else None
        names: list = []
        for m in models or []:
            if isinstance(m, dict):
                name = m.get("name") or m.get("model")
                if name:
                    names.append(str(name))
        out["ollama_local_models"] = sorted(set(names))
    except Exception as exc:
        logger.debug("nemoclaw ollama model roster query failed (%s): %s", host, exc)
    return out


def _read_model_router_model_list() -> dict:
    """Read the proxy-config YAML written by ``model-router proxy-config --output <path>``.

    Tries several candidate locations in priority order, then falls back to
    a ``model_name:`` line-regex when PyYAML is not installed. Returns a dict
    with ``modelRouterModelList`` (list of model-name strings) and
    ``modelRouterModelCount`` (int) when any config file is found; empty dict
    otherwise — never raises.
    """
    import os
    import re
    from pathlib import Path

    home = Path.home()
    venv = os.environ.get("NEMOCLAW_MODEL_ROUTER_VENV") or str(
        home / ".nemoclaw" / "model-router-venv"
    )
    # Explicit env-var override (harness or user can set this)
    env_path = os.environ.get("NEMOCLAW_MODEL_ROUTER_CONFIG", "")
    candidates = [
        Path(env_path) if env_path else None,
        home / ".nemoclaw" / "model-router-config.yaml",
        home / ".nemoclaw" / "proxy-config.yaml",
        Path(venv) / "proxy-config.yaml",
    ]

    for path in candidates:
        if path is None or not path.exists():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except Exception as exc:
            logger.debug("nemoclaw model-router config read failed (%s): %s", path, exc)
            continue
        try:
            try:
                import yaml  # type: ignore[import]
                data = yaml.safe_load(text) or {}
                names = [
                    str(entry.get("model_name", ""))
                    for entry in data.get("model_list", [])
                    if isinstance(entry, dict) and entry.get("model_name")
                ]
            except ImportError:
                # PyYAML not installed — regex fallback over raw text
                names = re.findall(r"model_name:\s*(.+?)(?:\s|$)", text)
            if names:
                return {
                    "modelRouterModelList": names,
                    "modelRouterModelCount": len(names),
                }
        except Exception as exc:
            logger.debug("nemoclaw model-router config parse failed (%s): %s", path, exc)
    return {}


def _read_nemoclaw_sandbox_lifecycle() -> dict:
    """Query openshell for sandbox name, phase, and policy (issue #3117).

    Tries ``openshell sandbox list --json`` first; falls back to plain-text
    parsing of ``openshell sandbox list``.  For each sandbox, attempts
    ``openshell sandbox get <name>`` (text) to extract the Policy field when
    it is not already present in the JSON output.  Returns
    ``{"sandboxes": [{name, phase, policy}, …]}`` or ``{}`` on any failure;
    never raises.
    """
    import os as _os
    import shutil as _shutil
    import subprocess as _sub
    import json as _j

    openshell_bin: str | None = None
    for _name in ("openshell", "openshell-cli"):
        _p = _shutil.which(_name)
        if _p:
            openshell_bin = _p
            break
    if not openshell_bin:
        for _c in ("/usr/local/bin/openshell", "/opt/openshell/bin/openshell", "/usr/bin/openshell"):
            if _os.path.isfile(_c):
                openshell_bin = _c
                break
    if not openshell_bin:
        return {}

    sandboxes: list[dict] = []
    _json_succeeded = False

    # Try JSON first (structured, preferred)
    try:
        out = _sub.check_output(
            [openshell_bin, "sandbox", "list", "--json"],
            stderr=_sub.DEVNULL,
            timeout=10,
        ).decode()
        raw = _j.loads(out)
        _json_succeeded = True
        for sb in (raw if isinstance(raw, list) else []):
            sandboxes.append({
                "name": sb.get("name", ""),
                "phase": sb.get("phase", sb.get("status", "Unknown")),
                "policy": sb.get("policy", ""),
            })
    except Exception:
        pass

    # Fall back to text: "<name> <phase>" per line (only when JSON unavailable)
    if not _json_succeeded:
        try:
            out = _sub.check_output(
                [openshell_bin, "sandbox", "list"],
                stderr=_sub.DEVNULL,
                timeout=10,
            ).decode()
            for line in out.splitlines():
                parts = line.split(None, 1)
                if parts:
                    sandboxes.append({
                        "name": parts[0],
                        "phase": parts[1].strip() if len(parts) > 1 else "Unknown",
                        "policy": "",
                    })
        except Exception:
            pass

    # Enrich each sandbox with policy via `openshell sandbox get <name>`
    for sb in sandboxes:
        if sb.get("policy") or not sb.get("name"):
            continue
        try:
            get_out = _sub.check_output(
                [openshell_bin, "sandbox", "get", sb["name"]],
                stderr=_sub.DEVNULL,
                timeout=5,
            ).decode()
            for line in get_out.splitlines():
                if line.startswith("Policy:"):
                    sb["policy"] = line[len("Policy:"):].strip()
                    break
        except Exception:
            pass

    if not sandboxes:
        return {}
    return {"sandboxes": sandboxes}


_NEMOCLAW_TRACE_TIMING_SCHEMA = "nemoclaw.trace_timing.v1"


def _read_onboard_trace_timing() -> dict:
    """Read the NemoClaw onboarding trace-timing artifact (#3651).

    Tries several candidate paths for the JSON artifact written by the harness
    during onboarding (``src/lib/onboard/tracing``). Validates
    ``schema_version`` and surfaces:
    - ``onboardTotalDurationMs`` (int) — total onboarding wall-clock time
    - ``onboardPhases`` (dict) — per-phase durations keyed by phase name

    Handles both dict-format phases ``{phase_name: duration_ms}`` and
    list-format phases ``[{name, duration_ms}]``.  Returns ``{}`` when the
    file is absent, the schema mismatches, or any parse error occurs — never
    raises.
    """
    import os as _os
    import json as _json
    from pathlib import Path

    home = Path.home()
    nemoclaw_dir = home / ".nemoclaw"
    env_path = _os.environ.get("NEMOCLAW_TRACE_TIMING_PATH", "")
    candidates = [
        Path(env_path) if env_path else None,
        nemoclaw_dir / "onboard-trace-timing.json",
        nemoclaw_dir / "scorecard" / "trace-timing.json",
        nemoclaw_dir / "scorecard-trace-timing.json",
    ]

    for path in candidates:
        if path is None or not path.exists():
            continue
        try:
            raw = _json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.debug("nemoclaw onboard trace-timing read failed (%s): %s", path, exc)
            continue
        if not isinstance(raw, dict):
            continue
        if raw.get("schema_version") != _NEMOCLAW_TRACE_TIMING_SCHEMA:
            logger.debug(
                "nemoclaw onboard trace-timing schema mismatch (%s): got %r",
                path,
                raw.get("schema_version"),
            )
            continue
        out: dict = {}
        total = raw.get("total_duration_ms")
        if isinstance(total, (int, float)) and total >= 0:
            out["onboardTotalDurationMs"] = int(total)
        phases_raw = raw.get("phases", raw.get("phase_breakdown"))
        if isinstance(phases_raw, dict):
            out["onboardPhases"] = {
                str(k): int(v)
                for k, v in phases_raw.items()
                if isinstance(v, (int, float))
            }
        elif isinstance(phases_raw, list):
            phases_dict: dict = {}
            for entry in phases_raw:
                if isinstance(entry, dict):
                    name = entry.get("name") or entry.get("phase")
                    dur = entry.get("duration_ms") or entry.get("durationMs")
                    if name and isinstance(dur, (int, float)):
                        phases_dict[str(name)] = int(dur)
            if phases_dict:
                out["onboardPhases"] = phases_dict
        if out:
            return out
    return {}


def _read_onboard_otel_trace() -> dict:
    """Read the NemoClaw onboarding OTel-format trace artifact (#5411).

    The harness (``src/lib/trace.ts``) writes this artifact when
    ``NEMOCLAW_TRACE=1``. Path resolution order:
    1. ``NEMOCLAW_TRACE_FILE`` env var (absolute or relative path).
    2. Most-recently-modified ``*.json`` under ``NEMOCLAW_TRACE_DIR`` env var.
    3. Most-recently-modified ``*.json`` under ``~/.nemoclaw/.e2e/traces/``.

    Surfaces these keys into the adapter ``meta`` dict:
    - ``onboardOtelTraceId``      (str)  — top-level ``trace_id``
    - ``onboardOtelTotalMs``      (int)  — top-level ``total_duration_ms``
    - ``onboardOtelSlowestSpans`` (list) — top-level ``slowest_spans`` list
    - ``onboardOtelHasError``     (bool) — True if any span carries
                                           ``status.code == "ERROR"``

    Returns ``{}`` when no file is found, the JSON is malformed, or any
    other error occurs — never raises.
    """
    import os as _os
    import json as _json
    from pathlib import Path

    def _find_latest_json(directory: Path):
        if not directory.is_dir():
            return None
        candidates = sorted(directory.glob("*.json"),
                            key=lambda p: p.stat().st_mtime,
                            reverse=True)
        return candidates[0] if candidates else None

    artifact_path = None
    env_file = _os.environ.get("NEMOCLAW_TRACE_FILE", "")
    if env_file:
        p = Path(env_file)
        if p.exists():
            artifact_path = p

    if artifact_path is None:
        env_dir = _os.environ.get("NEMOCLAW_TRACE_DIR", "")
        if env_dir:
            artifact_path = _find_latest_json(Path(env_dir))

    if artifact_path is None:
        artifact_path = _find_latest_json(Path.home() / ".nemoclaw" / ".e2e" / "traces")

    if artifact_path is None:
        return {}

    try:
        raw = _json.loads(artifact_path.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.debug("nemoclaw otel trace read failed (%s): %s", artifact_path, exc)
        return {}

    if not isinstance(raw, dict):
        return {}

    out: dict = {}
    if isinstance(raw.get("trace_id"), str) and raw["trace_id"]:
        out["onboardOtelTraceId"] = raw["trace_id"]
    total = raw.get("total_duration_ms")
    if isinstance(total, (int, float)) and total >= 0:
        out["onboardOtelTotalMs"] = int(total)
    if isinstance(raw.get("slowest_spans"), list):
        out["onboardOtelSlowestSpans"] = raw["slowest_spans"]

    has_error = False
    for rs in raw.get("resource_spans", []):
        if not isinstance(rs, dict):
            continue
        for ss in rs.get("scope_spans", []):
            if not isinstance(ss, dict):
                continue
            for span in ss.get("spans", []):
                if not isinstance(span, dict):
                    continue
                status = span.get("status")
                code = (status.get("code") if isinstance(status, dict)
                        else status)
                if code == "ERROR":
                    has_error = True
                    break
    out["onboardOtelHasError"] = has_error

    return out


# Orchestration capture (nemoclaw leg) ---------------------------------------
# A sandboxed OpenClaw child is "running" only while the registry row shows
# no endedAt AND recent activity — a child killed with the sandbox never gets
# a terminal write, so recency is the honest liveness signal (same window the
# hermes/claude_code legs use).
_NEMO_CHILD_RUNNING_WINDOW_S = 180.0


def _nemoclaw_subagent_rows() -> list[dict]:
    """``subagents`` rows for ``agent_type='nemoclaw'``. -> [].

    Goes through ``query_subagents`` (daemon-proxy allowlisted, see
    ``routes/local_query.py``) instead of raw ``_fetch`` SQL so the dashboard
    process — where ``get_store()`` returns the ``_ProxyStore`` and ``_fetch``
    is deliberately not proxyable — still sees the delegation rows."""
    try:
        from clawmetry import local_store as _ls
        store = _ls.get_store(read_only=True)
        rows = store.query_subagents(agent_type="nemoclaw", limit=500)
        return rows if isinstance(rows, list) else []
    except Exception as exc:
        logger.debug("nemoclaw subagent rows read failed: %s", exc)
        return []


def _nemoclaw_child_texts(store, session_id: str) -> tuple[str, str]:
    """(prompt, reply) for a sandboxed child from its OWN DuckDB events.

    The sandbox jsonl is OpenClaw v3, so ``_parse_v3_event`` lands the
    child's first user turn as ``prompt.submitted`` (``data.finalPromptText``
    — for a spawn this IS the task text the parent handed over) and its final
    answer as ``model.completed`` (``data.completionText``). Returns ('', '')
    when the child has no such events (e.g. a spawn that failed before
    writing a transcript) — never invented. Uses ``_fetch``, which is
    unavailable through the daemon proxy; the enrichment then degrades to
    the registry facts only, which is the honest floor."""
    prompt = reply = ""

    def _text(rows, key: str) -> str:
        for r in rows or []:
            raw = r[0]
            try:
                if isinstance(raw, (bytes, bytearray)):
                    raw = bytes(raw).decode("utf-8", "replace")
                obj = json.loads(raw) if isinstance(raw, str) else raw
                if isinstance(obj, dict):
                    val = obj.get(key) or (obj.get("data") or {}).get(key)
                    if val:
                        return str(val)[:400]
            except Exception:
                continue
        return ""

    try:
        rows = store._fetch(
            "SELECT data FROM events WHERE agent_type = ? AND session_id = ? "
            "AND event_type = 'prompt.submitted' ORDER BY ts ASC LIMIT 1",
            ["nemoclaw", str(session_id)],
        )
        prompt = _text(rows, "finalPromptText")
        rows = store._fetch(
            "SELECT data FROM events WHERE agent_type = ? AND session_id = ? "
            "AND event_type = 'model.completed' ORDER BY ts DESC LIMIT 3",
            ["nemoclaw", str(session_id)],
        )
        reply = _text(rows, "completionText")
    except Exception as exc:
        logger.debug("nemoclaw child text read failed: %s", exc)
    return prompt, reply


def _nemoclaw_apply_subagent_row(session: Session, row: dict, store) -> None:
    """Enrich one child Session in place from its ``subagents`` row.

    parent_id is set ONLY when the sandbox registry resolved a real spawner
    (``spawnedBy`` -> parent transcript uuid) — advisor-dir sessions and
    orphan children keep parent_id None rather than getting a guessed edge."""
    data = row.get("data") if isinstance(row.get("data"), dict) else {}
    parent = row.get("parent_session_id")
    if parent:
        session.parent_id = str(parent)
    session.extra["kind"] = "subagent"
    session.extra["isSubagent"] = True
    session.extra["depth"] = int(data.get("depth") or 1)
    # OpenClaw spawns carry no named persona — subagentRole ('leaf' /
    # 'coordinator') is the closest on-disk fact; never invent one.
    session.extra["agentType"] = data.get("subagentRole") or "subagent"
    label = str(data.get("label") or "")
    if label:
        session.extra["label"] = label
        if not session.title or session.title.startswith("NemoClaw session"):
            session.title = label
    if data.get("sandbox"):
        session.extra["sandbox"] = data["sandbox"]
    prompt, reply = _nemoclaw_child_texts(store, session.id)
    # The registry task (parent-declared) wins as prompt; the child's first
    # user turn is the same text when the transcript exists.
    task = str(row.get("task") or "")
    if task:
        session.extra["prompt"] = task[:400]
    elif prompt:
        session.extra["prompt"] = prompt
    if reply:
        session.extra["reply"] = reply
    status = str(row.get("status") or "").lower()
    raw_status = str(data.get("rawStatus") or status).lower()
    if any(b in raw_status for b in ("error", "fail", "kill", "cancel", "timeout")):
        session.end_reason = "error"
    ended_ms = int(data.get("endedAtMs") or 0)
    updated_ms = int(data.get("updatedAtMs") or 0)
    if not ended_ms and updated_ms:
        if (time.time() - updated_ms / 1000.0) <= _NEMO_CHILD_RUNNING_WINDOW_S:
            session.cost_status = "running"
    if ended_ms and session.ended_at is None:
        session.ended_at = ended_ms / 1000.0
    started_ms = int(data.get("startedAtMs") or 0)
    if started_ms and not session.started_at:
        session.started_at = started_ms / 1000.0


class NemoClawAdapter(AgentAdapter):
    """Read-side adapter for the NemoClaw Free runtime.

    Reads events tagged ``agent_type='nemoclaw'`` from DuckDB. Detection
    is "any nemoclaw-tagged events present" so an OSS install with no
    NemoClaw data does not clutter the chip bar.

    Orchestration capture: a NemoClaw sandbox hosts a full OpenClaw
    workspace, so a sandboxed agent can spawn sub-agents exactly like host
    OpenClaw (``agent:main:subagent:<uuid>`` entries in the sandbox's own
    ``sessions.json``). The sync daemon reads that index per sandbox
    (``sync.py::sync_sandbox_sessions_openshell`` +
    ``_parse_openclaw_subagent_index``) and upserts ``subagents`` rows with
    ``agent_type='nemoclaw'``; ``list_sessions`` joins those rows back so a
    child appears as a Session with ``parent_id`` + ``extra.kind='subagent'``
    and its prompt/reply lifted from its OWN transcript events. Advisor-dir
    sessions are sibling agents, not delegations — they never get a parent
    edge. NOT recoverable: per-child token splits when the sandboxed
    OpenClaw predates per-subagent usage stamping, and any child whose
    sandbox was deleted before a sync tick ran.
    """

    name = "nemoclaw"
    display_name = "NemoClaw"

    def detect(self) -> DetectResult:
        n = 0
        try:
            from clawmetry import local_store as _ls
            store = _ls.get_store(read_only=True)
            # MUST be a query_* shape, not ``_fetch``. Outside the daemon
            # process this is a ``_ProxyStore``, which refuses private helpers
            # and returns None, so the raw-SQL form made ``detected`` False on
            # every standard install (the daemon holds the writer lock) while
            # logging a warning into ``clawmetry status``. NemoClaw is one of
            # the two FREE runtimes, so it silently vanished from the runtime
            # list for anyone not running single-process.
            n = int(store.query_event_count(runtime="nemoclaw") or 0)
        except Exception as exc:
            logger.debug("nemoclaw detect read failed: %s", exc)
        meta: dict = {"event_count": n}
        meta.update(_read_nemoclaw_skill_catalog())
        meta.update(_read_model_router_model_list())
        meta.update(_read_nemoclaw_sandbox_lifecycle())
        meta["ollama_inference"] = _read_nemoclaw_ollama_inference()
        meta.update(_read_onboard_trace_timing())
        meta.update(_read_onboard_otel_trace())
        return DetectResult(
            name=self.name,
            display_name=self.display_name,
            detected=n > 0,
            running=False,
            workspace="(DuckDB-backed runtime view)",
            session_count=0,
            capabilities=[c.value for c in self.capabilities()],
            meta=meta,
        )

    def list_sessions(self, limit: int = 100) -> list[Session]:
        sessions: list[Session] = []
        try:
            from clawmetry import local_store as _ls
            store = _ls.get_store(read_only=True)
            rows = store._fetch(
                "SELECT session_id, MIN(ts) AS started, MAX(ts) AS ended, "
                "COUNT(*) AS n_events, SUM(token_count) AS tokens, "
                "SUM(cost_usd) AS cost, ANY_VALUE(runtime_kind) AS runtime_kind "
                "FROM events "
                "WHERE agent_type = ? AND session_id IS NOT NULL "
                "GROUP BY session_id ORDER BY started DESC LIMIT ?",
                ["nemoclaw", int(limit)],
            )
            for r in rows or []:
                sid = r[0]
                started = r[1] or 0.0
                ended = r[2] or 0.0
                # ts column is VARCHAR (ISO string or epoch-as-string);
                # coerce to float for the dataclass typed fields.
                try:
                    started_f = float(started) if started not in ("", None) else 0.0
                except (TypeError, ValueError):
                    started_f = 0.0
                try:
                    ended_f = float(ended) if ended not in ("", None) else None
                except (TypeError, ValueError):
                    ended_f = None
                n_ev = int(r[3] or 0)
                tokens = int(r[4] or 0)
                cost = float(r[5] or 0.0)
                rk = str(r[6]) if r[6] else ""
                extra: dict = {}
                if rk:
                    extra["runtimeKind"] = rk
                sessions.append(Session(
                    agent=self.name,
                    id=str(sid),
                    title=f"NemoClaw session {str(sid)[:8]}",
                    started_at=started_f,
                    ended_at=ended_f,
                    message_count=n_ev,
                    total_tokens=tokens,
                    cost_usd=cost,
                    extra=extra,
                ))
        except Exception as exc:
            logger.debug("nemoclaw list_sessions read failed: %s", exc)

        # Orchestration capture: join the sandbox registry's delegation rows
        # back onto the event-derived sessions. Children whose transcript
        # events already landed (session_id == subagent uuid, or the legacy
        # pre-capture file uuid via data.sessionId) are enriched in place;
        # a child the registry knows but that never wrote a transcript
        # (observed live: a 55 ms 'failed' spawn) is synthesised from the
        # registry row alone — with NO prompt/reply invented for it.
        try:
            sa_rows = _nemoclaw_subagent_rows()
            if sa_rows:
                from clawmetry import local_store as _ls
                store = _ls.get_store(read_only=True)
                by_id: dict[str, dict] = {}
                for row in sa_rows:
                    said = str(row.get("subagent_id") or "")
                    if not said:
                        continue
                    by_id[said] = row
                    d = row.get("data") if isinstance(row.get("data"), dict) else {}
                    if d.get("sessionId"):
                        by_id.setdefault(str(d["sessionId"]), row)
                seen: set[str] = set()
                for s in sessions:
                    row = by_id.get(s.id)
                    if row is not None:
                        _nemoclaw_apply_subagent_row(s, row, store)
                        seen.add(str(row.get("subagent_id") or ""))
                for row in sa_rows:
                    said = str(row.get("subagent_id") or "")
                    if not said or said in seen:
                        continue
                    child = Session(
                        agent=self.name,
                        id=said,
                        title=f"NemoClaw session {said[:8]}",
                        message_count=0,
                        total_tokens=int(row.get("token_count") or 0),
                        cost_usd=float(row.get("cost_usd") or 0.0),
                    )
                    _nemoclaw_apply_subagent_row(child, row, store)
                    sessions.append(child)
        except Exception as exc:
            logger.debug("nemoclaw subagent enrichment failed: %s", exc)
        return sessions

    def list_events(self, session_id: str, limit: int = 500) -> list[Event]:
        events: list[Event] = []
        try:
            from clawmetry import local_store as _ls
            store = _ls.get_store(read_only=True)
            rows = store._fetch(
                "SELECT id, event_type, ts, model, token_count, data, runtime_kind "
                "FROM events WHERE agent_type = ? AND session_id = ? "
                "ORDER BY ts ASC LIMIT ?",
                ["nemoclaw", str(session_id), int(limit)],
            )
            for r in rows or []:
                ts_raw = r[2]
                try:
                    ts_f = float(ts_raw) if ts_raw not in (None, "") else 0.0
                except (TypeError, ValueError):
                    ts_f = 0.0
                extra: dict = {}
                if r[3]:
                    extra["model"] = r[3]
                if r[6]:
                    extra["runtimeKind"] = str(r[6])
                raw_data = r[5]
                if raw_data is not None:
                    try:
                        if isinstance(raw_data, (bytes, bytearray)):
                            raw_data = bytes(raw_data).decode("utf-8", "replace")
                        obj = (
                            json.loads(raw_data) if isinstance(raw_data, str) else raw_data
                        )
                        if isinstance(obj, dict):
                            if r[1] == "sandbox.audit_log":
                                for _field in (
                                    "class_uid", "type_uid", "activity_name",
                                    "verdict", "rule_name",
                                ):
                                    _val = obj.get(_field)
                                    if _val is not None:
                                        extra[_field] = _val
                                extra["ocsf"] = True
                            elif r[1] in (
                                "analysis_error", "ANALYSIS_ERROR",
                                "commit_prose",   "COMMIT_PROSE",
                                "repair_prose",   "REPAIR_PROSE",
                            ):
                                # Advisor-session run output-state classification
                                # (#3840): emitAnalysisError / emitCommitProse /
                                # emitRepairProse each produce a distinct event
                                # so the dashboard can tell apart the three
                                # advisor outcomes.
                                _ot = (
                                    obj.get("outputType")
                                    or obj.get("output_type")
                                    or r[1].lower()
                                )
                                extra["output_type"] = str(_ot)
                            # Advisor-session tool-execution retry/exhaustion
                            # lifecycle (#3650): tool_execution_start /
                            # tool_execution_end events carry attempt number,
                            # per-attempt error flag, and resolved retry outcome
                            # so the dashboard can distinguish a single clean
                            # call from fail-then-success or exhaustion.
                            # isError uses is-not-None (False is meaningful).
                            _attempt = (
                                obj.get("attemptNumber")
                                or obj.get("attempt_number")
                            )
                            if _attempt is not None:
                                try:
                                    extra["attempt_number"] = int(_attempt)
                                except (TypeError, ValueError):
                                    pass
                            _is_err = obj.get("isError")
                            if _is_err is None:
                                _is_err = obj.get("is_error")
                            if _is_err is not None:
                                extra["is_error"] = bool(_is_err)
                            _rr = (
                                obj.get("retryResponse")
                                or obj.get("retry_response")
                            )
                            if _rr:
                                extra["retry_response"] = _rr
                    except Exception:
                        pass
                events.append(Event(
                    agent=self.name,
                    session_id=str(session_id),
                    id=str(r[0]),
                    type=str(r[1] or "event"),
                    ts=ts_f,
                    tokens=int(r[4] or 0),
                    extra=extra,
                ))
        except Exception as exc:
            logger.debug("nemoclaw list_events read failed: %s", exc)
        return events

    def capabilities(self) -> set[Capability]:
        return {
            Capability.SESSIONS,
            Capability.EVENTS,
            Capability.BRAIN,
            Capability.COST,
            Capability.SKILLS,
            Capability.LOGS,
            # Genuinely emitted: list_sessions joins the sandbox registry's
            # subagents rows and sets parent_id + extra.kind='subagent' on
            # every persisted delegation (orchestration capture, nemoclaw leg).
            Capability.SUBAGENTS,
            # Same transcript format as OpenClaw (the sandboxed agent writes
            # OpenClaw session JSONL): thinking blocks survive when set.
            Capability.REASONING,
        }

    def trail_coverage(self) -> dict:
        """NemoClaw runs OpenClaw inside the sandbox, so the session rows it
        ingests carry the same assistant ``message.content[]`` ``thinking``
        blocks OpenClaw writes, under the same condition (a thinking level
        set for the session). The guardrail audit log adds decisions but no
        model reasoning of its own.

        Inputs are ``none``: the sandbox hosts a full OpenClaw workspace, so
        the trajectory sidecar with context.compiled EXISTS inside the
        sandbox, but the sandbox sync (sync.py, openshell ls/cat) pulls the
        transcript only and skips ".trajectory." files. Until that reader is
        extended the honest answer is none: nothing is captured, not
        "partially"."""
        return {
            "inputs": "none",
            "reasoning": "partial",
            "note": ("OpenClaw-format assistant message.content[] thinking "
                     "blocks, present only while a thinking level is set; "
                     "sandbox.audit_log rows carry guardrail decisions, not "
                     "model reasoning. Sandbox sync reads <sid>.jsonl only; the "
                     ".trajectory.jsonl sidecar that carries context.compiled is "
                     "not pulled from the sandbox yet."),
        }


# Back-compat alias: the previous (mis-named) class still imports OK so
# any out-of-tree code that referenced ``NeMoReaderAdapter`` from
# ``clawmetry.adapters.nemo`` keeps working. Marked for removal once
# downstream usage is confirmed clean.
NeMoReaderAdapter = NemoClawAdapter


__all__ = [
    "NeMoAdapter",
    "NemoClawAdapter",
    "NeMoReaderAdapter",  # back-compat alias for NemoClawAdapter
    "MAPPED_EVENT_TYPES",
    "NEMO_FREE_DAILY_CAP",
    "get_nemo_cap_state",
]
