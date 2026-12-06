"""The real local route consumes stored collector evidence without discovery."""
import time
import json

import pytest

from tests.test_agent_inventory import app_and_store, _iso, _wait_flush


@pytest.fixture
def local_roster(app_and_store, monkeypatch, tmp_path):
    app, ls, route = app_and_store
    from clawmetry import sync, process_control, runtime_presence
    from clawmetry.adapters import registry
    config_file = tmp_path / 'node-config.json'
    config_file.write_text(json.dumps({'node_id': 'agent+test'}))
    monkeypatch.setattr(sync, 'CONFIG_FILE', config_file)
    monkeypatch.setattr(sync, '_build_runtime_summary', lambda: {'codex': {'sessions': 3}})
    monkeypatch.setattr(sync, '_outcomes_slice_for_snapshot', lambda **kw: {})
    monkeypatch.setattr(sync, '_collect_activity_counters_today', lambda **kw: {})
    monkeypatch.setattr(sync, '_build_tool_catalog_slice', lambda: {})
    calls = []
    monkeypatch.setattr(sync, '_build_billing_payload', lambda *args: calls.append('billing') or {})
    config_reads = []
    original_load = sync.load_config
    def load_config():
        config_reads.append(True)
        return original_load()
    monkeypatch.setattr(sync, 'load_config', load_config)
    monkeypatch.setattr(registry, 'detect_all', lambda: calls.append('adapter') or [])
    monkeypatch.setattr(process_control, 'live_sessions', lambda: calls.append('process') or [])
    monkeypatch.setattr(runtime_presence, 'observed', lambda: calls.append('presence') or {})
    return app.test_client(), ls.get_store(), route, calls, config_reads


def _heartbeat(store, runtime, *, node='agent+test', **extra):
    store.ingest_heartbeat({'node_id': node, 'ts': _iso(time.time()),
                            'detected_runtimes': [runtime], **extra})
    _wait_flush(store)


def test_actual_route_uses_current_node_persisted_evidence_without_scans(local_roster, monkeypatch):
    client, store, route, calls, config_reads = local_roster
    observed_at = time.time() - 3
    _heartbeat(store, {'id': 'codex', 'label': 'Codex', 'sessions': 500,
                       'presence': {'state': 'present', 'roles': ['cli'], 'observed_at': observed_at}},
               billing={'node_id': 'agent+test', 'runtimes': {'codex': {'mode': 'metered', 'label': 'API'}}})
    # A newer heartbeat from another node must never supply this node's state.
    _heartbeat(store, {'id': 'codex', 'presence': {'state': 'not_observed',
                                                'observed_at': time.time()}}, node='other-node')
    original = route._ls_call
    queries = []
    def query(method, **kwargs):
        if method == 'query_heartbeats':
            queries.append(kwargs)
        return original(method, **kwargs)
    monkeypatch.setattr(route, '_ls_call', query)
    body = client.get('/api/inventory?runtime=codex').get_json()
    row = body['agents'][0]
    assert row['running'] is True and row['runningKnown'] is True
    assert row['presence'] == {'state': 'present', 'roles': ['cli'], 'observed_at': observed_at}
    assert row['sessions'] == 3  # Recorded sessions, not detected files or processes.
    assert row['billingMode'] == 'metered' and row['billingLabel'] == 'API'
    assert queries == [{'node_id': 'agent+test', 'limit': 1, 'include_data': True}]
    assert len(config_reads) == 1  # Current-node identity only; no billing config lookup.
    assert calls == []
    assert client.get('/api/inventory').get_json()['processesLive'] is None
    assert len(config_reads) == 2  # One identity read per request.
    assert calls == []


@pytest.mark.parametrize('state,offset,known,running', [
    ('present', -91, False, None), ('present', 30, False, None),
    ('unknown', -3, False, None), ('garbled', -3, False, None),
    ('not_observed', -3, True, False),
])
def test_expired_future_and_unknown_evidence_never_claim_presence(local_roster, state, offset, known, running):
    client, store, _, calls, _ = local_roster
    at = time.time() + offset
    _heartbeat(store, {'id': 'codex', 'running': True,
                       'presence': {'state': state, 'roles': ['cli'], 'observed_at': at}})
    row = client.get('/api/inventory').get_json()['agents'][0]
    assert row['runningKnown'] is known and row['running'] is running
    assert row['presence']['observed_at'] == at
    assert row['presence']['state'] == ('not_observed' if known else 'unknown')
    assert calls == []


