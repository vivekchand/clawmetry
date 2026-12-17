"""History boundaries and continuation against isolated daemon-owned DuckDB."""
import importlib

import pytest

from clawmetry.application_history import explicit_conversation


@pytest.fixture(scope="session", autouse=True)
def server():
    """Isolated store/protocol checks never boot the installed gateway."""
    yield None


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAWMETRY_LOCAL_STORE_PATH", str(tmp_path / "history.duckdb"))
    import clawmetry.local_store as ls
    importlib.reload(ls)
    monkeypatch.setattr(ls, "_daemon_registered", lambda: False)
    ls._reset_singleton_for_tests()
    s = ls.get_store()
    yield s
    s.stop(flush=True)
    ls._reset_singleton_for_tests()


def span(sid, tid, ts, app="app", cid=None, **extra):
    value = dict(span_id=sid, trace_id=tid, start_ts=ts, end_ts=ts + 1,
                 name="answer", agent_type=app, session_id=cid or app + ":trace:" + tid)
    if cid:
        value["attributes"] = {"gen_ai.conversation.id": cid}
    value.update(extra)
    return value


def query(store, **extra):
    args = dict(agent_type="app", since_ms=100000, until_ms=200000, view="traces", limit=50)
    args.update(extra)
    return store.query_application_history(**args)


def test_conversation_evidence_not_compatibility_id():
    assert explicit_conversation({"session_id": "app:trace:abc"}) == (None, None)
    assert explicit_conversation({"attributes": {"session.id": "thread"}}) == ("thread", "span:session.id")
    assert explicit_conversation({}, {"gen_ai.conversation.id": "thread"}) == ("thread", "resource:gen_ai.conversation.id")
    assert explicit_conversation({"attributes": {"session.id": "child"}},
                                 {"gen_ai.conversation.id": "parent"}) == ("parent", "resource:gen_ai.conversation.id")


def test_complete_trace_half_open_boundaries_and_nullable_usage(store):
    store.ingest_spans_batch([
        span("a", "selected", 100, cid="thread"),
        span("b", "selected", 210, cost_usd=.03, token_count=12),
        span("c", "before", 99), span("d", "before", 110),
        span("e", "end", 200),
    ])
    result = query(store)
    assert [r["trace_id"] for r in result["items"]] == ["selected"]
    trace = result["items"][0]
    assert trace["span_count"] == 2
    assert trace["cost_usd"] == .03
    assert trace["duration_ms"] == 111000
    assert trace["conversation_id"] == "thread"
    assert trace["cost_recorded_spans"] == 1
    assert trace["tokens_input"] is None


def test_sessions_separate_apps_and_use_period_membership(store):
    store.ingest_spans_batch([
        span("a", "first", 90, cid="same"),
        span("b", "second", 110, cid="same"),
        span("c", "third", 120, cid="same"),
        span("d", "other", 130, app="other", cid="same"),
        span("e", "ungrouped", 140),
    ])
    result = query(store, view="sessions")
    assert len(result["items"]) == 1
    assert result["items"][0]["trace_count"] == 2
    assert result["items"][0]["cost_usd"] is None
    assert result["ungrouped_traces"] == 1
    assert result["totals_scope"] == "selected_period"
    whole = query(store, since_ms=0, conversation_id="same")
    assert len(whole["items"]) == 3


def test_immutable_cursor_equal_times_late_updates_and_scope(store):
    store.ingest_spans_batch([span(str(n), "t" + str(n), 110) for n in range(4)])
    first = query(store, limit=2)
    store.ingest_span(span("new", "new", 120))
    store.ingest_span(span("3", "t3", 110, cost_usd=100))
    second = query(store, limit=2, cursor=first["next_cursor"])
    assert [r["trace_id"] for r in first["items"] + second["items"]] == ["t3", "t2", "t1", "t0"]
    assert first["items"][0]["cost_usd"] is None
    assert first["as_of_ms"] == second["as_of_ms"]
    assert query(store, agent_type="other", limit=2, cursor=first["next_cursor"])["refresh_required"]
    assert query(store, limit=2, cursor=first["next_cursor"] + "bad")["refresh_required"]
    assert query(store, until_ms=190000, limit=2, cursor=first["next_cursor"])["refresh_required"]


