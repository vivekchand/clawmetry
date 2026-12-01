"""Connected Costs against an isolated real writer, not the user's database."""
import copy
import json

import pytest

from tests.test_application_history import store, server  # noqa: F401
from tests.test_application_accounting import _record
from clawmetry.application_accounting import KEY, project_span
from clawmetry.application_history import invalidate_history


def put(store, record=None, **extra):
    record = record or _record()
    row = project_span(dict(name="call", input={"prompt": "never read by Costs"}, **extra), record)
    return store.ingest_spans_batch([row], with_outcome=True)


def query(store, **extra):
    record = _record()
    return store.query_application_history(**dict(agent_type=record["app_id"], view="costs",
        since_ms=1796083200000, until_ms=1796256000000, **extra))


def test_costs_atomic_companion_replay_and_metadata_only_correction(store):
    """
    AC-APP-COSTS-CORE-001.2: metadata changes replace the same stored operation.
    """
    first = put(store)
    assert first["written"] == 1 and first["custom_operation_contract"] == "custom-operation/1"
    assert put(store)["written"] == 0
    result = query(store)
    assert result["totals"]["input"] == "100" and result["totals"]["derived_total"] == "120"
    assert result["totals"]["reported_usd"] is None
    assert result["totals"]["money_missing"] == 1
    assert result["models"][0]["model"] == "response-model"
    record = _record(); record["models"]["response_model"]["value"] = "corrected"
    assert put(store, record)["written"] == 1
    invalidate_history(store)
    corrected = query(store)
    assert corrected["revision"] == result["revision"] + 1
    assert corrected["models"][0]["model"] == "corrected"
    assert store._fetch("SELECT cost_usd FROM spans", []) == [(None,)]


def test_costs_unknown_zero_scoped_filters_and_precise_money(store):
    """
    AC-APP-COSTS-CORE-002.2: known zero and tiny reported money stay distinct.
    """
    record = _record({"gen_ai.operation.name": "chat", "input_tokens": 0,
        "output_tokens": 0, "cost_usd": "0.000000000000000000000000000001"})
    put(store, record)
    result = query(store)
    assert result["totals"]["derived_total"] == "0"
    assert result["totals"]["reported_usd"] == "0.000000000000000000000000000001"
    assert query(store, model="other")["totals"]["reported_usd"] is None
    assert query(store, provider="other")["total"] == 0


def test_costs_budget_precedes_blob_fetch_and_filtered_zero_is_partial(store, monkeypatch):
    """
    AC-APP-COSTS-CORE-003.1: capped candidates cannot claim complete filtered zero.
    """
    put(store)
    from clawmetry import application_costs
    monkeypatch.setattr(application_costs, "MAX_METADATA_BYTES", 1)
    result = query(store, model="older-model")
    assert result["metadata_bytes"] == 0 and result["items"] == []
    assert result["truncated"] and not result["total_is_complete"]


def test_costs_continuation_keeps_summary_and_rejects_filter_changes(store):
    """
    AC-APP-COSTS-CORE-002.3: pages retain the same immutable totals.
    """
    for n in range(3):
        record = _record(extra={"spanId": format(n + 10, "016x")})
        put(store, record)
    first = query(store, limit=1)
    changed = _record(extra={"spanId": "00" * 7 + "ff"})
    put(store, changed)
    second = query(store, limit=1, cursor=first["next_cursor"])
    assert second["total"] == 3 and second["totals"] == first["totals"]
    assert second["items"] != first["items"]
    assert query(store, limit=1, cursor=first["next_cursor"], model="other")["refresh_required"]


def test_costs_overflow_mirrors_are_null_and_invalid_time_is_excluded(store):
    """
    AC-APP-COSTS-CORE-001.1: int64 measurements survive narrow legacy columns.
    """
    record = _record({"gen_ai.operation.name": "chat", "input_tokens": 3000000000, "output_tokens": 1})
    put(store, record)
    assert query(store)["totals"]["input"] == "3000000000"
    assert store._fetch("SELECT tokens_input FROM spans", []) == [(None,)]
    put(store, _record(extra={"spanId": "04" * 8, "startTimeUnixNano": "bad"}))
    invalidate_history(store)
    result = query(store)
    assert result["total"] == 1 and result["invalid_times"] == 1


