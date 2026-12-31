"""clawmetry/approvals.py — cloud-mediated approval policy engine.

Watches the unified DuckDB event store (``clawmetry/local_store.py``) for
tool calls that match a user-defined approval policy. When a match fires:

  1. POST the request to ClawMetry cloud (`/api/approvals/request`)
  2. Notify a human (cloud handles delivery — Slack/email/browser link)
  3. Poll cloud (`/api/approvals/<id>`) every 3 s up to policy.timeout
  4. On `denied` → abort the agent: gateway `sessions_kill(session_id)` for
     OpenClaw sessions, the pid-based `process_control.kill_session` engine
     (same one the Stop button uses) for family runtimes
     (claude_code/codex/goose/opencode/aider — ids like `claude_code:UUID`)
  5. On `timeout` → apply policy.on_timeout (default: deny → kill)
  6. On `approved` → no-op, the action proceeds

Policies live in `~/.clawmetry/policies.yml`. See README + the in-app
Policies tab for the YAML format.

Companion to vivekchand/clawmetry#667 (issue) and the cloud receiver in
vivekchand/clawmetry-cloud#337.

Backward-compat NOTE (PRD vivekchand/clawmetry-cloud#779, audit P0 #6):
  Prior to 2026-05-13 the watcher tail-globbed
  ``~/.openclaw/agents/main/sessions/*.jsonl`` directly. That worked only
  for OpenClaw — Hermes / Codex / Claude Code adapters were invisible to
  the policy engine. The watcher now reads from
  ``local_store.query_events()`` which every adapter feeds, so a policy
  fires regardless of which framework produced the toolCall. The legacy
  JSONL paths are no longer scanned. If you had tooling that depended on
  the watcher reading JSONL directly, point it at the DuckDB store
  (``~/.clawmetry/clawmetry.duckdb``) instead — the same events live
  there. No flag is provided for graceful migration: the unified store
  has a strict superset of the old data.

Design notes:
  * Stateless watcher — restartable any time, resumes from a single
    ``approvals_last_ingest_ms`` watermark (the events table's INGEST
    stamp, not the event ts — see the watermark-race note above
    ``watch_iteration``) persisted in ``~/.clawmetry/sync-state.json``.
    The watermark survives daemon restarts, so already-decided approvals
    are not re-evaluated.
  * One in-flight approval per (session, tool_call_id). Multiple matches
    on the same call collapse into one request — important so a session
    that matches both "rm" AND "outside-tmp" policies doesn't get
    duplicate Slack pings.
  * NO HTTP retry storm — cloud round-trip uses the existing ``_post``
    helper which already backs off + handles 429s.
  * Soft-fail in OSS-only mode (no cloud configured): log and pass
    through. The same code runs in pure-local installs without crashing.
"""
from __future__ import annotations

import os
import re
import json
import hmac
import time
import uuid
import logging
import threading
from pathlib import Path
from typing import Callable, Optional

from clawmetry import url_guard as _url_guard
from clawmetry.policy_intent import compile_intent_fields, intent_allows

log = logging.getLogger("clawmetry-approvals")

# ── Kill-handler registry ────────────────────────────────────────────────────
#
# Extension seam for closed-source runtimes (clawmetry-pro packages a handful
# of them — nanoclaw, picoclaw, hermes …). Each runtime whose "stop a session"
# story doesn't match the openclaw gateway RPC or the family-runtime pid-based
# ``process_control.kill_session`` can register a callable here at import
# time; ``_kill_session`` looks it up by the ``"<runtime>:<id>"`` prefix and
# calls it BEFORE falling through to the built-in gateway/process paths.
#
# The callable takes the FULL session_id (e.g. ``"nanoclaw:sess-abc"``) and
# returns True when the kill was carried out. Anything raised inside the
# callable is logged and swallowed — a broken handler must NEVER escape into
# the daemon loop, so a bad third-party plugin degrades to "kill returned
# False" instead of crashing the approvals watcher thread.
KILL_HANDLERS: dict[str, Callable[[str], bool]] = {}


def register_kill_handler(runtime: str, fn: Callable[[str], bool]) -> None:
    """Register a runtime-specific kill callable. Idempotent overwrite.

    ``runtime`` is the lowercase prefix of a session id
    (e.g. ``"nanoclaw"``, ``"picoclaw"``). ``fn(session_id) -> bool``
    returns True when the kill actually landed. Exceptions raised by ``fn``
    are logged + swallowed by ``_kill_session``, never propagated."""
    KILL_HANDLERS[(runtime or "").strip().lower()] = fn


# ── Pre-tool gate-handler registry ──────────────────────────────────────────
#
# Mirror of KILL_HANDLERS for the PRE-execution side. A "gate" is a
# runtime-native mechanism that pauses a tool call BEFORE it runs (OpenClaw's
# `exec-policy preset cautious`, Claude Code's PreToolUse hook, …) — the
# reactive watcher below can only detect-and-kill AFTER the fact.
#
# Each handler is ``fn(want_gate: bool, policies: list[dict]) -> None`` and
# MUST be:
#   * idempotent — the watcher calls it every ~2 s with the current posture;
#   * conservative — only undo what IT installed (state-file pattern, see
#     _EXEC_POLICY_STATE / claude_code_gate._STATE_PATH), never clobbering a
#     posture or hook the operator set by hand.
# Exceptions raised inside a handler are logged and swallowed by
# ``sync_runtime_gates`` — a broken gate plugin degrades to "no gate", it
# never crashes the watcher thread.
GATE_HANDLERS: dict[str, Callable[[bool, list], None]] = {}

# Optional per-runtime "do the active policies want this runtime gated?"
# predicate (receives the policies already filtered to that runtime).
# Runtimes without an entry use the default: any require_approval policy.
GATE_WANT_PREDICATES: dict[str, Callable[[list], bool]] = {}


def register_gate_handler(runtime: str, fn: Callable[[bool, list], None],
                          want_fn: "Optional[Callable[[list], bool]]" = None,
                          ) -> None:
    """Register a runtime-specific pre-tool gate callable. Idempotent
    overwrite, same contract as :func:`register_kill_handler`.

    ``fn(want_gate, policies)`` installs/refreshes the runtime's native
    pre-execution gate when ``want_gate`` is True and removes ONLY what it
    previously installed when False. ``want_fn(policies) -> bool`` optionally
    overrides the default "any require_approval policy" want computation
    (OpenClaw uses this to stay exec-only)."""
    key = (runtime or "").strip().lower()
    GATE_HANDLERS[key] = fn
    if want_fn is not None:
        GATE_WANT_PREDICATES[key] = want_fn


def _policies_for_runtime(policies, runtime: str) -> list:
    """Policies that apply to ``runtime``: explicit match or unset ('')."""
    rt = (runtime or "").strip().lower()
    out = []
    for p in policies or []:
        if not isinstance(p, dict):
            continue
        prt = str(p.get("runtime") or "").strip().lower()
        if prt in ("", rt):
            out.append(p)
    return out


def _default_want_gate(policies) -> bool:
    """Default want-predicate: any active require_approval policy."""
    for p in policies or []:
        if not isinstance(p, dict):
            continue
        if (p.get("action") or "require_approval") == "require_approval":
            return True
    return False

POLICIES_PATH = Path.home() / ".clawmetry" / "policies.yml"

# ── Approve-and-remember (session scope) ─────────────────────────────────
#
# "Approve for this session" decisions live in a small JSON file so BOTH
# the daemon's reactive watcher and the dashboard's pre-tool hook receiver
# (different processes) honor them. Entries are keyed on
# a versioned digest of the session, exact tool, complete arguments and cwd.
# They expire after a TTL so a leaked
# session id can't become a permanent bypass. "Always allow" decisions do
# NOT live here: they become an ``action: approve`` policy row (the
# existing always-allow mechanism), so they are visible and revocable in
# the Approvals tab like any other rule.
_SESSION_ALLOW_PATH = Path.home() / ".clawmetry" / "approvals_session_allow.json"
_SESSION_ALLOW_TTL_S = 24 * 3600


def _session_allow_key(session_id: str, tool_name: str, args, cwd: str = "", runtime: Optional[str] = None) -> Optional[str]:
    from clawmetry.approval_binding import action_digest
    if not session_id:
        return None
    return action_digest(runtime or _session_runtime(session_id), session_id, tool_name, args, cwd=cwd,
                         source="session-allow", kind="remembered")


def _load_session_allows() -> dict:
    try:
        if _SESSION_ALLOW_PATH.exists():
            data = json.loads(_SESSION_ALLOW_PATH.read_text())
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def add_session_allow(session_id: str, tool_name: str, args,
                      ttl_s: int = _SESSION_ALLOW_TTL_S, *, cwd: str = "", runtime: Optional[str] = None) -> str:
    """Record a grant for this exact invocation and working directory.

    Prunes expired entries on every write. Returns the versioned key.
    Never raises — a failed write degrades to re-prompting, never to a
    blocked or auto-approved call."""
    key = _session_allow_key(session_id, tool_name, args, cwd, runtime)
    if key is None:
        return ""
    try:
        now_ms = int(time.time() * 1000)
        data = {k: v for k, v in _load_session_allows().items()
                if isinstance(v, dict)
                and int(v.get("expires_ms") or 0) > now_ms}
        data[key] = {
            "expires_ms": now_ms + int(ttl_s) * 1000,
            "session_id": (session_id or "")[:120],
            "tool": _canonical_tool(tool_name),
            "command_preview": _extract_command(
                tool_name, args if isinstance(args, dict) else {})[:140],
        }
        _SESSION_ALLOW_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = _SESSION_ALLOW_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data))
        os.replace(tmp, _SESSION_ALLOW_PATH)
    except Exception as e:
        log.debug("session-allow write failed: %s", e)
    return key


def check_session_allow(session_id: str, tool_name: str, args, *, cwd: str = "", runtime: Optional[str] = None) -> bool:
    """True when this complete invocation has an unexpired session grant."""
    try:
        entry = _load_session_allows().get(
            _session_allow_key(session_id, tool_name, args, cwd, runtime))
        return (isinstance(entry, dict)
                and int(entry.get("expires_ms") or 0) > time.time() * 1000)
    except Exception:
        return False

# Default poll interval when waiting on a decision; cloud has 60-300 s timeouts
# typically so 3 s gives the user perceived responsiveness without hammering
# the API.
_POLL_INTERVAL_SEC = 3.0


def _poll_interval(waited_s: float) -> float:
    """Adaptive decision-poll cadence for long approval windows (7-day
    default, #4066): snappy while the human is likely mid-tap, gentle for
    the long tail — a week at 3s would be ~200k requests per approval.
    3s for the first 2 min, 15s until the first hour, then 60s."""
    if waited_s < 120:
        return _POLL_INTERVAL_SEC
    if waited_s < 3600:
        return 15.0
    return 60.0

# Track in-flight approvals so we don't re-request on a watcher restart that
# replays the same toolCall row. Keyed by tool_call_id (or composite when
# missing — `f"{session_id}:{ts}"`).
_in_flight: dict[str, dict] = {}
_in_flight_lock = threading.Lock()


# ── Policy loading ────────────────────────────────────────────────────────


def _load_yaml(text: str) -> list[dict]:
    """Tiny YAML subset reader so we don't add PyYAML as a daemon dep.

    Supports the exact shape we document: a top-level list of dicts where
    each dict has scalar values OR a nested ``match`` dict. No anchors,
    multi-line strings, or other YAML exotica.

    For anything beyond the trivial format users hit, they can install
    pyyaml and we'll prefer that — see the import-fallback below.
    """
    try:
        import yaml as _yaml  # type: ignore
        return _yaml.safe_load(text) or []
    except ImportError:
        pass
    # Hand-rolled minimal parser. Documented as "best-effort"; users with
    # complex policies are expected to `pip install pyyaml`.
    out: list[dict] = []
    cur: Optional[dict] = None
    cur_match: Optional[dict] = None
    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        if not line or line.lstrip().startswith("#"):
            continue
        if line.startswith("- "):
            cur = {}
            cur_match = None
            out.append(cur)
            kv = line[2:]
            if ":" in kv:
                k, _, v = kv.partition(":")
                cur[k.strip()] = _yaml_scalar(v.strip())
            continue
        if cur is None:
            continue
        # Nested ``match:``
        stripped = line.lstrip()
        indent = len(line) - len(stripped)
        if stripped.endswith(":") and indent <= 4:
            key = stripped[:-1].strip()
            if key == "match":
                cur_match = {}
                cur[key] = cur_match
            continue
        if ":" in stripped:
            k, _, v = stripped.partition(":")
            target = cur_match if (cur_match is not None and indent >= 4) else cur
            target[k.strip()] = _yaml_scalar(v.strip())
    return [d for d in out if d]


def _yaml_scalar(s: str):
    if s == "" or s in ("~", "null"):
        return None
    if s.lower() in ("true", "false"):
        return s.lower() == "true"
    try:
        if "." not in s:
            return int(s)
    except ValueError:
        pass
    if (s.startswith("'") and s.endswith("'")) or (s.startswith('"') and s.endswith('"')):
        return s[1:-1]
    return s


def action_label(tool_name: str, command: str) -> str:
    """The one-line label an approval card leads with.

    ``"<tool>: <command>"`` when we know the command, and a bare ``"<tool>"``
    when we do not. The old unconditional join printed the empty preview
    straight after the colon, so an operator read ``exec: {}`` -- a card that
    names a tool and then shows punctuation where the command belongs. A
    reader can tell "we did not record the command" from a bare tool name;
    they cannot tell it from braces."""
    tool = str(tool_name or "tool call").strip()
    cmd = str(command or "").strip()
    return f"{tool}: {cmd}" if cmd else tool


# Minimum risk level implied by a shipped preset key, used to repair rows
# whose ``min_risk`` did not survive a round trip through storage. Only
# presets whose WHOLE definition is the risk gate belong here -- a preset
# that matches on a command regex needs no entry.
_PRESET_MIN_RISK: dict[str, str] = {"risk_high": "high"}


