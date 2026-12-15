"""OpenInference projections use supplied facts, bounded content and privacy.

AC-PHX-OI-101.1: Alias, numeric fallback, zero, and resource priority cases.
AC-PHX-OI-101.2: Both-zero totals, missing split, and strict versioned conflict.
AC-PHX-OI-101.3: Namespace isolation and indexed tool/content extraction.
AC-PHX-OI-101.4: Sparse indices, oversized messages and explicit limit markers.
AC-PHX-OI-101.6: Metadata withholding, malformed source, secret redaction.
AC-PHX-OI-101.10: Actual JavaScript tool/document rendering stays inert and fetch-free.
"""
import json

import pytest

from clawmetry.openinference import project, semantic_kind


@pytest.fixture(scope="session", autouse=True)
def server():
    yield None


def test_aliases_and_explicit_zero():
    row = project({"llm.model_name": "local-model", "llm.token_count.prompt": 0,
                   "llm.token_count.completion": 0, "llm.cost.total": 0}, {})
    assert row["model"] == "local-model"
    assert row["tokens_input"] == row["tokens_output"] == row["token_count"] == 0
    assert row["cost_usd"] == 0
    assert project({"llm.token_count.prompt": 12}, {})["token_count"] is None


@pytest.mark.parametrize("bad", [True, -1, 1.5, float("nan"), float("inf"), {}, [], 2147483648, "1e-9999", "1.5"])
def test_invalid_numeric_falls_through(bad):
    row = project({"gen_ai.usage.input_tokens": bad, "llm.token_count.prompt": 4}, {})
    assert row["tokens_input"] == 4
    assert row["token_count"] is None


def test_mixed_alias_precedence_and_no_namespace_splicing():
    attrs = {"gen_ai.request.model": "canonical", "llm.model_name": "other",
             "gen_ai.input.messages": [{"role": "user", "content": "original"}],
             "llm.input_messages.0.message.role": "system",
             "llm.input_messages.1.message.content": "must not splice"}
    row = project(attrs, {})
    assert row["model"] == "canonical"
    assert row["input"] == [{"role": "user", "content": "original"}]


def test_openinference_indexed_tools_and_blocks():
    attrs = {"llm.output_messages.0.message.role": "assistant",
             "llm.output_messages.0.message.contents.0.message_content.type": "text",
             "llm.output_messages.0.message.contents.0.message_content.text": "Checking",
             "llm.output_messages.0.message.tool_calls.0.tool_call.id": "call1",
             "llm.output_messages.0.message.tool_calls.0.tool_call.function.name": "search",
             "llm.output_messages.0.message.tool_calls.0.tool_call.function.arguments": '{"q":"help"}',
             "llm.output_messages.999999999999.message.content": "out of bounds"}
    output = project(attrs, {})["output"]
    assert len(output) == 1
    assert output[0]["role"] == "assistant"
    assert output[0]["content"][0]["text"] == "Checking"
    assert output[0]["tool_calls"][0]["function"]["name"] == "search"


def test_raw_json_mime_and_invalid_text():
    assert project({"input.value": '{"x":1}', "input.mime_type": "application/json"}, {})["input"] == {"x": 1}
    assert project({"input.value": "{bad", "input.mime_type": "application/json"}, {})["input"] == "{bad"


@pytest.mark.parametrize("value,expected", [("LLM", "llm"), ("RETRIEVER", "retrieval"),
    ("EMBEDDING", "embedding"), ("RERANKER", "reranker"), ("GUARDRAIL", "guardrail"),
    ("CHAIN", "chain"), ("EVALUATOR", "evaluator")])
def test_semantic_kinds(value, expected):
    assert semantic_kind({"openinference.span.kind": value}) == expected


def test_metadata_profile_covers_new_aliases_and_source(monkeypatch):
    from clawmetry.otlp_content import minimise_span_row, WITHHELD
    monkeypatch.setenv("CLAWMETRY_OTLP_CONTENT", "metadata")
    row = minimise_span_row({"semantic_kind": "llm", "input": "private",
        "attributes": {"openinference.span.kind": "LLM", "llm.model_name": "local",
                       "llm.token_count.prompt": 3, "input.value": "secret question"},
        "source_metadata": {"resource": {"service.name": "support", "custom.secret": "private"},
                            "scope": {"name": "instrumentor", "attributes": {"custom.secret": "private"}}}})
    assert row["input"] == WITHHELD
    assert row["attributes"]["llm.token_count.prompt"] == 3
    assert "private" not in json.dumps(row["source_metadata"])


def test_header_kind_uses_scalar_not_transport():
    from routes.tracing import _span_ui_kind
    assert _span_ui_kind({"name": "step", "kind": "CLIENT", "semantic_kind": "retrieval"}) == "retrieval"


def test_real_receiver_projection_and_versioned_authority():
    from opentelemetry.proto.trace.v1 import trace_pb2
    from opentelemetry.proto.common.v1 import common_pb2
    from opentelemetry.proto.resource.v1 import resource_pb2
    import dashboard
    from clawmetry.application_accounting import build_operation, project_span
    from clawmetry.custom_operations import capture_attributes
    attrs = {"openinference.span.kind": "LLM", "llm.model_name": "model",
             "gen_ai.usage.input_tokens": True, "llm.token_count.prompt": 7,
             "llm.token_count.completion": 3, "llm.cost.total": 0,
             "llm.input_messages.0.message.role": "user",
             "llm.input_messages.0.message.content": "Actual question"}
    wire = trace_pb2.Span(name="step", trace_id=b"t"*16, span_id=b"s"*8,
        start_time_unix_nano=1000000000, end_time_unix_nano=2000000000, kind=3)
    for key, value in attrs.items():
        field = "bool_value" if isinstance(value, bool) else "int_value" if isinstance(value, int) else "string_value"
        wire.attributes.append(common_pb2.KeyValue(key=key, value=common_pb2.AnyValue(**{field:value})))
    row = dashboard._otel_to_row(wire, {"service.name": "support"})
    assert row["model"] == "model" and row["semantic_kind"] == "llm"
    assert row["tokens_input"] == 7 and row["token_count"] == 10
    assert row["kind"] == "CLIENT" and row["cost_usd"] == 0
    assert row["input"][0]["content"] == "Actual question"
    record = build_operation(wire, capture_attributes(wire.attributes),
        capture_attributes(resource_pb2.Resource().attributes), service_name="support")
    strict = project_span(row, record)
    assert record["usage"]["input"]["state"] in ("invalid", "conflict")
    assert strict["tokens_input"] is None and strict["token_count"] is None
    assert strict["semantic_kind"] == "llm"  # presentation does not alter accounting


