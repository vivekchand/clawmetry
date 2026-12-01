# WO-APP-HISTORY-001: Application sessions and historical tracing

Scope: implement the application-history requirements and blueprint as one
investigation workflow. Preserve the completed custom-app SDK/workspace release.

Requirements: [Application history](../application-history.md).
Blueprint: [Application history blueprint](../application-history-blueprint.md).
Existing ingest composition: [OTel SDK and ingest](../../blueprints/otel-sdk-and-ingest.md).

Deliverables: explicit conversation identity/provenance, complete scoped trace
summaries, immutable paginated query snapshots, shared period controls and Sessions/
Traces navigation, sealed query requests/results through the existing relay, and
separately verified durable encrypted archive coverage with lifecycle handling.
Online and offline milestones must retain truthful coverage until both are live.

Exclusions: changing agent behavior, collecting additional message bodies,
evaluation/model-routing engines, alert delivery engines and billing activation.
Those later work orders consume this shared application/trace identity and date
contracts. This is not a claim of full Arize feature parity.

Acceptance: all REQ-HISTORY-* criteria. Verify real recorded older work and a real
multi-request application session; use fixtures only for isolated boundary tests.
Ship through feature PR, complete CI, separate release, inspected wheel, cloud
promotion, actual encrypted hosted results and browser evidence.