def test_costs_preserves_maximum_decimal_precision_in_single_and_multirow_sum(store):
    amount = "0." + "1" * 120
    put(store, _record({"gen_ai.operation.name":"chat", "cost_usd":amount}))
    assert query(store)["totals"]["reported_usd"] == amount
    put(store, _record({"gen_ai.operation.name":"chat", "cost_usd":amount}, extra={"spanId":"05" * 8}))
    invalidate_history(store)
    assert query(store)["totals"]["reported_usd"] == "0." + "2" * 120


def test_costs_legacy_unsupported_and_pre_activation_ranges_are_not_complete_zero(store):
    assert query(store)["available"] is False
    assert query(store)["total_is_complete"] is False
    put(store)
    invalidate_history(store)
    result = query(store)
    assert result["activated_ms"] > result["period"]["since_ms"]
    assert not result["total_is_complete"]


def test_costs_fallback_and_sealed_transport_preserve_model_provider_filters(store):
    """
    AC-APP-COSTS-CORE-002.4: query binding covers the exact filtered result.
    """
    from clawmetry import sync, local_store
    from clawmetry.history_protocol import seal_request, open_request
    from unittest.mock import patch
    put(store)
    args = dict(agent_type=_record()["app_id"], view="costs", since_ms=1796083200000,
        until_ms=1796256000000, model="other", provider="provider")
    key = "01" * 32
    sealed = seal_request(args, key, "owned-node")
    normalized = open_request(sealed, key, "owned-node")
    with patch.object(local_store, "get_store", return_value=store):
        result = sync._local_dispatch_fallback("application_history", normalized)
    assert result["total"] == 0
    assert result["filters"]["model"] == "other"


def test_costs_descriptor_rescrub_preserves_measurements_hash_and_replay(store, monkeypatch):
    """
    AC-APP-COSTS-CORE-001.4: privacy rewrites cannot corrupt numeric evidence or be undone by retry.
    """
    monkeypatch.setenv("CLAWMETRY_REDACT", "0")
    record = _record({"gen_ai.operation.name":"chat", "gen_ai.response.model":"dana.canary@example.com",
        "input_tokens":123456789, "output_tokens":0, "cost_usd":"0.123456789"})
    put(store, record)
    before = store._fetch("SELECT custom_operation, content_hash FROM spans", [])[0]
    first = query(store)
    monkeypatch.delenv("CLAWMETRY_REDACT")
    monkeypatch.setenv("CLAWMETRY_REDACT_PII", "1")
    scrubbed = store.rescrub_spans(apply=True)
    assert scrubbed["changed"] == 1
    body, digest = store._fetch("SELECT custom_operation, content_hash FROM spans", [])[0]
    assert b"dana.canary@example.com" not in body and digest == before[1]
    assert json.loads(body)["usage"]["input"]["value"] == "123456789"
    assert query(store)["totals"] == first["totals"]
    assert put(store, record)["written"] == 0
    assert store._fetch("SELECT custom_operation FROM spans", [])[0][0] == body


def test_costs_span_state_and_history_roll_back_together(store, monkeypatch):
    """
    AC-APP-COSTS-CORE-001.2: failed transactions cannot expose orphaned Costs.
    """
    def failed(*args, **kwargs):
        raise RuntimeError("isolated transaction fault")
    monkeypatch.setattr(store, "_refresh_history_traces_locked", failed)
    with pytest.raises(RuntimeError):
        put(store)
    assert store._fetch("SELECT COUNT(*) FROM spans", [])[0][0] == 0
    assert store._fetch("SELECT COUNT(*) FROM application_costs_apps", [])[0][0] == 0


def test_costs_exact_start_boundaries_and_conversation_model_provider_scope(store):
    """
    AC-APP-COSTS-CORE-002.1: every subtotal uses exact operation-start boundaries and filters.
    """
    put(store, _record({"gen_ai.operation.name":"chat", "gen_ai.conversation.id":"thread",
        "gen_ai.response.model":"model", "gen_ai.provider.name":"provider", "input_tokens":12, "output_tokens":3}))
    start = int(_record()["start_ns"]["value"])
    args = dict(agent_type=_record()["app_id"], view="costs", model="model", provider="provider", conversation_id="thread")
    chosen = store.query_application_history(**args, since_ms=start//1000000, until_ms=start//1000000+1)
    assert chosen["total"] == 1 and chosen["totals"]["derived_total"] == "15"
    after = store.query_application_history(**args, since_ms=start//1000000+1, until_ms=start//1000000+2)
    assert after["total"] == 0 and after["totals"]["derived_total"] is None
