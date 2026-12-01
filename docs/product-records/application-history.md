# Application sessions and trace history

## Overview

Application builders need to investigate a request from yesterday or last week,
not only the few traces in a recent system snapshot. The founder requested dated
history and a session/trace investigation flow comparable to Arize on 2026-12-01.
A session groups related requests; each request trace contains its operation spans.
This extends the existing custom application workspace without changing native
agent behavior or enabling any additional message capture. Existing intake may retain redacted
content when an application explicitly supplies it.

## Terminology

- Application scope: the selected application identity and source node, with no
  alias expansion for custom service names.
- Session: an explicit nonempty conversation identifier, scoped to an application.
  A generated request identifier is not evidence of a multi-request conversation.
  Provenance shall distinguish explicitly supplied IDs from generated fallbacks.
- Trace: one instrumented request, identified independently of its session.
- Span: one recorded operation inside a trace.
- Coverage: what remains stored or archived, when it was updated, and what is missing.

## Requirements

### REQ-HISTORY-001: Dated investigations

As an application operator, I want to select a period so I can investigate older
requests and current activity without entering trace identifiers.

- AC-HISTORY-001.1: When a period is selected, the system shall offer Now, Today,
  Yesterday, Last 7 days and an explicit custom start/end range.
- AC-HISTORY-001.2: When calendar dates are selected, the system shall show the
  timezone and convert boundaries to UTC half-open intervals. Yesterday shall
  respect local calendar boundaries, including daylight-saving transitions.
- AC-HISTORY-001.3: When a trace starts within the requested interval, its displayed
  totals shall include the complete scoped trace rather than only spans that
  happen to begin inside the interval.
- AC-HISTORY-001.4: When a result exceeds one page, the system shall expose a stable
  cursor and a visible way to continue. Equal timestamps shall not skip rows.
  Cursors shall be bound to node, application, date range, filters and protocol
  version. The query shall declare its as-of time and consistency contract;
  concurrent new traces shall not reshuffle continued pages. Late updates shall
  not silently change a completed page snapshot. Expired cursors shall ask for
  refresh rather than silently restarting at the first page.
- AC-HISTORY-001.5: When results are stale or unavailable, the system shall describe
  their source and coverage rather than presenting an empty healthy result.

### REQ-HISTORY-002: Conversations and requests

As a chatbot or agent application builder, I want related requests grouped so I
can follow how an interaction unfolded.

- AC-HISTORY-002.1: When an explicit conversation ID is recorded, the system shall
  group its requests by receiver, application and conversation identity and order
  them by time. It shall not trust legacy rows grouped by bare session ID.
- AC-HISTORY-002.6: When a period is selected, sessions shall be included when they
  contain a matching request. List totals shall be labeled as period totals;
  opening the whole conversation shall be an explicit, separately labeled action.
- AC-HISTORY-002.2: When IDs match in different applications or nodes, their sessions
  shall remain separate unless an explicit future federation contract joins them.
- AC-HISTORY-002.3: When a session opens, the system shall show its constituent
  requests and allow opening each trace's existing tree, timing and span details.
- AC-HISTORY-002.4: When message bodies or usage are absent, the system shall show
  their absence without inventing conversations, costs, token counts or outputs.
- AC-HISTORY-002.5: When no conversation ID is supplied, traces shall remain visible
  and the Sessions view shall explain how to attach an ID using standard attributes.

### REQ-HISTORY-003: Retrieval and privacy

As a hosted viewer, I want historical results without exposing telemetry contents
to the cloud server.

- AC-HISTORY-003.1: When a connected node is queried, the system shall reuse the
  authenticated, ownership-bound query transport with bounded results. New history
  arguments and results shall both be encrypted: application names, conversation
  IDs, search text and cursor contents shall not enter cloud logs, queues or
  cache keys in plaintext. Visible routing metadata is limited to account/node,
  protocol version, opaque request fingerprint, payload size and lifecycle times.
  The daemon shall validate decrypted arguments and the browser shall verify
  response binding to the requested application, period and query identity.
- AC-HISTORY-003.2: When a node is offline, the system shall distinguish unavailable
  local history from durable uploaded archive coverage and cached query results.
- AC-HISTORY-003.3: When durable history is enabled, uploaded content and indexes
  shall remain encrypted, with server-side ownership checks and browser decryption.
- AC-HISTORY-003.4: When retries, late span updates or restarts occur, archive writes
  shall be idempotent and coverage shall not advance before durable acknowledgement.
- AC-HISTORY-003.5: When data has expired, was never captured/uploaded, or its key is
  unavailable, the system shall explain that limitation without promising recovery.
- AC-HISTORY-003.6: When retention expires or an account is deleted, archived data
  shall follow the declared retention/deletion contract. New admissions use the
  current cap; saved absolute expiries remain authoritative for existing
  admissions. Explicit deletion overrides those cohorts. Offline availability
  shall report the earliest required manifest-chain expiry, independently of
  longer-lived child objects.

### REQ-HISTORY-004: Efficient and reviewable delivery

As an operator, I want investigations to stay responsive and inexpensive.

- AC-HISTORY-004.1: When history is queried, the system shall use bounded queries,
  shared cache/deduplication and active-view polling. It shall not enlarge every
  system snapshot with arbitrary historical traces.
- AC-HISTORY-004.2: When ingest updates a trace, index maintenance shall run on the
  daemon-owned writer and preserve late updates without double-counting.
- AC-HISTORY-004.3: When the feature is delivered, validation shall cover actual
  old recorded work and a real multi-request application session. Backdated demo
  records shall not be represented as production evidence.
- AC-HISTORY-004.4: When any milestone ships, its UI and docs shall state its actual
  online/offline and retention guarantees. Full Arize feature parity shall not be
  claimed from date controls or conversation grouping alone.

## References and delivery boundary

The reference interaction model is documented by Arize at
https://arize.com/docs/ax/observe and
https://arize.com/docs/ax/observe/tracing/sessions-and-users.
This requirement does not add evaluations, prompt playgrounds, annotation queues
or a proprietary instrumentation protocol. Billing migration remains independent.
Online historical retrieval and durable offline retention are distinct milestones;
the latter is required before claiming that history remains available without the
source machine. The existing cache's one-hour default is not an archive.