@pytest.mark.parametrize('presence', [None, {}, {'state': 'present', 'observed_at': True},
                                     {'state': 'present', 'observed_at': 'now'}])
def test_legacy_or_invalid_timestamp_is_unknown(local_roster, presence):
    client, store, _, calls, _ = local_roster
    _heartbeat(store, {'id': 'codex', 'running': True, 'presence': presence})
    row = client.get('/api/inventory').get_json()['agents'][0]
    assert row['running'] is None and row['runningKnown'] is False
    assert row['presence']['state'] == 'unknown'
    assert calls == []


@pytest.mark.parametrize('failure', [False, True])
def test_missing_or_failed_heartbeat_read_stays_unknown(local_roster, monkeypatch, failure):
    client, _, route, calls, _ = local_roster
    original = route._ls_call
    def query(method, **kwargs):
        if method == 'query_heartbeats':
            if failure:
                raise RuntimeError('unavailable')
            return []
        return original(method, **kwargs)
    monkeypatch.setattr(route, '_ls_call', query)
    row = client.get('/api/inventory').get_json()['agents'][0]
    assert row['running'] is None and row['presence']['state'] == 'unknown'
    assert calls == []


def test_fresh_process_without_sessions_is_visible_and_scoped(local_roster):
    client, store, _, calls, _ = local_roster
    _heartbeat(store, {'id': 'devin', 'label': 'Devin', 'sessions': 0,
                       'presence': {'state': 'present', 'roles': ['app'], 'observed_at': time.time()}})
    body = client.get('/api/inventory?runtime=devin').get_json()
    assert body['total'] == 1 and body['agents'][0]['agentKey'] == 'devin'
    assert body['agents'][0]['sessions'] == 0
    assert body['agents'][0]['running'] is True
    assert client.get('/api/inventory?runtime=cursor').get_json() == {'agents': [], 'total': 0}
    assert calls == []


def test_missing_identity_never_falls_back_to_another_nodes_heartbeat(local_roster, monkeypatch):
    client, store, route, calls, _ = local_roster
    from clawmetry import sync
    _heartbeat(store, {'id': 'codex', 'presence': {'state': 'present', 'observed_at': time.time()}},
               node='other-node')
    sync.CONFIG_FILE.unlink()
    original = route._ls_call
    heartbeat_reads = []
    def query(method, **kwargs):
        if method == 'query_heartbeats':
            heartbeat_reads.append(kwargs)
        return original(method, **kwargs)
    monkeypatch.setattr(route, '_ls_call', query)
    body = client.get('/api/inventory').get_json()
    assert body['nodeId'] == '' and body['agents'][0]['running'] is None
    assert heartbeat_reads == [] and calls == []


def test_stale_heartbeat_billing_is_unknown_even_with_fresh_process_evidence(local_roster):
    client, store, _, calls, _ = local_roster
    _heartbeat(store, {'id': 'codex', 'presence': {'state': 'present', 'observed_at': time.time()}},
               ts=_iso(time.time() - 300), billing={'runtimes': {'codex': {'mode': 'subscription'}}})
    row = client.get('/api/inventory').get_json()['agents'][0]
    assert row['running'] is True and 'billingMode' not in row
    assert calls == []


def test_local_only_collector_persists_observations_without_egress(local_roster, monkeypatch):
    _, store, _, _, _ = local_roster
    from clawmetry import sync
    at = time.time() - 2
    detected = [{'id': 'codex', 'sessions': 0, 'presence': {
        'state': 'present', 'roles': ['cli'], 'observed_at': at}}]
    monkeypatch.setattr(sync, '_detect_runtimes_for_heartbeat', lambda: detected)
    posts = []
    monkeypatch.setattr(sync, '_post', lambda *a, **k: posts.append(a))
    sync.record_local_heartbeat({'node_id': 'agent+test'})
    _wait_flush(store)
    row = store.query_heartbeats(node_id='agent+test', limit=1, include_data=True)[0]
    assert row['data']['local_only'] is True
    assert row['data']['detected_runtimes'] == detected
    assert posts == []
