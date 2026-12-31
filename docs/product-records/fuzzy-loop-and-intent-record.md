# Fuzzy loop detection and the intent record (REQ-EVD-LOOP-001, REQ-EVD-INT-002)

## Requirement

Two honesty gaps in the current detectors, both measured by the
benchmark harness (REQ-EVD-BENCH-001):

1. `stuck_loop` matches calls by an exact hash of their arguments. A
   loop that perturbs its arguments (a fresh timestamp field, a bumped
   attempt counter inside the command, a new request id) produces a new
   hash every time and is never flagged. That perturbed shape is the
   common real loop, and it is the shape of the overnight loop that
   started this product. The harness corpus records both perturbed
   cases as misses.
2. Intent-gated policies (REQ-GOV-INT-001) fail open when the session's
   request text is unavailable: an `intent_regex` policy cannot fire
   and an `intent_not_regex` policy fires as if no constraint was
   stated. The enforcement behaviour is the standing contract and does
   not change. What is missing is the record: an evaluation that could
   not see the intent currently leaves no trace, so afterwards nobody
   can tell the gate was blind for that call.

## Blueprint

Fuzzy loop detection, deterministic, no model:

- `normalize_events` now also computes `args_norm` for each tool call:
  the canonical arguments with volatile values replaced by a `#`
  marker. Volatile means values whose change carries no new intent:
  fields with volatile names (timestamp, retry, attempt, nonce,
  request/trace/session/run ids), Unix epoch values, and UUID, ISO
  timestamp and long hex strings inside text. Ordinary numbers, query
  text, file paths and command text are left alone, so a changing
  search query or a paginated offset stays different work.
- `stuck_loop` gains a third pattern, `similar`, checked after the
  exact and cycle patterns: a tail run of at least K same-tool calls
  whose arguments are equal after normalisation, or whose normalised
  token sets stay at or above a similarity threshold (default 0.8,
  `CLAWMETRY_LOOP_FUZZY_SIMILARITY`), with at least two distinct exact
  argument hashes in the run. The evidence names the pattern, the match
  basis and the minimum similarity, so a reader can see it is a
  similarity judgement, not an exact repeat.

The intent record:

- `policy_intent.intent_status(policy, context)` returns
  `not_applicable`, `known` or `unknown` for one policy and call.
- The pre-tool hook handler (`routes/hooks.py`) computes, for the
  intent-gated policies that apply to the call's tool, whether intent
  was known. When it was not, it writes an audit record
  (`approval.decision`, result `intent_unknown`, naming the policies)
  and stamps `_cm_intent` into any approval row the call parks. The
  enforcement result is unchanged in every case.

Non-goals: no embedding model in this slice (the plan keeps it
optional and later), no fuzzy cycle detection, no change to the
fail-open enforcement contract, no recording of the request text
itself, and no change to `approvals.py` (over its size exemption; the
integration stays in `policy_intent.py` and `routes/hooks.py`). The
offline gate-policy cache path keeps its current behaviour and gains
no record in this slice; that limit is stated here, not hidden.

## Tests

`tests/test_fuzzy_loop_detection.py`: the two perturbed harness cases
fire with pattern `similar`; exact repeats still report `identical`;
changing search queries, varied reads and retries-then-progress stay
quiet; normalisation unit checks (volatile fields collapse, content
numbers do not).

`tests/test_intent_record.py`: `intent_status` for each policy and
context shape; the hook handler writes the `intent_unknown` audit
record and the `_cm_intent` stamp when intent text is absent, and
writes neither when the request text is present.
