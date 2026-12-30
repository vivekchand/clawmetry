# Cost and token sources (REQ-OBS-CEA-025)

## Requirement

Operators use Usage and Sessions to check spend. The published rate label can describe both a reported cost and a local calculation.
An operator needs to know which figures the runtime supplied before investigating a difference with a bill.

Show Official for reported figures, including zero. Show Estimated for local prices and allocations.
Show Mixed with counts when both sources contribute. Leave figures without evidence unlabeled.
Keep the financial explanation and all amounts. A reported count does not establish the source of a price.
The cost labels exclude parser health, hosted rendering and changes to rates.
A runtime name or a positive amount cannot establish the source because one runtime can supply both kinds of data.

## Blueprint

Store nullable origins on new events in clawmetry/local_store.py and session metadata in clawmetry/sync.py.
Use clawmetry/cost_origin.py to combine counts from the same rows as each total.
Extend provenance entries in usage, session, fleet and snapshot responses. Use provenance.js for display.
If some contributors lack evidence, record the gap. Suppress a single source label for incomplete totals.
Official means the runtime reported the figure. It does not confirm a charge.

A wrong label can mislead an operator during reconciliation. Test zero, missing history, allocation and mixed totals.
To roll back, remove the labels and stop writing origins. Leave the nullable columns in place.

## Slice C. Parser coverage

### Requirement

Operators need to distinguish quiet agents from unreadable logs. Show the latest scan for each detected runtime, even with zero usage.
Show file counts, drops by reason, status and last success when available. Do not infer reads from stored events.
Expansion and duplicate removal change the totals. Exclude history, source names, paths and record content.
A later idle scan can replace evidence of a failure. Keep the last successful parse time.

### Blueprint

Collect counts before ingestion in the OpenClaw journal and family session scans. Claude Code and Codex use the family scan.
Count returned adapter events. Leave file counts and internal adapter drops absent when the adapter cannot supply them.
Count each OpenClaw file once across pages. Count malformed records as parse errors and withheld records as drops.
Write one DuckDB row per runtime per scan through clawmetry/parser_coverage.py.
Set last_attempt_at on each scan. Advance last_success_at only if the scan parsed at least one file or record and had no read or parse errors.
Keep the previous success after an empty, unchanged or erroneous scan. A withheld record alone does not indicate a parse error.

Derive status on read. A clean parse is healthy. A parse with drops or errors is partial.
Errors without a parse mean failed. Drops alone mean partial. An empty or unchanged scan is idle.
Missing evidence means unknown. Omit the display when no row exists.
Use the model rollup for the local and encrypted runtime summaries. Show parserCoverage in Overview with the existing request.
Test the times, status, privacy and zero usage in tests/test_parser_coverage.py. To roll back, disconnect the recorder and summary fields.
