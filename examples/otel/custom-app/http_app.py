"""A real local classifier, exported as OTLP/JSON with Python's standard library.

This is a deterministic application example, not a model-provider integration.
No message content, invented token counts or inference costs are exported.
"""
import argparse
import json
import os
import secrets
import time
import urllib.parse
import urllib.request


def classify(text):
    return "billing" if any(w in text.lower() for w in ("invoice", "payment")) else "general"


def run(endpoint, service, text):
    trace_id, root_id = secrets.token_hex(16), secrets.token_hex(8)
    start = time.time_ns()
    child_start = time.time_ns()
    result = classify(text)
    child_end = time.time_ns()
    spans = [{
        "traceId": trace_id, "spanId": secrets.token_hex(8), "parentSpanId": root_id,
        "name": "predict category", "kind": 1,
        "startTimeUnixNano": str(child_start), "endTimeUnixNano": str(child_end),
        "status": {"code": 1},
    }, {
        "traceId": trace_id, "spanId": root_id, "name": "handle request", "kind": 1,
        "startTimeUnixNano": str(start), "endTimeUnixNano": str(time.time_ns()),
        "status": {"code": 1},
    }]
    body = {"resourceSpans": [{
        "resource": {"attributes": [
            {"key": "service.name", "value": {"stringValue": service}},
            {"key": "clawmetry.application.version", "value": {"stringValue": "1"}}]},
        "scopeSpans": [{"scope": {"name": "custom-app-http"}, "spans": spans}],
    }]}
    headers = {"Content-Type": "application/json"}
    raw_headers = os.environ.get("OTEL_EXPORTER_OTLP_TRACES_HEADERS",
                                 os.environ.get("OTEL_EXPORTER_OTLP_HEADERS", ""))
    for item in raw_headers.split(","):
        key, sep, value = item.partition("=")
        if sep:
            headers[key.strip()] = urllib.parse.unquote(value.strip())
    request = urllib.request.Request(endpoint, data=json.dumps(body).encode(), headers=headers)
    with urllib.request.urlopen(request, timeout=5) as response:
        outcome = json.loads(response.read(65536) or b"{}")
    if int(outcome.get("partialSuccess", {}).get("rejectedSpans", 0)):
        raise RuntimeError("The receiver refused part of this trace. Check its intake status.")
    return {"category": result, "trace_id": trace_id}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--text", default="My invoice payment failed")
    parser.add_argument("--service", default="support-classifier-http")
    parser.add_argument("--endpoint", default=os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")
                        or os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:8900").rstrip("/")
                        + "/v1/traces")
    args = parser.parse_args()
    print(json.dumps(run(args.endpoint, args.service, args.text)))
