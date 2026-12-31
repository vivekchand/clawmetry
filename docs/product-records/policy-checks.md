# Policy blast radius and the audited auto-approval tier (REQ-GOV-PCHK-001)

## Requirement

ClawMetry's policy engine has one pre-enable check nobody else
ships: `replay_policy`, which answers "what would this candidate
policy have paused" over recorded history. It does not answer the
other question an operator asks before enabling a rule, the one
NVIDIA OpenShell's Policy Prover answers statically: "what new
access does this grant". And when a call is auto-approved today
(an always-allow rule, a remembered session choice), the approval
record says which rule matched and nothing about why trusting it
was safe, because no checks ran.

This build adds both, beside `replay_policy`, without changing the
enforcement semantics of any existing policy:

1. A static blast-radius check for a candidate policy: the tools,
   hosts and paths it would newly cover relative to the policies
   already in force, the risk features it carries (a catch-all
   pattern, a destructive verb in an allow rule, no risk floor, no
   intent condition), each as a named finding with a severity.
2. An audited auto-approval tier. A policy may opt in with
   `auto_approve: true`. When such a policy matches a call, the
   tier runs both checks: the blast radius delta must be empty
   (the policy covers no tool, host, path or verb that no policy
   already in force covers, the OpenShell prover-delta rule) and
   the replay over recent history must show a narrow, consistent
   match pattern. Only then is the call auto-approved, and the approval
   record written for it states the basis: the policy and its
   fingerprint, the blast-radius result and the replay result, so
   "no human was involved, and here is why" is itself evidence.
   Any doubt defers to the human path, unchanged.

Non-goals: no change to `match_policy`, `replay_policy` or the
gate's fail-open behaviour; no auto-approval for any policy that
does not opt in; no formal verification (the blast radius is a
static summary of the compiled policy's surface, and says so). The
live gate wiring is deliberately not in this change: the decision
path lives in `clawmetry/approvals.py`, which is over its file-size
exemption and may only shrink, so the tier lands as the checked
decision function plus the record writer that gate callers adopt,
the same shape `policy_intent.py` landed in before its hook
integration.

## Blueprint

`clawmetry/policy_checks.py`, stdlib plus `clawmetry.approvals`
(the compiler, the matcher and replay) and `clawmetry.tool_risk`
(canonical tool names).

- `blast_radius(candidate, existing)`: compiles the candidate with
  the engine's own compiler, extracts its grant surface (tool scope,
  hosts and paths named literally in its patterns, destructive
  verbs, risk floor, intent conditions, the compiler's
  matches-everything flag), and diffs it against the surface of the
  existing policies with the same action. Findings name what is new
  and how much it matters; `clean` means no high-severity finding.
  Host and path extraction is literal-pattern heuristics and is
  labelled as such in the output.
- `auto_approval_basis(policy, existing, history_rows)`: the blast
  radius plus `replay_policy` over the supplied history, reduced to
  the tier's stated conditions (blast radius clean; replay ran over
  at least one tool call; the policy matched at least once and at
  most a tenth of scanned calls; every match is one canonical
  tool). Every failed condition is returned as a named reason.
- `evaluate_auto_approval(policies, tool_name, args, history_rows,
  ...)`: finds the first opted-in `require_approval` policy that
  matches the call (the engine's own matcher, context included),
  evaluates the basis, and returns the verdict. When the checks are
  clean it also returns the approval record.
- `build_auto_approval_record(...)` / `record_auto_approval(...)`:
  the record in exactly the shape the existing auto-approve paths
  write through `local_store.ingest_approval` (status
  `auto_approved`, actor policy), with the basis stamped into the
  args under the namespaced `_cm_auto` key (the `_cm_risk` /
  `_cm_ctx` pattern) and a `decision_reason` that states the basis
  in words: policy, blast-radius result, replay result.

## Tests

`tests/test_policy_checks.py`: blast radius for a narrow allow rule
already covered by the set (clean, no new surface), an allow rule
naming a new host (high finding, host named), a catch-all allow
(high finding), a gating candidate (direction reported as pauses),
and a new destructive verb in an allow pattern; the tier's basis
for a narrow opted-in policy over history rows it matched rarely
and consistently (clean), for the same policy with a dirty blast
radius (not clean, reason named), with no history (not clean), and
with a broad match pattern (not clean); evaluation end to end,
including that a non-opted-in policy never auto-approves; and the
record written into a real local store and read back with its basis
intact.
