# Instant report (IR-1)

## Requirement

Developers who already have Claude Code or Codex logs want to check activity
and likely cost before they set up ClawMetry. The existing usage command
needs a store or daemon. Manual token sums can count copied history twice
or apply the wrong price to long sessions.

## Acceptance criteria

The corresponding tests are in `tests/test_instant_report.py`.

1. `test_report_json` checks local sessions, responses, token categories,
   estimated USD and grouping by runtime, model and UTC day. Count copied
   Claude messages once. Count cached Codex input and reasoning output
   once within their respective totals.
2. `test_window` checks the default 30 days, relative and ISO limits and
   all history. Include undated usage in totals and runtime and model groups only.
3. `test_text` checks the estimate label, top ten models by tokens, last
   seven calendar days in the window and closing line.
4. `test_empty` checks that missing logs give a clear message and exit zero.
5. Scanner tests check malformed input, nested logs and cumulative counters.

## Non-goals and alternatives

No account, network, writes, import into storage, background process or other
runtimes. A store query would exclude first-time users. A provider billing
query would need credentials and network access.

## Risks and rollback

Missing logs, unknown models and skipped damaged records can affect estimates.
The report cannot confirm an invoice. A full scan can take time on large homes.
Remove the command registration to disable it. No data migration is necessary.

## Blueprint

`clawmetry/instant_report.py` streams bounded JSONL lines from Claude projects
and active and archived Codex rollouts. Each contributing file counts as one
session. A Codex token event counts even if usage is absent.
Claude identity requires both message and request IDs. Codex uses
the latest turn usage or the change in cumulative counts within a file.
Track counters before filtering by time. Price each response with
`clawmetry/providers_pricing.py` before aggregation.

`clawmetry/cli_cmds/__init__.py` dispatches the noun to
`clawmetry/cli_cmds/report.py`. It uses shared time and output flags.
JSON includes totals, by_runtime, by_model, by_day and estimate provenance.
Only the text view limits model and day rows. Neither format includes
transcript content or project paths.