def test_expired_cursor_requires_refresh(store, monkeypatch):
    import clawmetry.application_history as history
    store.ingest_spans_batch([span(str(n), str(n), 110) for n in range(2)])
    first = query(store, limit=1)
    now = history.time.time()
    monkeypatch.setattr(history.time, "time", lambda: now + history.SNAPSHOT_TTL + 1)
    assert query(store, limit=1, cursor=first["next_cursor"])["refresh_required"]


def test_conflicting_conversation_ids_do_not_join_arbitrary_session(store):
    store.ingest_spans_batch([span("a", "t", 110, cid="one"), span("b", "t", 111, cid="two")])
    result = query(store)
    assert result["items"][0]["conversation_conflict"]
    assert result["items"][0]["conversation_id"] is None
    assert query(store, view="sessions")["items"] == []


def test_no_conversation_span_retains_legacy_dedup_hash(store):
    from clawmetry.local_store import _content_hash, _span_row
    value = span("a", "t", 110)
    legacy = _span_row(value)[:29]
    assert store.ingest_spans_batch([value]) == 1
    assert store._fetch("SELECT content_hash FROM spans WHERE span_id = 'a'", [])[0][0] == _content_hash(legacy)
    assert store.ingest_spans_batch([value]) == 0


@pytest.mark.parametrize("extra", [dict(since_ms="nan"), dict(until_ms=float("inf")),
                                  dict(since_ms=True), dict(until_ms=1), dict(agent_type=""),
                                  dict(view="invalid")])
def test_invalid_query_is_rejected(store, extra):
    with pytest.raises(ValueError):
        query(store, **extra)


def test_legacy_backfill_is_bounded_checkpointed_and_uses_retained_evidence(store):
    import json
    store.ingest_spans_batch([span(str(n), "t" + str(n), 110) for n in range(3)])
    # Model an upgraded database: resource evidence was never in attributes.
    store._conn.execute("DELETE FROM application_history_state WHERE key='conversation_backfill_complete'")
    store._conn.execute("UPDATE spans SET attributes = ? WHERE span_id = '0'",
                        [json.dumps({"session.id": "old-thread"}).encode()])
    assert store.backfill_span_conversations(limit=1) == 1
    assert store._fetch("SELECT conversation_id FROM spans WHERE span_id='0'", [])[0][0] == "old-thread"
    assert not query(store)["conversation_backfill_complete"]
    assert store.backfill_span_conversations(limit=1) == 1
    assert store.backfill_span_conversations(limit=1) == 1
    assert store.backfill_span_conversations(limit=1) == 0
    assert query(store, limit=49)["conversation_backfill_complete"]
    assert store.backfill_span_conversations() == 0


def test_received_conversation_identity_is_not_collapsed_by_pii_redaction(store):
    store.ingest_spans_batch([
        span("a", "a", 110, conversation_id="first@example.com", conversation_source="resource:session.id"),
        span("b", "b", 120, conversation_id="second@example.com", conversation_source="resource:session.id"),
    ])
    result = query(store, view="sessions")
    assert len(result["items"]) == 2


def test_index_late_update_and_span_moves_replace_old_contribution(store):
    value = span('a', 'first', 110, cost_usd=1)
    store.ingest_span(value)
    value['cost_usd'] = 2
    store.ingest_span(value)
    assert query(store)['items'][0]['cost_usd'] == 2
    value.update(agent_type='other', trace_id='second')
    store.ingest_span(value)
    assert query(store, limit=49)['items'] == []
    assert query(store, agent_type='other')['items'][0]['cost_usd'] == 2


