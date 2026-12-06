"""Actual publisher and durable retry boundaries; no robot or remote calls."""
import copy
import json

import pytest

from tests.test_system_snapshot_dlq import _reload_local_store, _reload_sync


@pytest.fixture
def publisher(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('CLAWMETRY_HOME', str(tmp_path / '.clawmetry'))
    ls = _reload_local_store(tmp_path, monkeypatch)
    sync = _reload_sync(monkeypatch)
    from clawmetry import config, extensions
    monkeypatch.setattr(config, 'is_cloud_disabled', lambda: False)
    monkeypatch.setattr(sync, '_sync_allowed', lambda: True)
    monkeypatch.setattr(sync, 'INGEST_URL', 'https://actual-upload.test')
    monkeypatch.setattr(sync, 'load_config', lambda: {'api_key':'cm_other_disk_account','node_id':'different-disk-node'})
    robotics = {'runs': [
        {'run_id':'private-granted-vacuum', 'start':{'data':{'local_only':True}}},
        {'run_id':'private-string-flag', 'start':{'data':{'local_only':'true'}}},
        {'run_id':'normal-robot', 'start':{'data':{'local_only':False}}},
    ], 'cloud_sharing':{'roborock_status':True}, 'inventory':{'devices':[]}}
    scopes, posted = [], []
    def call(event, payload=None, default=None, **kwargs):
        if event == 'robotics.snapshot':
            scopes.append(payload.get('cloud_scope'))
            return robotics
        return default
    monkeypatch.setattr(extensions, 'call', call)
    monkeypatch.setattr(sync, '_post', lambda path, body, key, **kwargs: posted.append((path,body,key)))
    cfg = {'api_key':'cm_actual_upload','node_id':'actual-node','encryption_key':sync.generate_encryption_key()}
    paths = {'workspace':str(tmp_path),'sessions_dir':str(tmp_path)}
    yield sync, cfg, paths, robotics, scopes, posted, ls
    try:
        ls.get_store().stop(flush=False)
    except Exception:
        pass


def test_actual_upload_scope_reaches_plugin_but_never_serializes(publisher):
    sync, cfg, paths, robotics, scopes, posted, _ = publisher
    assert sync.sync_system_snapshot(cfg, {'spending':{}}, paths) == 1
    assert scopes == [{'api_key':cfg['api_key'],'node_id':cfg['node_id'],'endpoint':sync.INGEST_URL}]
    _, envelope, actual_key = posted[-1]
    assert actual_key == cfg['api_key'] and envelope['node_id'] == cfg['node_id']
    decoded = sync.decrypt_payload(envelope['blob'], cfg['encryption_key'])
    assert decoded['robotics'] == robotics
    assert cfg['api_key'] not in json.dumps(decoded) and 'cloud_scope' not in decoded


@pytest.mark.parametrize('replay_key', ['cm_different_account','cm_actual_upload'])
def test_encryption_retry_cannot_replay_a_prior_robot_grant(publisher, monkeypatch, replay_key):
    sync, cfg, paths, robotics, _, posted, ls = publisher
    before = copy.deepcopy(robotics)
    encrypt = sync.encrypt_payload
    monkeypatch.setattr(sync, 'encrypt_payload', lambda *args: (_ for _ in ()).throw(RuntimeError('test encryption failure')))
    assert sync.sync_system_snapshot(cfg, {'spending':{}}, paths) == 0
    assert not posted
    queued = ls.get_store().dlq_list()
    assert len(queued) == 1
    safe = json.loads(queued[0]['payload_json'])
    assert [run['run_id'] for run in safe['robotics']['runs']] == ['normal-robot']
    assert safe['robotics']['cloud_sharing']['roborock_status'] is False
    assert safe['robotics']['inventory'] == robotics['inventory']
    assert robotics == before
    assert cfg['api_key'] not in queued[0]['payload_json'] and 'cloud_scope' not in safe
    # A retry must not need any old grant, even under the same account after
    # revocation. A fresh ordinary snapshot will check the current grant.
    monkeypatch.setattr(sync, 'encrypt_payload', encrypt)
    new_key = sync.generate_encryption_key()
    assert sync._dlq_replay(api_key=replay_key, enc_key=new_key) == 1
    decoded = sync.decrypt_payload(posted[-1][1]['blob'], new_key)
    assert posted[-1][2] == replay_key
    assert [run['run_id'] for run in decoded['robotics']['runs']] == ['normal-robot']
