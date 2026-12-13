"""
clawmetry/quality_signals.py — evidence-bearing quality signals.

THE RULE THIS MODULE EXISTS TO ENFORCE:

    A verdict is a claim with evidence. No exhibits, no verdict.

Background (audit 2026-08-15). The previous Quality surface graded sessions
from a single string-similarity heuristic whose only false-positive guard read
tool use from ``data.message.content[*].type == "tool_use"`` — the OpenClaw /
Anthropic block-list shape. Every family runtime (claude_code, codex, cursor,
…) emits tool calls as SEPARATE ``tool_call`` events carrying
``data.tool_calls[*]``, so the guard parsed nothing, never fired, and the
detector flagged sessions that had made 39–63 real tool calls inside the very
window it examined. It also stamped every row's runtime from a loop variable.
Both bugs were silent: no exception, no empty result, just a confident wrong
answer. Tests stayed green because they ran OpenClaw fixtures through an
OpenClaw-shaped parser.

The defences, in order:

  1. **Two dialects, one reader.** ``normalize_events`` collapses the family
     vocabulary (``tool_call`` / ``tool_result`` / ``message`` / ``thinking`` /
     ``compaction`` / ``error``) AND the OpenClaw dotted vocabulary
     (``tool.use`` / ``tool.result`` / ``message`` / ``model.completed``) into
     one ``NormalizedEvent``. Signals never touch a raw payload again, so a new
     runtime shape is one reader change, not N silent blind spots.
  2. **Capabilities are declared and checked.** Every signal names the fields
     it needs. ``probe_capabilities`` reports what a runtime ACTUALLY emitted.
     A signal whose inputs are absent returns ``not_measurable`` — never a
     clean bill of health. That is the exact failure the audit found.
  3. **Exhibits or nothing.** ``Verdict.__post_init__`` refuses to construct a
     verdict with an empty exhibit list. The invariant is enforced at the type
     boundary, so no caller can route around it.
  4. **Confidence is derived.** From sample size and margin over threshold —
     never a literal. The old classifier returned a hardcoded 0.8 for every
     flagged session and 0.85 for every success, which made the surface
     unfalsifiable.

Public surface:
    normalize_events(rows)                 -> list[NormalizedEvent]
    probe_capabilities(events)             -> RuntimeCapabilities
    extract_signals(events, *, thresholds) -> list[Verdict]
    SIGNALS                                -> the declared signal registry
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Iterable

_FRAC_SEC_RE = re.compile(r"(\.\d+)")

# ── event-type dialects ────────────────────────────────────────────────────
#
# The family adapters normalise to the first column; OpenClaw's v3 parser
# emits the second. Anything not listed here is carried through as "other"
# rather than dropped, so a new event type shows up in capability probes
# instead of vanishing.

_KIND_BY_TYPE: dict[str, str] = {
    # family (normalised adapter envelope)
    "message":        "message",
    "tool_call":      "tool_call",
    "tool_result":    "tool_result",
    "thinking":       "thinking",
    "compaction":     "compaction",
    "error":          "error",
    "model_change":   "model_change",
    # OpenClaw v3 (dotted)
    "tool.use":       "tool_call",
    "tool.call":      "tool_call",
    "tool.result":    "tool_result",
    "model.completed": "message",
    "model.changed":  "model_change",
    "assistant":      "message",
    "user":           "message",
    "session.started": "session_start",
    "session.ended":  "session_end",
}

# Roles that mean "the agent spoke", across dialects.
_ASSISTANT_ROLES = frozenset({"assistant", "model", "ai"})


@dataclass
class NormalizedEvent:
    """One event, dialect-independent. Signals read ONLY this."""

    kind: str                      # message | tool_call | tool_result | ...
    ts: float | None               # epoch seconds, None when unparseable
    role: str = ""
    text: str = ""
    tool_name: str = ""
    tool_input: dict[str, Any] = field(default_factory=dict)
    is_error: bool | None = None   # None = the runtime told us nothing
    benign_error: bool = False
    raw_type: str = ""
    session_id: str = ""
    tool_call_id: str = ""
    tool_call_id_reported: bool = False

    @property
    def is_assistant(self) -> bool:
        return self.role in _ASSISTANT_ROLES

    @property
    def file_path(self) -> str:
        """The file a tool acted on, when the input names one."""
        for k in ("file_path", "path", "filename", "filepath", "notebook_path"):
            v = self.tool_input.get(k)
            if isinstance(v, str) and v:
                return v
        return ""

    @property
    def input_digest(self) -> str:
        """Stable short digest of the tool input, for repeat detection.

        Deliberately content-based, NOT identity-based: two Edit calls on the
        same file with the same payload must collide, while an Edit on a
        different file must not.
        """
        if not self.tool_input:
            return self.tool_name
        try:
            import hashlib
            import json
            blob = json.dumps(self.tool_input, sort_keys=True, default=str)[:4000]
            h = hashlib.sha256(blob.encode("utf-8")).hexdigest()[:10]
        except Exception:
            h = str(len(str(self.tool_input)))
        return f"{self.tool_name}:{h}"


def _epoch(ts: Any) -> float | None:
    """ISO / epoch-ms / epoch-s -> epoch seconds. None when unparseable."""
    if ts is None or isinstance(ts, bool):
        return None
    if isinstance(ts, (int, float)):
        v = float(ts)
        if not math.isfinite(v):
            return None
        # Heuristic: anything past year ~2001 in ms is a millisecond stamp.
        return v / 1000.0 if abs(v) >= 1e11 else v
    s = str(ts).strip()
    if not s:
        return None
    iso = s[:-1] + "+00:00" if s.endswith(("Z", "z")) else s
    iso = _FRAC_SEC_RE.sub(lambda m: (m.group(1) + "000000")[:7], iso, count=1)
    try:
        dt = datetime.fromisoformat(iso)
        # A naive stamp is UTC by convention everywhere in the store; without
        # this the epoch shifts by the local offset and every duration is wrong.
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except (ValueError, TypeError):
        pass
    try:
        v = float(s)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v):
        return None
    return v / 1000.0 if abs(v) >= 1e11 else v


def _text_of(data: dict[str, Any]) -> str:
    """Assistant-visible text across every shape we have observed.

    Family adapters put a plain string in ``content``. OpenClaw v3 uses a
    ``message`` envelope whose ``content`` may be a string or an Anthropic
    block list. ``finalPromptText`` / ``completionText`` / ``output`` cover the
    daemon-normalised v3 rows.
    """
    if not isinstance(data, dict):
        return ""
    c = data.get("content")
    if isinstance(c, str) and c:
        return c
    if isinstance(c, list):
        parts = [b.get("text") for b in c
                 if isinstance(b, dict) and isinstance(b.get("text"), str)]
        if parts:
            return " ".join(parts)
    msg = data.get("message")
    if isinstance(msg, dict):
        mc = msg.get("content")
        if isinstance(mc, str) and mc:
            return mc
        if isinstance(mc, list):
            parts = [b.get("text") for b in mc
                     if isinstance(b, dict) and isinstance(b.get("text"), str)]
            if parts:
                return " ".join(parts)
    for k in ("finalPromptText", "completionText", "text", "output", "result"):
        v = data.get(k)
        if isinstance(v, str) and v:
            return v
    return ""


def _input_of(tc: dict[str, Any]) -> dict:
    """A tool call's argument object, from ``input`` or ``arguments``.

    Codex (and the OpenAI function-calling shape generally) records
    ``arguments`` as a JSON-encoded STRING, not an object. Reading only dicts
    dropped every Codex input, so thrash detection was unsupported, no signal
    applied, and every Codex session was "not measurable" -- the Harness
    Engineering bench stamped the whole runtime "Can't see" (2026-09-11).
    """
    for k in ("input", "arguments"):
        v = tc.get(k)
        if isinstance(v, str) and v.lstrip().startswith("{"):
            try:
                import json
                v = json.loads(v)
            except Exception:
                continue
        if isinstance(v, dict) and v:
            return v
    return {}


def _identity_of(data: dict, keys: tuple[str, ...]) -> tuple[str, bool]:
    """Keep exact bounded native references; invalid presence is not absence."""
    values = [data[key] for key in keys if key in data]
    if not values:
        return "", False
    try:
        if any(type(value) is not str or not value
               or len(value) > 256 or len(value.encode("utf-8")) > 256
               for value in values):
            return "", True
    except UnicodeError:
        return "", True
    return (values[0] if all(value == values[0] for value in values) else ""), True


_RESULT_ID_KEYS = ("tool_call_id", "tool_use_id", "call_id", "toolCallId", "toolUseId")
_CALL_ID_KEYS = ("id",) + _RESULT_ID_KEYS


def _merge_identities(one, two):
    if not one[1]:
        return two
    if not two[1]:
        return one
    return (one[0] if one[0] and one[0] == two[0] else ""), True


def _envelope_identity_of(data, keys):
    extra = data.get("extra")
    return _merge_identities(
        _identity_of(data, keys),
        _identity_of(extra, _RESULT_ID_KEYS) if isinstance(extra, dict) else ("", False),
    )


def _tool_call_records_of(data: dict[str, Any]) -> list[tuple[str, dict, str, bool]]:
    """Name, input and native reference observations across both dialects.

    This is the function whose family-shape blindness caused the audit. It now
    reads, in order: the family ``data.tool_calls[]`` list, the family
    ``data.tool_name`` scalar, the OpenClaw v3 flat ``data.name`` + ``input``,
    and the Anthropic block list under ``data.message.content[]``.
    """
    out: list[tuple[str, dict, str, bool]] = []
    if not isinstance(data, dict):
        return out

    # family: {"tool_calls": [{"name": "Bash", "input": {...}}], ...}
    #
    # The argument key is NOT uniform: Claude Code / Copilot / Antigravity use
    # ``input``, while goose / opencode / qwen_code / n8n use ``arguments``.
    # Reading only one of them recovers the tool NAME but silently drops every
    # argument, which leaves thrash and forward-progress detection permanently
    # dead for those runtimes while the capability probe still looks healthy.
    # Caught by tests/test_quality_runtime_conformance.py; keep both keys.
    tcs = data.get("tool_calls")
    if isinstance(tcs, list):
        for tc in tcs:
            if isinstance(tc, dict):
                identity, reported = _envelope_identity_of(tc, _CALL_ID_KEYS)
                # OpenAI chat-completions nests the call one level down:
                # {"type": "function", "function": {"name", "arguments"}}.
                # hermes / kimi / devin / picoclaw / openworker write it that
                # way; reading only the top level lost even the tool NAME.
                fn = tc.get("function")
                if not tc.get("name") and isinstance(fn, dict):
                    inner_id, inner_reported = _envelope_identity_of(fn, _CALL_ID_KEYS)
                    if inner_reported:
                        if reported and (not inner_id or inner_id != identity):
                            identity = ""
                        elif not reported:
                            identity = inner_id
                        reported = True
                    tc = fn
                name = str(tc.get("name") or "").strip()
                out.append((name, _input_of(tc), identity, reported))
    if out:
        return out

    # OpenClaw v3 flat: {"name": "read_file", "input": {...}}
    name = data.get("name")
    if isinstance(name, str) and name:
        return [(name.strip(), _input_of(data), *_envelope_identity_of(data, _CALL_ID_KEYS))]

    # family scalar fallback (preserve any input/arguments on data)
    tn = data.get("tool_name")
    if isinstance(tn, str) and tn.strip():
        return [(tn.strip(), _input_of(data), *_envelope_identity_of(data, _CALL_ID_KEYS))]

    # Anthropic block list (nested under message.content or top-level content)
    block_lists: list[Any] = []
    msg = data.get("message")
    if isinstance(msg, dict) and isinstance(msg.get("content"), list):
        block_lists.append(msg["content"])
    if isinstance(data.get("content"), list):
        block_lists.append(data["content"])
    for blocks in block_lists:
        for blk in blocks:
            if isinstance(blk, dict) and blk.get("type") in ("tool_use", "tool_call"):
                out.append((str(blk.get("name") or "").strip(), _input_of(blk),
                            *_envelope_identity_of(blk, _CALL_ID_KEYS)))
        if out:
            break
    return out


def _tool_calls_of(data: dict[str, Any]) -> list[tuple[str, dict]]:
    """Compatibility projection of the dialect reader's name/input pairs."""
    return [(name, ipt) for name, ipt, _, _ in _tool_call_records_of(data)]


