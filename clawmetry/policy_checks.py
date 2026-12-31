"""Policy blast radius and the audited auto-approval tier
(REQ-GOV-PCHK-001).

Two checks that sit beside ``approvals.replay_policy``, answering
the questions replay does not:

- ``blast_radius``: what new access would this candidate policy
  cover, relative to the policies already in force? A static summary
  of the compiled policy's surface (tools, hosts and paths named
  literally in its patterns, destructive verbs, risk floor, intent
  conditions), diffed against the existing set, with named findings.
  It is a summary, not a proof, and the output says so.
- The auto-approval tier: a policy may opt in with
  ``auto_approve: true``. When it matches a call, the tier runs the
  blast radius and a replay over recent history; only when both are
  clean (an empty blast-radius delta against the set in force; a
  narrow, consistent match pattern in practice) is the call
  auto-approved, and the approval
  record written for it states that basis, so "no human was
  involved, and here is why" is itself evidence. Any doubt defers
  to the human path.

Nothing here changes the enforcement semantics of existing
policies: the matcher, the compiler and replay are the engine's
own, the tier only fires for policies that opt in, and the gate's
fail-open behaviour is untouched. The logic lives in this module
rather than ``approvals.py`` because that file is over its size
exemption and may only shrink (the ``policy_intent.py`` pattern).
"""
from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from typing import Any, Optional

from clawmetry.approvals import (
    _compile_policy, _extract_command, action_label, match_policy,
    replay_policy,
)
from clawmetry.tool_risk import _canonical_tool

# The tier's replay conditions. Deliberately conservative: the tier
# exists to absorb a narrow, well-understood class of calls, and
# every condition that cannot be verified defers to a human.
AUTO_MAX_MATCH_RATE = 0.10

_DESTRUCTIVE_VERBS = (
    "rm", "sudo", "chmod", "chown", "mkfs", "dd", "shutdown",
    "reboot", "kill", "curl", "wget", "ssh", "scp",
)
_URL_RE = re.compile(r"https?://([A-Za-z0-9.\-]+)(?::\d+)?")
_VERB_HOST_RE = re.compile(
    r"\b(?:curl|wget|ssh|scp|rsync|nc|ping)\s+(?:-\S+\s+)*"
    r"([A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+)")
_PATH_RE = re.compile(r"(?<![\w/])(/(?:[A-Za-z0-9._\-]+/)+[A-Za-z0-9._\-]*)")
_CATCH_ALL_PATTERNS = {"", ".*", ".+", "^.*$", "^.*", ".*$"}


def policy_fingerprint(policy: dict) -> str:
    """A stable short fingerprint of a raw policy dict.

    The basis record names the policy by name and by this
    fingerprint, so a later reader can tell exactly which text of
    the rule auto-approved a call, even after the rule is edited.
    """
    try:
        blob = json.dumps(policy, sort_keys=True, default=str)
    except (TypeError, ValueError):
        blob = str(policy)
    return "sha256:" + hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def _pattern_strings(policy: dict) -> list:
    """The raw grant-pattern strings of a policy, both shapes."""
    match = policy.get("match") or {}
    out = []
    for source in (match, policy):
        for key in ("command_regex", "args_regex"):
            value = source.get(key)
            if isinstance(value, str) and value:
                out.append(value)
    if policy.get("pattern_type") == "command_regex":
        value = policy.get("pattern")
        if isinstance(value, str) and value:
            out.append(value)
    return out