def test_detail_is_scoped_complete_and_payload_is_bounded(store):
    store.ingest_spans_batch([
        span('a', 't', 110, cid='session', input={'text':'retained'}, cost_usd=.01),
        span('b', 't', 210, output='x'*70000, attributes={'large_field':'x'*70000}),
        span('c', 't', 130, app='other', input='other app content'),
    ])
    detail = query(store, view='trace_detail', trace_id='t')
    assert detail['available']
    assert detail['summary']['span_count'] == 2
    assert detail['summary']['duration_ms'] == 101000
    assert [s['span_id'] for s in detail['spans']] == ['a','b']
    assert detail['spans'][0]['detail'] == ''  # Header query does not load bodies.
    full = query(store, view='span_detail', trace_id='t', span_id='a')
    assert full['span']['input'] == {'text':'retained'}
    large = query(store, view='span_detail', trace_id='t', span_id='b')['span']
    assert 'exceeds history content limit' in large['output']
    assert large['attributes']['clawmetry.history.content_limited']
    assert not query(store, view='span_detail', trace_id='t', span_id='c')['available']


def test_index_bootstrap_is_idempotent_for_legacy_rows(store):
    store.ingest_span(span('a','t',110))
    store._conn.execute('DELETE FROM application_history_traces')
    store._conn.execute("DELETE FROM application_history_state WHERE key='trace_index_complete'")
    assert query(store)['items'] == []
    store.initialize_application_history()
    # Expire the deliberate short read cache to observe the new index.
    from clawmetry.application_history import _cache
    _cache(store).entries.clear()
    assert len(query(store)['items']) == 1
    assert query(store)['history_index_complete']
    before = store._fetch('SELECT revision_ns FROM application_history_traces', [])
    store.initialize_application_history()
    assert before == store._fetch('SELECT revision_ns FROM application_history_traces', [])


def test_legacy_redacted_identifiers_are_not_joined_into_one_session(store):
    from clawmetry.redaction import redact_span
    import json
    store.ingest_spans_batch([span('a','a',110),span('b','b',120)])
    store._conn.execute("DELETE FROM application_history_state WHERE key='conversation_backfill_complete'")
    for sid, value in [('a','first@example.com'),('b','second@example.com')]:
        attrs=redact_span({'attributes':{'session.id':value}})['attributes']
        store._conn.execute('UPDATE spans SET attributes=? WHERE span_id=?',[json.dumps(attrs).encode(),sid])
    store.backfill_span_conversations()
    assert query(store,view='sessions')['items']==[]
    assert query(store)['ungrouped_traces']==2


def test_rescrub_replaces_summary_and_invalidates_retained_pages(store, monkeypatch):
    monkeypatch.setenv('CLAWMETRY_REDACT','0')
    store.ingest_spans_batch([span('a','a',110,name='Contact first@example.com'),span('b','b',120)])
    before=query(store,limit=1)
    assert before['next_cursor']
    monkeypatch.delenv('CLAWMETRY_REDACT')
    result=store.rescrub_spans(apply=True)
    assert result['changed']>=1
    refreshed=query(store,limit=2)
    assert 'first@example.com' not in str(refreshed)
    assert query(store,limit=1,cursor=before['next_cursor'])['refresh_required']
    assert 'first@example.com' not in str(store._fetch('SELECT title FROM application_history_traces',[]))


def test_conversation_preparation_completeness_is_conservative_and_frozen(store):
    import json
    store.ingest_spans_batch([span('a','a',110,cid='one'),span('b','b',120,cid='two'),span('c','c',130)])
    store._conn.execute("DELETE FROM application_history_state WHERE key='conversation_backfill_complete'")
    store._conn.execute("UPDATE spans SET attributes=? WHERE span_id='c'",[json.dumps({'session.id':'legacy'}).encode()])
    first=query(store,view='sessions',limit=1)
    assert first['total']==2
    assert not first['total_is_complete']
    assert not query(store,conversation_id='legacy')['total_is_complete']
    assert query(store)['total_is_complete']  # Unfiltered trace membership needs no conversation.
    while store.backfill_span_conversations(): pass
    continued=query(store,view='sessions',limit=1,cursor=first['next_cursor'])
    assert continued['total']==2
    assert not continued['total_is_complete']
    assert continued['as_of_ms']==first['as_of_ms']
    fresh=query(store,view='sessions',limit=49)
    assert fresh['total']==3
    assert fresh['total_is_complete']


