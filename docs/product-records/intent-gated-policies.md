# Intent-gated policies (REQ-GOV-INT-001)

## Requirement

The pre-tool gate decides on the call: the tool, the command, its arguments
and a risk rating of that call. Some constraints exist only in the request
itself, in the user's own words: a code freeze declared in a prompt, a
read-only review, "do not deploy today". A command-only check cannot see
them, so today they are enforced nowhere at the moment of the call, only
visible afterwards in the session record.

A policy author needs a condition that matches the session's current
request: `intent_regex` (the policy fires only when the request matches)
and `intent_not_regex` (the policy fires only when it does not). Matching
is case-insensitive, because the text is prose.

Non-goals: no natural-language understanding beyond the author's pattern,
no inference of intent from the agent's behaviour, no change to any
existing policy's behaviour when the new fields are absent.

## Blueprint

The Claude Code hook client already reads the session transcript beside
the live turn for the untrusted-content context. It now also extracts the
last real user prompt (`prompt_injection.intent_from_claude_transcript`,
bounded tail read, text capped at 4000 chars) and sends it to the local
dashboard in the same POST as the tool call. The receiver
(`routes/hooks.py`) places it in the match context as `intent_text`;
`approvals.match_policy` evaluates the two new conditions against it.
`_compile_policy` compiles both fields with re.IGNORECASE and rejects a
policy whose intent pattern is invalid, like every other pattern field.
The gate policy cache serializes and restores the compiled patterns so
the fallback path keeps the same behaviour.

The request text is used for one comparison and never stored, logged or
synced. When no request text is available, an `intent_regex` policy
cannot fire (the gate's fail-open contract is unchanged) and an
`intent_not_regex` policy treats the request as "constraint not stated".

Risk: a user prompt is untrusted input to a matcher. The patterns are
author-supplied, the text is only ever searched, never executed or
rendered, and the worst case of a miss is today's behaviour.

## Tests

`tests/test_policy_intent.py`: freeze policy fires on a write during a
declared freeze, stays quiet without the freeze wording, without any
intent text, and for reads; case-insensitivity; `intent_not_regex`
semantics including the absent-text case; invalid regex rejected at
compile; nested `match` block accepted; gate cache round-trip; transcript
extractor takes the last real prompt and ignores tool results and meta
rows.
