# Distinguish usage logs by trace context (#7166)

Operators can lose a billable call when otherwise equal log records have different span or trace IDs. Preserve valid nonzero OTLP context in dashboard.py before live deduplication and DuckDB ingestion. Reuse the trace column and store the span in ledger attributes. Keep the existing identity for context-free logs. JSON hex and protobuf bytes must agree.

## Acceptance

Two equal-time calls differing only by trace or span must total $8.20 for two $4.10 calls after initial export and replay, including across encodings and store restarts. Invalid, zero and absent IDs must not create artificial identities. No new schema or changes to trace or metric ingestion.

## Compatibility and rollback

Older rows lack the very evidence required to determine whether a new context matches. Never rewrite, remove or assign context to a historical row. Favor preserving new calls over silently discarding them. Replaying a pre-upgrade contextual log after upgrade can count it once more. Drain exporter queues before switching versions in either direction. A rollback restores the old deduplication behavior and cannot reconstruct lost calls.
