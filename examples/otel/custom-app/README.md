# A custom application, three ways to connect

Each starter executes a deterministic support-message classifier and exports
`handle request` with a child `predict category`. No model credentials are
needed, and no prompt bodies, token counts or inference costs are invented.

Start ClawMetry in a separate terminal:

```sh
pip install 'clawmetry[otel]'
clawmetry
```

Set these in your application's shell:

```sh
export OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:8900
export OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf
export OTEL_METRICS_EXPORTER=none
export OTEL_LOGS_EXPORTER=none
```

Choose a starter, from the repository root:

| Starter | Command |
|---|---|
| HTTP with Python's standard library | `python examples/otel/custom-app/http_app.py` |
| Standard Python OTel SDK | Install `opentelemetry-sdk opentelemetry-exporter-otlp-proto-http`, then `python examples/otel/custom-app/python_app.py` |
| Standard Java OTel SDK | Java 17+ and Maven: `mvn -q -f examples/otel/custom-app/java/pom.xml compile exec:java` |

Each prints a category and trace ID. Open **Tracing** in the dashboard and select
`support-classifier-http`, `support-classifier-python` or
`support-classifier-java` in the runtime switcher. The service names become
underscore-separated IDs in the query API.

Java pins OpenTelemetry 1.68.0 in `java/pom.xml`. The CI Python recipe uses the
repository's existing hash-pinned OTel environment. These are local integration
examples, not proof of a model-provider call or a hosted deployment.

For an existing application, reuse its OTel provider and add a batch exporter
instead of installing a second global provider. For credentials, Collector
routing, cost metadata and the lightweight Python helper, read
[Connect your AI application](../../../docs/AI_APPLICATIONS.md).
