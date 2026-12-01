"""The same local application with the standard OpenTelemetry Python SDK."""
import json
import os

from http_app import classify
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor


def main():
    provider = TracerProvider(resource=Resource.create({
        "service.name": os.environ.get("OTEL_SERVICE_NAME", "support-classifier-python"),
        "clawmetry.application.version": "1",
    }))
    # The HTTP exporter honors OTEL_EXPORTER_OTLP_* endpoints and headers.
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    tracer = provider.get_tracer("custom-app-python")
    try:
        with tracer.start_as_current_span("handle request") as root:
            with tracer.start_as_current_span("predict category"):
                category = classify("My invoice payment failed")
            trace_id = trace.format_trace_id(root.get_span_context().trace_id)
        print(json.dumps({"category": category, "trace_id": trace_id}))
    finally:
        provider.shutdown()


if __name__ == "__main__":
    main()