def _result_identity_of(data: dict) -> tuple[str, bool, dict | None]:
    """A result's own event id is not an invocation reference."""
    identity, reported = _envelope_identity_of(data, _RESULT_ID_KEYS)
    msg = data.get("message")
    blocks = msg.get("content") if isinstance(msg, dict) else data.get("content")
    results = [b for b in blocks if isinstance(b, dict) and b.get("type") == "tool_result"] if isinstance(blocks, list) else []
    if len(results) > 1:
        return "", True, None
    if results:
        block = results[0]
        inner_id, inner_reported = _envelope_identity_of(block, _RESULT_ID_KEYS)
        if inner_reported:
            if reported and (not inner_id or inner_id != identity):
                return "", True, block
            if not reported:
                identity = inner_id
            reported = True
        return identity, reported, block
    return identity, reported, None


def _opt_bool(v: Any) -> bool | None:
    """Parse an optional boolean flag; ``None`` means unreported."""
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, int):
        return bool(v)
    if isinstance(v, float):
        return bool(v) if math.isfinite(v) else None
    if isinstance(v, str):
        s = v.strip().lower()
        if s in ("true", "1", "yes"):
            return True
        if s in ("false", "0", "no"):
            return False
        return None
    return None


def _error_of(data: dict[str, Any]) -> tuple[bool | None, bool]:
    """(is_error, benign) from either dialect.

    Returns ``(None, ...)`` when the runtime reported NOTHING about success,
    which is materially different from "reported success". Signals must not
    treat silence as a pass; that distinction is what makes
    ``not_measurable`` possible instead of a false clean bill of health.
    """
    if not isinstance(data, dict):
        return (None, False)
    extra = data.get("extra")
    extra_d = extra if isinstance(extra, dict) else {}
    benign = bool(
        _opt_bool(data.get("benign_error"))
        or _opt_bool(extra_d.get("benign_error"))
    )
    for k in ("isError", "is_error"):
        if k in extra_d:
            parsed = _opt_bool(extra_d[k])
            if parsed is not None:
                return (parsed, benign)
    for k in ("is_error", "isError"):
        if k in data:
            parsed = _opt_bool(data[k])
            if parsed is not None:
                return (parsed, benign)
    return (None, benign)