def test_history_scope_values_are_bound_not_sql_fragments(store):
    store.ingest_span(span('a','a',110,cid='one'))
    injected="app' OR 1=1 --"
    assert query(store,agent_type=injected)['items']==[]
    assert not query(store,view='trace_detail',trace_id="a' OR 1=1 --")['available']
    assert not query(store,view='span_detail',trace_id='a',span_id="a' OR 1=1 --")['available']
    assert query(store)['items'][0]['trace_id']=='a'


def _profile_history_write(store, tmp_path, rows):
    """Capture the executing aggregate, across both supported profile layouts."""
    import json

    raw_connection = store._conn
    profiles = []

    class ProfileWriter:
        def __getattr__(self, name):
            return getattr(raw_connection, name)

        def execute(self, sql, params=None):
            if sql.lstrip().startswith('INSERT INTO application_history_traces'):
                path = tmp_path / ('refresh-' + str(len(profiles)) + '.json')
                raw_connection.execute("PRAGMA enable_profiling='json'")
                raw_connection.execute("SET profiling_output = ?", [str(path)])
                try:
                    result = raw_connection.execute(sql, params or [])
                    result.fetchall()  # Finish the actual INSERT profile.
                finally:
                    raw_connection.execute('PRAGMA disable_profiling')
                profiles.append(json.loads(path.read_text()))
                return result
            return raw_connection.execute(sql, params or [])

    store._conn = ProfileWriter()
    try:
        written = store.ingest_spans_batch(rows)
    finally:
        store._conn = raw_connection
    assert profiles, 'The regression must exercise the real writer aggregate.'
    scans = []

    def visit(node):
        if node.get('extra_info', {}).get('Table', '').split('.')[-1] == 'spans':
            scans.append(node)
        for child in node.get('children', []):
            visit(child)

    for profile in profiles:
        visit(profile)
        for operator in profile.get('operator', []):
            visit(operator)
    assert scans, 'Actual physical raw-span scans must be inspected.'
    return written, scans


@pytest.mark.parametrize("members", [100, 4096])
def test_selective_writer_refresh_does_not_scan_unrelated_history(store, tmp_path, members):
    """Profile the executed writer INSERT, with enough matches to defeat IN scans."""
    total = 250000 + 64 * members
    store._conn.execute("""
        INSERT INTO spans(span_id, trace_id, agent_type, name, start_ts, end_ts,
                          cost_usd, token_count, status, model, ts, created_at)
        SELECT 'history-perf-span-' || i, 'history-perf-trace-' || (i // ?),
               'app', 'answer', 110.0 + i * 0.00001, 111.0 + i * 0.00001,
               0.01, 2, 'ok', 'fixture-model', 110.0 + i * 0.00001, 0
        FROM range(?) r(i)
    """, [members, total])
    if members > 1024:
        # A normal upgraded store already has complete summaries. Rebuild that
        # fixture once before profiling mutations, not during the measured write.
        store._conn.execute("DELETE FROM application_history_state WHERE key='trace_index_complete'")
        store.initialize_application_history()
    written, scans = _profile_history_write(store, tmp_path, [
        span('history-perf-span-' + str(i * members),
             'history-perf-trace-' + str(i), 110, cost_usd=1, token_count=4)
        for i in range(64)
    ])
    assert written == 64
    visited = sum(node.get('operator_rows_scanned', node.get('rows_scanned', 0)) for node in scans)
    if members == 100:
        # ART may also visit the64replacedMVCCslots, but no unrelated history.
        assert visited <= 64 * (members + 1)
        assert all(node['extra_info'].get('Type') == 'Index Scan' for node in scans)
    else:
        # High-fanout traces share one scan, never64scans of retained history.
        assert visited <= total + 64
        assert sum(node['extra_info'].get('Type') == 'Sequential Scan' for node in scans) <= 1
    for node in scans:
        assert not set(node['extra_info'].get('Projections', [])) & {
            'input', 'output', 'attributes', 'events', 'links'}
    ids = ['history-perf-trace-' + str(i) for i in range(64)]
    rows = store._fetch('SELECT span_count, token_count, cost_usd FROM application_history_traces WHERE trace_id IN (' + ','.join('?' for _ in ids) + ')', ids)
    assert len(rows) == 64
    for count, tokens, cost in rows:
        assert count == members
        assert tokens == members * 2 + 2
        assert cost == pytest.approx(1 + .01 * (members - 1))


