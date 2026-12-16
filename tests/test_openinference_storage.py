"""Bounded stored semantic/source evidence.

AC-PHX-OI-101.5: Scalar header-only kind without decompression.
AC-PHX-OI-101.7: Hash changes, legacy nulls and restart persistence.
AC-PHX-OI-101.8: Live source caps, application scope and explicit rescrub.
AC-PHX-OI-101.9: Archive source budget and missing-source compatibility.
"""
import importlib

import pytest


@pytest.fixture(scope="session", autouse=True)
def server():
    yield None


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAWMETRY_LOCAL_STORE_PATH", str(tmp_path / "oi.duckdb"))
    import clawmetry.local_store as ls
    importlib.reload(ls)
    monkeypatch.setattr(ls, "_daemon_registered", lambda: False)
    ls._reset_singleton_for_tests()
    value = ls.get_store()
    yield value
    value.stop(flush=True)
    ls._reset_singleton_for_tests()


def span(**extra):
    value = dict(span_id="a", trace_id="t", agent_type="app", name="operation",
                 kind="INTERNAL", start_ts=110, end_ts=111)
    value.update(extra)
    return value


def history(store, view="trace_detail"):
    return store.query_application_history(agent_type="app", since_ms=100000,
        until_ms=200000, view=view, trace_id="t", span_id="a")


def test_nonfinite_wire_conversation_stays_ungrouped_after_backfill(store):
    import dashboard
    from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue
    from opentelemetry.proto.trace.v1.trace_pb2 import Span
    wire = Span(name="identity", trace_id=b"t"*16, span_id=b"s"*8,
                start_time_unix_nano=110_000_000_000, end_time_unix_nano=111_000_000_000)
    wire.attributes.append(KeyValue(key="gen_ai.conversation.id", value=AnyValue(double_value=float("nan"))))
    row = dashboard._otel_to_row(wire, {"service.name": "wire-identity"})
    assert row["conversation_id"] is None
    store.ingest_span(row)
    store._conn.execute("DELETE FROM application_history_state WHERE key LIKE 'conversation_backfill%'")
    store.backfill_span_conversations()
    persisted = store.query_spans(span_id=row["span_id"])[0]
    assert store._fetch("SELECT conversation_id FROM spans WHERE span_id=?", [row["span_id"]]) == [(None,)]
    assert persisted["attributes"]["gen_ai.conversation.id"] == {"clawmetry.otel.nonfinite_double": "NaN"}


def test_semantic_and_source_roundtrip_updates_hash(store):
    value = span(semantic_kind="retrieval", source_metadata={"resource": {"service.name": "app"}})
    assert store.ingest_spans_batch([value]) == 1
    row = store.query_spans(span_id="a")[0]
    assert row["semantic_kind"] == "retrieval"
    assert row["kind"] == "INTERNAL"
    assert row["source_metadata"] == value["source_metadata"]
    assert store.ingest_spans_batch([value]) == 0
    previous = store._fetch("SELECT content_hash FROM spans", [])[0][0]
    value["semantic_kind"] = "reranker"
    assert store.ingest_spans_batch([value]) == 1
    assert store._fetch("SELECT content_hash FROM spans", [])[0][0] != previous
    value["source_metadata"] = {"resource": {"service.name": "changed"}}
    assert store.ingest_spans_batch([value]) == 1
    assert store.query_spans(span_id="a")[0]["source_metadata"] == value["source_metadata"]


def test_header_only_reads_scalar_without_decompressing(store, monkeypatch):
    store.ingest_span(span(semantic_kind="retrieval", attributes={"sensitive": "body"}))
    def no_decompress(*args, **kwargs):
        raise AssertionError("Header must not decompress content")
    monkeypatch.setattr("clawmetry.ccr.maybe_decompress", no_decompress)
    row = history(store)["spans"][0]
    assert row["kind"] == "retrieval"
    assert "sensitive" not in str(row)