def normalize_events(rows: Iterable[dict[str, Any]] | None) -> list[NormalizedEvent]:
    """Raw DuckDB event rows → dialect-independent events, oldest first.

    ``data`` may arrive as a dict or as a JSON blob/bytes (DuckDB BLOB
    column); both are handled. Never raises — a row that cannot be parsed is
    skipped rather than poisoning the whole session.
    """
    out: list[NormalizedEvent] = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        data = r.get("data")
        if isinstance(data, (bytes, bytearray)):
            try:
                import json
                data = json.loads(data.decode("utf-8", "replace"))
            except Exception:
                data = {}
        elif isinstance(data, str):
            try:
                import json
                data = json.loads(data)
            except Exception:
                data = {}
        if not isinstance(data, dict):
            data = {}

        raw_type = str(r.get("event_type") or "").strip()
        kind = _KIND_BY_TYPE.get(raw_type.lower(), "other")
        is_err, benign = _error_of(data)

        # Tool use is not always carried by a tool-typed event. OpenClaw and
        # any Anthropic-style transcript put ``tool_use`` blocks INSIDE an
        # assistant message, so a message event can be a tool call. Parse
        # first, classify second — keying off the event type alone is exactly
        # the assumption that made the previous detector blind, and skipping
        # this promotion would rebuild the same blind spot facing the other
        # dialect.
        calls: list[tuple[str, dict, str, bool]] = []
        if kind in ("tool_call", "message"):
            calls = _tool_call_records_of(data)
            if any(c[0] for c in calls) and kind == "message":
                kind = "tool_call"

        msg = data.get("message") if isinstance(data.get("message"), dict) else None
        role = str(
            data.get("role")
            or (msg.get("role") if msg is not None else "")
            or ""
        ).strip().lower()
        ts = _epoch(r.get("ts"))
        text = _text_of(data)
        sid = str(r.get("session_id") or "")
        result_id, result_reported, result_block = _result_identity_of(data) if kind == "tool_result" else ("", False, None)
        if result_block is not None and is_err is None:
            is_err, block_benign = _error_of(result_block)
            benign = benign or block_benign

        if kind == "tool_call" and len(calls) > 1:
            named_calls = [c for c in calls if c[0]] or calls
            for idx, (name, ipt, call_id, reported) in enumerate(named_calls):
                out.append(NormalizedEvent(
                    kind=kind,
                    ts=ts,
                    role=role,
                    text=text if idx == 0 else "",
                    tool_name=name,
                    tool_input=ipt,
                    is_error=is_err,
                    benign_error=benign,
                    raw_type=raw_type,
                    session_id=sid,
                    tool_call_id=call_id,
                    tool_call_id_reported=reported,
                ))
        else:
            name, ipt, call_id, reported = calls[0] if calls else ("", {}, "", False)
            if kind == "tool_result" and not name:
                name = str(data.get("tool_name") or data.get("name") or "").strip()
            out.append(NormalizedEvent(
                kind=kind,
                ts=ts,
                role=role,
                text=text,
                tool_name=name,
                tool_input=ipt,
                is_error=is_err,
                benign_error=benign,
                raw_type=raw_type,
                session_id=sid,
                tool_call_id=result_id if kind == "tool_result" else call_id,
                tool_call_id_reported=result_reported if kind == "tool_result" else reported,
            ))
    out.sort(key=lambda e: (e.ts is None, e.ts or 0.0))
    return out


