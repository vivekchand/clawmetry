"""Versioned Costs opt-in through the real receiver and writer."""
import copy
import json

import pytest

from tests.test_otlp_durable_ack import client, store, ls, _clean_module_state  # noqa: F401
from tests.test_application_history import server  # noqa: F401
from clawmetry.custom_operations import application_key, storage_span_key

TRACE, SPAN = "a1" * 16, "b2" * 8


def resource(version="1", *, name="versioned-app", sid=SPAN):
    attributes = [{"key":"service.name", "value":{"stringValue":name}}]
    if version is not None:
        attributes.append({"key":"clawmetry.application.version", "value":version if isinstance(version, dict) else {"stringValue":version}})
    return {"resource":{"attributes":attributes}, "scopeSpans":[{"spans":[{
        "traceId":TRACE,"spanId":sid,"name":"model call", "startTimeUnixNano":"1796157634000000000",
        "endTimeUnixNano":"1796157634100000000","attributes":[
            {"key":"gen_ai.operation.name","value":{"stringValue":"chat"}},
            {"key":"gen_ai.usage.input_tokens","value":{"intValue":"3000000000"}},
            {"key":"gen_ai.usage.output_tokens","value":{"intValue":"20"}},
            {"key":"gen_ai.response.model","value":{"stringValue":"model-actual"}}]}]}]}


def post(client, resources):
    return client.post("/v1/traces", data=json.dumps({"resourceSpans":resources}), content_type="application/json")


def test_resource_contract_is_explicit_and_mixed_batches_keep_legacy_behavior(client, store):
    """
    AC-APP-COSTS-CORE-001.2: v1 selection is per resource; legacy identities stay unchanged.
    """
    legacy = resource(None, name="legacy-app", sid="c3" * 8)
    legacy["scopeSpans"][0]["spans"][0]["attributes"][1]["value"] = {"intValue":"100"}
    response = post(client, [legacy, resource()])
    assert response.status_code == 200
    rows = store.query_spans(trace_id=TRACE)
    assert {row["agent_type"] for row in rows} == {"legacy_app", application_key("versioned-app")}
    assert {row["span_id"] for row in rows} == {"c3" * 8, storage_span_key(application_key("versioned-app"), TRACE, SPAN)}
    assert store._fetch("SELECT custom_operation_bytes FROM spans WHERE agent_type='legacy_app'", []) == [(None,)]


@pytest.mark.parametrize("version", ["2", "", {"boolValue":True}, {"intValue":"1"}, {"stringValue":"1","intValue":"1"}])
def test_explicit_unsupported_resource_version_is_refused_not_downgraded(client, store, version):
    """
    AC-APP-COSTS-CORE-001.1: malformed explicit versions cannot enter the legacy path.
    """
    response = post(client, [resource(version)])
    assert response.status_code == 200
    assert response.get_json()["partialSuccess"]["rejectedSpans"] == "1"
    assert store.query_spans(trace_id=TRACE) == []


def test_old_writer_ack_cannot_confirm_new_accounting(client, store, monkeypatch):
    """
    AC-APP-COSTS-CORE-001.3: metadata is acknowledged only by a contract-aware writer.
    """
    write = store.ingest_spans_batch
    def old_ack(**kwargs):
        result = write(**kwargs)
        result.pop("custom_operation_contract", None)
        return result
    monkeypatch.setattr(store, "ingest_spans_batch", old_ack)
    assert post(client, [resource()]).status_code == 503
    monkeypatch.setattr(store, "ingest_spans_batch", write)
    assert post(client, [resource()]).status_code == 200
    assert len(store.query_spans(trace_id=TRACE)) == 1


def test_resource_namespace_cannot_disappear_after_capture_budget(client, store):
    source = resource()
    source["resource"]["attributes"] += [{"key":"unrelated"+str(n),"value":{"stringValue":"x"}} for n in range(4096)]
    source["resource"]["attributes"].append({"key":"service.namespace","value":{"stringValue":"production"}})
    response = post(client, [source])
    assert response.get_json()["partialSuccess"]["rejectedSpans"] == "1"
    assert store.query_spans(trace_id=TRACE) == []


@pytest.mark.parametrize("hidden_key", ["clawmetry.application.version", "service.namespace"])
def test_duplicate_resource_key_cannot_hide_version_or_namespace(client, store, hidden_key):
    source = resource()
    body = json.dumps({"resourceSpans":[source]})
    if hidden_key == "clawmetry.application.version":
        body = body.replace('"key": "clawmetry.application.version"', '"key":"clawmetry.application.version","key":"unrelated"')
    else:
        body = body.replace('"attributes": [', '"attributes": [{"key":"service.namespace","key":"unrelated","value":{"stringValue":"production"}},', 1)
    response = client.post("/v1/traces", data=body, content_type="application/json")
    assert response.get_json()["partialSuccess"]["rejectedSpans"] == "1"
    assert store.query_spans(trace_id=TRACE) == []
