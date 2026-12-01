"""Exercise the actual JSON decoder before permissive projections lose evidence."""
import json

import pytest

from clawmetry.custom_operations import capture_attributes, numeric_evidence, timestamp_cell
from clawmetry.otlp_json import decode


def _request(span_text, *, resource_extra="", scope_extra=""):
    return ('{"resourceSpans":[{' + resource_extra + '"scopeSpans":[{' +
            scope_extra + '"spans":[' + span_text + ']}]}]}')


def _span(text):
    return decode(_request(text), "traces").resource_spans[0].scope_spans[0].spans[0]


def test_actual_numeric_timestamp_lexeme_survives_float_rounding():
    span = _span('{"startTimeUnixNano":1796157634942234001.0}')
    assert span.start_time_unix_nano != 1796157634942234001  # legacy projection
    assert timestamp_cell(span._raw_start_time).value == "1796157634942234001"


def test_actual_exponent_token_value_survives_legacy_int_coercion():
    span = _span('{"attributes":[{"key":"input_tokens","value":{"intValue":"1.20e2"}}]}')
    assert span.attributes[0].value.int_value == 0  # legacy projection
    assert numeric_evidence(capture_attributes(span.attributes), ("input_tokens",)).value == "120"


def test_raw_duplicate_anyvalue_members_are_not_lost_before_accounting():
    span = _span('{"attributes":[{"key":"input_tokens","value":{"intValue":"120","intValue":"0"}}]}')
    cell = numeric_evidence(capture_attributes(span.attributes), ("input_tokens",))
    assert cell.state == "invalid" and cell.reason == "duplicate_anyvalue_field"


def test_raw_duplicate_keyvalue_members_do_not_become_a_valid_measurement():
    span = _span('{"attributes":[{"key":"input_tokens","key":"output_tokens","value":{"intValue":"1"}}]}')
    cell = numeric_evidence(capture_attributes(span.attributes), ("output_tokens",))
    assert cell.state == "invalid" and cell.reason == "ambiguous_attribute_key"


@pytest.mark.parametrize("body", [
    '{"resourceSpans":[],"resourceSpans":[]}',
    _request('{"traceId":"a","traceId":"b"}'),
    _request('{"traceId":"a","trace_id":"b"}'),
    '{"resourceSpans":[{"scopeSpans":[],"scopeSpans":[]}]}',
])
def test_ambiguous_trace_structure_refuses_instead_of_selecting_an_identity(body):
    with pytest.raises(ValueError, match="duplicate fields"):
        decode(body, "traces")


def test_unknown_duplicate_fields_remain_ignored_at_their_message_level():
    assert decode('{"unknown":1,"unknown":2,"resourceSpans":[]}', "traces").resource_spans == []
    # spanId is unknown at the request level, despite being known on a Span.
    assert decode('{"spanId":"a","spanId":"b","resourceSpans":[]}', "traces").resource_spans == []


def test_timestamp_duplicates_retain_invalid_source_evidence_without_now_fallback():
    span = _span('{"startTimeUnixNano":"1","startTimeUnixNano":"2"}')
    assert span._raw_start_time is None and span._raw_start_issue == "duplicate_field"
    assert span.start_time_unix_nano == 2  # legacy remains last-wins


def test_scope_and_resource_schema_provenance_survive_decoding():
    request = decode(_request('{}', resource_extra='"schemaUrl":"resource-schema",',
                             scope_extra='"schemaUrl":"scope-schema","scope":{"name":"instrumenter","version":"1.0"},'), "traces")
    resource = request.resource_spans[0]
    assert resource.schema_url == "resource-schema"
    assert resource.scope_spans[0].schema_url == "scope-schema"
    assert resource.scope_spans[0].scope.name == "instrumenter"
    assert resource.scope_spans[0].scope.version == "1.0"


def test_repeated_keyvalue_attributes_remain_distinct_from_duplicate_json_members():
    raw = {"attributes": [{"key": "input_tokens", "value": {"intValue": "1"}}] * 2}
    span = _span(json.dumps(raw))
    cell = numeric_evidence(capture_attributes(span.attributes), ("input_tokens",))
    assert cell.state == "conflict" and cell.reason == "duplicate_attribute"


def test_nonfinite_integer_source_does_not_crash_before_invalid_evidence_capture():
    span = _span('{"startTimeUnixNano":Infinity,"attributes":[{"key":"input_tokens","value":{"intValue":Infinity}}]}')
    assert timestamp_cell(span._raw_start_time).state == "invalid"
    assert numeric_evidence(capture_attributes(span.attributes), ("input_tokens",)).state == "invalid"