def test_source_metadata_secret_redaction(monkeypatch):
    from clawmetry.redaction import redact_span
    monkeypatch.delenv("CLAWMETRY_REDACT", raising=False)
    result = redact_span({"span_id": "s", "semantic_kind": "tool", "source_metadata": {
        "resource": {"service.name": "support", "api_key": "sk-proj-" + "x"*48},
        "scope": {"attributes": {"authorization": "Bearer " + "a"*50}}}})
    assert "sk-proj-" + "x"*48 not in json.dumps(result)


def test_actual_javascript_inspector():
    import shutil
    import subprocess
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is required for the JavaScript inspector check")
    subprocess.run([node, "tests/test_openinference_inspector.js"], check=True, timeout=15)


@pytest.mark.parametrize("bad", [True, -1, float("nan"), float("inf"), {}, [], "1e-9999"])
def test_invalid_money_does_not_shadow_valid_alias(bad):
    row = project({"gen_ai.usage.cost_usd": bad, "llm.cost.total": "0.125"}, {})
    assert row["cost_usd"] == 0.125


def test_resource_precedence_and_bounded_content_markers():
    assert project({"llm.model_name": "span-alias"}, {"gen_ai.request.model": "canonical-resource"})["model"] == "canonical-resource"
    messages = [{"role": "user", "content": "small"} for _ in range(129)]
    output = project({"gen_ai.input.messages": messages}, {})["input"]
    assert len(output) == 129 and output[-1] == {"content_limited": True}
    output = project({"llm.input_messages.0.message.content": "x"*200001}, {})["input"]
    assert output == [{"content_limited": True}]


def test_metadata_malformed_source_fails_closed(monkeypatch):
    from clawmetry.otlp_content import minimise_span_row
    monkeypatch.setenv("CLAWMETRY_OTLP_CONTENT", "metadata")
    output = minimise_span_row({"source_metadata": {"resource": ["private"],
        "scope": {"attributes": ["private"]}, "arbitrary": "private"}})
    assert "private" not in json.dumps(output)


@pytest.mark.parametrize("candidate", [[{}], [{"junk": "unknown"}], [{"content": 42}],
    [{"content": {}}], [{"tool_calls": "bad"}], [{"content": ""}], [{"content": []}]])
def test_malformed_messages_allow_lower_namespace(candidate):
    value = project({"gen_ai.input.messages": candidate,
        "llm.input_messages.0.message.role": "user",
        "llm.input_messages.0.message.content": "use this"}, {})
    assert value["input"][0]["content"] == "use this"


def test_empty_assistant_content_with_valid_tools_is_preserved():
    message = {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "search", "arguments": "{}"}}]}
    assert project({"gen_ai.output.messages": [message]}, {})["output"] == [message]


def test_indexed_genai_tool_only_and_anthropic_blocks_stay_usable():
    result = project({"gen_ai.completion.0.role": "assistant",
        "gen_ai.completion.0.tool_calls.0.name": "lookup",
        "gen_ai.completion.0.tool_calls.0.arguments": "{}"}, {})["output"]
    assert result[0]["tool_calls"][0]["function"]["name"] == "lookup"
    message = {"role": "assistant", "content": [{"type": "tool_use", "name": "lookup", "input": {}}]}
    assert project({"gen_ai.output.messages": [message]}, {})["output"] == [message]


def test_metadata_alias_values_are_validated_everywhere(monkeypatch):
    from clawmetry.otlp_content import minimise_span_row
    monkeypatch.setenv("CLAWMETRY_OTLP_CONTENT", "metadata")
    attrs = {"openinference.span.kind": "private prompt body", "llm.cost.total": {"prompt": "private"},
             "llm.model_name": ["private"], "llm.token_count.prompt": -10}
    result = minimise_span_row({"attributes": attrs, "events": [{"attributes": attrs}],
        "links": [{"attributes": attrs}], "source_metadata": {"resource": attrs, "scope": {"attributes": attrs}}})
    serialized = json.dumps(result)
    assert "private" not in serialized and "-10" not in serialized


def test_source_capture_bound_before_storage():
    from clawmetry.openinference import bounded_source_metadata
    value = bounded_source_metadata({"resource": {"large": "x"*70000}})
    assert value["content_limited"] is True
    assert len(json.dumps(value)) < 1000


def test_raw_json_messages_cannot_bypass_chat_bounds():
    value = [{"role": "user", "content": "short"} for _ in range(129)]
    result = project({"input.value": json.dumps(value), "input.mime_type": "application/json"}, {})["input"]
    assert len(result) == 129 and result[-1] == {"content_limited": True}


def test_legacy_flat_prompt_text_precedes_indexed_messages():
    value = project({"gen_ai.prompt": "original flat input",
        "gen_ai.prompt.0.content": "different indexed input"}, {})["input"]
    assert value == "original flat input"
