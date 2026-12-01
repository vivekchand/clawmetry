# Application observability and governance

The operator needs one connected investigation: what happened, what it cost,
whether the result met expectations, and whether someone needs to respond.
Requested on 2026-12-01. This extends custom-application tracing; it does not
claim parity with another vendor from a matching set of navigation labels.

## REQ-APP-OBS-001: Canonical model usage

- Identify the model operation within its receiver/application/request and count
  it once across retries, source mirrors and late corrections.
- Preserve input, output and cache-token semantics, including whether cache reads
  are already included in input. Parent totals and child usage are not added a
  second time. Ambiguous overlapping reports carry unresolved coverage.
- Preserve reported amounts, versioned pricing estimates, explicit zero and
  missing cost separately. A reported amount is not proof of an invoiced bill.
- Late revisions replace the original contribution in the original period.
  Preserve accounting and rate-book versions and reported/derived provenance.
- Model spend, evaluation spend and product subscription usage are distinct.

## REQ-APP-OBS-002: Costs and models

- Application, source node, period and conversation filters apply consistently
  to totals, daily series, model/provider rows and operation drill-downs.
- Show token and cache splits, latency/error coverage, known amounts and unknown
  coverage. Sampling/missing telemetry is not presented as complete spending.
- Every amount declares basis, coverage and as-of revision; totals reconcile to
  the same canonical operations used by request details.
- Queries and active-view refreshes reuse bounded caches; history is not copied
  into each system snapshot and model rows do not launch individual pollers.

## REQ-APP-OBS-003: Evaluate a recorded request

- Offer applicable typed checks from a request, with prerequisites visible.
  Missing, withheld or truncated evidence yields cannot-assess, never a pass.
- Persist an append-only evaluation run with input revision, evaluator/rubric
  version, dataset revision, judge configuration, result, evidence and cost basis.
- Execute asynchronous durable jobs with idempotent admission, bounded retries,
  progress/cancellation and durable token/dollar reservations for model judges.
- Deterministic checks work without enabling a model judge. Judge calls require
  explicit opt-in and stay inside the declared customer-side privacy boundary.
- Cloud use supports encrypted read/command transport; a saved check must actually
  execute and a hosted Run button must never fall through to an empty container.

## REQ-APP-OBS-004: Validate improvement suggestions

- Link a suggestion to observed operation/model evidence and label it as a
  candidate experiment until measured.
- Compare baseline/candidate against the same versioned dataset with declared
  quality metrics, held-out examples, cost/latency/error guardrails and uncertainty.
- Grading a recorded output does not validate a changed model or application.
  Claim improvement only with supported candidate execution/replay evidence.
- Replays isolate tool side effects; applying a change uses a separate supported
  deployment or control integration. Telemetry access grants no change authority.

## REQ-APP-OBS-005: Application alerts

- Persist versioned application/node-scoped rules with thresholds, windows,
  cooldowns and delivery destinations.
- Support tool repetition, failures, spend/usage and evaluation thresholds only
  when the corresponding metric is implemented and its evidence is available.
- A repeated tool name alone is not proof of a stuck loop. Use available arguments,
  outcomes/progress and source deduplication; state reduced confidence if withheld.
- Define event-time/arrival-time behavior and treatment of late updates, backfills
  and retrospective scans. Historical replay must not resend old alerts as new.
- Persist incident identity, evidence, rule version, watermark and notification
  outbox/delivery state across restarts. Retries do not duplicate incidents.
- Reuse canonical tool events, existing detectors and verified delivery channels.
  Receiving spans does not enable pause, stop or pre-tool prevention.

## Delivery order

Application history and explicit conversations are the shared foundation:
[history requirements](application-history.md),
[history blueprint](application-history-blueprint.md),
[active work order](work-orders/WO-APP-HISTORY-001.md).
Then canonical accounting, costs/models and trace evaluations, followed by
validated experiments and scoped alerts. Each implementation work order needs
its own architecture review and release evidence. New navigation is exposed only
when its complete local/hosted path works. Billing strategy and migration records
remain in the private cloud repository.
