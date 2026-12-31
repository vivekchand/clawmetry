"""Intent conditions for approval policies.

A policy may gate on the session's current request, not only on the call:
``intent_regex`` fires only when the request matches, ``intent_not_regex``
only when it does not. The request text reaches the matcher through
``match_policy``'s context as ``intent_text`` (the Claude Code hook reads
it from the session transcript; see
``prompt_injection.intent_from_claude_transcript``). The text is used for
one comparison and never stored.

Kept out of approvals.py on purpose: that file is over its size exemption
and may not grow, so the intent logic lives here and approvals.py only
calls in.
"""
from __future__ import annotations

import re
from typing import Optional

_MAX_INTENT_CHARS = 4000


def compile_intent_fields(raw_policy: dict, match: dict) -> Optional[dict]:
    """Compile a raw policy's intent patterns, or None on a bad pattern.

    Returns {"intent_regex": Pattern|None, "intent_not_regex": Pattern|None}.
    Patterns are case-insensitive: they match prose, not commands.
    """
    intent_re_str = match.get("intent_regex") or raw_policy.get("intent_regex")
    intent_not_re_str = match.get("intent_not_regex") or raw_policy.get("intent_not_regex")
    try:
        return {
            "intent_regex": re.compile(intent_re_str, re.IGNORECASE) if intent_re_str else None,
            "intent_not_regex": re.compile(intent_not_re_str, re.IGNORECASE) if intent_not_re_str else None,
        }
    except re.error:
        return None


def intent_text_of(context: Optional[dict]) -> str:
    """The session's current request text from a match context, or ''."""
    if context:
        raw = context.get("intent_text")
        if isinstance(raw, str):
            return raw[:_MAX_INTENT_CHARS]
    return ""


def intent_status(policy: dict, context: Optional[dict]) -> str:
    """What the gate knew about intent for this policy and call.

    ``not_applicable``: the policy carries no intent condition.
    ``known``: request text was available to match against.
    ``unknown``: the policy is intent-gated but no request text was
    available, so the condition was decided blind (REQ-EVD-INT-002).
    Enforcement still fails open; this status exists so the evaluation
    can be recorded as blind instead of passing silently.
    """
    if not policy.get("intent_regex") and not policy.get("intent_not_regex"):
        return "not_applicable"
    return "known" if intent_text_of(context) else "unknown"


def intent_allows(policy: dict, context: Optional[dict]) -> bool:
    """True when the policy's intent conditions pass for this call.

    Absent request text means the intent is unknown: an ``intent_regex``
    policy cannot fire (fail-open, the gate's standing contract), and an
    ``intent_not_regex`` policy treats an unseen request as "constraint
    not stated", so it can fire.
    """
    intent_re = policy.get("intent_regex")
    intent_not_re = policy.get("intent_not_regex")
    if not intent_re and not intent_not_re:
        return True
    intent_text = intent_text_of(context)
    if intent_re and not (intent_text and intent_re.search(intent_text)):
        return False
    if intent_not_re and intent_text and intent_not_re.search(intent_text):
        return False
    return True