def test_selected_source_caps_and_scope(store):
    source = {"resource": {"service.name": "app"}, "scope": {"name": "instrumentor"}}
    store.ingest_span(span(semantic_kind="llm", source_metadata=source))
    assert history(store, "span_detail")["span"]["source_metadata"] == source
    store._conn.execute("UPDATE spans SET source_metadata=?", [b'x' * 65537])
    assert "exceeds history content limit" in history(store, "span_detail")["span"]["source_metadata"]
    foreign = store.query_application_history(agent_type="other", since_ms=100000,
        until_ms=200000, view="span_detail", trace_id="t", span_id="a")
    assert foreign["span"] is None


def test_archive_keeps_scalar_and_bounded_source(store):
    from clawmetry.application_archive_capture import capture_locked, decode
    source = {"resource": {"service.name": "app"}}
    store.ingest_span(span(semantic_kind="tool", source_metadata=source))
    with store._write_lock:
        captured = capture_locked(store._conn, [{"agent_type": "app", "trace_id": "t"}])
    archived = decode(captured)[0]["spans"][0]
    assert archived["semantic_kind"] == "tool"
    assert archived["source_metadata"] == source
    store._conn.execute("UPDATE spans SET source_metadata=?", [b'x' * 32769])
    with store._write_lock:
        captured = capture_locked(store._conn, [{"agent_type": "app", "trace_id": "t"}])
    result = decode(captured)[0]
    assert result["coverage"]["content_limited"]
    assert "exceeds history content limit" in result["spans"][0]["source_metadata"]


def test_legacy_rows_remain_nullable_and_transport_unchanged(store):
    store.ingest_span(span())
    row = store.query_spans(span_id="a")[0]
    assert row["semantic_kind"] is None
    assert row["source_metadata"] is None
    assert row["kind"] == "INTERNAL"


def test_source_and_semantic_survive_store_restart(store, monkeypatch):
    import clawmetry.local_store as ls
    store.ingest_span(span(semantic_kind="agent", source_metadata={"scope": {"name": "sdk"}}))
    store.stop(flush=True)
    ls._reset_singleton_for_tests()
    reopened = ls.get_store()
    try:
        assert reopened.query_spans(span_id="a")[0]["semantic_kind"] == "agent"
        assert reopened.ingest_spans_batch([span(semantic_kind="agent", source_metadata={"scope": {"name": "sdk"}})]) == 0
    finally:
        reopened.stop(flush=True)
        ls._reset_singleton_for_tests()


def test_explicit_rescrub_rewrites_source_metadata(store, monkeypatch):
    import json
    monkeypatch.setenv("CLAWMETRY_REDACT", "1")
    store.ingest_span(span(semantic_kind="tool"))
    secret = "sk-ant-" + "q" * 40
    # Model retained evidence written before a redaction rule was introduced.
    store._conn.execute("UPDATE spans SET source_metadata=?", [
        json.dumps({"resource": {"authorization": secret}}).encode()])
    before = store._fetch("SELECT content_hash FROM spans", [])[0][0]
    preview = store.rescrub_spans(apply=False)
    assert preview["changed"] == 1
    assert secret in str(store.query_spans()[0]["source_metadata"])
    result = store.rescrub_spans(apply=True)
    assert result["changed"] == 1
    assert secret not in str(store.query_spans()[0]["source_metadata"])
    assert store._fetch("SELECT content_hash FROM spans", [])[0][0] == before


def test_invalid_semantic_kind_cannot_expand_headers(store):
    store.ingest_span(span(semantic_kind="x" * 100000))
    assert store.query_spans()[0]["semantic_kind"] is None


def test_source_is_bounded_before_store_redaction(store, monkeypatch):
    import json
    from clawmetry import redaction
    original = redaction.redact_span
    observed = []
    def bounded(row):
        observed.append(row["source_metadata"])
        assert len(json.dumps(row["source_metadata"])) < 1000
        return original(row)
    monkeypatch.setattr(redaction, "redact_span", bounded)
    store.ingest_span(span(source_metadata={"resource": {"large": "x"*70000}}))
    assert observed and observed[0]["content_limited"]
    assert history(store, "span_detail")["span"]["source_metadata"]["content_limited"]
