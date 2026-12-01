"""Validated operation metadata retained atomically with an OTLP span.

The first Costs increment uses producer-reported USD only. No pricing network,
invoice claim, separate writer or implicit model invocation belongs here.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re

from clawmetry.custom_operations import (
    CONTRACT, IDENTITY_BYTES, INT64_MAX, MONEY_ALIASES, TEXT_ALIASES,
    TOKEN_ALIASES, UINT64_MAX, Capture, Cell, application_key,
    compatibility_session_key, integer_cell, money_cell, numeric_evidence,
    storage_span_key, text_evidence, timestamp_cell,
)

MAX_BYTES = 32768
KEY = "_cm_custom_operation_v1"
VERSION_ATTRIBUTE = "clawmetry.application.version"
_TEXT_FIELDS = ("requested_model", "response_model", "model", "provider", "api_flavor")
_STATES = {"known", "missing", "invalid", "conflict", "not_applicable"}
_OPERATIONS = {"chat", "generate_content", "text_completion", "embeddings"}
_TOP_KEYS = {"contract", "app_id", "service_name", "namespace", "trace_id", "span_id",
             "wire_span_id", "parent_span_id", "conversation_id", "conversation_source",
             "session_id", "eligible", "operation", "parser", "start_ns", "end_ns",
             "duration_ns", "reported_error", "usage", "reported_usd", "models",
             "scope", "flags", "descriptors_scrubbed", "operation_evidence", "openinference_kind"}


def canonical_bytes(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode()


def _time(span, which):
    issue = getattr(span, "_raw_" + which + "_issue", None)
    if issue == "not_supplied":
        return Cell("missing", reason=issue)
    if issue:
        return Cell("invalid", reason=issue)
    raw = getattr(span, "_raw_" + which + "_time",
                  getattr(span, which + "_time_unix_nano", None))
    cell = timestamp_cell(raw)
    return Cell(cell.state, cell.value, ("span:" + which + "_time_unix_nano",), cell.reason)


def _status(span):
    status = getattr(span, "status", None)
    if status is None:
        return Cell("missing")
    raw = getattr(status, "_raw", None)
    if isinstance(raw, dict) and "code" in getattr(raw, "_duplicate_keys", ()):
        return Cell("conflict", reason="duplicate_field")
    code = raw.get("code", 0) if isinstance(raw, dict) else getattr(status, "code", 0)
    if isinstance(code, bool):
        return Cell("invalid", reason="invalid_status")
    if code in (2, "STATUS_CODE_ERROR"):
        return Cell("known", "1", ("span:status.code",))
    if code in (1, "STATUS_CODE_OK"):
        return Cell("known", "0", ("span:status.code",))
    return Cell("missing" if code in (0, "STATUS_CODE_UNSET", None) else "invalid",
                reason="unknown_status")


def _conversation(span, resource):
    # Match the existing history precedence: the logical conversation/thread
    # outranks a source's request/session fallback, even at resource level.
    for key in TEXT_ALIASES["conversation"]:
        cell = text_evidence(span, (key,), resource=resource, maximum=4096)
        if cell.state == "missing" or cell.reason == "empty_text":
            continue
        if cell.state == "known" and len(cell.value) <= 1024:
            return cell.value, cell.sources[0]
        return None, None
    return None, None


def build_operation(span, attributes: Capture, resources: Capture, *, service_name,
                    namespace=None, scope=None):
    """Build the fixed companion before legacy projection/minimization."""
    app = application_key(service_name, namespace)
    trace = span.trace_id.hex() if isinstance(span.trace_id, bytes) else span.trace_id
    wire = span.span_id.hex() if isinstance(span.span_id, bytes) else span.span_id
    parent = span.parent_span_id.hex() if isinstance(span.parent_span_id, bytes) else span.parent_span_id
    sid = storage_span_key(app, trace, wire)
    cid, cid_source = _conversation(attributes, resources)
    operation = text_evidence(attributes, TEXT_ALIASES["operation"])
    oi_kind = text_evidence(attributes, TEXT_ALIASES["openinference_kind"])
    eligible = operation.state == "known" and operation.value in _OPERATIONS
    profile = "otel-gen-ai/1"
    if operation.state == "missing" and oi_kind.state == "known" and oi_kind.value == "LLM":
        eligible, profile = True, "openinference-llm/1"
    op = operation.value if eligible and operation.state == "known" else "llm" if eligible else None
    usage = {key: numeric_evidence(attributes, aliases) if eligible else Cell("not_applicable")
             for key, aliases in TOKEN_ALIASES.items()}
    if op == "embeddings":
        usage["output"] = Cell("not_applicable")
        usage["reasoning"] = Cell("not_applicable")
    flags = []
    inputs, outputs = usage["input"], usage["output"]
    if inputs.state == "known" and (outputs.state == "known" or op == "embeddings"):
        total = int(inputs.value) + (int(outputs.value) if outputs.state == "known" else 0)
        usage["derived_total"] = (Cell("known", str(total), ("derived:input+output",))
                                  if total <= INT64_MAX else Cell("invalid", reason="derived_overflow"))
    else:
        usage["derived_total"] = Cell("missing") if eligible else Cell("not_applicable")
    if usage["total"].state == usage["derived_total"].state == "known" and usage["total"].value != usage["derived_total"].value:
        flags.append("reported_total_disagrees")
    cache = [usage[key] for key in ("cache_read", "cache_write")]
    if inputs.state == "known" and any(cell.state == "known" and int(cell.value) > int(inputs.value) for cell in cache):
        flags.append("cache_exceeds_input")
    if inputs.state == "known" and all(cell.state == "known" for cell in cache) and sum(int(cell.value) for cell in cache) > int(inputs.value):
        if "cache_exceeds_input" not in flags:
            flags.append("cache_exceeds_input")
    if usage["reasoning"].state == outputs.state == "known" and int(usage["reasoning"].value) > int(outputs.value):
        flags.append("reasoning_exceeds_output")
    start, end = _time(span, "start"), _time(span, "end")
    if start.state == end.state == "known":
        delta = int(end.value) - int(start.value)
        duration = Cell("known", str(delta), ("derived:end-start",)) if delta >= 0 else Cell("invalid", reason="end_before_start")
    else:
        duration = Cell("missing")
    record = dict(contract=CONTRACT, app_id=app, service_name=service_name,
        namespace=namespace or "", trace_id=trace.lower(), span_id=sid, wire_span_id=wire.lower(),
        parent_span_id=storage_span_key(app, trace, parent) if parent else None,
        conversation_id=cid, conversation_source=cid_source,
        session_id=compatibility_session_key(app, trace, cid), eligible=eligible,
        operation=op, parser=profile, start_ns=start.as_dict(), end_ns=end.as_dict(),
        operation_evidence=operation.as_dict(), openinference_kind=oi_kind.as_dict(),
        duration_ns=duration.as_dict(), reported_error=_status(span).as_dict(),
        usage={key: cell.as_dict() for key, cell in usage.items()},
        reported_usd=(numeric_evidence(attributes, MONEY_ALIASES, money=True) if eligible else Cell("not_applicable")).as_dict(),
        models={key: text_evidence(attributes, TEXT_ALIASES[key], resource=resources).as_dict()
                for key in _TEXT_FIELDS}, scope=scope or {}, flags=flags,
        descriptors_scrubbed=False)
    return validate_operation(record)


def _cell(value, *, number=None):
    if not isinstance(value, dict) or set(value) != {"state", "value", "sources", "reason"} or value["state"] not in _STATES:
        raise ValueError("Invalid operation evidence.")
    sources, reason = value["sources"], value["reason"]
    if not isinstance(sources, list) or len(sources) > 16 or any(not isinstance(s, str) or len(s) > 256 for s in sources):
        raise ValueError("Invalid operation evidence.")
    if reason is not None and (not isinstance(reason, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", reason)):
        raise ValueError("Invalid operation evidence.")
    raw = value["value"]
    if value["state"] != "known":
        if raw is not None:
            raise ValueError("Invalid operation evidence.")
    elif not isinstance(raw, str) or len(raw.encode("utf-8")) > 4096:
        raise ValueError("Invalid operation evidence.")
    elif number is not None:
        parsed = money_cell(raw, kind="string") if number == "money" else integer_cell(raw, maximum=number)
        if parsed.state != "known" or parsed.value != raw:
            raise ValueError("Invalid operation measurement.")


def validate_operation(raw):
    if not isinstance(raw, dict) or set(raw) != _TOP_KEYS or raw.get("contract") != CONTRACT:
        raise ValueError("Update the collector to record model usage.")
    encoded = canonical_bytes(raw)
    if len(encoded) > MAX_BYTES:
        raise ValueError("Operation evidence exceeds the supported size.")
    if not isinstance(raw["descriptors_scrubbed"], bool) or not isinstance(raw["eligible"], bool):
        raise ValueError("Invalid operation evidence.")
    if not raw["descriptors_scrubbed"] and application_key(raw["service_name"], raw["namespace"]) != raw["app_id"]:
        raise ValueError("Invalid application identity.")
    if storage_span_key(raw["app_id"], raw["trace_id"], raw["wire_span_id"]) != raw["span_id"]:
        raise ValueError("Invalid operation identity.")
    for key in ("service_name", "namespace", "session_id"):
        if not isinstance(raw[key], str) or len(raw[key].encode("utf-8")) > IDENTITY_BYTES:
            raise ValueError("Invalid operation identity.")
    if raw["conversation_id"] is not None and (not isinstance(raw["conversation_id"], str) or len(raw["conversation_id"]) > 1024):
        raise ValueError("Invalid conversation identity.")
    source = raw["conversation_source"]
    sources = {level + ":" + key for level in ("span", "resource") for key in TEXT_ALIASES["conversation"]}
    if (raw["conversation_id"] is None and source is not None) or (raw["conversation_id"] is not None and source not in sources):
        raise ValueError("Invalid conversation identity.")
    if raw["session_id"] != compatibility_session_key(raw["app_id"], raw["trace_id"], raw["conversation_id"]):
        raise ValueError("Invalid conversation identity.")
    if raw["parent_span_id"] is not None and not re.fullmatch(r"cs_[0-9a-f]{64}", raw["parent_span_id"]):
        raise ValueError("Invalid operation identity.")
    if raw["operation"] not in _OPERATIONS | {"llm", None} or raw["parser"] not in ("otel-gen-ai/1", "openinference-llm/1"):
        raise ValueError("Unsupported operation evidence.")
    if raw["eligible"] != (raw["operation"] is not None):
        raise ValueError("Unsupported operation evidence.")
    _cell(raw["operation_evidence"])
    _cell(raw["openinference_kind"])
    if not isinstance(raw["models"], dict) or set(raw["models"]) != set(_TEXT_FIELDS):
        raise ValueError("Invalid model evidence.")
    for cell in raw["models"].values():
        _cell(cell)
    if not isinstance(raw["usage"], dict) or set(raw["usage"]) != set(TOKEN_ALIASES) | {"derived_total"}:
        raise ValueError("Invalid operation measurement.")
    for cell in raw["usage"].values():
        _cell(cell, number=INT64_MAX)
    for key in ("start_ns", "end_ns", "duration_ns"):
        _cell(raw[key], number=UINT64_MAX)
        if key != "duration_ns" and raw[key]["state"] == "known" and raw[key]["value"] == "0":
            raise ValueError("Invalid operation time.")
    _cell(raw["reported_error"], number=1)
    _cell(raw["reported_usd"], number="money")
    if not isinstance(raw["scope"], dict) or set(raw["scope"]) - {"name", "version", "resource_schema", "scope_schema"} or any(not isinstance(v, str) or len(v.encode("utf-8")) > 1024 for v in raw["scope"].values()):
        raise ValueError("Invalid source evidence.")
    if not isinstance(raw["flags"], list) or len(raw["flags"]) > 3 or any(flag not in {"reported_total_disagrees", "cache_exceeds_input", "reasoning_exceeds_output"} for flag in raw["flags"]):
        raise ValueError("Invalid operation evidence.")
    return copy.deepcopy(raw)


def capture_digest(operation):
    return hashlib.sha256(canonical_bytes(validate_operation(operation))).hexdigest()


def scrub_operation(operation, span=None):
    """Apply current policy only to descriptions, never decimal measurements."""
    from clawmetry import redaction
    from clawmetry.otlp_content import personal_data_applies_to_span

    result = validate_operation(operation)
    pii = personal_data_applies_to_span(span or {})

    def scrub(value):
        if redaction._disabled():
            return value
        return redaction.scrub_payload(value, pii=pii)[0]

    for key in ("service_name", "namespace"):
        result[key] = scrub(result[key])
    for key in _TEXT_FIELDS:
        if result["models"][key]["state"] == "known":
            result["models"][key]["value"] = scrub(result["models"][key]["value"])
    for key in ("operation_evidence", "openinference_kind"):
        if result[key]["state"] == "known":
            result[key]["value"] = scrub(result[key]["value"])
    result["scope"] = {key: scrub(value) for key, value in result["scope"].items()}
    result["descriptors_scrubbed"] = True
    return validate_operation(result)


def project_span(span, operation):
    """Use the same accepted evidence for legacy trace/session money mirrors."""
    result = dict(span)
    for column, key in (("span_id", "span_id"), ("trace_id", "trace_id"),
                        ("parent_span_id", "parent_span_id"), ("agent_type", "app_id"),
                        ("session_id", "session_id"), ("conversation_id", "conversation_id"),
                        ("conversation_source", "conversation_source")):
        result[column] = operation[key]
    result["service_name"] = operation["service_name"]
    models = operation["models"]
    result["model"] = next((models[key]["value"] for key in (
        "response_model", "requested_model", "model") if models[key]["state"] == "known"), None)
    for column, key in (("tokens_input", "input"), ("tokens_output", "output"),
                        ("token_count", "derived_total")):
        cell = operation["usage"][key]
        value = int(cell["value"]) if cell["state"] == "known" else None
        result[column] = value if value is not None and value <= 2147483647 else None
    money = operation["reported_usd"]
    # Never carry the old mapper's automatic estimate into linked trace/session
    # views when the first Costs view correctly reports producer money missing.
    result["cost_usd"] = float(money["value"]) if money["state"] == "known" else None
    start, end = operation["start_ns"], operation["end_ns"]
    result["start_ts"] = int(start["value"]) / 1e9 if start["state"] == "known" else 0.0
    result["end_ts"] = int(end["value"]) / 1e9 if end["state"] == "known" else result["start_ts"]
    duration = operation["duration_ns"]
    ns = int(duration["value"]) if duration["state"] == "known" else None
    result["duration_ns"] = ns if ns is not None and ns <= INT64_MAX else None
    result["duration_ms"] = ns / 1e6 if ns is not None else None
    result[KEY] = operation
    return result


def intake_context(span, resource, effective_resource, scope=None):
    """Capture source evidence before the legacy mapper coerces attributes."""
    from clawmetry.custom_operations import CAPTURE_KEYS, capture_attributes, structural_text_map
    from clawmetry.otel_openclaw import SPAN_SOURCE_KEYS, register_profile
    from clawmetry.otel_profiles import classify_span

    register_profile()
    resources = capture_attributes(getattr(resource, "attributes", ()))
    attributes = capture_attributes(span.attributes, keys=CAPTURE_KEYS | SPAN_SOURCE_KEYS)
    if not attributes.complete:
        raise ValueError("Span evidence exceeds the supported size or has ambiguous keys.")
    original, invalid_resource = structural_text_map(resources)
    if not resources.complete:
        raise ValueError("Resource evidence exceeds the supported size.")
    values, invalid_span = structural_text_map(attributes)
    invalid_identity = invalid_resource & {"service.name", "service.namespace", "service.version"}
    evidence = dict(original_resource=original, effective_resource=effective_resource,
        invalid_identity_keys=invalid_identity, span_attributes=values,
        typed_span_attributes=attributes, span_name=span.name,
        span_kind={1:"INTERNAL", 2:"SERVER", 3:"CLIENT", 4:"PRODUCER", 5:"CONSUMER"}.get(span.kind, "UNSPECIFIED"),
        scope=scope or {}, invalid_span_keys=invalid_span)
    classification = classify_span(evidence)
    operation = None
    if classification.custom_accounting_supported:
        # A routing name identifies a custom application; namespace remains the
        # exact resource identity. Neither grants native runtime capabilities.
        operation = build_operation(span, attributes, resources,
            service_name=effective_resource["service.name"],
            namespace=original.get("service.namespace"), scope=scope)
    return classification, operation


def application_version(resource):
    """Absent is legacy; malformed or unknown explicit contracts never downgrade."""
    from clawmetry.custom_operations import capture_attributes
    attributes = getattr(resource, "attributes", ())
    if any(getattr(attribute, "_key_ambiguous", False) for attribute in attributes):
        raise ValueError("Resource attribute keys are ambiguous.")
    if not any(attribute.key == VERSION_ATTRIBUTE for attribute in attributes):
        return None
    captured = capture_attributes(attributes, keys=frozenset({VERSION_ATTRIBUTE}))
    values = captured.attributes
    if not captured.complete or len(values) != 1 or values[0].issue or values[0].kind != "string" or values[0].value != "1":
        raise ValueError("Unsupported application format. Set resource clawmetry.application.version to the string 1.")
    return "1"