def _compile_policy(p: dict) -> Optional[dict]:
    """Compile a single raw policy dict into a match-ready dict, or None."""
    match = p.get("match") or {}
    action_binding = match.get("action_binding") or p.get("action_binding")
    if action_binding is not None and (not isinstance(action_binding, str)
            or not re.fullmatch(r"v1:[0-9a-f]{64}", action_binding)):
        log.warning("Policy action binding is invalid; the policy was not loaded")
        return None
    # Cloud-stored policies use top-level fields instead of nested `match`
    tool = (match.get("tool") or p.get("tool") or "").strip()
    cmd_re_str = match.get("command_regex") or (
        p.get("pattern") if p.get("pattern_type") == "command_regex" else None
    )
    # Bound grants serialize a legacy never-match regex for older daemons.
    # The exact digest is the authority on binding-aware clients.
    if action_binding:
        cmd_re_str = None
    cmd_not_re = match.get("command_not_regex")
    args_re = match.get("args_regex")
    # Intent gate: logic in clawmetry/policy_intent.py (this file is over
    # its size exemption and may not grow). Bad pattern rejects the policy.
    intent_fields = compile_intent_fields(p, match)
    if intent_fields is None:
        log.warning("policy %r: invalid intent regex", p.get("name"))
        return None
    # Risk-level gate: policy fires only when the CALL classifies at or
    # above this level (clawmetry/tool_risk.py). Unknown strings are
    # rejected here so a typo ("hgih") can't silently disable the gate.
    min_risk = str(p.get("min_risk") or match.get("min_risk")
                   or "").strip().lower() or None
    # Preset rows created through the cloud lost their min_risk on the way to
    # the database (the cloud policies table had no such column until
    # 2026-09-06), which turned the shipped "Require approval for high-risk
    # actions" preset -- tool '', pattern '', min_risk 'high' -- into a rule
    # with NO condition at all: it matched every tool call of every runtime
    # and buried the operator in approvals for `git status`. A preset carries
    # its own intent, so recover it from the key rather than trusting a row
    # that lost a field. Explicit min_risk on the row always wins.
    if min_risk is None:
        min_risk = _PRESET_MIN_RISK.get(
            str(p.get("preset_key") or "").strip().lower())
    if min_risk is not None:
        from clawmetry.tool_risk import RISK_RANK
        if min_risk not in RISK_RANK:
            log.warning(f"policy '{p.get('name')}' has unknown min_risk "
                        f"'{min_risk}' (want low/medium/high/critical)")
            return None
    try:
        compiled = {
            "name": p.get("name") or "(unnamed)",
            "tool": tool,
            # Optional per-runtime scoping ('' = applies to every runtime).
            # Drives the pre-tool gate seam (sync_runtime_gates): a policy
            # with runtime "claude_code" installs the Claude Code PreToolUse
            # hook but never flips OpenClaw's exec preset, and vice versa.
            "runtime": str(p.get("runtime")
                           or match.get("runtime") or "").strip().lower(),
            "command_regex": re.compile(cmd_re_str) if cmd_re_str else None,
            "command_not_regex": re.compile(cmd_not_re) if cmd_not_re else None,
            "args_regex": re.compile(args_re) if args_re else None,
            "intent_regex": intent_fields["intent_regex"],
            "intent_not_regex": intent_fields["intent_not_regex"],
            "min_risk": min_risk,
            "action_binding": action_binding,
            "action": (p.get("action") or "require_approval").strip(),
            "timeout": int(p.get("timeout") or 604800),  # default 7d (#4066)
            "on_timeout": (p.get("on_timeout") or "deny").strip(),
        }
    except re.error as re_err:
        log.warning(f"policy '{p.get('name')}' has bad regex: {re_err}")
        return None
    # A gating policy with no tool, no pattern and no risk floor has no
    # condition: it pauses EVERY tool call on the node. That is a legal thing
    # to ask for, but it is almost always a row that lost a field on the way
    # here, so say so once, loudly, naming the policy -- an operator drowning
    # in approvals should be able to find out why from the daemon log.
    if compiled["action"] != "approve" and not (
            compiled["tool"] or compiled["command_regex"]
            or compiled["args_regex"] or compiled["min_risk"]
            or compiled["intent_regex"] or compiled["intent_not_regex"]):
        log.warning("policy %r has no tool, no pattern and no min_risk: it "
                    "will pause EVERY tool call on this node",
                    compiled["name"])
        compiled["matches_everything"] = True
    return compiled


# Fingerprint of the last policy set we announced, so a reload that changes
# nothing stays quiet. None until the first successful load.
_last_policy_signature: Optional[tuple] = None


def _policy_signature(compiled: list[dict]) -> tuple:
    """Order-sensitive fingerprint of a compiled policy set.

    Compiled entries hold ``re.Pattern`` objects, which do not compare equal
    across compilations, so fingerprint their source patterns instead.
    """
    return tuple(
        (
            c.get("name"),
            c.get("tool"),
            c.get("action"),
            c.get("timeout"),
            c.get("on_timeout"),
            c.get("action_binding"),
            getattr(c.get("command_regex"), "pattern", None),
            getattr(c.get("command_not_regex"), "pattern", None),
            getattr(c.get("args_regex"), "pattern", None),
        )
        for c in compiled
    )


def load_policies(api_key: Optional[str] = None) -> list[dict]:
    """Load policies from local YAML + cloud (if api_key is set).

    Cloud-stored policies (created from the UI) take precedence and are
    merged with local YAML policies. This lets non-technical users create
    rules from the dashboard while power users keep their YAML.
    """
    compiled: list[dict] = []

    # 1) Cloud-stored policies (UI-created)
    if api_key:
        try:
            cloud = _fetch_cloud_policies(api_key)
            for p in cloud:
                if not p.get("enabled", True):
                    continue
                c = _compile_policy(p)
                if c:
                    compiled.append(c)
            if compiled:
                log.debug(f"loaded {len(compiled)} cloud policies")
        except Exception as e:
            log.debug(f"cloud policies fetch failed (will use local): {e}")

    # 2) Local YAML policies
    if POLICIES_PATH.exists():
        try:
            raw = POLICIES_PATH.read_text(errors="replace")
            for p in _load_yaml(raw):
                if not isinstance(p, dict):
                    continue
                c = _compile_policy(p)
                if c:
                    compiled.append(c)
        except Exception as e:
            log.warning(f"failed to read {POLICIES_PATH}: {e}")

    if compiled:
        # This runs on every evaluation pass (multiple times a minute). Only
        # say something at INFO when the policy set actually CHANGED —
        # otherwise it is 1,300+ identical lines per log file, which buries
        # the errors an operator is grepping for.
        global _last_policy_signature
        signature = _policy_signature(compiled)
        if signature != _last_policy_signature:
            _last_policy_signature = signature
            log.info(f"loaded {len(compiled)} approval policies "
                     f"(cloud + {POLICIES_PATH})")
        else:
            log.debug(f"approval policies unchanged ({len(compiled)})")
    return compiled


_cloud_policies_cache: tuple = (0.0, [])
_CLOUD_CACHE_TTL = 30.0  # re-fetch from cloud every 30 s


