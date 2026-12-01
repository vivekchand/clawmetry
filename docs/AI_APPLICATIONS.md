# Connect your AI application

ClawMetry can observe a chatbot, predictive assistant, recommendation service or
custom agent. Your application does not need to use a named agent runtime.
Send OpenTelemetry traces to a ClawMetry receiver that you run. Each request
becomes a trace: open it to see which operations ran, their duration, their
parent-child relationships and any reported errors.

## Choose an integration

| Your application | Connect it with |
|---|---|
| Already instrumented with OpenTelemetry | Its existing OTLP/HTTP exporter |
| Python application | The standard OpenTelemetry Python SDK, or the optional lightweight `clawmetry.trace` helper |
| Java, Spring Boot or JVM application | The standard OpenTelemetry Java SDK or Java agent |
| Another language or a custom framework | That language's OTel SDK, or OTLP/JSON over HTTP |
| A gRPC-only exporter | An OpenTelemetry Collector that exports `otlphttp` to ClawMetry |

Start the receiver:

```sh
pip install 'clawmetry[otel]'
clawmetry
```

In the application's environment:

```sh
export OTEL_SERVICE_NAME=support-assistant
export OTEL_RESOURCE_ATTRIBUTES=clawmetry.application.version=1
export OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:8900
export OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf
export OTEL_METRICS_EXPORTER=none
export OTEL_LOGS_EXPORTER=none
```

The base endpoint gets `/v1/traces` appended by standard HTTP exporters. If you
use `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`, provide the complete URL ending in
`/v1/traces`. The receiver also has a loopback compatibility listener on port
4318 when that port is available. Port 8900 is the explicit dashboard endpoint.

Python and Java binary exporters need the receiver's `otel` extra. OTLP/JSON
works on a base install, but JSON export support varies between SDKs. Do not
set `http/json` on a binary-only exporter. Native gRPC intake is not provided.

## Run the starters

The [custom application examples](../examples/otel/custom-app/README.md) include
Python, Java and dependency-free HTTP versions of a local support classifier.
They execute real application code without a provider key. They demonstrate
telemetry delivery, not model inference or prediction quality.

For the standard Python SDK:

```sh
pip install opentelemetry-sdk opentelemetry-exporter-otlp-proto-http
python examples/otel/custom-app/python_app.py
```

For Java 17+ with Maven:

```sh
mvn -q -f examples/otel/custom-app/java/pom.xml compile exec:java
```

For HTTP with Python's standard library:

```sh
python examples/otel/custom-app/http_app.py
```

Open `http://127.0.0.1:8900`, select the application's service in the runtime
switcher, and open **Tracing**. The starters print their trace ID. The trace
contains `handle request` and its child `predict category`. Each request stays
visible in Traces without a conversation ID. To group requests in Sessions, send
an opaque `gen_ai.conversation.id` or `session.id` as a span or resource attribute.
Use the same value across the conversation's requests.

## Investigate yesterday or last week

Within **Tracing**, choose **Traces** for individual requests or **Sessions** for
explicit conversations. The shared time picker offers **Now**, **Today**,
**Yesterday**, **Last 7 days** and a custom start/end range. Calendar dates follow
the displayed timezone, including daylight-saving changes. The end boundary is
excluded; a request is selected by its start time and its totals include its full
recorded trace.

Open a session to see its requests in the selected period, then open a request's
operation tree. **Open whole conversation** separately requests all retained
requests up to now. Identical conversation IDs in different applications or
connected machines remain separate. Requests without confirmed IDs stay visible
in Traces. Existing redacted attributes are checked in the background on upgrade;
resource-only conversation IDs from older versions cannot be recovered when that
resource evidence was not stored.

Use **Load more** to continue a stable result snapshot. Pages keep the same as-of
point for up to five minutes. Expired pages ask for refresh. A query is limited to
10,000 request summaries; narrower periods are required for complete results above
that limit. The interface labels partial totals and conversation preparation.
Trees show at most 2,000 operations; complete request totals remain separate.
One selected operation's content is loaded on demand, with a 64 KiB limit per
content field and an explicit marker for oversized content.

