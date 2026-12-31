# Approvals & tool-risk policies

ClawMetry can gate risky tool calls behind a manual sign-off, from the
dashboard or from your phone. Approvals and policies are a Pro feature
(see [ENTITLEMENTS.md](ENTITLEMENTS.md)).

![Approvals tab](https://raw.githubusercontent.com/vivekchand/clawmetry/main/screenshots/approvals.png)

**Pre-execution blocking for Claude Code** — one command installs a
PreToolUse hook that pauses matching tool calls *before* they run and waits
for your decision (one tap from your phone with
[cloud push notifications](https://app.clawmetry.com/push) enabled):

```bash
clawmetry hooks install     # writes ~/.claude/settings.json (idempotent)
clawmetry hooks status      # what's wired + how many policies are active
clawmetry hooks uninstall   # removes only ClawMetry's entries
```

A deny blocks just that one tool call — the agent keeps its session and can
try another approach. Approving on your phone skips Claude Code's own
permission prompt (you already answered). Unmatched tools cost ~40ms and
fall through to Claude Code's normal permission flow. You also get a phone
push when Claude Code itself is waiting on you (`permission_prompt` /
`idle_prompt` notifications).

**Risk-based policies** — ClawMetry scores every tool call
`low / medium / high / critical` from what the call actually touches
(recursive deletes, force pushes, sudo, credential files, reverse shells,
cloud metadata endpoints, and more), across every supported runtime. One
rule gates all of it:

```yaml
# ~/.clawmetry/policies.yml
- name: 'Require approval for high-risk actions'
  min_risk: 'high'          # low | medium | high | critical
  action: 'require_approval'
  timeout: 604800
  on_timeout: 'deny'
```

`min_risk` composes with `tool` / `match.command_regex` and works in the
policy replay eval, the reactive watcher, and the Claude Code pre-execution
hook alike. Pending approvals and the audit feed show the risk level with
the reasons. When you approve, you can also **Approve for session** (skip
the prompt for this exact command for the rest of that session) or
**Always allow** (writes a visible `action: approve` rule you can revoke
in the Approvals tab).

**Intent-gated policies**: the conditions above all look at the call: the
tool, the command, its arguments, its risk. Some constraints live only in
the request itself, in the user's own words: a code freeze, a read-only
review, "do not deploy today". `intent_regex` and `intent_not_regex` let a
policy match on that request text (case-insensitive), which the Claude Code
hook reads from the session transcript and passes to the local gate for
this one comparison; the text is never stored.

```yaml
# ~/.clawmetry/policies.yml
- name: 'Code freeze: pause writes'
  tool: 'exec'
  match:
    command_regex: 'git (commit|push)|sed -i|tee |>>? '
    intent_regex: 'code freeze|do not (modify|edit|change)|read.only'
  action: 'require_approval'
  timeout: 604800
  on_timeout: 'deny'
```

With this rule, a write during a declared freeze pauses for a human, while
the same command in an ordinary session runs untouched. Intent is only
known when the hook can read the current request: when no request text is
available, an `intent_regex` policy cannot fire (the gate stays fail-open),
and an `intent_not_regex` policy treats an unseen request as "constraint
not stated".