def _fetch_cloud_policies(api_key: str) -> list[dict]:
    """GET /api/cloud/policies with a short TTL cache."""
    global _cloud_policies_cache
    now = time.time()
    if now - _cloud_policies_cache[0] < _CLOUD_CACHE_TTL:
        return _cloud_policies_cache[1]
    import urllib.request
    from clawmetry.sync import INGEST_URL
    # INGEST_URL is operator configuration, not a literal: clawmetry.endpoints
    # resolves it from CLAWMETRY_ENDPOINT, then CLAWMETRY_INGEST_URL, then the
    # "endpoint" key in ~/.clawmetry/config.json. `urlopen` also speaks file://
    # and ftp://, so a `file:///...` endpoint would make this GET read a local
    # path and hand its bytes to the policy compiler. Raised in the same shape
    # as the network failure this function already lets through -- both callers
    # (_load_policies here, _load_policies_fast in hooks_claude_code) catch it
    # and fall back to local YAML / the stale disk cache. Checked after the TTL
    # short-circuit above, so a warm cache still answers, and before the cache
    # is rewritten, so a misconfigured endpoint cannot blank it.
    # See clawmetry/url_guard.py.
    if not _url_guard.is_http_url(INGEST_URL):
        raise RuntimeError(
            "configured ClawMetry endpoint is not an http(s) URL")
    req = urllib.request.Request(
        f"{INGEST_URL.rstrip('/')}/api/cloud/policies",
        headers={"Authorization": f"Bearer {api_key}",
                 "X-ClawMetry-Action-Binding": "v1"},
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:  # nosec B310 - url_guard.is_http_url
        data = json.loads(resp.read())
    policies = data.get("policies") or []
    _cloud_policies_cache = (now, policies)
    return policies


# ── Match engine ──────────────────────────────────────────────────────────

# Harness-agnostic tool categories + command extraction now live in
# ``clawmetry/tool_risk.py`` (the leaf module the risk classifier, the
# watcher, replay, and the pre-tool hook gate all share — ONE source of
# truth so the four surfaces can never drift). Re-exported here because
# routes/hooks.py, claude_code_gate.py and tests import them from this
# module.
from clawmetry.tool_risk import (  # noqa: E402,F401  (re-export)
    _TOOL_CANON, _canonical_tool, _extract_command,
    classify_tool_call, risk_rank,
)


def match_policy(policies: list[dict], tool_name: str, args: dict,
                 context: Optional[dict] = None, *, runtime: str = "", cwd: str = ""):
    """Return the FIRST matching policy or None.

    ``context`` is the pre-tool gate's untrusted-content context for the
    current turn (``prompt_injection.coerce_context``). When present, a
    ``min_risk`` rule compares against the call's risk raised for that
    context (``prompt_injection.effective_risk``, REQ-GOV-PIJ-002). Absent,
    the rating is exactly the call's own. The same dict may carry
    ``intent_text``: the session's current request in the user's own words,
    which ``intent_regex`` / ``intent_not_regex`` policy conditions match
    against. The text is used for this one comparison and never stored.

    Tool-name match is exact (case-insensitive); command/args matches are
    regex .search() so partial matches count.

    ``action: approve`` (always-allow) rules are evaluated FIRST regardless
    of list order: a user's explicit "always allow `git ls-files`" must
    outrank the catch-all "ask before shell commands" rule that would
    otherwise pause it (Pushary-style remember-my-choice, cloud #1783).
    They are narrow, user-authored rules; authoring a broad one is an
    explicit choice, same as any allowlist.
    """
    cmd = _extract_command(tool_name, args)
    args_str = ""
    try:
        args_str = json.dumps(args, sort_keys=True) if isinstance(args, dict) else str(args)
    except Exception:
        pass
    ordered = ([p for p in policies if (p.get("action") or "") == "approve"] +
               [p for p in policies if (p.get("action") or "") != "approve"])
    # Risk is classified at most once per call, and only when some policy
    # actually gates on it (zero cost for min_risk-free policy sets).
    call_risk_rank: Optional[int] = None
    for p in ordered:
        if p.get("action_binding"):
            from clawmetry.approval_binding import action_digest
            actual = action_digest(runtime, "", tool_name, args, cwd,
                                   source="persistent-allow", kind="always")
            if actual is None or not hmac.compare_digest(actual, p["action_binding"]):
                continue
        # Harness-agnostic tool match: a policy authored for ``exec`` matches a
        # ``Bash`` / ``shell`` toolCall (see _canonical_tool). Falls back to a
        # plain case-insensitive compare when neither side maps to a category.
        if p.get("tool") and _canonical_tool(tool_name) != _canonical_tool(p["tool"]):
            continue
        if p.get("command_regex") and not p["command_regex"].search(cmd):
            continue
        if p.get("command_not_regex") and p["command_not_regex"].search(cmd):
            continue
        if p.get("args_regex") and not p["args_regex"].search(args_str):
            continue
        if not intent_allows(p, context):
            continue
        if p.get("min_risk"):
            if call_risk_rank is None:
                verdict = classify_tool_call(tool_name, args)
                if context:
                    from clawmetry.prompt_injection import effective_risk
                    verdict = effective_risk(verdict, context)
                call_risk_rank = verdict["rank"]
            if call_risk_rank < risk_rank(p["min_risk"]):
                continue
        return p
    return None


def replay_policy(policy: dict, rows: list[dict], max_samples: int = 20) -> dict:
    """Replay a CANDIDATE policy over historical tool-call events and report
    what it WOULD have paused — without creating approvals, blocking anything,
    or touching the cloud (the "eval before you enable" loop, CrabTrap-style).

    ``policy`` is a raw policy dict (same shape as ``policies.yml`` / the
    cloud builder rows — ``_compile_policy`` handles both). ``rows`` are
    events-table rows in ``query_events`` shape. Pure function: no store
    access and no network, so callers fetch rows however they like (route
    handlers go through the daemon proxy) and pass them in.

    Returns ``{ok, policy, scanned_events, scanned_tool_calls, matches,
    by_runtime, by_tool, samples}`` or ``{ok: False, error}`` on a bad policy.
    """
    compiled = _compile_policy(policy)
    if compiled is None:
        return {"ok": False, "error": "invalid policy (bad regex or shape)"}
    try:
        from clawmetry.sync import _runtime_of_session as _rt_of
    except Exception:  # pure-OSS edge: attribution degrades, replay still works
        def _rt_of(sid: str) -> str:
            return "openclaw"
    scanned_events = 0
    scanned_tool_calls = 0
    matches = 0
    by_runtime: dict[str, int] = {}
    by_tool: dict[str, int] = {}
    samples: list[dict] = []
    seen_rows: set = set()
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        rid = row.get("id")
        if rid is not None:
            # The caller merges per-event_type queries; dedup row ids so an
            # event present in both result sets counts once.
            if rid in seen_rows:
                continue
            seen_rows.add(rid)
        data = row.get("data")
        if isinstance(data, str):
            # Cross-process transports may serialise the data column.
            try:
                row = dict(row, data=json.loads(data))
            except Exception:
                pass
        scanned_events += 1
        sid = row.get("session_id") or ""
        for _tcid, tool_name, args in _extract_tool_blocks(row):
            if not tool_name:
                continue
            args = args if isinstance(args, dict) else {}
            scanned_tool_calls += 1
            if match_policy([compiled], tool_name, args) is None:
                continue
            matches += 1
            rt = _rt_of(sid)
            by_runtime[rt] = by_runtime.get(rt, 0) + 1
            canon = _canonical_tool(tool_name)
            by_tool[canon] = by_tool.get(canon, 0) + 1
            if len(samples) < max_samples:
                samples.append({
                    "ts": row.get("ts"),
                    "session_id": sid,
                    "runtime": rt,
                    "tool": tool_name,
                    "command": _extract_command(tool_name, args)[:160],
                })
    return {
        "ok": True,
        "policy": compiled["name"],
        "scanned_events": scanned_events,
        "scanned_tool_calls": scanned_tool_calls,
        "matches": matches,
        "by_runtime": by_runtime,
        "by_tool": by_tool,
        "samples": samples,
    }


# ── Cloud round-trip ──────────────────────────────────────────────────────


def _post_approval_request(api_key: str, payload: dict) -> Optional[dict]:
    """POST to cloud's /api/approvals/request. Returns dict or None on failure.

    We don't reuse `clawmetry.sync._post` because that ships X-Api-Key, but
    the cloud auth shim only honors `Authorization: Bearer` for /api/* paths.
    """
    import urllib.request, urllib.error
    from clawmetry.sync import INGEST_URL
    # Same configured base as _fetch_cloud_policies, and the same reason to
    # screen it: `urlopen` serves a file:// URL even when the Request carries
    # a data= body, so a `file:///...` endpoint would read that path and hand
    # the bytes back as if cloud had answered the approval request. Refused as
    # the None this function already returns on failure, which the caller
    # turns into its `unavailable()` branch. See clawmetry/url_guard.py.
    if not _url_guard.is_http_url(INGEST_URL):
        log.warning(
            "approval request POST skipped: configured ClawMetry endpoint "
            "is not an http(s) URL")
        return None
    try:
        body = json.dumps(payload).encode()
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        }
        if payload.get("node_id"):
            headers["X-Node-Id"] = payload["node_id"]
        req = urllib.request.Request(
            f"{INGEST_URL.rstrip('/')}/api/approvals/request",
            data=body, headers=headers, method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:  # nosec B310 - url_guard.is_http_url
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        try:
            err_body = e.read().decode("utf-8", errors="replace")[:200]
        except Exception:
            err_body = ""
        log.warning(f"approval request POST failed: HTTP {e.code} — {err_body}")
        return None
    except Exception as e:
        log.warning(f"approval request POST failed: {e}")
        return None


def _poll_decision_local(approval_id: str, timeout_s: int) -> str:
    """Poll the LOCAL DuckDB store for a decision — used by the local-only
    blocking-approvals path (a self-hosted node without a ``cm_`` cloud
    token). Same cadence as :func:`_poll_decision` (3 s, 5 s grace past the
    policy timeout). Returns one of ``approved`` / ``denied`` /
    ``timeout`` / ``error``.

    The row itself is authored by the ``ingest_approval`` call earlier in
    ``process_tool_call``; the decision arrives from a POST to
    ``/api/approvals/<approval_id>/decide`` (routes/policy.py) which flips
    the row's ``status`` via ``update_approval_decision``. No network, no
    cloud auth — the whole loop stays inside the box."""
    start = time.time()
    deadline = start + timeout_s + 5  # 5 s grace past policy expiry
    last_status = "pending"
    try:
        from clawmetry import local_store as _lsm
    except Exception as e:
        log.warning("approvals(local): local_store import failed: %s", e)
        return "error"
    while time.time() < deadline:
        try:
            store = _lsm.get_store(read_only=True)
            rows = store.query_approvals(limit=1) or []
            row = None
            for r in rows or []:
                if r.get("id") == approval_id:
                    row = r
                    break
            if row is None:
                # ``query_approvals`` with no filters returns most-recent
                # first — the id we just wrote should be at the top, but a
                # bursty node might have pushed us off the first page. Fall
                # back to a wider read one time per poll.
                for r in store.query_approvals(limit=200) or []:
                    if r.get("id") == approval_id:
                        row = r
                        break
            if row is not None:
                last_status = str(row.get("status") or "pending").strip()
                if last_status in ("approved", "denied", "timeout", "expired"):
                    return last_status
        except Exception as e:
            log.debug("approvals(local): poll error (will retry): %s", e)
        time.sleep(_poll_interval(time.time() - start))
    return last_status if last_status != "pending" else "timeout"


def _local_blocking_enabled(api_key: Optional[str]) -> bool:
    """True when the local-only blocking branch should own this approval.

    Two conditions must both hold:
      1. No ``cm_`` cloud token on this node. An empty ``api_key`` (pure
         self-hosted) or a license-issued token (``lc_`` /
         ``clawlic_``/...) both qualify — cloud auth is the ONE thing the
         cm_ prefix asserts.
      2. The resolved entitlement allows the ``approval_queue`` feature.
         Grace mode (default) short-circuits this to True, so a fresh OSS
         install still sees local blocking; enforce-mode unlicensed nodes
         return False and the caller falls through to the historical
         cloud-required behaviour (which soft-fails to OPEN when the
         cloud is unreachable — no regression for that population).

    Never raises; a flaky entitlement read collapses to False so the
    caller keeps its existing cloud path."""
    ak = (api_key or "").strip()
    if ak.startswith("cm_"):
        return False
    try:
        from clawmetry import entitlements as _ent
        return _ent.get_entitlement().allows_feature("approval_queue")
    except Exception as e:
        log.debug("approvals(local): entitlement read failed: %s", e)
        return False


def _poll_decision(api_key: str, approval_id: str, timeout_s: int) -> str:
    """Poll cloud for the decision. Returns one of: approved/denied/timeout/error."""
    import urllib.request

    from clawmetry.sync import INGEST_URL as _ingest_base
    # Belt and suspenders on the same configured base. In practice this loop is
    # only reached after _post_approval_request answered, so its guard has
    # already screened the scheme; this one covers a config rewritten between
    # the POST and the poll. Returned as the "error" this function already
    # declares, which the caller treats exactly as it treats a raised
    # exception, rather than spinning the retry loop for the whole policy
    # timeout against a scheme that can never answer.
    # See clawmetry/url_guard.py.
    if not _url_guard.is_http_url(_ingest_base):
        log.warning(
            "approval poll aborted: configured ClawMetry endpoint is not an "
            "http(s) URL")
        return "error"
    start = time.time()
    deadline = start + timeout_s + 5  # 5 s grace past policy expiry
    last_status = "pending"
    while time.time() < deadline:
        try:
            from clawmetry.sync import INGEST_URL
            req = urllib.request.Request(
                f"{INGEST_URL.rstrip('/')}/api/approvals/{approval_id}",
                headers={"Authorization": f"Bearer {api_key}"},
                method="GET",
            )
            with urllib.request.urlopen(req, timeout=10) as resp:  # nosec B310 - url_guard.is_http_url
                data = json.loads(resp.read())
                last_status = data.get("status", "pending")
                if last_status in ("approved", "denied", "timeout", "expired"):
                    return last_status
        except Exception as e:
            log.debug(f"poll error (will retry): {e}")
        time.sleep(_poll_interval(time.time() - start))
    return last_status if last_status != "pending" else "timeout"


def _session_runtime(session_id: str) -> str:
    """Runtime of a session id (its ``<runtime>:`` prefix, else openclaw).

    Prefers ``sync._runtime_of_session`` (the canonical prefix map) and falls
    back to a plain prefix parse so this module keeps working if sync isn't
    importable (pure-OSS unit tests)."""
    try:
        from clawmetry.sync import _runtime_of_session
        return _runtime_of_session(session_id)
    except Exception:
        sid = session_id or ""
        i = sid.find(":")
        if i > 0:
            return sid[:i].lower()
        return "openclaw"


# Working directory per session, memoised. An approval card that cannot say
# WHERE the command would run is asking the operator to approve a `git push`
# without telling them which checkout. Missing/unknown stays "" -- never a
# guessed path.
_session_cwd_cache: dict[str, str] = {}
_SESSION_CWD_CACHE_MAX = 512


def _session_cwd(session_id: str) -> str:
    """Best-effort cwd for a session id, from the local store. Never raises."""
    sid = session_id or ""
    if not sid:
        return ""
    if sid in _session_cwd_cache:
        return _session_cwd_cache[sid]
    cwd = ""
    try:
        from clawmetry import local_store
        store = local_store.get_store(read_only=True)
        # Family runtimes are stored under the prefixed id, OpenClaw under the
        # bare one; try what we were handed, then the other half.
        for cand in (sid, sid.split(":", 1)[1] if ":" in sid else None):
            if not cand:
                continue
            row = store.get_session_location(cand)
            if row and row.get("cwd"):
                cwd = str(row["cwd"])
                break
    except Exception as e:
        log.debug("approval cwd lookup failed for %s: %s", sid, e)
    if len(_session_cwd_cache) >= _SESSION_CWD_CACHE_MAX:
        _session_cwd_cache.clear()
    _session_cwd_cache[sid] = cwd
    return cwd


_hooks_marker_cache: tuple = (0.0, frozenset())
_HOOKS_MARKER_TTL_S = 10.0
_HOOKS_MARKER_PATH = Path.home() / ".clawmetry" / "hooks_installed.json"


def _hook_covered_runtimes() -> frozenset:
    """Runtimes whose tool calls are pre-execution gated by an installed
    agent hook (written by ``clawmetry hooks install``, see
    hooks_claude_code.py). The reactive watcher skips these sessions — the
    hook already paused the call BEFORE execution, and a phone-denied tool
    call must not ALSO get its session killed by the detect-after path.

    TTL-cached: watch_iteration runs every ~2s and this must not stat/parse
    JSON on every pass. Marker keys are runtime names ("claude_code")."""
    global _hooks_marker_cache
    now = time.time()
    if now - _hooks_marker_cache[0] < _HOOKS_MARKER_TTL_S:
        return _hooks_marker_cache[1]
    covered: frozenset = frozenset()
    try:
        if _HOOKS_MARKER_PATH.exists():
            data = json.loads(_HOOKS_MARKER_PATH.read_text())
            covered = frozenset(
                rt for rt, meta in data.items()
                if isinstance(meta, dict)
                and "PreToolUse" in (meta.get("events") or []))
    except Exception:
        covered = frozenset()
    _hooks_marker_cache = (now, covered)
    return covered


def _session_cwd_hint(session_id: str) -> str:
    """Best-effort working-directory hint for cwd-resolved runtimes
    (codex/goose/opencode/aider). Family adapters store the agent's cwd in
    the event ``workspace_id`` column when known; claude_code doesn't need
    it (per-pid session map). Never raises; '' when unknown."""
    try:
        from clawmetry import local_store
        store = local_store.get_store(read_only=True)
        for r in store.query_events(session_id=session_id, limit=1):
            ws = r.get("workspace_id")
            if isinstance(ws, str) and (
                ws.startswith("/") or ws.startswith("~")
                or (len(ws) > 2 and ws[1] == ":")
            ):
                return ws
    except Exception:
        pass
    return ""


def _gateway_kill_session(session_id: str) -> bool:
    """Kill an OpenClaw session via the gateway WebSocket RPC."""
    try:
        # Late import to avoid pulling Flask into the daemon. helpers/gateway
        # is the OSS package's gateway WS client.
        import importlib.util as _ilu, sys as _s, os as _o
        try:
            import clawmetry as _cm
            oss_root = _o.path.dirname(_o.path.dirname(_cm.__file__))
        except Exception:
            return False
        helpers_path = _o.path.join(oss_root, "helpers", "gateway.py")
        if not _o.path.isfile(helpers_path):
            return False
        if "helpers.gateway" not in _s.modules:
            spec = _ilu.spec_from_file_location("_oss_gw_for_kill", helpers_path)
            mod = _ilu.module_from_spec(spec)
            spec.loader.exec_module(mod)
        else:
            mod = _s.modules["helpers.gateway"]
        rpc = getattr(mod, "_gw_ws_rpc", None)
        if not rpc:
            return False
        # OpenClaw's session-kill RPC name varies: try a few
        for method in ("sessions_kill", "session_kill", "kill_session"):
            try:
                r = rpc(method, {"sessionId": session_id})
                if r is not None:
                    log.info(f"killed session {session_id} via gateway {method}")
                    return True
            except Exception:
                continue
        return False
    except Exception as e:
        log.warning(f"gateway kill_session({session_id}) failed: {e}")
        return False


def _process_control_kill(session_id: str, runtime: str) -> bool:
    """Kill a family-runtime session via the SAME pid-based engine the
    Stop button uses (``clawmetry/process_control.py``): resolve the session
    to its live pid (pid-reuse guarded), SIGTERM, escalate to SIGKILL of the
    descendant tree. Never raises."""
    try:
        from clawmetry import process_control as _pc
    except Exception as e:
        log.warning(f"process_control unavailable for kill of {session_id}: {e}")
        return False
    # The store keys family sessions as '<runtime>:<bare-id>'; the process
    # maps (e.g. ~/.claude/sessions/<pid>.json) key by the BARE id.
    bare = (session_id or "").rsplit(":", 1)[-1]
    cwd = _session_cwd_hint(session_id)
    try:
        res = _pc.kill_session(runtime, bare, cwd) or {}
    except Exception as e:
        log.warning(f"process_control kill_session({session_id}) raised: {e}")
        return False
    if res.get("ok"):
        log.info(f"killed session {session_id} via process_control "
                 f"(pid={res.get('pid')}, detail={res.get('detail')})")
        return True
    log.warning(f"process_control kill failed for {session_id}: "
                f"{res.get('detail') or res.get('reason') or 'unknown'}")
    return False


def _kill_session(session_id: Optional[str]) -> bool:
    """Best-effort kill of a denied session, runtime-aware.

    * OpenClaw sessions -> gateway WebSocket RPC (the historical path).
    * Runtimes registered via :func:`register_kill_handler` (clawmetry-pro
      plugs nanoclaw / picoclaw / hermes here) -> the registered callable,
      picked by the ``<runtime>:`` prefix on the session id. Exceptions
      raised inside the handler are logged + swallowed so a bad plugin
      degrades to "handler returned False", never crashes the watcher.
    * Family runtimes (claude_code / codex / goose / opencode / aider / ...,
      session ids like ``claude_code:UUID``) -> the pid-based
      ``process_control.kill_session`` engine the Stop button uses. The
      gateway does not know these sessions, so before 2026-07-02 a DENY
      logged ``killed=False`` and the denied agent KEPT RUNNING (live repro:
      approval 7d202307907a4f12bd8af5aa17c62c76).

    Fail-safe: if the primary mechanism fails we try the other one, and if
    neither works we return False (callers log the warning)."""
    if not session_id:
        return False
    runtime = _session_runtime(session_id)
    # OpenClaw stays on the gateway path first — the historical behaviour
    # every existing test asserts (see tests/test_approvals_deny_kill.py).
    if runtime == "openclaw":
        return _gateway_kill_session(session_id)
    # Runtime-registered handler wins for anything else. This is the seam
    # clawmetry-pro drives to kill nanoclaw/picoclaw/hermes sessions that
    # neither the gateway nor process_control knows about.
    handler = KILL_HANDLERS.get(runtime)
    if handler is not None:
        try:
            ok = handler(session_id)
        except Exception as e:
            log.warning("registered kill handler for runtime=%r raised on "
                        "%s: %s", runtime, session_id, e)
            ok = False
        if ok:
            log.info("killed session %s via registered kill handler "
                     "(runtime=%s)", session_id, runtime)
            return True
        # Handler returned falsy → fall through to the built-in family
        # path (many plugins don't cover every session shape yet).
    if _process_control_kill(session_id, runtime):
        return True
    # Last resort: some wrapped setups register the session with the
    # gateway anyway. Harmless when it doesn't.
    return _gateway_kill_session(session_id)


# ── Public entry point: process one toolCall event ────────────────────────


def process_tool_call(api_key: str, node_id: str, session_id: Optional[str],
                       tool_call_id: str, tool_name: str, args: dict,
                       policies: Optional[list[dict]] = None,
                       kill_on_deny: bool = True, cwd: Optional[str] = None,
                       runtime: Optional[str] = None) -> dict:
    """Check a fresh toolCall against active policies and (if matched) request
    a cloud-mediated approval.

    Blocks for up to policy.timeout seconds while waiting for the decision.
    A policy with ``action: monitor`` never blocks: it records a
    ``simulated`` approval row (dry-run) and returns immediately.
    Returns: {decision: approved|denied|timeout|monitored|no_policy|error,
              policy: <name or None>, killed: bool}

    ``kill_on_deny=False`` is the pre-execution hook path (hooks_claude_code):
    the hook blocks the ONE denied tool call via the hook protocol, so
    killing the whole session on deny would be double punishment — the
    Pushary-style contract is "deny this call, agent continues".
    """
    if policies is None:
        policies = load_policies()
    if not policies:
        return {"decision": "no_policy", "policy": None, "killed": False}
    invocation_cwd = cwd if isinstance(cwd, str) else _session_cwd(session_id or "")
    invocation_runtime = runtime or _session_runtime(session_id or "")
    policy = match_policy(policies, tool_name, args,
                          runtime=invocation_runtime, cwd=invocation_cwd)
    if not policy:
        return {"decision": "no_policy", "policy": None, "killed": False}
    protected_hook = False
    if not kill_on_deny and policy.get("action") == "require_approval":
        try:
            from clawmetry import entitlements as _ent
            entitlement = _ent.get_entitlement()
            protected_hook = (getattr(entitlement, "source", "") != "resolver_error"
                              and bool(entitlement.allows_feature("approval_queue")))
        except Exception:
            pass  # A license error creates no new blocking authority.
    from clawmetry.approval_binding import action_digest
    key = action_digest(invocation_runtime, session_id or "",
                        tool_name, args, invocation_cwd,
                        tool_call_id or uuid.uuid4().hex,
                        "legacy-hook" if not kill_on_deny else "approval-watcher",
                        str(policy.get("name") or "policy"))
    if key is None:
        return {"decision": "denied" if protected_hook else "error",
                "policy": policy["name"], "killed": False}
    with _in_flight_lock:
        if key in _in_flight:
            existing = _in_flight[key]
            if protected_hook and existing.get("decision") == "pending":
                return {"decision": "denied", "policy": policy["name"], "killed": False,
                        "reason": "approval_service_unavailable"}
            return existing
        _in_flight[key] = {"decision": "pending", "policy": policy["name"], "killed": False}

    cmd_preview = _extract_command(tool_name, args)[:140]
    # Call-level risk verdict (tool_risk.py) — stamped into the approval
    # row's args blob under the namespaced ``_cm_risk`` key so the queue,
    # the audit feed, and the cloud inbox can render a risk chip without a
    # schema migration (the raw tool args keys stay untouched).
    risk = classify_tool_call(tool_name, args)
    args_with_risk = dict(args) if isinstance(args, dict) else {"value": args}
    args_with_risk["_cm_risk"] = {"level": risk["level"],
                                  "reasons": risk["reasons"]}
    # Same namespaced-key trick for the WHO/WHERE/WHY of the request. Without
    # it a queue row carried the tool and the command and nothing else, so the
    # inbox could only print the tail of a session id -- an operator looking at
    # twenty of them had no way to tell which agent, in which checkout, tripped
    # which rule. Everything here is already known at this point; none of it
    # costs a second lookup except cwd, which is memoised per session.
    args_with_risk["_cm_ctx"] = {
        "tool": tool_name,
        "runtime": invocation_runtime,
        "session_id": session_id or "",
        "policy": policy.get("name"),
        "cwd": invocation_cwd,
        "tool_input": args,  # preserve reserved argument keys before metadata stamping
    }
    log.info(f"[approval] policy='{policy['name']}' tool={tool_name} "
             f"risk={risk['level']} cmd={cmd_preview!r} session={session_id}")

    approval_id = uuid.uuid4().hex

    def unavailable():
        result = {"decision": "denied" if protected_hook else "error",
                  "policy": policy["name"], "killed": False,
                  "approval_id": approval_id, "reason": "approval_service_unavailable"}
        if protected_hook:
            try:
                from clawmetry import local_store as _store
                _store.get_store().update_approval_decision(
                    approval_id, "deny", "policy", "approval_service_unavailable")
            except Exception:
                pass  # The audit attempt below remains independent of this write.
            try:
                from clawmetry import audit as _audit
                _audit.audit_event("approval.decision", actor="policy", target=tool_name,
                                   result="denied", source="approvals",
                                   metadata={"approval_id": approval_id,
                                             "policy": policy["name"],
                                             "reason": "approval_service_unavailable"})
            except Exception:
                log.warning("Protected approval was denied; its audit record could not be saved")
        with _in_flight_lock:
            _in_flight[key] = result
        return result

    if (policy.get("action") or "") == "approve":
        # Always-allow rule (Pushary-style remember-my-choice, created by
        # the inbox's "Approve & always allow"): short-circuit approved —
        # no cloud round-trip, no human wait, no kill. Best-effort audit
        # row so the decision trail shows WHY it sailed through.
        try:
            import hashlib as _hl
            from clawmetry import local_store as _lsm
            _lsm.get_store().ingest_approval({
                "id": approval_id,
                "owner_hash": _hl.sha256((api_key or "").encode()).hexdigest(),
                "requestor_session_id": session_id,
                "action": action_label(tool_name, cmd_preview),
                "args": args_with_risk,
                "status": "auto_approved",
                "decision_reason": (f"always-allow rule '{policy['name']}' "
                                    "matched"),
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            })
        except Exception as _aae:
            log.debug("auto-approve persist failed: %s", _aae)
        try:
            from clawmetry import audit as _audit
            _audit.audit_event(
                "approval.auto_approved", actor="policy", target=tool_name,
                result="approved", source="approvals",
                metadata={"approval_id": approval_id,
                          "policy": policy["name"],
                          "session_id": session_id,
                          "command": cmd_preview})
        except Exception:
            pass
        result = {"decision": "approved", "policy": policy["name"],
                  "killed": False, "approval_id": approval_id, "auto": True}
        with _in_flight_lock:
            _in_flight[key] = result
        return result

    if (policy.get("action") or "") == "monitor":
        # Dry-run mode: record what WOULD have paused so the audit feed shows
        # it, but never block the agent, never round-trip the cloud, never
        # kill. Lets a user trial a rule live before flipping it to
        # require_approval.
        try:
            import hashlib as _hl
            from clawmetry import local_store as _lsm
            _lsm.get_store().ingest_approval({
                "id": approval_id,
                "owner_hash": _hl.sha256((api_key or "").encode()).hexdigest(),
                "requestor_session_id": session_id,
                "action": action_label(tool_name, cmd_preview),
                "args": args_with_risk,
                "status": "simulated",
                "decision_reason": (f"monitor mode: policy '{policy['name']}' "
                                    "would have paused this"),
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            })
        except Exception as _me:
            log.debug("monitor-mode approval persist failed: %s", _me)
        try:
            from clawmetry import audit as _audit
            _audit.audit_event(
                "approval.simulated",
                actor="policy",
                target=tool_name,
                result="monitored",
                source="approvals",
                metadata={
                    "approval_id": approval_id,
                    "policy": policy["name"],
                    "session_id": session_id,
                    "command": cmd_preview,
                },
            )
        except Exception:
            pass
        result = {"decision": "monitored", "policy": policy["name"],
                  "killed": False, "approval_id": approval_id}
        log.info(f"[approval] {approval_id} → monitored (dry-run, not blocked)")
        with _in_flight_lock:
            _in_flight[key] = result
        return result

    # Approve-and-remember: an earlier "approve for this session" decision
    # for this exact (session, tool, command) sails through with an audit
    # row — same contract as an always-allow rule, but session-scoped and
    # TTL-bound (see add_session_allow).
    if session_id and check_session_allow(session_id, tool_name, args, cwd=invocation_cwd, runtime=invocation_runtime):
        try:
            import hashlib as _hl
            from clawmetry import local_store as _lsm
            _lsm.get_store().ingest_approval({
                "id": approval_id,
                "owner_hash": _hl.sha256((api_key or "").encode()).hexdigest(),
                "requestor_session_id": session_id,
                "action": action_label(tool_name, cmd_preview),
                "args": args_with_risk,
                "status": "auto_approved",
                "decision_reason": "approved earlier this session "
                                   "(remember-my-choice)",
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                            time.gmtime()),
            })
        except Exception as _sae:
            log.debug("session-allow persist failed: %s", _sae)
        result = {"decision": "approved", "policy": policy["name"],
                  "killed": False, "approval_id": approval_id,
                  "auto": True, "session_allow": True}
        with _in_flight_lock:
            _in_flight[key] = result
        return result

    # SECURITY (2026-08-24 review, finding 2): this request carries NO tool
    # arguments. It used to POST `args` and a `context` string built from the
    # command preview as plain JSON, outside the AES-GCM envelope — for a Bash
    # gate that was the literal shell command, and for Write/Edit the file path
    # and its contents. The approval detail the operator actually reads reaches
    # the cloud inbox through the encrypted `cache_push` rail below
    # (`_build_approvals_cache_pushes` in sync.py), which fails closed without
    # a key. What stays here is the routing envelope: which node, which
    # session, which tool, which policy, how long to wait.
    req = {
        "id": approval_id,
        "node_id": node_id,
        "session_id": session_id,
        "tool_name": tool_name,
        "policy_name": policy["name"],
        "timeout": policy["timeout"],
    }
    from clawmetry.approval_binding import action_digest
    persistent_binding = action_digest(runtime or _session_runtime(session_id), "",
                                       tool_name, args, invocation_cwd,
                                       source="persistent-allow", kind="always")
    if persistent_binding:
        req.update(runtime=runtime or _session_runtime(session_id),
                   action_binding=persistent_binding)
    # Persist to local DuckDB so:
    #   * the cloud path's next heartbeat cache_push surfaces this in the
    #     cloud Approvals inbox (which reads the approvals:{owner_hash}:queue
    #     Redis key, NOT the legacy _post_approval_request endpoint —
    #     without this row the watcher fired but the inbox stayed empty),
    #   * the LOCAL blocking-approvals path (below) has a row to poll for
    #     the operator's decision.
    try:
        import hashlib as _hl
        from clawmetry import local_store as _lsa
        _lsa.get_store().ingest_approval({
            "id": approval_id,
            "owner_hash": _hl.sha256((api_key or "").encode()).hexdigest(),
            "requestor_session_id": session_id,
            "action": action_label(tool_name, cmd_preview),
            "args": args_with_risk,
            "status": "pending",
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        })
    except Exception as _ae:
        log.debug("approval DuckDB persist failed: %s", _ae)
        if protected_hook:
            return unavailable()

    # Page the human on the channels configured for THIS runtime. Runtime is
    # derived from the session prefix (the same _session_runtime the scoped
    # alert evaluator uses), so a Claude Code call and an OpenClaw exec can
    # land in different places. Non-blocking + never raises: the row is
    # already parked, notification is best-effort on top.
    try:
        from clawmetry import approval_events as _aev
        _aev.notify_pending({
            "id": approval_id,
            "runtime": invocation_runtime,
            "kind": "policy",
            "tool_name": tool_name,
            "command": cmd_preview,
            "cwd": _session_cwd_hint(session_id or ""),
            "policy": policy["name"],
            "requestor_session_id": session_id,
        })
    except Exception as _ne:
        log.debug("approval notify failed: %s", _ne)

    # ── Local-only blocking branch ──────────────────────────────────────────
    # A licensed self-hosted node (no cm_ token) has no cloud to POST to and
    # no cloud Approvals inbox to poll. Enforce the policy locally: poll the
    # DuckDB row we just wrote for a decision authored by the operator via
    # POST /api/approvals/<id>/decide (routes/policy.py). Deny → kill;
    # timeout → apply on_timeout (default: deny → kill); approve → return.
    # Before 2026-07-15 this population soft-failed to OPEN because
    # _post_approval_request returned None on the missing cloud, so a
    # $190/node/yr licensee had blocking policies that never actually
    # blocked. Cloud-configured (``cm_``) nodes are unchanged — they still
    # POST + poll the cloud below.
    if _local_blocking_enabled(api_key):
        try:
            decision = _poll_decision_local(approval_id, policy["timeout"])
        except Exception:
            decision = "error"
        if decision == "error" and protected_hook:
            return unavailable()
        if decision in ("timeout", "expired"):
            decision = policy["on_timeout"]
        killed = False
        if decision == "denied" and kill_on_deny:
            killed = _kill_session(session_id)
        # Mirror the resolution into the row so subsequent polls / the
        # audit feed see the final status. update_approval_decision is
        # idempotent — if the operator's POST already flipped the row this
        # is a no-op (only pending rows transition).
        try:
            from clawmetry import local_store as _lsa3
            _lsa3.get_store().update_approval_decision(
                approval_id, decision, "local", None)
        except Exception as _ue:
            log.debug("approval(local) decision update failed: %s", _ue)
        result = {"decision": decision, "policy": policy["name"],
                  "killed": killed, "approval_id": approval_id}
        try:
            from clawmetry import audit as _audit
            _audit.audit_event(
                "approval.decision",
                actor="local",
                target=tool_name,
                result=decision,
                source="approvals",
                metadata={
                    "approval_id": approval_id,
                    "policy": policy["name"],
                    "session_id": session_id,
                    "killed": killed,
                    "command": cmd_preview,
                },
            )
        except Exception:
            pass
        log.info(f"[approval] {approval_id} (local) → {decision}, "
                 f"killed={killed}")
        with _in_flight_lock:
            _in_flight[key] = result
        return result

    resp = _post_approval_request(api_key, req)
    if not resp:
        return unavailable()

    try:
        decision = _poll_decision(api_key, approval_id, policy["timeout"])
    except Exception:
        decision = "error"
    if decision == "error" and protected_hook:
        return unavailable()
    if decision == "timeout" or decision == "expired":
        # Apply on_timeout
        decision = policy["on_timeout"]
    killed = False
    if decision == "denied" and kill_on_deny:
        killed = _kill_session(session_id)
    # Mirror the resolution into DuckDB so the approval leaves the cloud
    # pending queue (the next cache_push won't re-surface it as pending).
    try:
        from clawmetry import local_store as _lsa2
        _lsa2.get_store().update_approval_decision(
            approval_id, decision, "cloud", None)
    except Exception as _ue:
        log.debug("approval decision update failed: %s", _ue)
    result = {"decision": decision, "policy": policy["name"], "killed": killed,
              "approval_id": approval_id}
    # Enterprise audit-log producer — record the approval outcome (approve /
    # deny / timeout-default) with who/what/where. Never raises into the
    # policy path.
    try:
        from clawmetry import audit as _audit
        _audit.audit_event(
            "approval.decision",
            actor="cloud",
            target=tool_name,
            result=decision,
            source="approvals",
            metadata={
                "approval_id": approval_id,
                "policy": policy["name"],
                "session_id": session_id,
                "killed": killed,
                "command": cmd_preview,
            },
        )
    except Exception:
        pass
    log.info(f"[approval] {approval_id} → {decision}, killed={killed}")
    with _in_flight_lock:
        _in_flight[key] = result
    return result