# ── capability probing ─────────────────────────────────────────────────────

@dataclass
class RuntimeCapabilities:
    """What a runtime ACTUALLY emitted — observed, never assumed.

    ``unknown`` is a first-class state. A runtime we have not seen data from
    does not get an optimistic default; its signals report not_measurable and
    the UI says so, rather than implying health we cannot observe.
    """

    runtime: str = ""
    event_kinds: set[str] = field(default_factory=set)
    has_tool_calls: bool = False
    has_tool_inputs: bool = False       # tool_call carries a parseable input
    has_file_paths: bool = False        # tool input names a file
    has_error_flags: bool = False       # tool_result carries isError
    has_timestamps: bool = False
    sample_events: int = 0

    def supports(self, signal_name: str) -> bool:
        sig = SIGNALS.get(signal_name)
        return bool(sig and sig.requires(self))

    def as_dict(self) -> dict[str, Any]:
        return {
            "runtime":         self.runtime,
            "event_kinds":     sorted(self.event_kinds),
            "has_tool_calls":  self.has_tool_calls,
            "has_tool_inputs": self.has_tool_inputs,
            "has_file_paths":  self.has_file_paths,
            "has_error_flags": self.has_error_flags,
            "has_timestamps":  self.has_timestamps,
            "sample_events":   self.sample_events,
            "supported_signals": sorted(
                n for n in SIGNALS if self.supports(n)
            ),
        }