Hosted connected queries encrypt both their arguments and results with the
machine key. A cached answer has its own as-of label and is distinct from a
saved archive. Without an acknowledged archive or cached answer, the collector
must be online to answer historical queries.

### Save encrypted history for offline viewing

On a connected machine, enable publishing explicitly:

```sh
clawmetry history enable
clawmetry history status
```

The hosted deployment must support encrypted archives. A self-hosted cloud
requires its private archive storage and maintenance service to be configured.
The ordinary local dashboard keeps working without cloud publishing.

Open **Saved history** in the hosted fleet to choose an acknowledged machine
archive. It remains separate from live health and controls, including when a
quiet machine no longer appears in the live fleet. Unlock it with the key that
published it, choose an application, then use Sessions, Traces and the shared
date controls. Current activity uses the connected collector; historical ranges
can use an acknowledged archive. Source and as-of labels distinguish them.

The publisher captures bounded batches, uploads encrypted immutable pages, and
advances coverage only after acknowledgement. Recorded content stays encrypted
along with application names, dates, conversation IDs and indexes. Preparation
and upload lag are visible; an archive does not recover pruned or uncaptured
requests. Archive details keep at most 128 operations with 32 KiB per content
field, plus byte limits and explicit omission markers. Connected detail limits
above are separate.

New uploads use the workspace's current retention cap. Existing admissions keep
their original absolute expiry, including after a plan change. Repeated uploads
and directory renewal do not extend a trace's expiry. The saved view reports
the earliest expiry on its required lookup path; source machines renew directory
paths while online. A key, account or destination change pauses publishing until
explicit setup. A fresh setup never silently changes an archive generation.

```sh
clawmetry history pause
```

Pause stops new publishing and preserves already uploaded pages until their
original expiry or explicit account/source data removal. Normal enable resumes
the acknowledged binding. The explicit `enable --restart` recovery option replaces
the archive and queues removal of its previous uploaded pages; use it only when
that reset is intended. Lost encryption keys cannot be recovered by the cloud.


## Instrument your own work

For an application with no existing telemetry, the optional lightweight helper
needs only the ClawMetry package:

```python
import clawmetry.trace as ct

ct.init(app="my-assistant", endpoint="http://127.0.0.1:8900/v1/traces", application_version="1")

@ct.trace
async def handle_request():
    with ct.span("predict priority"):
        return await predict_priority()

# At program shutdown, after application requests have finished:
# delivered = ct.flush(timeout=5)
```

Nested spans share request context across awaits. Separate asyncio requests
keep separate roots. Raised exceptions propagate unchanged and mark the span
as failed; exception messages are not collected automatically. `tool_call`
records tool identity and error status when you supply `error=`.

`ct.flush(timeout=5)` waits for spans queued at the time of the call and returns
false on timeout or a failed export while waiting. The helper has a bounded
512-span queue, drops new spans when full and does not retry failed sends.
It is best effort. Use the standard SDK and a suitably configured Collector
when you need retries and buffering through outages. A process killed before
its batch is exported can lose pending telemetry.

## What appears in the dashboard

Each observed service appears in the **Your applications** dropdown group.
Select it to open a focused workspace: **Tracing** for its requests and
**Costs** for validated model usage, plus **Agent Inventory** for connected sources. Native-runtime navigation returns
when you switch back. Model calls, tools, tokens and cost appear inside a trace
when the application reports them. Missing usage is shown as not reported.

This first integration does not unlock native runtime setup, filesystem memory,
skills, approvals or process controls. A custom service is observed through its
telemetry; these features need separately supported integration. Conversation
IDs group stored sessions, but generic spans alone do not provide a full chat
transcript. Hosted Tracing shows a bounded recent sync window and labels it.

## What the telemetry tells you

| Sent by your application | Available evidence |
|---|---|
| Generic spans, parent context and status | Trace tree, duration and reported errors |
| Resource `service.name` | Application identity in the runtime switcher |
| `gen_ai.conversation.id` | Grouping into a conversation/session |
| `gen_ai.request.model`, `gen_ai.provider.name` | Model and provider attribution |
| `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens` | Reported token usage |
| Resource `clawmetry.application.version` set to string `1` | Validated model accounting with exact application identities |
| `gen_ai.usage.cost_usd` | Application-reported USD, with no price estimate in Costs |
| `gen_ai.tool.name` | Tool identity |