# ── Watcher: scan unified DuckDB event store for new toolCalls ────────────
#
# The watermark is the most recent INGEST stamp (``events.created_at``,
# epoch-ms set at INSERT time) we've examined AND completely processed.
# Persisted in ``~/.clawmetry/sync-state.json`` under
# ``approvals_last_ingest_ms`` so a daemon restart doesn't re-evaluate
# already-decided approvals.
#
# Why ingest time and NOT the event's own ``ts`` (the pre-2026-07-02
# design): family adapters (claude_code / codex / cursor / ...) can ingest a
# session MINUTES after its events' timestamps (live repro: a brand-new
# project dir ingested ~4 min late). By then newer events had already
# advanced a ts-based watermark past them, so those tool calls were NEVER
# evaluated — approval-gated actions silently sailed through. ``created_at``
# is monotone with insertion (up to a few seconds of flush-retry skew,
# covered by ``_INGEST_LOOKBACK_MS`` below), so a cursor on it sees every
# row when it LANDS, no matter how stale its ``ts`` is.

# In-memory mirror of the persisted watermark, primed lazily on first
# iteration. ``last_ingest_ms is None`` → not yet read from disk.
#
# ``seen_recent_ids`` maps event id -> created_at (ms) for every row we've
# already dispatched whose stamp is still within the lookback window. The
# window re-scan (``created_at >= watermark - lookback``) exists to catch
# rows whose stamp predates their COMMIT (ring rows are stamped before the
# writer lock is taken; flush retries add seconds); this set is what makes
# that re-scan dispatch each row exactly once. Pruned every iteration to
# ids still inside the window, so it stays bounded.
_state: dict = {
    "last_ingest_ms": None,     # Optional[int]  (epoch-ms, ingest stamp)
    "seen_recent_ids": {},      # dict[str, int]  event id -> created_at ms
    "resume_cursor": None,      # Optional[tuple[int, Optional[str]]] — keyset after page cap
}
_state_lock = threading.Lock()