def probe_capabilities(
    events: list[NormalizedEvent],
    *,
    runtime: str = "",
) -> RuntimeCapabilities:
    """Observe what this runtime emits. Pure; never raises."""
    caps = RuntimeCapabilities(runtime=runtime, sample_events=len(events))
    for e in events:
        caps.event_kinds.add(e.kind)
        if e.kind == "tool_call":
            if e.tool_name:
                caps.has_tool_calls = True
            if e.tool_input:
                caps.has_tool_inputs = True
            if e.file_path:
                caps.has_file_paths = True
        if e.kind == "tool_result" and e.is_error is not None:
            caps.has_error_flags = True
        if e.ts is not None:
            caps.has_timestamps = True
    return caps


# ── the verdict contract ───────────────────────────────────────────────────

class EvidenceError(ValueError):
    """Raised when a verdict is constructed without exhibits.

    This is deliberately a hard failure rather than a silent downgrade: a
    verdict with no evidence is the exact defect this module exists to
    prevent, and swallowing it would reintroduce it.
    """


@dataclass
class Verdict:
    """A quality claim, inseparable from the evidence for it."""

    name: str
    runtime: str
    confidence: float
    signal: str
    observed: dict[str, Any]
    threshold: dict[str, Any]
    window: dict[str, Any]
    exhibits: list[dict[str, Any]]
    session_id: str = ""
    severity: str = "rough"           # rough | note

    def __post_init__(self) -> None:
        if not self.exhibits:
            raise EvidenceError(
                f"verdict {self.name!r} has no exhibits; "
                "a claim without evidence must not exist"
            )
        if isinstance(self.confidence, bool):
            c = 0.0
        else:
            try:
                c = float(self.confidence)
            except (TypeError, ValueError):
                c = 0.0
            if not math.isfinite(c):
                c = 0.0
        self.confidence = max(0.0, min(1.0, c))

    def as_dict(self) -> dict[str, Any]:
        return {
            "verdict":    self.name,
            "runtime":    self.runtime,
            "confidence": round(self.confidence, 3),
            "severity":   self.severity,
            "session_id": self.session_id,
            "evidence": {
                "signal":    self.signal,
                "observed":  self.observed,
                "threshold": self.threshold,
                "window":    self.window,
                "exhibits":  self.exhibits[:12],
                "exhibit_count": len(self.exhibits),
            },
        }


def _confidence(sample: int, observed: float, threshold: float,
                *, min_sample: int) -> float:
    """Derived confidence — never a literal.

    Two independent terms, multiplied so a weakness in either drags the result
    down:

      * sample term  — how much evidence we have, saturating at 4x the signal's
        declared minimum. Four tool calls cannot yield high confidence no
        matter how extreme the rate.
      * margin term  — how far past the threshold the observation sits,
        saturating at 3x. Scraping the line is a weak claim.

    Floored at 0.25 so a real, exhibit-backed finding is never reported as
    near-zero, and capped at 0.95 because a deterministic signal on a bounded
    event window is not certainty.
    """
    if sample <= 0 or threshold <= 0:
        return 0.25
    sample_term = min(1.0, sample / float(max(1, min_sample) * 4))
    margin_term = min(1.0, max(0.0, (observed - threshold) / (threshold * 2)))
    raw = 0.35 + 0.65 * (0.5 * sample_term + 0.5 * margin_term)
    return max(0.25, min(0.95, raw))


# ── signal registry ────────────────────────────────────────────────────────

@dataclass
class Signal:
    """A declared quality signal: what it needs, and how it decides."""

    name: str
    label: str                                   # plain English, user-facing
    requires: Callable[[RuntimeCapabilities], bool]
    detect: Callable[..., Verdict | None]
    min_sample: int = 5


def _pos_int(v: Any, default: int) -> int:
    if isinstance(v, bool):
        return default
    if isinstance(v, float) and not math.isfinite(v):
        return default
    try:
        iv = int(v)
    except (TypeError, ValueError, OverflowError):
        return default
    return iv if iv > 0 else default


def _nonneg_float(v: Any, default: float) -> float:
    if isinstance(v, bool):
        return default
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    return f if math.isfinite(f) and f >= 0 else default


def _effective_session_scope(events, session_id="") -> Callable[[NormalizedEvent], str | None]:
    """Use one ownership rule for outcome joins and repeated-input groups."""
    scopes = {e.session_id for e in events if e.session_id}
    fallback = session_id if not scopes or scopes == {session_id} else None

    def scope(e):
        return e.session_id or fallback

    return scope