def _surface(policy: dict, compiled: dict) -> dict:
    """The grant surface of one compiled policy.

    Hosts and paths are extracted from the literal text of the
    patterns: a heuristic summary, labelled as such in the output,
    not a proof about what a regex can match.
    """
    patterns = _pattern_strings(policy)
    hosts: set = set()
    paths: set = set()
    verbs: set = set()
    for pattern in patterns:
        for host in _URL_RE.findall(pattern):
            hosts.add(host.lower())
        for host in _VERB_HOST_RE.findall(pattern):
            hosts.add(host.lower())
        without_urls = _URL_RE.sub(" ", pattern)
        for path in _PATH_RE.findall(without_urls):
            paths.add(path)
        for verb in _DESTRUCTIVE_VERBS:
            if re.search(r"\b" + verb + r"\b", pattern):
                verbs.add(verb)
    tool = compiled.get("tool") or ""
    has_intent = bool(compiled.get("intent_regex")
                      or compiled.get("intent_not_regex"))
    # The compiler flags matches_everything only for gating policies;
    # for an allow rule the same absence of any narrowing condition
    # is the most dangerous shape there is, so the surface reports
    # it the same way.
    narrows = bool(tool or patterns or compiled.get("min_risk") or has_intent)
    return {
        "tool": _canonical_tool(tool) if tool else "",
        "all_tools": not tool,
        "hosts": sorted(hosts),
        "paths": sorted(paths),
        "destructive_verbs": sorted(verbs),
        "min_risk": compiled.get("min_risk"),
        "has_intent_condition": has_intent,
        "matches_everything": bool(compiled.get("matches_everything"))
        or not narrows
        or any(p.strip() in _CATCH_ALL_PATTERNS for p in patterns),
        "extraction": "literal patterns in the policy text (heuristic)",
    }


def _union_surface(surfaces: list) -> dict:
    out = {"all_tools": False, "tools": set(), "hosts": set(),
           "paths": set(), "destructive_verbs": set()}
    for surface in surfaces:
        out["all_tools"] = out["all_tools"] or surface["all_tools"]
        if surface["tool"]:
            out["tools"].add(surface["tool"])
        out["hosts"].update(surface["hosts"])
        out["paths"].update(surface["paths"])
        out["destructive_verbs"].update(surface["destructive_verbs"])
    return out


def blast_radius(candidate: dict, existing: list) -> dict:
    """Static blast radius of a candidate policy against the set in
    force.

    The diff is against existing policies with the same action: for
    an allow rule, what it would newly allow; for a gating rule,
    what it would newly pause. Returns ``{ok, policy, policy_id,
    action, direction, surface, new_surface, findings, clean}`` or
    ``{ok: False, error}`` on a bad policy, in ``replay_policy``'s
    shape.
    """
    compiled = _compile_policy(candidate)
    if compiled is None:
        return {"ok": False, "error": "invalid policy (bad regex or shape)"}
    action = compiled.get("action") or "require_approval"
    surface = _surface(candidate, compiled)
    peers = []
    for raw in existing or []:
        if not isinstance(raw, dict) or raw is candidate:
            continue
        other = _compile_policy(raw)
        if other is None or (other.get("action") or "require_approval") != action:
            continue
        peers.append(_surface(raw, other))
    union = _union_surface(peers)

    new_tools: list = []
    if surface["all_tools"] and not union["all_tools"]:
        new_tools = ["*"]
    elif surface["tool"] and not union["all_tools"] \
            and surface["tool"] not in union["tools"]:
        new_tools = [surface["tool"]]
    new_hosts = [h for h in surface["hosts"] if h not in union["hosts"]]
    new_paths = [p for p in surface["paths"] if p not in union["paths"]]
    new_verbs = [v for v in surface["destructive_verbs"]
                 if v not in union["destructive_verbs"]]

    allows = action == "approve"
    findings: list = []

    def add(kind, severity, detail):
        findings.append({"kind": kind, "severity": severity,
                         "detail": detail})

    if new_tools:
        add("new_tools", "high" if allows else "medium",
            f"covers tool scope {', '.join(new_tools)} that no existing "
            f"{action} policy covers")
    if new_hosts:
        add("new_hosts", "high" if allows else "medium",
            f"names host(s) {', '.join(new_hosts)} that no existing "
            f"{action} policy names")
    if new_paths:
        add("new_paths", "medium" if allows else "low",
            f"names path(s) {', '.join(new_paths)} that no existing "
            f"{action} policy names")
    if new_verbs:
        if allows:
            add("new_destructive_verbs", "high",
                f"pattern names destructive verb(s) "
                f"{', '.join(new_verbs)} that no existing allow policy "
                f"names")
        else:
            add("covers_destructive_verbs", "info",
                f"pattern names destructive verb(s) "
                f"{', '.join(new_verbs)}; pausing those is the usual "
                f"intent of a gating rule")
    if surface["matches_everything"]:
        add("catch_all", "high" if allows else "medium",
            "the policy has no tool, pattern or risk condition that "
            "narrows it: it matches every tool call")
    if allows and not surface["min_risk"] \
            and not surface["has_intent_condition"]:
        add("no_risk_floor", "medium",
            "an allow rule with no risk floor and no intent condition: "
            "it allows on tool and pattern match alone")

    return {
        "ok": True,
        "policy": compiled["name"],
        "policy_id": policy_fingerprint(candidate),
        "action": action,
        "direction": "allows" if allows else "pauses",
        "surface": surface,
        "new_surface": {"tools": new_tools, "hosts": new_hosts,
                        "paths": new_paths,
                        "destructive_verbs": new_verbs},
        "findings": findings,
        "clean": not any(f["severity"] == "high" for f in findings),
    }