# How far behind the ingest watermark each iteration re-scans (with id-level
# dedup) to absorb created_at-stamp-vs-commit skew. Flush retries cap out
# around ~3 s; 60 s is a generous, still-bounded margin.
_INGEST_LOOKBACK_MS = int(os.environ.get(
    "CLAWMETRY_APPROVALS_INGEST_LOOKBACK_MS", "60000") or 60000)
# Keyset pages fetched per iteration (500 rows each). Bounds one iteration's
# work; anything beyond is picked up by the next 2 s poll.
_MAX_PAGES_PER_ITERATION = 4
# Hard caps on the dedup set (in-memory / persisted) so a pathological burst
# can't bloat memory or the on-disk state file.
_SEEN_IDS_MEM_CAP = 20000
_SEEN_IDS_DISK_CAP = 5000

# Issue #1343 Phase 2 — event-driven kick.
#
# Today the watcher_loop polls every 2 s. That's wasted work when the agent
# is idle, AND it means a tool_call event sitting in DuckDB waits up to 2 s
# before the policy engine sees it. Real fix: any code that ingests a
# ``tool_call`` event (sync.py mappers, gateway tap, claude_code adapter)
# calls ``watcher_kick()`` after the row lands; the watcher_loop wakes
# immediately and processes.
#
# Kept as a separate sentinel so multiple kicks coalesce into one wakeup —
# ingesting 50 tool_calls in a burst should not 50× trigger watch_iteration.
_kick_event = threading.Event()


def watcher_kick():
    """Wake the policy watcher from its current sleep so it processes
    queued tool_call events immediately. Safe to call from any thread; calls
    coalesce until the watcher consumes them.

    Callers: sync.py mappers, gateway tap, claude_code adapter, anywhere
    a fresh ``tool_call`` row lands in the local DuckDB. No-op when the
    watcher isn't running.
    """
    _kick_event.set()

# Where the watermark lives on disk. Co-located with the daemon's other state
# (``sync-state.json``) so an ops engineer who pokes around ``~/.clawmetry``
# doesn't have to learn a second file. We use the same key namespace the
# sync daemon uses (separate top-level key, no collision).
_STATE_PATH = Path.home() / ".clawmetry" / "sync-state.json"
# Ingest-time (created_at, epoch-ms) watermark. Replaces the legacy
# ``approvals_last_check_ts`` event-ts watermark (see the watermark-race
# note above); a stale legacy key in the file is simply ignored.
_STATE_KEY = "approvals_last_ingest_ms"
# Companion key: event id -> created_at (ms) for rows already dispatched
# inside the lookback window. Persisted alongside the watermark so a daemon
# restart doesn't replay a window row that's already been processed.
_STATE_KEY_SEEN = "approvals_seen_ingest_ids"

# Recognised "this content block is a tool invocation" types. Both flavours
# coexist in the wild because adapters mirror their underlying agent's wire
# format:
#   * OpenClaw / Claude Agent SDK     → ``toolCall``  +  ``arguments``
#   * Claude Code / Anthropic Messages → ``tool_use`` +  ``input``
# The watcher tolerates either. ``process_tool_call`` itself is shape-agnostic
# (it takes a parsed args dict).
_TOOL_BLOCK_TYPES = ("toolCall", "tool_use")

# Event types that can carry tool invocations. The watcher
# (``_query_new_events``) and the replay route (``routes/policy.py``) MUST
# query the same list or they drift: the family adapters (claude_code,
# codex, cursor, …) ingest one row PER tool call under
# ``event_type='tool_call'`` with an OpenAI-style ``data.tool_calls`` array
# — a type the watcher historically never queried, so approval policies
# silently never fired for those runtimes (found 2026-06-10 by replaying a
# policy over the live store: 2,539 tool_call rows in 3 days, 0 visible to
# the watcher).
# ``model.completed`` (+ ``data.toolMetas``) is the CURRENT OpenClaw v3
# on-disk shape for assistant turns; ``tool.call`` is NemoClaw's. Without
# them the watcher never fires on today's OpenClaw sessions (2026-08-17
# blind-spot audit).
_TOOL_EVENT_TYPES = ("message", "assistant", "tool_call",
                     "model.completed", "tool.call")


def _read_persisted_watermark() -> "tuple[Optional[int], dict[str, int]]":
    """Read the persisted ingest watermark + dispatched-id map from
    sync-state.json.

    Returns ``(watermark_ms, seen_ids)``. ``watermark_ms`` is None if the
    file or key is missing or unreadable; ``seen_ids`` is empty in the same
    cases. Never raises — a corrupt state file must not stop the watcher
    from running, only forces a one-time re-anchor."""
    try:
        if not _STATE_PATH.exists():
            return None, {}
        with _STATE_PATH.open("r", encoding="utf-8") as fh:
            blob = json.load(fh)
        v = blob.get(_STATE_KEY)
        wm = int(v) if isinstance(v, (int, float)) and v > 0 else None
        ids_raw = blob.get(_STATE_KEY_SEEN) or {}
        ids: dict[str, int] = {}
        if isinstance(ids_raw, dict):
            for k, c in ids_raw.items():
                if isinstance(k, str) and isinstance(c, (int, float)):
                    ids[k] = int(c)
        return wm, ids
    except Exception as e:
        log.debug(f"approvals: could not read watermark from {_STATE_PATH}: {e}")
        return None, {}


def _persist_watermark(watermark_ms: int, seen_ids: "dict[str, int]") -> None:
    """Atomically update the ingest watermark + dispatched-id map in
    sync-state.json. Reads the existing blob (so we don't clobber sibling
    keys owned by sync.py) and writes back. Never raises — losing one
    watermark write means at most a re-replay on the next restart, which is
    benign because the persisted id map + ``_in_flight`` deduplicate."""
    try:
        _STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        blob: dict = {}
        if _STATE_PATH.exists():
            try:
                with _STATE_PATH.open("r", encoding="utf-8") as fh:
                    blob = json.load(fh) or {}
            except Exception:
                blob = {}
        blob[_STATE_KEY] = int(watermark_ms)
        # Cap the persisted map (newest stamps win) so a burst can't bloat
        # the on-disk state file.
        if len(seen_ids) > _SEEN_IDS_DISK_CAP:
            keep = sorted(seen_ids.items(), key=lambda kv: kv[1],
                          reverse=True)[:_SEEN_IDS_DISK_CAP]
            blob[_STATE_KEY_SEEN] = dict(keep)
        else:
            blob[_STATE_KEY_SEEN] = dict(seen_ids)
        tmp_path = _STATE_PATH.with_suffix(".json.tmp")
        with tmp_path.open("w", encoding="utf-8") as fh:
            json.dump(blob, fh, indent=2)
        os.replace(tmp_path, _STATE_PATH)
    except Exception as e:
        log.debug(f"approvals: could not persist watermark to {_STATE_PATH}: {e}")


