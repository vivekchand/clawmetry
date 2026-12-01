"""Source-contract vectors, not captured turns or production E2E proof.

Official recorder snapshot: fd1793305f2005882682ff4706084e35723bae73,
extensions/diagnostics-otel/src/service-recorders-*.ts and service-genai-attributes.ts.
Missing session content, versions and configurable service names are deliberate.
"""
import json

import pytest

from clawmetry import otel_profiles
from clawmetry.custom_operations import CAPTURE_KEYS, capture_attributes
from clawmetry.otel_openclaw import PROFILE, SPAN_SOURCE_KEYS, matches_native_span
from clawmetry.otlp_json import decode


# These inputs are independently transcribed from the recorder source. Do not
# derive them from the matcher's shape table, which would hide missing families.
SHAPES = [
    ("openclaw.run", {}),
    ("openclaw.harness.run", {"openclaw.harness.id": "one"}),
    ("openclaw.context.assembled", {"openclaw.context.message_count": 5}),
    ("openclaw.model.failover", {"openclaw.failover.reason": "rate-limit"}),
    ("openclaw.model.usage", {"openclaw.provider": "anthropic", "openclaw.model": "reported-model"}),
    ("openclaw.message.delivery", {"openclaw.channel": "webchat", "openclaw.delivery.kind": "reply"}),
    ("openclaw.message.processed", {"openclaw.channel": "webchat"}),
    ("openclaw.webhook.processed", {"openclaw.channel": "webchat", "openclaw.webhook": "incoming"}),
    ("openclaw.webhook.error", {"openclaw.channel": "webchat", "openclaw.webhook": "incoming"}),
    ("openclaw.session.stuck", {"openclaw.state": "processing"}),
    ("openclaw.tool.loop", {"openclaw.loop.detector": "repeat", "openclaw.loop.count": 5}),
    ("openclaw.memory.pressure", {"openclaw.memory.level": "warning", "openclaw.memory.rss_bytes": 1024}),
    ("openclaw.tool.execution", {"openclaw.toolName": "read"}),
    ("openclaw.skill.used", {"openclaw.skill.name": "lookup", "openclaw.skill.source": "workspace"}),
    ("openclaw.exec", {"openclaw.exec.target": "host", "openclaw.exec.mode": "local"}),
    ("openclaw.liveness.warning", {"openclaw.liveness.reason": "timeout", "openclaw.liveness.active": 1}),
    ("openclaw.diagnostic.phase", {"openclaw.phase": "model"}),
    ("openclaw.gateway.rpc.response", {"openclaw.gateway.rpc.method": "query", "openclaw.gateway.rpc.phase": "response"}),
    ("openclaw.gateway.rpc.handler", {"openclaw.gateway.rpc.method": "query", "openclaw.gateway.rpc.phase": "handler"}),
    ("openclaw.gateway.rpc.dispatch", {"openclaw.gateway.rpc.method": "query", "openclaw.gateway.rpc.phase": "dispatch"}),
]


def _evidence(name, attrs, *, kind=1, scope="openclaw"):
    values = []
    for key, value in attrs.items():
        field = "boolValue" if isinstance(value, bool) else "intValue" if isinstance(value, int) else "stringValue"
        values.append({"key": key, "value": {field: str(value) if field == "intValue" else value}})
    body = {"resourceSpans": [{"resource": {"attributes": [
        {"key": "service.name", "value": {"stringValue": "configured-production-name"}}]},
        "scopeSpans": [{"scope": {"name": scope}, "spans": [{"name": name, "kind": kind, "attributes": values}]}]}]}
    source = decode(json.dumps(body), "traces").resource_spans[0].scope_spans[0]
    span = source.spans[0]
    return dict(original_resource={"service.name": "configured-production-name"},
                effective_resource={"service.name": "a-routing-name"},
                scope={"name": source.scope.name, "version": source.scope.version},
                span_name=span.name, span_kind=span.kind,
                typed_span_attributes=capture_attributes(span.attributes, keys=CAPTURE_KEYS | SPAN_SOURCE_KEYS))


@pytest.mark.parametrize("name,attrs", SHAPES)
def test_current_fixed_recorder_shapes_without_session_or_version(name, attrs):
    assert matches_native_span(_evidence(name, attrs))


@pytest.mark.parametrize("operation", ["chat", "text_completion", "generate_content"])
@pytest.mark.parametrize("latest", [False, True])
def test_default_and_opt_in_model_request_shapes(operation, latest):
    name = operation + " reported-model" if latest else "openclaw.model.call"
    attrs = {"gen_ai.operation.name": operation, "openclaw.model_call.observation_unit": "request"}
    assert matches_native_span(_evidence(name, attrs, kind=3))


@pytest.mark.parametrize("name", ["invoke_agent", "openclaw.model.call"])
def test_model_turn_shapes(name):
    assert matches_native_span(_evidence(name, {"gen_ai.operation.name": "invoke_agent",
        "openclaw.model_call.observation_unit": "turn"}, kind=3))


@pytest.mark.parametrize("scope,name,attrs,kind", [
    ("other", "openclaw.run", {}, 1), ("", "openclaw.run", {}, 1),
    ("openclaw", "openclaw.unknown", {}, 1),
    ("openclaw", "openclaw.tool.execution", {"openclaw.toolName": True}, 1),
    ("openclaw", "openclaw.tool.loop", {"openclaw.loop.detector": "repeat", "openclaw.loop.count": True}, 1),
    ("openclaw", "openclaw.gateway.rpc.handler", {"openclaw.gateway.rpc.method": "query", "openclaw.gateway.rpc.phase": "received"}, 1),
    ("openclaw", "openclaw.model.call", {"gen_ai.operation.name": "chat", "openclaw.model_call.observation_unit": "request"}, 1),
    ("openclaw", "chat ", {"gen_ai.operation.name": "chat", "openclaw.model_call.observation_unit": "request"}, 3),
    ("openclaw", "chat model", {"gen_ai.operation.name": "chat", "openclaw.model_call.observation_unit": "turn"}, 3),
])
def test_incomplete_or_wrong_structures_are_not_native(scope, name, attrs, kind):
    assert not matches_native_span(_evidence(name, attrs, scope=scope, kind=kind))


def test_empty_run_and_configurable_service_match_through_generic_registry():
    previous = otel_profiles.all_profiles()
    otel_profiles._reset_for_tests()
    try:
        otel_profiles.register(PROFILE)
        result = otel_profiles.classify_span(_evidence("openclaw.run", {}))
        assert result.source_kind == "native_profile" and result.profile is PROFILE
        assert not result.custom_accounting_supported
        evidence = _evidence("openclaw.run", {}, scope="other")
        evidence["effective_resource"].update({"service.name": "openclaw", "scope.name": "openclaw", "agent.type": "openclaw"})
        assert otel_profiles.classify_span(evidence).custom_accounting_supported
    finally:
        otel_profiles._reset_for_tests()
        for profile in previous:
            otel_profiles.register(profile)