# ── the audited auto-approval tier ──────────────────────────────────────────

def auto_approval_basis(policy: dict, existing: list,
                        history_rows: list) -> dict:
    """The checks behind one auto-approval decision, as evidence.

    Clean requires all of: the blast-radius delta against the set
    in force is empty; replay ran over at least one historical tool
    call; the policy matched at least once and at most
    ``AUTO_MAX_MATCH_RATE`` of scanned calls; and every match is
    one canonical tool. Each failed condition is
    returned as a named reason, because the record of a decision
    that deferred to a human should say why as plainly as the
    record of one that did not.
    """
    blast = blast_radius(policy, existing)
    replay = replay_policy(policy, history_rows or [])
    reasons: list = []
    if not blast.get("ok"):
        reasons.append("the policy does not compile")
    else:
        # The tier's blast rule is stricter than the standalone
        # check's severity flag, on the OpenShell pattern: auto
        # approval only when the delta is empty. Any surface this
        # policy covers that no policy already in force covers, and
        # any catch-all shape, defers to a human.
        new_surface = blast.get("new_surface") or {}
        widened = [f"{kind}: {', '.join(values)}"
                   for kind, values in new_surface.items() if values]
        if widened:
            reasons.append("the policy covers surface no policy in "
                           "force covers (" + "; ".join(widened) + ")")
        if blast["surface"].get("matches_everything"):
            reasons.append("the policy matches every tool call")
    scanned = replay.get("scanned_tool_calls", 0) if replay.get("ok") else 0
    matches = replay.get("matches", 0) if replay.get("ok") else 0
    match_rate = (matches / scanned) if scanned else None
    if not replay.get("ok"):
        reasons.append("replay failed: " + str(replay.get("error")))
    else:
        if scanned < 1:
            reasons.append("no historical tool calls to replay against")
        if matches < 1:
            reasons.append("the policy has never matched a recorded call")
        if match_rate is not None and match_rate > AUTO_MAX_MATCH_RATE:
            reasons.append(
                f"the policy matches {match_rate:.0%} of recorded calls, "
                f"over the tier's {AUTO_MAX_MATCH_RATE:.0%} ceiling")
        if matches >= 1 and len(replay.get("by_tool") or {}) != 1:
            reasons.append("historical matches span more than one tool")
    return {
        "policy": blast.get("policy"),
        "policy_id": policy_fingerprint(policy),
        "blast_radius": blast,
        "replay": {"ok": replay.get("ok", False),
                   "scanned_tool_calls": scanned,
                   "matches": matches,
                   "match_rate": match_rate,
                   "by_tool": replay.get("by_tool") or {}},
        "checks_clean": not reasons,
        "reasons": reasons,
    }


