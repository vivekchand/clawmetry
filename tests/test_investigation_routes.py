"""Investigation HTTP uses the q/1 shape and reports failed reads honestly."""
import pytest
from flask import Flask

from tests import test_incident_lifecycle as lifecycle

server = lifecycle.server
store = lifecycle.store
from routes import investigations as route


@pytest.fixture
def client():
    app = Flask(__name__)
    app.register_blueprint(route.bp_investigations)
    return app.test_client()


def test_read_dispatch_preserves_scope_and_cursor(client, monkeypatch):
    calls = []
    def dispatch(shape, args):
        calls.append((shape, args))
        return {"rows": [], "coverage": {"node_reachable": True}}
    monkeypatch.setattr(route, "_dispatch", dispatch)
    result = client.get('/api/investigation?session_id=codex%3Aa&runtime=codex&node_id=n&cursor=c')
    assert result.status_code == 200
    assert calls == [("investigation", {"session_id": "codex:a", "runtime": "codex", "node_id": "n", "cursor": "c"})]


def test_failed_store_read_is_unavailable_not_empty_success(client, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("private path must not leak")
    monkeypatch.setattr(route, "_dispatch", broken)
    result = client.get('/api/guard/incidents')
    assert result.status_code == 503
    assert result.json["available"] is False
    assert result.json["coverage"]["node_reachable"] is False
    assert b"private path" not in result.data


def test_acknowledgement_blocks_cross_site_and_non_boolean_input(client):
    url = '/api/guard/incidents/inc_' + 'a' * 32 + '/acknowledge'
    assert client.post(url, json={"acknowledged": True}, headers={"Origin": "https://other.test"}).status_code == 403
    assert client.post(url, json={"acknowledged": "false"}).status_code == 400


def test_shared_contract_is_content_scoped_and_daemon_allowlisted():
    from clawmetry.query_contract import QUERY_CONTRACT
    from routes.local_query import _DAEMON_METHODS
    for shape in ("incidents", "investigation", "activity", "error_groups", "session_catalog"):
        assert QUERY_CONTRACT[shape]["trust"] == "e2e"
        assert QUERY_CONTRACT[shape]["scope"] == "read:content"
        assert QUERY_CONTRACT[shape]["backing"] in _DAEMON_METHODS
    assert "acknowledge_incident" in _DAEMON_METHODS


def test_activity_dispatches_through_the_daemon_method_endpoint(store, monkeypatch):
    from routes import local_query
    monkeypatch.setattr(local_query, '_store', lambda: store)
    app = Flask(__name__)
    app.register_blueprint(local_query.bp_local_query)
    response = app.test_client().post('/__local_query__/query_activity', json={
        'kwargs': {'runtime': 'codex', 'node_id': 'node-a'}})
    assert response.status_code == 200
    assert response.json['result']['rows'] == []
    assert response.json['result']['cursor']


def test_sandbox_logs_keep_the_single_method_proxy_contract(monkeypatch):
    from routes import local_query
    calls = []
    def proxy(method, **kwargs):
        calls.append((method, kwargs))
        return [{'id': 'audit-entry'}]
    monkeypatch.setattr(local_query, 'local_store_via_daemon', proxy)
    app = Flask(__name__)
    app.register_blueprint(local_query.bp_local_query)
    response = app.test_client().get('/api/local/sandbox-logs/demo?limit=25')
    assert response.status_code == 200
    assert response.json == {'events': [{'id': 'audit-entry'}], 'sandbox': 'demo'}
    assert calls == [('query_events', {'event_type': 'sandbox.audit_log', 'agent_id': 'demo', 'limit': 25})]


def test_pending_investigation_and_activity_use_real_encrypted_daemon_contract(store, monkeypatch):
    import base64
    import json

    from clawmetry import sync
    from routes import local_query
    sent = []
    def missing(*args):
        raise FileNotFoundError('test has no daemon socket')
    monkeypatch.setattr(local_query, '_proxy_dispatch', missing)
    monkeypatch.setattr(local_query, '_store', lambda: store)
    monkeypatch.setattr(sync, '_post', lambda path, payload, token: sent.append((path, payload)))
    key = base64.urlsafe_b64encode(bytes(range(32))).decode().rstrip('=')
    scope = {"node_id": 'node-a', "runtime": 'codex', "session_id": 'codex:session'}
    store.ingest(dict(id='event', agent_type='codex', event_type='tool_result',
                      ts='2026-10-02T10:00:00Z', data={'text': 'private result'}, **{k:v for k,v in scope.items() if k != 'runtime'}))
    store._flush_now()
    requests = [{'id': str(i), 'shape': shape, 'args': scope, 'cache_key': 'opaque-' + shape}
                for i, shape in enumerate(['incidents', 'investigation', 'activity'])]
    sync._dispatch_pending_queries({"api_key": 'test-only', "encryption_key": key, "node_id": 'node-a'}, requests)
    assert len(sent) == 3
    for path, payload in sent:
        assert path == '/ingest/cache' and payload['ttl'] == 15
        assert 'private result' not in json.dumps(payload)
        decoded = sync.decrypt_payload(payload['blob'], key)
        assert decoded['_shape'] == payload['shape']
        if payload['shape'] != 'incidents':
            assert decoded['rows'][0]['id'] == 'event'
            assert decoded['scope'] == scope
        if payload['shape'] == 'activity':
            assert decoded['cursor'] and decoded['brain_events'][0]['eventId'] == 'event'


def test_sse_checkpoints_after_batch_and_releases_slot(monkeypatch):
    import sys
    from types import SimpleNamespace

    from routes import activity
    calls = []
    monkeypatch.setitem(sys.modules, 'dashboard', SimpleNamespace(
        _acquire_stream_slot=lambda key: True,
        _release_stream_slot=lambda key: calls.append(key), SSE_MAX_SECONDS=60))
    monkeypatch.setattr(activity, '_dispatch', lambda shape, args: {
        'brain_events': [{'eventId': 'a', 'time': 'now'}], 'cursor': 'committed-position'})
    app = Flask(__name__)
    app.add_url_rule('/stream', view_func=activity.brain_stream)
    with app.test_request_context('/stream'):
        response = activity.brain_stream()
        iterator = iter(response.response)
        assert next(iterator).startswith('event: connected')
        assert next(iterator).startswith('data: ')
        assert next(iterator).startswith('id: committed-position\nevent: checkpoint')
        response.close()
    assert calls == ['brain']


def test_persisted_activity_preserves_the_recorded_tool_name():
    from routes.brain import _stored_brain_events
    rows = _stored_brain_events([
        {'id': 'call', 'event_type': 'tool_call', 'session_id': 'codex:s', 'agent_type': 'codex', 'node_id': 'node-a',
         'data': {'tool_name': 'exec', 'tool_calls': [{'name': 'exec', 'arguments': {}}]}},
        {'id': 'message', 'event_type': 'message', 'session_id': 'codex:s', 'data': {'text': 'hello'}},
        {'id': 'native', 'event_type': 'assistant', 'session_id': 'openclaw-session',
         'data': {'message': {'role': 'assistant', 'content': [
             {'type': 'tool_use', 'id': 'read-a', 'name': 'Read', 'input': {}},
             {'type': 'tool_use', 'id': 'read-b', 'name': 'Read', 'input': {}},
         ]}}},
    ])
    assert rows[0]['tool'] == 'exec'
    assert (rows[0]['runtime'], rows[0]['nodeId']) == ('codex', 'node-a')
    assert not rows[1].get('tool')
    assert rows[2]['type'] == 'ASSISTANT'
    assert rows[2]['toolCalls'] == [{'id': 'read-a', 'name': 'Read'}, {'id': 'read-b', 'name': 'Read'}]


def _brain_stream_setup(monkeypatch, dispatch_fn, *, sse_max=60):
    """Return (app, releases_list) with dashboard stubbed and dispatch patched."""
    import sys
    from types import SimpleNamespace
    from routes import activity
    releases = []
    monkeypatch.setitem(sys.modules, 'dashboard', SimpleNamespace(
        _acquire_stream_slot=lambda key: True,
        _release_stream_slot=lambda key: releases.append(key),
        SSE_MAX_SECONDS=sse_max))
    monkeypatch.setattr(activity, '_dispatch', dispatch_fn)
    app = Flask(__name__)
    app.add_url_rule('/stream', view_func=activity.brain_stream)
    return app, releases


def _collect_sse(response):
    """Drain a Flask Response object (SSE) until StopIteration."""
    chunks = []
    for chunk in response.response:
        chunks.append(chunk if isinstance(chunk, bytes) else chunk.encode())
    return b''.join(chunks).decode()


def test_slot_released_exactly_once_on_close_after_iteration(monkeypatch):
    app, releases = _brain_stream_setup(monkeypatch,
        lambda shape, args: {'brain_events': [{'id': 'e'}], 'cursor': 'c', 'has_more': False},
        sse_max=60)
    with app.test_request_context('/stream'):
        resp = app.view_functions['brain_stream']()
        it = iter(resp.response)
        next(it)  # connected
        next(it)  # data
        next(it)  # checkpoint
        resp.close()  # triggers call_on_close; finally also runs on GeneratorExit
    assert releases.count('brain') == 1


def test_non_dict_page_emits_unavailable_and_stops(monkeypatch):
    from routes import activity
    app, releases = _brain_stream_setup(monkeypatch,
        lambda shape, args: ['not', 'a', 'dict'])
    with app.test_request_context('/stream'):
        resp = app.view_functions['brain_stream']()
        text = _collect_sse(resp)
    assert 'event: unavailable' in text
    assert 'event: connected' not in text
    assert releases.count('brain') == 1


def test_non_list_brain_events_treated_as_empty(monkeypatch):
    app, releases = _brain_stream_setup(monkeypatch,
        lambda shape, args: {'brain_events': 'not-a-list', 'cursor': 'c', 'has_more': False},
        sse_max=0.01)  # tiny budget so the loop exits after one iteration
    with app.test_request_context('/stream'):
        resp = app.view_functions['brain_stream']()
        text = _collect_sse(resp)
    assert 'event: connected' in text
    # Only connected payload and checkpoint payload — no chars from iterating the string.
    data_lines = [l for l in text.splitlines() if l.startswith('data: ')]
    assert len(data_lines) == 2


def test_cursor_newlines_stripped_from_sse_id_frame(monkeypatch):
    app, _ = _brain_stream_setup(monkeypatch,
        lambda shape, args: {'brain_events': [], 'cursor': 'cur\r\nsor', 'has_more': False},
        sse_max=0.01)
    with app.test_request_context('/stream'):
        resp = app.view_functions['brain_stream']()
        text = _collect_sse(resp)
    assert 'id: cursor' in text
    id_value = text.split('id: ')[1].split('\n')[0]
    assert '\r' not in id_value and '\n' not in id_value


def test_resync_once_then_unavailable_on_second_resync(monkeypatch):
    from routes import activity
    call_count = [0]
    def dispatch(shape, args):
        call_count[0] += 1
        return {'resync_required': True}
    app, releases = _brain_stream_setup(monkeypatch, dispatch)
    with app.test_request_context('/stream?cursor=stale'):
        resp = app.view_functions['brain_stream']()
        text = _collect_sse(resp)
    assert 'event: resync' in text
    assert 'event: unavailable' in text
    assert releases.count('brain') == 1
    assert call_count[0] == 2  # one for original cursor, one for cursor=None


def test_activity_endpoint_returns_503_on_non_dict_dispatch(monkeypatch):
    from routes import activity
    monkeypatch.setattr(activity, '_dispatch', lambda shape, args: [1, 2, 3])
    app = Flask(__name__)
    app.register_blueprint(activity.bp_activity)
    resp = app.test_client().get('/api/activity')
    assert resp.status_code == 503
    assert resp.json['available'] is False


def test_sleep_bounded_by_remaining_sse_budget(monkeypatch):
    slept = []
    def fake_sleep(s):
        slept.append(s)
    monkeypatch.setattr('time.sleep', fake_sleep)
    app, _ = _brain_stream_setup(monkeypatch,
        lambda shape, args: {'brain_events': [], 'cursor': 'c', 'has_more': False},
        sse_max=0.01)
    with app.test_request_context('/stream'):
        resp = app.view_functions['brain_stream']()
        _collect_sse(resp)
    for s in slept:
        assert 0.0 <= s <= 2.0


@pytest.mark.parametrize('session,agent_type,expected', [
    ('codex:session', 'main', 'codex'), ('bare-session', 'codex', 'codex'),
    ('bare-session', 'main', 'openclaw'), ('bare-session', 'subagent', 'openclaw'),
    ('bare-session', 'cron', 'openclaw'), ('bare-session', '', 'openclaw'),
])
def test_activity_projection_uses_the_query_contract_runtime(session, agent_type, expected):
    from routes.brain import _stored_brain_events
    row = _stored_brain_events([{'id': 'call', 'event_type': 'tool_call',
                                'session_id': session, 'agent_type': agent_type, 'data': {}}])[0]
    assert row['runtime'] == expected
