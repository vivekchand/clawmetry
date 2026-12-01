"""Typed model evidence, independent of price estimation or invoices."""
import copy
import json

import pytest

from clawmetry.application_accounting import build_operation, capture_digest, scrub_operation, validate_operation
from clawmetry.custom_operations import capture_attributes
from clawmetry.otlp_json import decode


def _record(attrs=None, *, extra=None, resource_attrs=None):
    attrs = attrs if attrs is not None else {
        "gen_ai.operation.name": "chat", "gen_ai.request.model": "requested-model",
        "gen_ai.response.model": "response-model", "gen_ai.provider.name": "provider",
        "gen_ai.usage.input_tokens": 100, "gen_ai.usage.output_tokens": 20,
        "gen_ai.usage.cache_read.input_tokens": 90,
        "gen_ai.usage.reasoning.output_tokens": 5,
    }

    def kv(key, value):
        field = "boolValue" if isinstance(value, bool) else "intValue" if isinstance(value, int) else "doubleValue" if isinstance(value, float) else "stringValue"
        return {"key": key, "value": {field: str(value) if field == "intValue" else value}}

    source = {"traceId": "01" * 16, "spanId": "02" * 8, "parentSpanId": "03" * 8,
              "name": "call", "startTimeUnixNano": "1796157634942234001",
              "endTimeUnixNano": "1796157634942234101", "status": {"code": 1},
              "attributes": [kv(k, v) for k, v in attrs.items()]}
    source.update(extra or {})
    request = decode(json.dumps({"resourceSpans": [{"resource": {"attributes": [kv(k, v) for k, v in (resource_attrs or {}).items()]},
        "scopeSpans": [{"spans": [source]}]}]}), "traces")
    resource = request.resource_spans[0]
    span = resource.scope_spans[0].spans[0]
    return build_operation(span, capture_attributes(span.attributes), capture_attributes(resource.resource.attributes),
                           service_name="my-app", namespace="production")


def test_counts_keep_cache_and_reasoning_as_subsets_not_additional_usage():
    record = _record()
    assert record["eligible"]
    assert record["usage"]["derived_total"]["value"] == "120"
    assert record["usage"]["cache_read"]["value"] == "90"
    assert record["usage"]["reasoning"]["value"] == "5"
    assert record["reported_usd"]["state"] == "missing"
    assert record["models"]["response_model"]["value"] == "response-model"
    assert record["duration_ns"]["value"] == "100"


@pytest.mark.parametrize("cost", [0, 0.125])
def test_producer_usd_is_retained_without_a_price_estimate(cost):
    record = _record({"gen_ai.operation.name": "chat", "gen_ai.usage.cost_usd": cost})
    assert record["reported_usd"]["state"] == "known"
    assert float(record["reported_usd"]["value"]) == cost
    assert "estimated_usd" not in record


def test_model_name_and_parent_usage_do_not_make_a_wrapper_an_extra_inference():
    record = _record({"gen_ai.operation.name": "invoke_agent", "model": "model",
                      "input_tokens": 100, "cost_usd": 1.0})
    assert not record["eligible"]
    assert record["usage"]["input"]["state"] == "not_applicable"
    assert record["reported_usd"]["state"] == "not_applicable"


def test_openinference_declared_llm_and_usd_attributes_are_supported():
    record = _record({"openinference.span.kind": "LLM", "llm.token_count.prompt": 10,
        "llm.token_count.completion": 3, "llm.model_name": "model", "llm.cost.total": 0.125})
    assert record["eligible"] and record["parser"] == "openinference-llm/1"
    assert record["usage"]["derived_total"]["value"] == "13"
    assert record["reported_usd"]["value"] == "0.125"


def test_embedding_output_is_inapplicable_and_unknown_input_is_not_zero():
    record = _record({"gen_ai.operation.name": "embeddings", "input_tokens": 10, "output_tokens": 5})
    assert record["usage"]["output"]["state"] == "not_applicable"
    assert record["usage"]["derived_total"]["value"] == "10"
    record = _record({"gen_ai.operation.name": "chat", "input_tokens": 10})
    assert record["usage"]["derived_total"]["state"] == "missing"


def test_explicit_zeros_and_invalid_bool_are_distinct():
    record = _record({"gen_ai.operation.name": "chat", "input_tokens": 0, "output_tokens": 0})
    assert record["usage"]["derived_total"]["value"] == "0"
    record = _record({"gen_ai.operation.name": "chat", "input_tokens": True})
    assert record["usage"]["input"]["state"] == "invalid"


def test_conversation_precedence_matches_history_including_resource_level():
    record = _record({"gen_ai.operation.name": "chat", "session.id": "fallback"},
                     resource_attrs={"gen_ai.conversation.id": "logical-conversation"})
    assert record["conversation_id"] == "logical-conversation"
    assert record["conversation_source"] == "resource:gen_ai.conversation.id"


def test_missing_invalid_or_duplicate_status_cannot_be_a_measured_success():
    assert _record(extra={"status": {}})["reported_error"]["state"] == "missing"
    assert _record(extra={"status": {"code": True}})["reported_error"]["state"] == "invalid"
    assert _record(extra={"status": {"code": 2}})["reported_error"]["value"] == "1"


def test_missing_or_invalid_time_has_no_current_time_fallback():
    record = _record(extra={"startTimeUnixNano": "bad"})
    assert record["start_ns"]["state"] == "invalid"
    assert record["duration_ns"]["state"] == "missing"
    assert _record(extra={"startTimeUnixNano": "0"})["start_ns"]["state"] == "missing"


def test_capture_digest_changes_for_metadata_only_corrections():
    old = _record()
    changed = copy.deepcopy(old)
    changed["models"]["response_model"]["value"] = "corrected-model"
    assert capture_digest(old) != capture_digest(changed)


def test_companion_is_not_a_freeform_redaction_bypass():
    record = _record()
    record["prompt"] = "must not be accepted"
    with pytest.raises(ValueError):
        validate_operation(record)
    record = _record()
    record["usage"]["input"]["value"] = True
    with pytest.raises(ValueError):
        validate_operation(record)


def test_descriptor_scrub_keeps_exact_measurements_and_structural_identity(monkeypatch):
    monkeypatch.delenv("CLAWMETRY_REDACT", raising=False)
    secret = "sk-proj-" + "x" * 48
    record = _record({"gen_ai.operation.name": "chat", "gen_ai.request.model": secret,
                      "input_tokens": 9223372036854775807})
    scrubbed = scrub_operation(record)
    assert secret not in json.dumps(scrubbed)
    assert scrubbed["usage"]["input"]["value"] == "9223372036854775807"
    assert scrubbed["start_ns"]["value"] == "1796157634942234001"
    assert scrubbed["app_id"] == record["app_id"]
    assert scrubbed["span_id"] == record["span_id"]