_EMPTY_OWNER_HASH = hashlib.sha256(b"").hexdigest()


def build_auto_approval_record(policy: dict, basis: dict, *,
                               tool_name: str, args: dict,
                               session_id: str = "", owner_hash: str = "",
                               approval_id: Optional[str] = None) -> dict:
    """The approval record for an auto-approved call.

    Exactly the shape the existing auto-approve paths write through
    ``local_store.ingest_approval``, with the basis stamped into the
    args under the namespaced ``_cm_auto`` key (the ``_cm_risk`` /
    ``_cm_ctx`` pattern) and a ``decision_reason`` that states the
    basis in words. The caller supplies ``owner_hash`` precomputed
    (the gate paths already derive it from the node's key): this
    module never handles the raw key.
    """
    cmd_preview = _extract_command(tool_name, args)[:140]
    replay = basis["replay"]
    rate = replay.get("match_rate")
    rate_text = f"{rate:.0%}" if rate is not None else "n/a"
    reason = (
        f"auto-approved by policy '{basis['policy']}': blast radius "
        f"clean (no new tools, hosts, paths or destructive verbs), "
        f"replay over {replay['scanned_tool_calls']} recorded tool "
        f"calls matched {replay['matches']} ({rate_text}, one tool)")
    args_out = dict(args) if isinstance(args, dict) else {"value": args}
    args_out["_cm_auto"] = {
        "auto": True,
        "policy": basis["policy"],
        "policy_id": basis["policy_id"],
        "blast_radius": {
            "clean": basis["blast_radius"].get("clean"),
            "findings": basis["blast_radius"].get("findings"),
            "new_surface": basis["blast_radius"].get("new_surface"),
        },
        "replay": replay,
    }
    return {
        "id": approval_id or uuid.uuid4().hex,
        "owner_hash": owner_hash or _EMPTY_OWNER_HASH,
        "requestor_session_id": session_id,
        "action": action_label(tool_name, cmd_preview),
        "args": args_out,
        "status": "auto_approved",
        "decision_reason": reason,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


def record_auto_approval(record: dict, store: Any = None) -> bool:
    """Persist an auto-approval record, best-effort like the
    existing auto-approve paths: a failed write is reported as
    False, never raised into the gate."""
    try:
        if store is None:
            from clawmetry import local_store as _lsm
            store = _lsm.get_store()
        store.ingest_approval(record)
        return True
    except Exception:
        return False


def evaluate_auto_approval(policies: list, tool_name: str, args: dict,
                           history_rows: list, *,
                           context: Optional[dict] = None,
                           runtime: str = "", cwd: str = "",
                           session_id: str = "",
                           owner_hash: str = "") -> Optional[dict]:
    """Decide whether one call may be auto-approved under the tier.

    Considers only policies that opt in (``auto_approve: true``)
    and gate (``require_approval``); the first that matches the call
    (the engine's own matcher) is evaluated. Returns None when no
    opted-in policy matches, else ``{auto_approved, policy, basis,
    record}`` where ``record`` is present only when the checks are
    clean. A matched policy whose checks fail returns
    ``auto_approved: False`` with the reasons, so the caller parks
    the call for a human and can show why the tier did not fire.
    """
    for raw in policies or []:
        if not isinstance(raw, dict) or not raw.get("auto_approve"):
            continue
        compiled = _compile_policy(raw)
        if compiled is None:
            continue
        if (compiled.get("action") or "require_approval") != "require_approval":
            continue
        if match_policy([compiled], tool_name, args, context,
                        runtime=runtime, cwd=cwd) is None:
            continue
        others = [p for p in policies if p is not raw]
        basis = auto_approval_basis(raw, others, history_rows)
        record = None
        if basis["checks_clean"]:
            record = build_auto_approval_record(
                raw, basis, tool_name=tool_name, args=args,
                session_id=session_id, owner_hash=owner_hash)
        return {"auto_approved": basis["checks_clean"],
                "policy": basis["policy"], "basis": basis,
                "record": record}
    return None