A predictive model does not need a chat operation or token count. Wrap inference
in an ordinary span. Missing cost metadata is not evidence that inference was
free. Sampling and omitted spans limit what you can infer about total usage.
This integration does not provide model-quality evaluation, a general metric
warehouse or a generic log explorer. Trace access does not imply support for
all project/environment filters in every screen.

## Inspect model usage and reported cost

Use resource `clawmetry.application.version=1` to opt new instrumentation into
validated Costs. With a standard SDK, set `OTEL_RESOURCE_ATTRIBUTES` as above
or add the string attribute to its Resource. The lightweight helper accepts
`application_version="1"`. Existing helper defaults and unversioned emitters
keep their existing identity and session behavior. Opting in creates a separate
application group; earlier traces remain in their earlier group. The versioned
format covers traces. It does not migrate generic log identities.

In **Costs**, choose a period to see model/provider usage, daily totals in UTC,
and individual model calls. Model, provider and conversation filters apply to
the same frozen totals and call pages. **Open request** loads the current trace,
which can include changes made after that accounting snapshot.

Mark a model operation with `gen_ai.operation.name` equal to `chat`,
`generate_content`, `text_completion` or `embeddings`. OpenInference `LLM` spans
are also supported. Root spans, tool calls and predictive classifier spans stay
in Tracing; they do not become extra model calls just because they name a model.
Report real input/output tokens and optional cache usage. Cache and reasoning
tokens are subsets, not extra tokens to add to the total. Costs shows requested
and reported response models and uses the reported response model for grouping
when supplied. That is source evidence, not proof of provider routing.

Costs sums only explicit, valid `gen_ai.usage.cost_usd` or supported USD aliases.
It does not estimate prices or claim to reproduce an invoice. Missing, invalid,
conflicting and explicit zero measurements stay distinct. Sampling and omitted
calls limit coverage. The first view reads at most 10,000 candidate operations
and 8 MiB of accounting metadata; narrow the period when results are partial.
Older traces have no validated accounting and cannot establish zero usage.

Hosted Costs requires the collector to be connected, for every date range.
Arguments and results are encrypted. Saved trace archives do not substitute for
accounting data, and Costs is unavailable in the saved-only workspace.

## Deployment and content

```text
Python / Java / custom app
    -> OTLP/HTTP -> your ClawMetry receiver -> daemon-owned DuckDB -> Tracing
```

Run the receiver on your machine, server or private network. On another machine,
use TLS and a scoped ingest key created on that receiver:

```sh
clawmetry key create --name support-app --scope write:ingest --origin none
export OTEL_EXPORTER_OTLP_ENDPOINT=https://clawmetry.internal
export OTEL_EXPORTER_OTLP_HEADERS='x-clawmetry-key=YOUR_INGEST_KEY'
```

The key can push telemetry; it does not grant trace read access. Keep it in the
server application's secret configuration, never a browser or mobile client.
A browser chatbot should export from its backend. Loopback needs no key.

OTLP payloads are visible to the receiving ClawMetry process. Hosted access uses
the existing daemon sync and client-side decryption path; the hosted dashboard
URL is not a public plaintext OTLP collector. These starters verify the local
path. Hosted visibility must be checked for the deployed version and connected
node before promising cloud parity.

The starters send no message bodies. Set `CLAWMETRY_OTLP_CONTENT=metadata` on
the receiver to withhold content from other emitters. The default redacted
profile can retain content after configured filtering; redaction does not
remove every kind of personal information. See [the ingest contract](INGEST.md).

A trace stream provides observation. Pausing an external chatbot or agent needs
a separate supported control path; it cannot be inferred from incoming spans.
For framework-specific examples, see [bring your own agent](BRING_YOUR_OWN_AGENT.md).

Protocol references: [OTLP](https://opentelemetry.io/docs/specs/otlp/),
[exporter configuration](https://opentelemetry.io/docs/specs/otel/protocol/exporter/),
[Java SDK](https://opentelemetry.io/docs/languages/java/sdk/).
