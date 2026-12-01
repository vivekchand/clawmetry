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
contains `handle request` and its child `predict category`. A session is
created from the trace even when no conversation ID is sent. To group several
requests into a conversation, send `gen_ai.conversation.id` consistently on
its spans.

## Instrument your own work

For an application with no existing telemetry, the optional lightweight helper
needs only the ClawMetry package:

```python
import clawmetry.trace as ct

ct.init(app="my-assistant", endpoint="http://127.0.0.1:8900/v1/traces")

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
**Agent Inventory** for the connected sources. Native-runtime navigation returns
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
| Token usage and a recognized priced model | Estimated model cost where pricing is known |
| `gen_ai.usage.cost_usd` | Application-supplied cost, taking precedence over an estimate |
| `gen_ai.tool.name` | Tool identity |

A predictive model does not need a chat operation or token count. Wrap inference
in an ordinary span. Missing cost metadata is not evidence that inference was
free. Sampling and omitted spans limit what you can infer about total usage.
This integration does not provide model-quality evaluation, a general metric
warehouse or a generic log explorer. Trace access does not imply support for
all project/environment filters in every screen.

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
