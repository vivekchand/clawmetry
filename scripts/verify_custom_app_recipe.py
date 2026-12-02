#!/usr/bin/env python3
"""Run custom application recipes against a live receiver and read their traces.

Uses the agent's own Python environment and, optionally, Java/Maven. This checks
real classifier executions and transport, not model-provider inference.
"""
import argparse
import json
import os
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from clawmetry.custom_operations import application_key

# `urlopen` opens whatever scheme has a handler registered -- file:, ftp:,
# data: -- and it serves a file: URL even when the Request carries a body. The
# receiver `--url` names is operator input, so a mistyped or hostile base would
# turn this verifier's reads into local file reads and then assert on, and
# print, whatever came back. Same guard, same spelling, as the four sibling
# scripts pinned by tests/test_scripts_url_scheme_guard.py.
_ALLOWED_URL_SCHEMES = ("http", "https")


def _require_web_url(url):
    """Return ``url`` unchanged, or raise when it is not http(s)."""
    scheme = urllib.parse.urlsplit(url).scheme.lower()
    if scheme not in _ALLOWED_URL_SCHEMES:
        raise ValueError(
            "refusing to open {0!r}: expected an http(s) URL, got scheme {1!r}".format(
                url, scheme or "(none)"
            )
        )
    return url


def verify(url, token, python, java=False):
    # Screened once, here, rather than only at the fetch: `url` is also handed
    # to each recipe subprocess as its OTLP endpoint, so the scheme has to be
    # refused before anything is spawned, not just before `get()` runs.
    _require_web_url(url)
    env = os.environ.copy()
    env.update({"OTEL_EXPORTER_OTLP_ENDPOINT": url,
                "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": url.rstrip("/") + "/v1/traces",
                "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
                "OTEL_EXPORTER_OTLP_TRACES_PROTOCOL": "http/protobuf",
                "OTEL_METRICS_EXPORTER": "none", "OTEL_LOGS_EXPORTER": "none",
                "OTEL_TRACES_EXPORTER": "otlp"})
    # This verifier uses a loopback receiver; no ingest credential is needed.
    for key in ("OTEL_EXPORTER_OTLP_HEADERS", "OTEL_EXPORTER_OTLP_TRACES_HEADERS", "OTEL_SERVICE_NAME"):
        env.pop(key, None)
    examples = ROOT / "examples/otel/custom-app"
    commands = [
        ("http", "support-classifier-http", [sys.executable, str(examples / "http_app.py")]),
        ("python", "support-classifier-python", [python, str(examples / "python_app.py")]),
    ]
    if java:
        commands.append(("java", "support-classifier-java", ["mvn", "-q", "-f", str(examples / "java/pom.xml"), "compile", "exec:java"]))

    def get(path):
        headers = {"Authorization": "Bearer " + token} if token else {}
        request = urllib.request.Request(_require_web_url(url.rstrip("/") + path),
                                         headers=headers)
        with urllib.request.urlopen(request, timeout=15) as response:  # nosec B310 - _require_web_url
            return json.load(response)

    evidence = []
    for language, service, command in commands:
        runtime = application_key(service)
        result = subprocess.run(command, env=env, cwd=ROOT, capture_output=True,
                                text=True, timeout=300, check=True)
        output = next(json.loads(line) for line in result.stdout.splitlines()
                      if line.strip().startswith('{"category"'))
        assert output["category"] == "billing", output
        trace_id = output["trace_id"]
        detail = get("/api/trace/" + trace_id)
        assert detail["source"] == "spans", detail
        assert len(detail["spans"]) == 2, detail
        roots = detail["root_span_ids"]
        assert len(roots) == 1, detail
        child = next(s for s in detail["spans"] if s["name"] == "predict category")
        assert child["parent_span_id"] == roots[0], detail
        assert not child.get("tokens") and not child.get("model"), child
        listing = get("/api/traces?runtime=" + runtime)
        assert any(t["trace_id"] == trace_id for t in listing["traces"]), listing
        assert not get("/api/traces?runtime=absent_custom_app")["traces"]
        evidence.append({"language": language, "runtime": runtime,
                         "trace_id": trace_id, "span_count": len(detail["spans"]),
                         "workload": "deterministic local classifier"})
    return evidence


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8900")
    parser.add_argument("--token", default="")
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--java", action="store_true")
    args = parser.parse_args()
    print(json.dumps(verify(args.url, args.token, args.python, args.java), indent=2))