def _tool_outcomes_by_call(events, *, session_id="") -> dict[int, NormalizedEvent]:
    """Unique session-scoped outcomes; uncertainty cannot establish failure.

    Keys are in-memory call object identities, not invented native identifiers.
    Explicit references never fall back to temporal inference. Legacy inference
    requires a unique outstanding call and consumes each result once.
    """
    scope = _effective_session_scope(events, session_id)

    def reported(e):
        return e.tool_call_id_reported or bool(e.tool_call_id)

    # Stable input order within one timestamp is not native execution order.
    # See the entire cohort before assigning an anonymous result, including a
    # call listed after that result at the same instant.
    cohort_calls = {}
    for e in events:
        if e.kind == "tool_call" and scope(e) is not None:
            cohort_calls.setdefault((scope(e), e.ts), []).append(e)
    calls, results = {}, {}
    for e in events:
        if e.kind not in ("tool_call", "tool_result") or scope(e) is None:
            continue
        if reported(e) and e.tool_call_id:
            bucket = calls if e.kind == "tool_call" else results
            bucket.setdefault((scope(e), e.tool_call_id), []).append(e)

    matches, result_calls = {}, {}
    for key, group in calls.items():
        outcomes = results.get(key, ())
        if len(group) != 1 or len(outcomes) != 1:
            continue
        call, res = group[0], outcomes[0]
        if call.tool_name and res.tool_name and call.tool_name != res.tool_name:
            continue
        matches[id(call)] = res
        result_calls[id(res)] = call

    # Anonymous overlapping outcomes cannot prove which invocation completed.
    # Do not infer a drained queue from receipt counts: duplicates or missing
    # receipts could otherwise lend an old failure to a later call. Explicit
    # unique matches above remain usable independently of this uncertainty.
    pending, ambiguous = {}, set()
    for e in events:
        owner = scope(e)
        if owner is None or e.kind not in ("tool_call", "tool_result"):
            continue
        active = pending.setdefault(owner, {})
        # Introduce every call in this timestamp cohort before ANY result in
        # it. An exact retirement earlier in the row order cannot establish
        # that a same-time anonymous invocation started afterward.
        for call in cohort_calls.pop((owner, e.ts), ()):
            if active:
                ambiguous.add(owner)
            active[id(call)] = call
        if e.kind == "tool_call":
            continue
        exact_call = result_calls.get(id(e))
        if exact_call is not None:
            active.pop(id(exact_call), None)
        elif reported(e):
            # Unknown/malformed/mismatched explicit reference is not a legacy
            # receipt, even when a call happens to have a nearby timestamp.
            continue
        elif active:
            if len(active) == 1 and owner not in ambiguous:
                call = next(iter(active.values()))
                if reported(call):
                    continue
                if call.tool_name and e.tool_name and call.tool_name != e.tool_name:
                    continue
                if call.ts is not None and e.ts is not None and e.ts > call.ts:
                    matches[id(call)] = e
                    active.clear()
                else:
                    ambiguous.add(owner)
            else:
                ambiguous.add(owner)
    return matches


def _sig_tool_error_rate(events, *, runtime, thresholds, session_id) -> Verdict | None:
    """Real (non-benign) tool failure rate above this runtime's own normal.

    The signal the old classifier ignored while guessing from message text:
    ``extra.isError`` is ground truth the runtime itself reported.
    """
    results = [e for e in events if e.kind == "tool_result" and e.is_error is not None]
    if len(results) < 5:
        return None
    errors = [e for e in results if e.is_error and not e.benign_error]
    pct = 100.0 * len(errors) / len(results)
    limit = _nonneg_float(thresholds.get("tool_error_pct", 8.0), 8.0)
    if pct <= limit:
        return None
    exhibits = [{
        "ts":    e.ts,
        "tool":  e.tool_name,   # may be "" — some runtimes don't name results
        "error": (e.text or "")[:240],
    } for e in errors[:12]]
    if not exhibits:
        return None
    return Verdict(
        name="tool_failures",
        runtime=runtime,
        confidence=_confidence(len(results), pct, limit, min_sample=5),
        signal="tool_error_rate",
        observed={"tool_results": len(results), "tool_errors": len(errors),
                  "pct": round(pct, 1)},
        threshold={"pct": round(limit, 1),
                   "source": thresholds.get("_source", "cold-start default")},
        window={"events_examined": len(events)},
        exhibits=exhibits,
        session_id=session_id,
    )