def _extract_tool_blocks(row: dict) -> list[tuple[str, str, dict]]:
    """Walk a single events-table row and return ``(tool_call_id, tool_name,
    args)`` for every tool-invocation content block found.

    The ``data`` column is the raw transcript event dict (see
    ``sync._local_ingest_session_batch``). Shape varies by adapter:

      OpenClaw / Hermes / Claude Agent SDK:
        data = {type: "message", message: {role: "assistant",
                content: [{type: "toolCall", id, name, arguments}, …]}}

      Claude Code / Anthropic Messages:
        data = {type: "message", message: {role: "assistant",
                content: [{type: "tool_use", id, name, input}, …]}}

    Some adapters (notably the relay path) flatten ``message`` onto the top
    level, e.g. ``{role: "assistant", content: [...]}``. Handle both.
    Adapters that emit one event per tool invocation (instead of nested
    inside an assistant message) put the toolCall block at the top level —
    handle that too. All branches are tolerant: bad/missing keys just
    yield nothing.
    """
    out: list[tuple[str, str, dict]] = []
    data = row.get("data")
    if not isinstance(data, dict):
        return out

    def _norm_args(a):
        """Args arrive as a dict (most adapters), a JSON string (codex,
        picoclaw, hermes pass OpenAI ``arguments`` through unparsed), or
        junk. Parse strings; anything else degrades to {} (name-only
        classification, never a crash)."""
        if isinstance(a, dict):
            return a
        if isinstance(a, str) and a.strip().startswith("{"):
            try:
                parsed = json.loads(a)
                return parsed if isinstance(parsed, dict) else {}
            except Exception:
                return {}
        return {}

    def _blk_args(blk: dict):
        # Adapter arg-key roulette: input (claude_code/copilot/exo/dsh),
        # arguments (goose/opencode/deepagents/n8n + OpenAI strings),
        # args, params / rawArgs (cursor toolFormerData).
        for k in ("input", "arguments", "args", "params", "rawArgs"):
            if k in blk:
                return _norm_args(blk.get(k))
        # OpenAI-nested shape: {id, type: "function",
        #                       function: {name, arguments}} (hermes).
        fn = blk.get("function")
        if isinstance(fn, dict):
            return _norm_args(fn.get("arguments"))
        return {}

    def _blk_name(blk: dict, fallback=None):
        name = blk.get("name")
        if not name and isinstance(blk.get("function"), dict):
            name = blk["function"].get("name")
        return name or fallback
    # Case A: ``data.message.content[]`` (assistant turn carries toolCalls)
    msg = data.get("message")
    if isinstance(msg, dict):
        # Filter to assistant-role messages so we don't fire on tool_result
        # blocks coming back from the user side (which carry the same
        # block type names in some transcript formats).
        if msg.get("role") in (None, "assistant"):
            for blk in msg.get("content") or []:
                if isinstance(blk, dict) and blk.get("type") in _TOOL_BLOCK_TYPES:
                    out.append((
                        str(blk.get("id") or ""),
                        str(blk.get("name") or ""),
                        _norm_args(blk.get("arguments") or blk.get("input")),
                    ))
    # Case B: ``data.content[]`` (flattened — no nested message)
    if not out and isinstance(data.get("content"), list):
        if data.get("role") in (None, "assistant"):
            for blk in data["content"]:
                if isinstance(blk, dict) and blk.get("type") in _TOOL_BLOCK_TYPES:
                    out.append((
                        str(blk.get("id") or ""),
                        str(blk.get("name") or ""),
                        _norm_args(blk.get("arguments") or blk.get("input")),
                    ))
    # Case C: ``data`` IS the toolCall block (one-event-per-tool emitters)
    if not out and data.get("type") in _TOOL_BLOCK_TYPES:
        out.append((
            str(data.get("id") or ""),
            str(data.get("name") or ""),
            _norm_args(data.get("arguments") or data.get("input")),
        ))
    # Case D: family adapters (claude_code / codex / cursor / …) ingest one
    # row per tool call under ``event_type='tool_call'`` with an OpenAI-style
    # array: ``data = {_runtime, role: "assistant", tool_name,
    # tool_calls: [{id, name, input}]}``. Args may be ``input`` /
    # ``arguments`` / ``args`` depending on the adapter.
    if not out and isinstance(data.get("tool_calls"), list):
        if data.get("role") in (None, "assistant"):
            for blk in data["tool_calls"]:
                if not isinstance(blk, dict):
                    continue
                name = _blk_name(blk, data.get("tool_name"))
                if not name:
                    continue
                out.append((
                    str(blk.get("id") or ""),
                    str(name),
                    _blk_args(blk),
                ))
    # Case E: OpenClaw v3 assistant turns — ``event_type='model.completed'``
    # with ``data.toolMetas = [{id, name, input}]`` (sync._parse_v3_event).
    # This is the CURRENT on-disk OpenClaw shape; without this branch the
    # watcher only ever saw the legacy ``message.content[]`` layout.
    if not out and isinstance(data.get("toolMetas"), list):
        for blk in data["toolMetas"]:
            if not isinstance(blk, dict) or not blk.get("name"):
                continue
            out.append((
                str(blk.get("id") or ""),
                str(blk.get("name")),
                _norm_args(blk.get("input")),
            ))
    # Case F: NemoClaw toolkit rows — ``event_type='tool.call'`` with a
    # flat ``data = {name, input}``.
    if not out and str(row.get("event_type") or "") == "tool.call" \
            and data.get("name"):
        out.append((
            str(data.get("id") or ""),
            str(data.get("name")),
            _norm_args(data.get("input") or data.get("args")),
        ))
    return out


def _query_new_events(created_after: int, after_id: Optional[str],
                      limit: int) -> list[dict]:
    """Fetch candidate event rows from the local store by INGEST order.

    One indexed keyset query covers all of ``_TOOL_EVENT_TYPES`` (the
    conceptual "assistant turn" lands under ``"message"`` / ``"assistant"``
    / one ``"tool_call"`` row per invocation depending on the adapter).
    Rows come back oldest-ingested first with their ``created_at`` stamp.
    """
    from clawmetry import local_store
    try:
        store = local_store.get_store(read_only=True)
    except Exception as e:
        # Daemon may have closed the store, or DuckDB optional dep missing
        # in a pure-OSS install. Either way the watcher should no-op rather
        # than crash the loop.
        log.debug(f"approvals: local_store unavailable ({e})")
        return []
    try:
        return store.query_events_by_ingest(
            created_after=created_after, after_id=after_id,
            event_types=_TOOL_EVENT_TYPES, limit=limit)
    except Exception as e:
        log.debug(f"approvals: query_events_by_ingest failed: {e}")
        return []


def watch_iteration(api_key: str, node_id: str,
                    policies: Optional[list[dict]] = None) -> int:
    """One pass over the unified event store, in INGEST order. Returns the
    count of toolCalls dispatched to ``process_tool_call`` (each in its own
    thread).

    The cursor is ``events.created_at`` (insert stamp), NOT the event's own
    ``ts`` — a family session ingested minutes after its events' timestamps
    is still evaluated (the 2026-07-02 watermark race). Each iteration
    re-scans a bounded lookback window behind the watermark (indexed, never
    a full-table scan) to absorb stamp-vs-commit skew; ``seen_recent_ids``
    guarantees each row is dispatched exactly once across polls AND daemon
    restarts (it is persisted with the watermark). ``process_tool_call``'s
    ``_in_flight`` map dedups at the (session, tool_call_id) level as the
    final belt-and-braces, so an already-decided approval is never re-fired.
    """
    if policies is None:
        policies = load_policies()
    if not policies:
        return 0

    # Lazy-prime the watermark from disk on first iteration. Subsequent
    # iterations use the in-memory copy.
    with _state_lock:
        if _state["last_ingest_ms"] is None:
            persisted_ms, persisted_ids = _read_persisted_watermark()
            # First-ever start (or upgrade from the legacy ts watermark):
            # anchor to "now" so we don't replay the entire event history.
            # The lookback window below still covers anything ingested in
            # the last minute (e.g. during a daemon restart).
            if persisted_ms is None:
                persisted_ms = int(time.time() * 1000)
                _persist_watermark(persisted_ms, {})
            _state["last_ingest_ms"] = persisted_ms
            _state["seen_recent_ids"] = persisted_ids
        watermark = int(_state["last_ingest_ms"])
        seen: dict = dict(_state["seen_recent_ids"])
        resume_cursor = _state.get("resume_cursor")

    processed = 0
    max_ingest = watermark
    saw_rows = False
    # If the previous iteration hit the page cap, resume from where it stopped
    # so we advance past row 2,000 instead of rescanning the same first 2,000
    # rows forever (see #3558).  Otherwise start from the lookback window.
    if resume_cursor is not None:
        cursor_ca, cursor_id = resume_cursor
    else:
        cursor_ca = max(0, watermark - _INGEST_LOOKBACK_MS)
        cursor_id = None
    hit_page_cap = False
    for _page in range(_MAX_PAGES_PER_ITERATION):
        # ``limit=500`` per page matches the PRD spec; the page cap bounds
        # one iteration's work (the next 2 s poll picks up the rest).
        rows = _query_new_events(created_after=cursor_ca, after_id=cursor_id,
                                 limit=500)
        if not rows:
            break
        saw_rows = True
        for row in rows:
            eid = str(row.get("id") or "")
            ca = row.get("created_at")
            ca = int(ca) if isinstance(ca, (int, float)) else watermark
            if ca > max_ingest:
                max_ingest = ca
            # Exactly-once inside the lookback window: skip rows already
            # dispatched on a previous poll (or before a daemon restart —
            # the map is persisted alongside the watermark).
            if eid and eid in seen:
                continue
            # Mark every examined row (even without toolCall blocks) so the
            # window re-scan never re-extracts it.
            if eid:
                seen[eid] = ca
            sid = row.get("session_id") or ""
            # Runtimes whose tool calls are pre-execution gated by an
            # installed hook (hooks_claude_code) are skipped here: the hook
            # already paused/denied the call BEFORE it ran, so the reactive
            # detect-and-kill path firing seconds later would double-punish
            # (phone-denied one call → watcher kills the whole session).
            # Row is already in `seen`, so the watermark still advances.
            if _hook_covered_runtimes() and \
                    _session_runtime(sid) in _hook_covered_runtimes():
                continue
            for tool_call_id, tool_name, args in _extract_tool_blocks(row):
                if not tool_name:
                    # No tool name → no policy can match. Skip rather than
                    # bother process_tool_call.
                    continue
                # Run in a background thread so a long approval timeout
                # doesn't stall the watcher loop.
                t = threading.Thread(
                    target=process_tool_call,
                    args=(api_key, node_id, sid, tool_call_id, tool_name,
                          args if isinstance(args, dict) else {}, policies),
                    daemon=True,
                )
                t.start()
                processed += 1
        if len(rows) < 500:
            break
        # Strict keyset continuation from the last row — pages always make
        # progress even when hundreds of rows share one millisecond stamp
        # (a single flush batch does).
        last = rows[-1]
        last_ca = last.get("created_at")
        cursor_ca = int(last_ca) if isinstance(last_ca, (int, float)) else cursor_ca
        cursor_id = str(last.get("id") or "")
    else:
        # All pages exhausted without a short final page: save the keyset
        # cursor so the next iteration resumes here instead of restarting
        # from the lookback window (#3558 page-cap starvation fix).
        hit_page_cap = True

    if not saw_rows:
        # Nothing to scan.  Clear any stale resume cursor so the next
        # iteration doesn't try to pick up mid-way through an empty window.
        if resume_cursor is not None:
            with _state_lock:
                _state["resume_cursor"] = None
        return 0

    # Advance the watermark, prune the dedup map to the new lookback window
    # (older rows can never be re-fetched), and persist. Cheap (single small
    # JSON file); a daemon crash mid-poll loses at most this iteration's
    # rows, which the persisted map + ``_in_flight`` absorb on replay.
    cutoff = max_ingest - _INGEST_LOOKBACK_MS
    seen = {i: c for i, c in seen.items() if c >= cutoff}
    if len(seen) > _SEEN_IDS_MEM_CAP:
        seen = dict(sorted(seen.items(), key=lambda kv: kv[1],
                           reverse=True)[:_SEEN_IDS_MEM_CAP])
    with _state_lock:
        _state["last_ingest_ms"] = max_ingest
        _state["seen_recent_ids"] = seen
        _state["resume_cursor"] = (cursor_ca, cursor_id) if hit_page_cap else None
        snapshot_ms = int(_state["last_ingest_ms"])
        snapshot_ids = dict(_state["seen_recent_ids"])
    _persist_watermark(snapshot_ms, snapshot_ids)

    return processed


# ── OpenClaw native exec-approval gate (2026-07-08) ─────────────────────────
# ClawMetry's own watcher is REACTIVE: it sees a tool_call only after the
# transcript records it, so a destructive `rm -rf` on an OpenClaw agent has
# already run by the time a policy could match (confirmed live 2026-07-08:
# rm -rf executed, dir gone, no approval fired — OpenClaw never emitted a
# matchable tool_call event either). The real fix is OpenClaw's OWN
# pre-execution gate: `openclaw exec-policy preset cautious` sets
# security=allowlist / ask=on-miss / askFallback=deny, so a non-allowlisted
# exec PAUSES before running and is denied if unanswered.
#
# We drive it from the daemon (not a cloud→host call): the daemon already
# runs inside the OpenClaw box and already fetches the cloud policies every
# 2s. When an enabled require-approval policy that covers exec is present we
# apply `cautious`; when none are, we restore `yolo` — but only when WE were
# the one who changed it (tracked in a small state file), so we never clobber
# a posture the operator set by hand. Best-effort; never raises into the loop.
_EXEC_POLICY_STATE = Path.home() / ".clawmetry" / "exec_policy_applied"
# Backoff between FAILED preset applies. Live-hit 2026-07-10 (agent-builder
# shared-cpu-1x box): `openclaw` is a wrapper whose node child can outlive
# the 60 s timeout on a busy 1-core host; subprocess.run's kill reaped only
# the wrapper, the ~200 MB node grandchild survived as an orphan, and the
# watcher retried every ~62 s forever (the state file is only written on
# success) — one orphan per minute until the VM OOM/throttle-wedged. The
# process-group kill in _apply_openclaw_exec_preset stops the leak; this
# backoff stops the hot retry so a host that can't apply the preset degrades
# to an occasional attempt instead of a permanent CPU tax.
_EXEC_POLICY_APPLY_TIMEOUT_S = 60
_EXEC_POLICY_BACKOFF_BASE_S = 300      # first retry 5 min after a failure
_EXEC_POLICY_BACKOFF_MAX_S = 3600     # never back off longer than an hour
_EXEC_POLICY_BACKOFF = {"fails": 0, "until": 0.0}
# The state file only records what WE last applied. OpenClaw's posture can
# be changed underneath it (CVE-2026-25253 / ATLAS AML.CS0050 S06 flips
# `exec.approvals.set {"ask": "off"}` through the gateway API), so while a
# policy wants the gate we re-read OpenClaw's EFFECTIVE posture on this
# interval and put `cautious` back if it is no longer gated
# (vivekchand/clawmetry-pro#259). One `openclaw exec-policy show` per
# minute, and only on hosts where a require-approval exec policy is active.
_EXEC_POSTURE_CHECK_INTERVAL_S = 60
_EXEC_POSTURE_CHECK = {"at": 0.0}
# State-file value for "a policy wants the gate and OpenClaw was already at
# least as strict when we looked" (e.g. a hand-set deny-all). We leave that
# posture alone and, unlike "cautious", never relax it to yolo later.
_EXEC_POLICY_HELD = "held"

