# Count sessions awaiting classification

Related to [#7174](https://github.com/vivekchand/clawmetry/issues/7174).

## Problem

A user checking a busy dashboard can see a success that the classifier never
reported. A read can return 1,000 sessions but only try to classify 200 of
them inline. A failed classification can also leave a session without a label.
Counting the remainder as successful inflates the success rate and the number
of finished sessions used to compare periods.

## Requirements

- Count each session row once, even if it contains multiple requests. Preserve
  the existing filters, windows and fields.
- Report missing, blank, malformed and unrecognized outcomes in a separate
  `unclassified` count. Keep them in `total`. Only known terminal outcomes
  contribute to the success rate and finished count. A later label replaces
  the unknown result on the next fresh read.
- Keep the existing zero rate for an empty denominator. Distinguish an empty
  store from an unavailable one using the existing `_source` field.

## Design and limits

Use the shared outcome aggregation function for local summaries, daily
buckets, trends and sync snapshots. Preserve case and whitespace normalization.
Keep the unavailable response compatible. Leave classification, storage,
billing, runtime scope and the 200-row work limit alone. This change covers
the counts behind Overview. Display text, drill-down and provenance are
separate parts of the issue.

Dropping unlabeled rows would hide real sessions. Raising the inline limit
would make a read slower and would still miss classification failures.

## Verification and rollback

Check a mixed window and a window without terminal outcomes. Exercise the
inline limit on a temporary DuckDB store, then classify the remaining row
and read again. Confirm that a multi-request session counts once. Check
the empty and unavailable API responses separately.

Rates and finished counts can fall for the same historical window. The change
only affects reads. Reverting the aggregation and response changes restores
the previous counts without migrating data.