def _sig_tool_thrash(events, *, runtime, thresholds, session_id) -> Verdict | None:
    """The same tool called with the same input, repeatedly, failing.

    This is what "stuck in a loop" actually looks like in the data — identical
    invocations that keep erroring. It replaces the text-similarity guess with
    an observation, and it CANNOT fire on an agent that is making progress,
    because a changed input changes the digest.
    """
    calls = [e for e in events if e.kind == "tool_call" and e.tool_name]
    if len(calls) < 3:
        return None
    limit = _pos_int(thresholds.get("thrash_repeats", 4), 4)

    outcomes = _tool_outcomes_by_call(events, session_id=session_id)
    scope = _effective_session_scope(events, session_id)

    by_digest: dict[tuple[str, str], list[NormalizedEvent]] = {}
    for c in calls:
        owner = scope(c)
        if owner is not None:
            by_digest.setdefault((owner, c.input_digest), []).append(c)

    # Check every candidate group >= limit so a benign high-count polling loop
    # never masks a genuinely failing thrash loop on another digest.
    candidates = [
        (k, g) for k, g in by_digest.items() if len(g) >= limit
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda item: -len(item[1]))

    best: tuple[int, int, tuple[str, str], list[NormalizedEvent], list[dict[str, Any]]] | None = None
    for k, group in candidates:
        failing = 0
        failures: list[dict[str, Any]] = []
        successes: list[dict[str, Any]] = []
        for c in group:
            res = outcomes.get(id(c))
            errored = bool(res and res.is_error and not res.benign_error)
            if errored:
                failing += 1
            evidence = failures if errored else successes
            if res is not None and res.is_error is not None and len(evidence) < 12:
                evidence.append({
                    "ts":      c.ts,
                    "tool":    c.tool_name,
                    "file":    c.file_path,
                    "errored": errored,
                })
        # Identical repeats that all SUCCEED are not thrash (a poll loop, a
        # formatter run). Require that the repetition is actually going wrong.
        if failing < 2:
            continue
        exhibits = failures + successes[:12 - len(failures)]
        cand = (len(group), failing, k, group, exhibits)
        if best is None or (cand[0], cand[1]) > (best[0], best[1]):
            best = cand
    if best is None:
        return None
    _, failing, (worst_scope, worst_key), worst, exhibits = best
    return Verdict(
        name="tool_thrash",
        runtime=runtime,
        confidence=_confidence(len(worst), float(len(worst)), float(limit),
                               min_sample=limit),
        signal="tool_thrash",
        observed={"tool": worst[0].tool_name, "identical_calls": len(worst),
                  "failed": failing, "digest": worst_key},
        threshold={"repeats": limit,
                   "source": thresholds.get("_source", "cold-start default")},
        window={"events_examined": len(events), "tool_calls": len(calls)},
        exhibits=exhibits,
        session_id=worst_scope or session_id,
    )


def _sig_no_forward_progress(events, *, runtime, thresholds, session_id) -> Verdict | None:
    """Repeated edits to one file with no verification between them.

    The honest version of the old "cognitive loop": it requires an observable
    edit-without-check pattern on a named file, not merely that the agent's
    prose rhymed. Runtimes that do not expose file paths cannot produce this
    verdict at all.
    """
    edits = [(idx, e) for idx, e in enumerate(events)
             if e.kind == "tool_call" and e.file_path
             and any(w in e.tool_name.lower()
                     for w in ("edit", "write", "replace", "patch", "apply"))]
    if len(edits) < 3:
        return None
    limit = _pos_int(thresholds.get("edit_repeats", 5), 5)

    verify_words = ("test", "bash", "run", "exec", "shell", "lint",
                    "check", "pytest", "build", "compile")
    by_file: dict[str, list[tuple[int, NormalizedEvent]]] = {}
    for idx, e in edits:
        by_file.setdefault(e.file_path, []).append((idx, e))

    # Check every file exceeding the edit limit (most edits first) so a
    # verified file never masks another file edited repeatedly without checks.
    candidates = [
        (f, g) for f, g in by_file.items() if len(g) >= limit
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda item: -len(item[1]))

    verify_events = [
        (idx, e) for idx, e in enumerate(events)
        if e.kind == "tool_call"
        and any(w in e.tool_name.lower() for w in verify_words)
    ]

    target, group, verified = "", [], 0
    for f, indexed_group in candidates:
        g = [e for _, e in indexed_group]
        lo = min((e.ts for e in g if e.ts is not None), default=None)
        first_idx = indexed_group[0][0]
        v_count = 0
        if lo is not None:
            for _, ve in verify_events:
                if ve.ts is not None and ve.ts >= lo:
                    v_count += 1
        else:
            for v_idx, _ in verify_events:
                if v_idx >= first_idx:
                    v_count += 1
        if v_count == 0:
            target, group, verified = f, g, v_count
            break
    if not group:
        return None
    exhibits = [{"ts": e.ts, "tool": e.tool_name, "file": e.file_path}
                for e in group[:12]]
    return Verdict(
        name="no_forward_progress",
        runtime=runtime,
        confidence=_confidence(len(group), float(len(group)), float(limit),
                               min_sample=limit),
        signal="no_forward_progress",
        observed={"file": target, "edits": len(group),
                  "checks_after_first_edit": verified},
        threshold={"edits": limit,
                   "source": thresholds.get("_source", "cold-start default")},
        window={"events_examined": len(events)},
        exhibits=exhibits,
        session_id=session_id,
    )


