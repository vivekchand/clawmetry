"""Free OpenClaw exporter compatibility, independent of configured service name.

Source contract: openclaw/openclaw fd1793305f2005882682ff4706084e35723bae73,
extensions/diagnostics-otel/src/service-recorders-{harness,model,usage,operations,tools}.ts
and service-genai-attributes.ts. These predicates do not authenticate an emitter.
Session content and scope/service versions are not required by that exporter.
"""
from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal

from clawmetry.custom_operations import Capture, INT64_MAX, _decimal
from clawmetry.otel_profiles import OtelRuntimeProfile

_SHAPES = {
    "openclaw.run": {},
    "openclaw.harness.run": {"openclaw.harness.id": "string"},
    "openclaw.context.assembled": {"openclaw.context.message_count": "number"},
    "openclaw.model.failover": {"openclaw.failover.reason": "string"},
    "openclaw.model.usage": {"openclaw.provider": "string", "openclaw.model": "string"},
    "openclaw.message.delivery": {"openclaw.channel": "string", "openclaw.delivery.kind": "string"},
    "openclaw.message.processed": {"openclaw.channel": "string"},
    "openclaw.webhook.processed": {"openclaw.channel": "string", "openclaw.webhook": "string"},
    "openclaw.webhook.error": {"openclaw.channel": "string", "openclaw.webhook": "string"},
    "openclaw.session.stuck": {"openclaw.state": "string"},
    "openclaw.tool.loop": {"openclaw.loop.detector": "string", "openclaw.loop.count": "number"},
    "openclaw.memory.pressure": {"openclaw.memory.level": "string", "openclaw.memory.rss_bytes": "number"},
    "openclaw.tool.execution": {"openclaw.toolName": "string"},
    "openclaw.skill.used": {"openclaw.skill.name": "string", "openclaw.skill.source": "string"},
    "openclaw.exec": {"openclaw.exec.target": "string", "openclaw.exec.mode": "string"},
    "openclaw.liveness.warning": {"openclaw.liveness.reason": "string", "openclaw.liveness.active": "number"},
    "openclaw.diagnostic.phase": {"openclaw.phase": "string"},
    **{"openclaw.gateway.rpc." + phase: {
        "openclaw.gateway.rpc.method": "string", "openclaw.gateway.rpc.phase": phase}
       for phase in ("response", "handler", "dispatch")},
}
SPAN_SOURCE_KEYS = frozenset(
    key for shape in _SHAPES.values() for key in shape
) | {"gen_ai.operation.name", "openclaw.model_call.observation_unit"}


def _matches_value(attribute, rule):
    if attribute is None or attribute.issue:
        return False
    if rule != "number":
        return (attribute.kind == "string" and isinstance(attribute.value, str)
                and (rule == "string" or attribute.value == rule))
    if attribute.kind not in ("int", "double"):
        return False
    try:
        number = _decimal(attribute.value)
        if attribute.kind == "int":
            return -(1 << 63) <= number <= INT64_MAX and number == number.to_integral_value()
        return number.copy_abs() <= Decimal("1.7976931348623157e308")
    except ValueError:
        return False


def matches_native_span(evidence):
    if not isinstance(evidence, Mapping):
        return False
    scope = evidence.get("scope")
    if not isinstance(scope, Mapping) or scope.get("name") != "openclaw":
        return False
    name = evidence.get("span_name")
    capture = evidence.get("typed_span_attributes")
    if not isinstance(name, str) or not isinstance(capture, Capture) or not capture.complete:
        return False
    attributes = {}
    for attribute in capture.attributes:
        if attribute.key not in SPAN_SOURCE_KEYS:
            continue
        if attribute.key in attributes:
            return False
        attributes[attribute.key] = attribute
    if name in _SHAPES:
        return all(_matches_value(attributes.get(key), rule)
                   for key, rule in _SHAPES[name].items())
    if evidence.get("span_kind") not in (3, "CLIENT", "SPAN_KIND_CLIENT"):
        return False
    operation = attributes.get("gen_ai.operation.name")
    unit = attributes.get("openclaw.model_call.observation_unit")
    if not _matches_value(operation, "string") or not _matches_value(unit, "string"):
        return False
    if operation.value == "invoke_agent" and unit.value == "turn":
        return name in ("openclaw.model.call", "invoke_agent")
    if operation.value not in ("chat", "text_completion", "generate_content") or unit.value != "request":
        return False
    return name == "openclaw.model.call" or (
        name.startswith(operation.value + " ") and bool(name[len(operation.value) + 1:].strip()))


PROFILE = OtelRuntimeProfile(
    runtime="openclaw", label="OpenClaw", service_names=(),
    span_matcher=matches_native_span,
    span_matcher_version="openclaw-diagnostics-2026.11.12/1",
)


def register_profile():
    """Called by receiver startup; tests can use an isolated explicit registry."""
    from clawmetry.otel_profiles import register
    register(PROFILE)