def test_first_large_batch_groups_without_existing_summary(store, tmp_path):
    rows = [span('first-large-' + str(i), 'first-trace-' + str(i // 1024),
                 110 + i * .00001, token_count=1, cost_usd=0)
            for i in range(2048)]
    written, scans = _profile_history_write(store, tmp_path, rows)
    assert written == 2048
    assert len(scans) == 1, 'First large traces should share one complete source scan.'
    assert store._fetch('SELECT span_count, token_count, cost_usd FROM application_history_traces ORDER BY trace_id', []) == [
        (1024, 1024, 0), (1024, 1024, 0)]


@pytest.mark.parametrize("value,expected", [
    ("A plain retrieval query", "A plain retrieval query"),
    ('[{"document":"retained"}]', [{"document":"retained"}]),
    ('"a JSON string"', "a JSON string"),
    ('42', 42), ('true', True), ('null', None),
    ('[{"excerpt":"redacted \\[email]"}]', '[{"excerpt":"redacted \\[email]"}]'),
    ('  exact whitespace\n', '  exact whitespace\n'),
    ('NaN', 'NaN'),
    ('Infinity', 'Infinity'),
    ('-Infinity', '-Infinity'),
    ('{"score":NaN}', '{"score":NaN}'),
    ('1e400', '1e400'),
    ('{"score":1e400}', '{"score":1e400}'),
    ('', ''), (b'bad \xff UTF8', None),
])
def test_selected_content_retains_text_and_json_without_guessing_structured_fields(store, value, expected):
    # AC-PHX-OI-101.3: real selected-operation payloads use raw UTF8 for text.
    observed = None if isinstance(value, bytes) else value
    store.ingest_span(span('content', 'text-request', 110, input=observed, output=observed))
    if isinstance(value, bytes):
        # Corrupt persisted bytes must exercise the reader, not ingestion privacy.
        store._conn.execute("UPDATE spans SET input=?, output=? WHERE span_id='content'", [value, value])
    detail = query(store, view='span_detail', trace_id='text-request', span_id='content')['span']
    assert detail['input'] == expected
    assert detail['output'] == expected
    assert detail['attributes'] is None


@pytest.mark.parametrize("value", [b"not JSON", b"NaN", b"Infinity", b"-Infinity", b'{"score":NaN}', b"1e400", b'{"score":1e400}'])
def test_text_fallback_does_not_accept_corrupt_structured_metadata(store, value):
    store.ingest_span(span('content', 'text-request', 110))
    for field in ('attributes', 'events', 'links', 'source_metadata'):
        store._conn.execute('UPDATE spans SET '+field+"=? WHERE span_id='content'", [value])
    detail = query(store, view='span_detail', trace_id='text-request', span_id='content')['span']
    assert all(detail[field] is None for field in ('attributes', 'events', 'links', 'source_metadata'))


def test_validate_args_guards_bool_nonfinite_limit_nonstring_view_and_blank_ids():
    from clawmetry.application_history import validate_args

    base = {"agent_type": "app", "since_ms": 0, "until_ms": 1000}
    assert validate_args({**base, "limit": float("inf")})["limit"] == 50
    assert validate_args({**base, "limit": float("-inf")})["limit"] == 50
    assert validate_args({**base, "limit": True})["limit"] == 50
    assert validate_args({**base, "limit": "0"})["limit"] == 1
    assert validate_args({**base, "view": ""})["view"] == "traces"

    for bad in (
        {"view": False},
        {"view": 0},
        {"view": []},
        {"view": "trace_detail", "trace_id": "   "},
        {"view": "span_detail", "trace_id": "t1", "span_id": " \t "},
    ):
        with pytest.raises(ValueError):
            validate_args({**base, **bad})


def test_explicit_conversation_guards_malformed_containers_and_redacted_placeholders():
    assert explicit_conversation(None) == (None, None)
    assert explicit_conversation({"attributes": {}}, resource="not-a-dict") == (None, None)
    assert explicit_conversation(
        {"conversation_id": "[REDACTED]", "conversation_source": "span:session.id"}
    ) == (None, None)
    assert explicit_conversation(
        {
            "conversation_id": "user-[email]",
            "conversation_source": "span:session.id",
            "attributes": {"conversation.id": "real-thread"},
        }
    ) == ("real-thread", "span:conversation.id")
    assert explicit_conversation(
        {"conversation_id": "t-1", "conversation_source": "   "}
    ) == (None, None)


def test_decode_memoryview_and_reject_tampered_non_base64_cursor(store):
    from clawmetry.application_history import decode_span_content

    assert decode_span_content(memoryview(b'{"k": 1}')) == {"k": 1}
    assert decode_span_content(memoryview(b"plain text"), allow_text=True) == "plain text"

    store.ingest_spans_batch([span(str(n), "t" + str(n), 110 + n) for n in range(3)])
    first = query(store, limit=1)
    assert first["next_cursor"]
    tampered = query(store, limit=1, cursor=first["next_cursor"] + "!!!!")
    assert tampered["refresh_required"] is True


def test_nonfinite_trace_metrics_timestamps_and_malformed_session_rows(store):
    from clawmetry.application_history import _sessions, format_trace_detail

    store.ingest_span(span("s1", "t-nan", 110, cid="conv-1", cost_usd=1.25))
    store._conn.execute(
        "UPDATE application_history_traces "
        "SET end_ts = CAST('NaN' AS DOUBLE), cost_usd = CAST('Infinity' AS DOUBLE) "
        "WHERE trace_id = 't-nan'"
    )
    listed = query(store)["items"]
    assert len(listed) == 1
    assert listed[0]["duration_ms"] is None
    assert listed[0]["cost_usd"] is None

    detail = query(store, view="trace_detail", trace_id="t-nan")
    assert detail["summary"]["duration_ms"] is None
    assert detail["summary"]["total_cost_usd"] is None

    rendered = format_trace_detail(
        [],
        {
            "agent_type": "app",
            "title": "bad",
            "start_ts": float("nan"),
            "end_ts": float("inf"),
            "span_count": 1,
            "token_count": 0,
            "cost_usd": float("nan"),
            "tokens_recorded_spans": 0,
            "cost_recorded_spans": 0,
            "model": None,
            "model_count": 0,
            "error_count": 0,
        },
        "t-bad",
        coverage={},
        now=float("nan"),
    )
    assert rendered["summary"]["duration_ms"] is None
    assert rendered["summary"]["total_cost_usd"] is None

    grouped = _sessions([
        {
            "conversation_id": "c1",
            "title": "Later title",
            "start_ms": 2000,
            "span_count": None,
            "error_count": True,
            "cost_usd": float("nan"),
            "token_count": 10,
        },
        {
            "conversation_id": "c1",
            "title": "",
            "start_ms": 3000,
            "span_count": 2,
            "error_count": 1,
            "cost_usd": 0.5,
            "token_count": None,
        },
    ])
    assert len(grouped) == 1
    assert grouped[0]["start_ms"] == 2000
    assert grouped[0]["last_ms"] == 3000
    assert grouped[0]["title"] == "Later title"
    assert grouped[0]["span_count"] == 2
    assert grouped[0]["error_count"] == 1
    assert grouped[0]["cost_usd"] == pytest.approx(0.5)
    assert grouped[0]["token_count"] == 10


def test_snapshot_cache_does_not_reuse_future_entry_after_clock_step_back(store, monkeypatch):
    import clawmetry.application_history as history

    clock = [1000.0]
    monkeypatch.setattr(history.time, "time", lambda: clock[0])
    store.ingest_span(span("s1", "t1", 110))
    first = query(store)
    assert len(first["items"]) == 1

    store.ingest_span(span("s2", "t2", 120))
    clock[0] = 900.0
    refreshed = query(store)
    assert len(refreshed["items"]) == 2

    clock[0] = 900.0006
    cached_a = query(store)
    store.ingest_span(span("s3", "t3", 130))
    cached_b = query(store)
    assert cached_b["as_of_ms"] == cached_a["as_of_ms"]
    assert len(cached_b["items"]) == 2