def _sig_hard_failure(events, *, runtime, thresholds, session_id) -> Verdict | None:
    """The runtime itself reported an error event, or ended on a failed tool."""
    errs = [e for e in events if e.kind == "error"]
    tail_fail = [e for e in events[-3:]
                 if e.kind == "tool_result" and e.is_error and not e.benign_error]
    hits = errs + [e for e in tail_fail if e not in errs]
    if not hits:
        return None
    exhibits = [{"ts": e.ts, "tool": e.tool_name or "(runtime)",
                 "error": (e.text or "")[:240]} for e in hits[:12]]
    return Verdict(
        name="hard_failure",
        runtime=runtime,
        confidence=min(0.95, 0.6 + 0.1 * len(hits)),
        signal="hard_failure",
        observed={"error_events": len(errs),
                  "failed_at_end": len(tail_fail)},
        threshold={"any": 1, "source": "runtime-reported"},
        window={"events_examined": len(events)},
        exhibits=exhibits,
        session_id=session_id,
    )


SIGNALS: dict[str, Signal] = {
    "tool_error_rate": Signal(
        name="tool_error_rate",
        label="Tools kept failing",
        requires=lambda c: c.has_error_flags,
        detect=_sig_tool_error_rate,
        min_sample=5,
    ),
    "tool_thrash": Signal(
        name="tool_thrash",
        label="Called the same thing over and over",
        requires=lambda c: c.has_tool_calls and c.has_tool_inputs,
        detect=_sig_tool_thrash,
        min_sample=4,
    ),
    "no_forward_progress": Signal(
        name="no_forward_progress",
        label="Edited the same file without ever checking it",
        requires=lambda c: c.has_file_paths,
        detect=_sig_no_forward_progress,
        min_sample=5,
    ),
    "hard_failure": Signal(
        name="hard_failure",
        label="Ended on an error",
        requires=lambda c: "error" in c.event_kinds or c.has_error_flags,
        detect=_sig_hard_failure,
        min_sample=1,
    ),
}


@dataclass
class SessionAssessment:
    """The full, honest read on one session."""

    session_id: str
    runtime: str
    verdicts: list[Verdict]
    capabilities: RuntimeCapabilities
    measurable: bool
    not_measurable_reason: str = ""

    @property
    def is_rough(self) -> bool:
        return any(v.severity == "rough" for v in self.verdicts)

    def as_dict(self) -> dict[str, Any]:
        return {
            "session_id":      self.session_id,
            "runtime":         self.runtime,
            "measurable":      self.measurable,
            "reason":          self.not_measurable_reason,
            "verdicts":        [v.as_dict() for v in self.verdicts],
            "capabilities":    self.capabilities.as_dict(),
        }


# A session needs at least this much signal before we will grade it at all.
# Below it, the honest answer is "we could not tell", not "success" — the old
# classifier's fallthrough handed a free pass to 12 of 62 sessions in the
# audit window, most of them pure research chats with zero tool calls.
MIN_GRADEABLE_EVENTS = 8
MIN_GRADEABLE_TOOL_RESULTS = 3


def assess_session(
    rows: Iterable[dict[str, Any]] | None,
    *,
    runtime: str,
    session_id: str = "",
    thresholds: dict[str, Any] | None = None,
) -> SessionAssessment:
    """Normalize → probe → run every supported signal. Never raises.

    A signal that the runtime cannot support is SKIPPED, not failed — and the
    capability record travels with the assessment so the UI can say "we cannot
    measure this here" instead of implying a clean result.
    """
    events = normalize_events(rows)
    caps = probe_capabilities(events, runtime=runtime)
    thresholds = dict(thresholds or {})

    tool_results = sum(1 for e in events if e.kind == "tool_result")
    if len(events) < MIN_GRADEABLE_EVENTS and tool_results < MIN_GRADEABLE_TOOL_RESULTS:
        return SessionAssessment(
            session_id=session_id, runtime=runtime, verdicts=[],
            capabilities=caps, measurable=False,
            not_measurable_reason=(
                "Too little activity to judge — "
                f"{len(events)} events, {tool_results} tool results."
            ),
        )

    supported = [s for s in SIGNALS.values() if s.requires(caps)]
    if not supported:
        return SessionAssessment(
            session_id=session_id, runtime=runtime, verdicts=[],
            capabilities=caps, measurable=False,
            not_measurable_reason=(
                f"This runtime does not report the signals we grade on "
                f"(saw: {', '.join(sorted(caps.event_kinds)) or 'nothing'})."
            ),
        )

    verdicts: list[Verdict] = []
    for sig in supported:
        try:
            v = sig.detect(events, runtime=runtime, thresholds=thresholds,
                           session_id=session_id)
        except EvidenceError:
            # A detector tried to emit a verdict with no exhibits. That is a
            # bug in the detector, and the contract correctly refused it —
            # drop the claim rather than weaken the invariant.
            continue
        except Exception:
            continue
        if v is not None:
            verdicts.append(v)

    verdicts.sort(key=lambda v: -v.confidence)
    return SessionAssessment(
        session_id=session_id, runtime=runtime, verdicts=verdicts,
        capabilities=caps, measurable=True,
    )