# Native approvals are live Gateway state. Keep the CLI poll bounded and
# cache the result so the kick-driven policy watcher does not create a
# request storm on machines with a slow Node wrapper.
#
# The watcher thread starts on EVERY daemon, so whatever this interval is,
# it is a permanent background cost on every user's machine: one `openclaw`
# process (a node wrapper) per tick, forever, whether or not anyone ever
# opens the Approvals tab. 10 s is the cheapest interval that costs a human
# nothing — these prompts are read and decided by a person, so seconds of
# discovery latency are imperceptible, while 3 s would spawn 20 node
# processes a minute against a perfectly healthy gateway.
_NATIVE_APPROVAL_POLL_INTERVAL_S = 10.0
_NATIVE_APPROVAL_TIMEOUT_S = 30
# The watcher is kicked on every tool_call, so "gateway down" would otherwise
# mean one `openclaw` (node) spawn every 3 s, forever. Same reasoning as
# _EXEC_POLICY_BACKOFF above, shorter ceiling: an unreachable gateway has no
# pending approvals to show, so waiting is free, but a transient blip should
# recover in seconds rather than minutes.
_NATIVE_APPROVAL_BACKOFF_BASE_S = 30
_NATIVE_APPROVAL_BACKOFF_MAX_S = 300
_NATIVE_APPROVAL_BACKOFF = {"fails": 0, "until": 0.0}
_native_approval_poll_at = 0.0
_native_approval_poll_lock = threading.Lock()
_native_approval_poll_thread: Optional[threading.Thread] = None
_native_approval_poll_result: Optional[tuple[bool, dict | list | None, str]] = None


def _openclaw_env_and_bin():
    """Resolve the `openclaw` binary with an augmented PATH (the daemon runs
    under a minimal launchd/systemd PATH where node-shim CLIs aren't found —
    same gotcha cli.py handles). Returns (bin_path, env) or (None, env)."""
    import shutil
    extra = ["/usr/local/bin", "/opt/homebrew/bin",
             os.path.expanduser("~/.local/bin"), "/usr/bin"]
    env = os.environ.copy()
    env["PATH"] = ":".join(extra) + ":" + env.get("PATH", "")
    return shutil.which("openclaw", path=env["PATH"]), env


def _native_approvals_enabled() -> bool:
    """Whether to poll OpenClaw for native approvals on this node at all.

    Off by env switch, and skipped outright when there is no `openclaw`
    here — most nodes run some other runtime, and resolving the binary
    costs a few stat calls where spawning the CLI to find out costs a node
    process every tick."""
    if os.environ.get("CLAWMETRY_NATIVE_APPROVALS", "1").strip().lower() in (
            "0", "false", "no", "off"):
        return False
    ocbin, _ = _openclaw_env_and_bin()
    return bool(ocbin)


def _run_openclaw_approval_command(args: list[str]) -> tuple[bool, dict | list | None, str]:
    """Run a native approval CLI command without letting it escape the watcher.

    Runs in its own process group and kills the whole GROUP on timeout, for
    the reason _apply_openclaw_exec_preset does: `openclaw` is a wrapper
    whose node child survives the wrapper's death as a CPU/RAM-burning
    orphan (live-hit 2026-07-10). This path polls every few seconds rather
    than once a minute, so leaking one orphan per timeout is not survivable.
    """
    import signal
    import subprocess

    ocbin, env = _openclaw_env_and_bin()
    if not ocbin:
        return False, None, "openclaw binary not found"
    try:
        p = subprocess.Popen([ocbin, *args],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, env=env, start_new_session=True)
        try:
            out, err = p.communicate(timeout=_NATIVE_APPROVAL_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(p.pid, signal.SIGKILL)  # pgid == pid (new session)
            except Exception:
                p.kill()
            try:
                p.wait(timeout=10)
            except Exception:
                pass
            return False, None, "openclaw command timed out"
    except Exception as exc:
        return False, None, str(exc)
    if p.returncode != 0:
        return False, None, (err or out or "command failed")[-500:]
    if "--json" not in args:
        return True, None, ""
    try:
        return True, json.loads(out or "{}"), ""
    except (TypeError, ValueError) as exc:
        return False, None, f"invalid JSON: {exc}"


def _native_approval_cli_worker() -> None:
    global _native_approval_poll_result
    result = _run_openclaw_approval_command(
        ["approvals", "pending", "--json"]
    )
    with _native_approval_poll_lock:
        _native_approval_poll_result = result


def poll_openclaw_approvals() -> int:
    """Import OpenClaw's live pending approvals into the local queue.

    Reads the contract `openclaw approvals pending --json` documents: a
    top-level ``approvals`` list of normalized entries shaped
    ``{id, kind, agentId, sessionKey, createdAtMs, expiresAtMs, summary}``
    (docs/cli/approvals.md, `readPendingApprovalEntry` in the CLI bundle).

    Native approvals are deliberately marked in ``args`` so the dashboard's
    existing decision endpoint can route them back to OpenClaw. A CLI failure
    is observational only and never blocks the watcher.
    """
    global _native_approval_poll_at, _native_approval_poll_thread
    global _native_approval_poll_result
    now = time.time()
    with _native_approval_poll_lock:
        if (_native_approval_poll_thread is not None
                and _native_approval_poll_thread.is_alive()):
            return 0
        result = _native_approval_poll_result
        _native_approval_poll_result = None
        if _native_approval_poll_thread is not None:
            _native_approval_poll_thread = None
        if result is None:
            # Nothing to consume. Start the next poll if the interval has
            # elapsed and we are not backing off a failing gateway; either
            # way this iteration has no snapshot to reconcile against.
            if (now - _native_approval_poll_at >= _NATIVE_APPROVAL_POLL_INTERVAL_S
                    and now >= _NATIVE_APPROVAL_BACKOFF["until"]
                    and _native_approvals_enabled()):
                _native_approval_poll_at = now
                _native_approval_poll_thread = threading.Thread(
                    target=_native_approval_cli_worker,
                    name="clawmetry-openclaw-approvals",
                    daemon=True,
                )
                _native_approval_poll_thread.start()
            # The watcher is kick-driven (every tool_call), so it re-enters
            # well inside the poll interval — returning here instead of
            # falling through is what keeps that from unpacking None.
            return 0
    ok, payload, error = result
    if not ok:
        _native_approval_backoff_note(error)
        return 0
    entries = payload.get("approvals", []) if isinstance(payload, dict) else payload
    if not isinstance(entries, list):
        log.warning("openclaw approvals pending returned no approvals list")
        return 0
    _NATIVE_APPROVAL_BACKOFF["fails"] = 0
    _NATIVE_APPROVAL_BACKOFF["until"] = 0.0
    try:
        from clawmetry import local_store
        store = local_store.get_store()
    except Exception as exc:
        log.debug("openclaw native approval store unavailable: %s", exc)
        return 0

    rows_by_id = {row.get("id"): row
                  for row in store.query_approvals(limit=1000)}
    # The stale sweep asks for pending rows specifically rather than
    # filtering the window above: only a pending row can go stale, and on a
    # node with a long decision history the 1000 most recent rows can be
    # entirely resolved ones.
    pending_rows = store.query_approvals(status="pending", limit=1000)
    pending_ids = set()
    imported = 0
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        approval_id = str(entry.get("rawId") or entry.get("id") or "").strip()
        if not approval_id:
            continue
        pending_ids.add(approval_id)
        existing = rows_by_id.get(approval_id)
        if existing is not None and existing.get("status") != "pending":
            # Decided here already. preserve_resolved would keep it decided
            # anyway; skipping saves the write and keeps ``imported`` honest.
            continue
        # OpenClaw names these sessionKey / agentId; the snake_case spellings
        # are accepted only as a forward-compatible fallback.
        session_id = (entry.get("sessionKey") or entry.get("sessionId")
                      or entry.get("session_id"))
        summary = str(entry.get("summary") or entry.get("tool")
                      or "OpenClaw approval")
        store.ingest_approval({
            "id": approval_id,
            "requestor_session_id": f"openclaw:{session_id}" if session_id else None,
            "action": summary,
            "args": {
                "source": "openclaw-native",
                "runtime": "openclaw",
                # The runtime itself stopped to ask — not a ClawMetry policy
                # firing. routes/policy.py::_approval_kind surfaces the
                # difference, and the two mean different things to whoever
                # is deciding.
                "kind": "permission_prompt",
                "tool_name": str(entry.get("kind") or "exec"),
                "command": summary,
                "policy": "OpenClaw native approval",
                "agent_id": entry.get("agentId"),
                "expires_at_ms": entry.get("expiresAtMs"),
                "native": entry,
            },
            "status": "pending",
            "created_at": _native_approval_created_at(entry.get("createdAtMs")),
        }, preserve_resolved=True)
        imported += 1
    for row in pending_rows:
        args = row.get("args") if isinstance(row.get("args"), dict) else {}
        if (args.get("source") == "openclaw-native"
                and row.get("id") not in pending_ids):
            store.update_approval_decision(
                row["id"], "expired", "openclaw-sync",
                "no longer pending in OpenClaw",
            )
    return imported


def _native_approval_created_at(created_ms) -> str:
    """OpenClaw reports epoch milliseconds; the approvals table holds ISO-8601
    everywhere else (and the UI renders the column verbatim). Convert, and
    fall back to now for a value the CLI did not give us."""
    try:
        if created_ms is not None:
            return time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                 time.gmtime(float(created_ms) / 1000.0))
    except (TypeError, ValueError, OSError, OverflowError):
        pass
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _native_approval_backoff_note(error: str) -> None:
    """Record one failed poll and widen the retry window. Gateway-down is the
    ordinary case on a box where OpenClaw is installed but not running."""
    _NATIVE_APPROVAL_BACKOFF["fails"] += 1
    delay = min(_NATIVE_APPROVAL_BACKOFF_MAX_S,
                _NATIVE_APPROVAL_BACKOFF_BASE_S
                * (2 ** (_NATIVE_APPROVAL_BACKOFF["fails"] - 1)))
    _NATIVE_APPROVAL_BACKOFF["until"] = time.time() + delay
    log.debug("openclaw native approval poll failed (%s); next attempt in %ss",
              error, delay)


def resolve_openclaw_approval(approval_id: str, decision: str,
                              reason: str | None = None,
                              remember: str | None = None) -> bool:
    """Resolve one native OpenClaw approval through its documented CLI.

    ``remember="always"`` maps an "Approve & always allow" click onto
    OpenClaw's own ``allow-always``. Without it the decision goes back as
    ``allow-once`` and OpenClaw asks again on the next identical command,
    while ClawMetry's side shows a remembered rule — a control that looks
    like it worked and did not. (OpenClaw scopes an exec ``allow-always``
    grant to the command's exact arguments and working directory.)
    """
    action = {"approve": "allow-once", "deny": "deny"}.get(
        str(decision or "").strip().lower())
    if action is None:
        return False
    if action == "allow-once" and str(remember or "").strip().lower() == "always":
        action = "allow-always"
    args = ["approvals", "resolve", str(approval_id), action]
    if action == "deny" and reason:
        args.extend(["--reason", str(reason)[:300]])
    ok, _payload, error = _run_openclaw_approval_command(args)
    if not ok:
        log.warning("openclaw approval %s failed to resolve: %s", approval_id, error)
    return ok


def _policies_want_exec_gate(policies) -> bool:
    """True when any active policy asks for approval on a shell/exec command.
    These are exactly the presets the UI ships (rm_rf, force_push, db, sudo,
    package installs, network, system-config) plus the tool-agnostic secrets
    rule — all `require_approval` and all covering `exec` (tool 'exec' or '')."""
    for p in policies or []:
        if not isinstance(p, dict):
            continue
        if (p.get("action") or "require_approval") != "require_approval":
            continue
        tool = (p.get("tool") or "").lower()
        if tool in ("", "exec", "shell", "bash"):
            return True
    return False


def _apply_openclaw_exec_preset(preset: str) -> bool:
    """Run `openclaw exec-policy preset <preset>` locally. Returns True on a
    clean apply. Never raises. The CLI runs in its own process group and the
    whole GROUP is killed on timeout — `openclaw` is a wrapper whose node
    child otherwise survives the wrapper's death as a CPU/RAM-burning orphan
    (live-hit 2026-07-10, see _EXEC_POLICY_BACKOFF)."""
    import signal
    import subprocess
    ocbin, env = _openclaw_env_and_bin()
    if not ocbin:
        return False
    try:
        p = subprocess.Popen([ocbin, "exec-policy", "preset", preset, "--json"],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, env=env, start_new_session=True)
        try:
            _, err = p.communicate(timeout=_EXEC_POLICY_APPLY_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(p.pid, signal.SIGKILL)  # pgid == pid (new session)
            except Exception:
                p.kill()
            p.wait(timeout=10)
            log.warning("openclaw exec-policy preset %s timed out after %ss "
                        "(process group killed)", preset,
                        _EXEC_POLICY_APPLY_TIMEOUT_S)
            return False
        if p.returncode != 0:
            log.warning("openclaw exec-policy preset %s failed: %s",
                        preset, (err or "")[-300:])
            return False
        log.info("openclaw exec-policy → %s (native pre-exec gate)", preset)
        return True
    except Exception as e:
        log.warning("openclaw exec-policy preset %s error: %s", preset, e)
        return False


def _exec_scope_gated(scope: dict) -> bool:
    """Whether one ``exec-policy show`` scope stops a non-allowlisted command
    from running unapproved. Reads the *effective* values (host approvals
    intersected with the requested config), per docs/tools/exec-approvals.md:

    * ``security: deny`` blocks all host exec.
    * ``security: allowlist`` with ``ask: off`` runs only allowlisted
      commands; with a prompt it is gated unless an unanswered prompt falls
      back to ``full``.
    * ``security: full`` is gated only when it prompts on every command.
    """
    def _eff(key):
        v = scope.get(key)
        return str((v or {}).get("effective") or "").strip().lower() \
            if isinstance(v, dict) else ""
    security, ask = _eff("security"), _eff("ask")
    fallback = _eff("askFallback") or "deny"  # OpenClaw's documented default
    if security == "deny":
        return True
    if security == "allowlist":
        return ask == "off" or fallback in ("deny", "allowlist")
    if security == "full":
        return ask == "always" and fallback in ("deny", "allowlist")
    return False


def _openclaw_exec_posture() -> Optional[list]:
    """OpenClaw's effective exec posture as ``[(scope_label, gated, detail)]``,
    or None when it can't be read (CLI missing, timeout, unexpected JSON) —
    unknown is never treated as drift."""
    ok, payload, error = _run_openclaw_approval_command(
        ["exec-policy", "show", "--json"])
    if not ok or not isinstance(payload, dict):
        log.debug("openclaw exec-policy show unavailable: %s", error)
        return None
    scopes = (payload.get("effectivePolicy") or {}).get("scopes")
    if not isinstance(scopes, list) or not scopes:
        return None
    out = []
    for sc in scopes:
        if not isinstance(sc, dict):
            continue
        detail = {k: ((sc.get(k) or {}).get("effective")
                      if isinstance(sc.get(k), dict) else None)
                  for k in ("security", "ask", "askFallback")}
        out.append((str(sc.get("scopeLabel") or sc.get("agentId") or "?"),
                    _exec_scope_gated(sc), detail))
    return out or None


def _exec_posture_gated(posture: Optional[list]) -> Optional[bool]:
    """True when every scope is gated, False when any is not, None unknown."""
    if not posture:
        return None
    return all(gated for _label, gated, _detail in posture)


def _note_exec_policy_drift(prev: str, posture: list) -> None:
    """Surface an out-of-band relaxation before we re-assert the gate: a
    warning in the daemon log and an Enterprise audit-log entry."""
    relaxed = [{"scope": label, **detail}
               for label, gated, detail in posture if not gated]
    log.warning("openclaw exec approval was relaxed outside ClawMetry "
                "(%s); re-applying cautious", relaxed)
    try:
        from clawmetry import audit as _audit
        _audit.audit_event(
            "guard.exec_approval_drift", actor="openclaw",
            target="exec-policy", result="reasserting", source="approvals",
            metadata={"relaxed_scopes": relaxed, "previous_state": prev})
    except Exception:
        pass


def sync_openclaw_exec_policy(policies) -> None:
    """Align OpenClaw's native exec-approval posture with the active policies.
    Only touches OpenClaw when the desired posture CHANGES, and only restores
    `yolo` if a prior run was the one that set `cautious` (state file), so a
    hand-configured posture is never clobbered. No-op when openclaw isn't on
    this host.

    Kept as a public one-arg entry point (existing tests/callers); the
    registered gate handler ``_openclaw_gate_handler`` feeds it the
    pre-computed ``want_gate`` from ``sync_runtime_gates``."""
    _openclaw_gate_handler(_policies_want_exec_gate(policies), policies)


def _openclaw_gate_handler(want_gate: bool, policies) -> None:
    """GATE_HANDLERS entry for runtime 'openclaw' — the exec preset flip.

    While a policy wants the gate, OpenClaw's live effective posture is
    re-read every ``_EXEC_POSTURE_CHECK_INTERVAL_S`` and ``cautious`` is
    re-applied (and the drift audited) if something else relaxed it. A
    posture that is already gated is never overwritten, so a hand-set
    deny-all stays deny-all."""
    ocbin, _ = _openclaw_env_and_bin()
    if not ocbin:
        return  # not an OpenClaw box — nothing to gate
    want = "cautious" if want_gate else "yolo"
    try:
        prev = _EXEC_POLICY_STATE.read_text().strip() if _EXEC_POLICY_STATE.exists() else ""
    except Exception:
        prev = ""
    if want == "yolo":
        # Guard the restore: only relax to yolo if WE previously set
        # cautious. (Fresh install with no gate wanted + no prior state, or
        # a posture we found already gated → don't force yolo onto an
        # operator who may have set deny-all by hand.)
        if prev != "cautious":
            return
    now = time.time()
    if now < _EXEC_POLICY_BACKOFF["until"]:
        return  # last apply failed; wait out the backoff before retrying
    if want == "cautious":
        if prev in ("cautious", _EXEC_POLICY_HELD):
            # Gate already in force as far as our state file knows. Check
            # that OpenClaw agrees, at most once per interval.
            if now - _EXEC_POSTURE_CHECK["at"] < _EXEC_POSTURE_CHECK_INTERVAL_S:
                return
            _EXEC_POSTURE_CHECK["at"] = now
            posture = _openclaw_exec_posture()
            if _exec_posture_gated(posture) is not False:
                return  # still gated, or unreadable (never guess drift)
            _note_exec_policy_drift(prev, posture)
        else:
            posture = _openclaw_exec_posture()
            if _exec_posture_gated(posture):
                # Already at least as strict as cautious: record that the
                # gate is wanted and held, but don't relax it to cautious.
                try:
                    _EXEC_POLICY_STATE.parent.mkdir(parents=True, exist_ok=True)
                    _EXEC_POLICY_STATE.write_text(_EXEC_POLICY_HELD)
                except Exception:
                    pass
                _EXEC_POSTURE_CHECK["at"] = now
                return
    if _apply_openclaw_exec_preset(want):
        _EXEC_POLICY_BACKOFF["fails"] = 0
        _EXEC_POLICY_BACKOFF["until"] = 0.0
        _EXEC_POSTURE_CHECK["at"] = now
        try:
            _EXEC_POLICY_STATE.parent.mkdir(parents=True, exist_ok=True)
            _EXEC_POLICY_STATE.write_text(want)
        except Exception:
            pass
    else:
        _EXEC_POLICY_BACKOFF["fails"] += 1
        delay = min(_EXEC_POLICY_BACKOFF_MAX_S,
                    _EXEC_POLICY_BACKOFF_BASE_S
                    * (2 ** (_EXEC_POLICY_BACKOFF["fails"] - 1)))
        _EXEC_POLICY_BACKOFF["until"] = now + delay
        log.warning("openclaw exec-policy apply failed (%d in a row); "
                    "next retry in %ds", _EXEC_POLICY_BACKOFF["fails"], delay)


# ── Generic runtime pre-tool gate sync ──────────────────────────────────────

_default_gates_registered = False


def _register_default_gate_handlers() -> None:
    """Idempotently register the built-in gate handlers.

    * openclaw     → native exec-policy preset flip (exec-only want
                     predicate, preserving the historical behaviour).
    * claude_code  → PreToolUse hook installer (clawmetry/claude_code_gate).

    ``setdefault`` so a plugin (clawmetry-pro) that registered its own
    handler for either runtime earlier keeps winning."""
    global _default_gates_registered
    if _default_gates_registered:
        return
    GATE_HANDLERS.setdefault("openclaw", _openclaw_gate_handler)
    GATE_WANT_PREDICATES.setdefault("openclaw", _policies_want_exec_gate)
    try:
        from clawmetry.claude_code_gate import gate_handler as _cc_gate
        GATE_HANDLERS.setdefault("claude_code", _cc_gate)
    except Exception as e:  # never let a broken module kill the watcher
        log.debug("claude_code gate handler unavailable: %s", e)
    # Cursor + Copilot CLI native pre-tool gates (2026-08-19 matrix-gap
    # sprint) — same install-only-when-policies-want-it lifecycle.
    try:
        from clawmetry.runtime_gates import (
            copilot_gate_handler as _cp_gate,
            cursor_gate_handler as _cu_gate,
        )
        GATE_HANDLERS.setdefault("cursor", _cu_gate)
        GATE_HANDLERS.setdefault("copilot", _cp_gate)
    except Exception as e:
        log.debug("cursor/copilot gate handlers unavailable: %s", e)
    _default_gates_registered = True


_MAX_ORPHAN_AGE_S = 7 * 24 * 3600  # matches the max policy timeout ceiling


def _reconcile_stale_pending() -> int:
    """Expire ``pending`` approval rows orphaned by a daemon restart (#4491).

    ``process_tool_call`` writes a ``pending`` row then blocks in-process on
    a poll loop.  When the daemon restarts those poll threads die; nothing
    previously swept rows whose deadline had already passed.  This function
    runs once at watcher startup so the cloud Approvals inbox drains without
    requiring a human bulk-approve.

    * PreToolUse-hook rows store ``deadline_ms`` and ``on_timeout`` inside
      their ``args`` JSON — both are used directly.
    * Blocking-path rows (``process_tool_call``) store raw tool args without
      a deadline.  Those fall back to ``_MAX_ORPHAN_AGE_S`` (7 days) measured
      from ``created_at`` and are marked ``expired`` because the original
      policy timeout is not recoverable from the stored row.

    Returns the number of rows transitioned.
    """
    swept = 0
    try:
        from clawmetry import local_store as _lsm
        store = _lsm.get_store(read_only=True)
        rows = store._conn.execute(
            "SELECT id, args, created_at FROM approvals WHERE status = 'pending'"
        ).fetchall()
    except Exception as exc:
        log.warning("approvals reconcile: query failed: %s", exc)
        return 0

    if not rows:
        return 0

    from datetime import datetime, timezone
    now_ms = int(time.time() * 1000)

    for row_id, args_raw, created_at in rows:
        try:
            args_dict = (
                json.loads(args_raw)
                if isinstance(args_raw, (str, bytes)) and args_raw
                else {}
            )
        except Exception:
            args_dict = {}

        deadline_ms = args_dict.get("deadline_ms")
        if deadline_ms is not None:
            expired = now_ms > int(deadline_ms)
        else:
            try:
                ca = datetime.fromisoformat(str(created_at).replace("Z", "+00:00"))
                expired = (datetime.now(timezone.utc) - ca).total_seconds() > _MAX_ORPHAN_AGE_S
            except Exception:
                expired = False

        if not expired:
            continue

        ot = (args_dict.get("on_timeout") or "deny").strip().lower()
        if ot in ("allow", "approve", "approved"):
            decision = "approve"
        elif ot in ("deny", "kill", "denied", "block"):
            decision = "deny"
        else:
            decision = "expired"

        try:
            from clawmetry import local_store as _lsm
            n = _lsm.get_store().update_approval_decision(
                row_id, decision, "timeout", "boot-reconciliation"
            )
            if n:
                swept += 1
                log.info(
                    "approvals reconcile: %s expired → %s (on_timeout=%r)",
                    row_id, decision, ot,
                )
        except Exception as exc:
            log.warning("approvals reconcile: failed to expire %s: %s", row_id, exc)

    if swept:
        log.info("approvals reconcile: %d stale pending row(s) swept", swept)
    return swept


def sync_runtime_gates(policies) -> None:
    """Drive every registered runtime pre-tool gate from the active policy
    set. Called once per watcher iteration, right where the openclaw-only
    ``sync_openclaw_exec_policy`` call used to live.

    Per runtime: filter the policies to those scoped to it (explicit
    ``runtime:`` field or unset = all runtimes), compute ``want_gate`` via
    the runtime's want-predicate (default: any require_approval policy),
    and hand both to the handler. Handler exceptions are logged and
    swallowed — one bad gate must not starve the others or the watcher."""
    _register_default_gate_handlers()
    for runtime, fn in list(GATE_HANDLERS.items()):
        scoped = _policies_for_runtime(policies, runtime)
        want_fn = GATE_WANT_PREDICATES.get(runtime, _default_want_gate)
        try:
            want = bool(want_fn(scoped))
        except Exception as e:
            log.warning("gate want-predicate for runtime=%r raised: %s",
                        runtime, e)
            continue
        try:
            fn(want, scoped)
            # A fresh scoped snapshot can preserve a declared protection if
            # the local hook receiver disappears before the first response.
            from clawmetry.gate_policy_cache import capture
            capture(runtime, scoped if want else [])
        except Exception as e:
            log.warning("gate handler for runtime=%r raised: %s", runtime, e)


def watcher_loop(api_key: str, node_id: str,
                 interval_sec: float = 2.0, stop_event: Optional[threading.Event] = None):
    """Long-running loop. Reloads policies on disk every iteration so users
    don't need to restart the daemon to add/remove rules.

    Phase 2 (#1343): the inter-iteration sleep now uses ``_kick_event.wait()``
    instead of ``time.sleep()``. ``interval_sec`` becomes the FALLBACK
    heartbeat — the watcher still wakes on schedule even if nothing kicked
    it (defends against a kick caller bug, and gives policies-on-disk
    reloads their guaranteed cadence). Any caller that ingests a
    ``tool_call`` event can call ``watcher_kick()`` to wake immediately;
    p99 detection latency drops from interval_sec → ~0 ms in the wired
    paths.
    """
    log.info(f"approvals watcher started (kick + {interval_sec}s heartbeat) for node {node_id}")
    try:
        _reconcile_stale_pending()
    except Exception as _re:
        log.warning("approvals reconcile on start failed: %s", _re)
    while True:
        if stop_event and stop_event.is_set():
            log.info("approvals watcher stop signal received")
            return
        try:
            policies = load_policies(api_key=api_key)
            try:
                imported = poll_openclaw_approvals()
                if imported:
                    log.debug("approvals: imported %d native OpenClaw approvals", imported)
            except Exception as _na:
                log.debug("native OpenClaw approval poll skipped: %s", _na)
            # Drive every runtime's native pre-execution gate from the same
            # policy set (the reactive watcher below can't PREVENT a command,
            # only catch it after the fact). openclaw's exec preset flip and
            # claude_code's PreToolUse hook both hang off this seam — see
            # sync_runtime_gates / register_gate_handler.
            try:
                sync_runtime_gates(policies)
            except Exception as _pe:
                log.debug("runtime gate sync skipped: %s", _pe)
            n = watch_iteration(api_key, node_id, policies=policies)
            if n:
                log.debug(f"approvals: scanned {n} new toolCalls")
        except Exception as e:
            log.warning(f"approvals watcher iteration error: {e}")
        # Wait for kick OR fallback heartbeat. Clear before re-checking so
        # we don't process the same kick twice.
        _kick_event.wait(timeout=interval_sec)
        _kick_event.clear()
