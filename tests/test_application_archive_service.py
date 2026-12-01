"""Explicit activation and fresh per-send consent, using isolated writer state."""
import hashlib,json
import pytest
from clawmetry import application_archive_service as service
from tests.test_application_history import store,span  # noqa:F401
from tests.test_application_archive_builder import NS,SECRET,BINDING
from tests.test_application_archive_publisher import Cloud

@pytest.fixture(scope='session',autouse=True)
def server():yield None


def connection():
    return {'namespace':service.namespace(BINDING),'binding':BINDING,'account_hash':hashlib.sha256(b'cm_test').hexdigest()}


def test_untouched_and_paused_nodes_never_create_network_clients(store,monkeypatch):
    monkeypatch.setattr(service,'ArchiveClient',lambda *a,**k:pytest.fail('disabled network'))
    assert service.tick(store,lambda:pytest.fail('disabled config'))['state']=='paused'
    store.archive_configure(connection(),store.archive_begin_setup()['intent'])
    assert store.archive_status()['enabled']
    assert store.archive_pause()=={'configured':True,'enabled':False}
    assert service.tick(store,lambda:pytest.fail('paused config'))['state']=='paused'


def test_setup_acknowledgement_is_required_and_records_no_secret(store,monkeypatch):
    from clawmetry import endpoints
    monkeypatch.setattr(endpoints,'ingest_url',lambda:BINDING['endpoint'])
    config={'node_id':'test-node','api_key':'cm_test','encryption_key':SECRET}
    class Setup:
        def __init__(self,provider,endpoint):self.provider=provider
        def consent(self):return 'explicit-intent'
        def enable(self,node,version,**kwargs):
            assert kwargs['consent_version']=='explicit-intent' and not kwargs['restart']
            assert self.provider()==config
            return {**BINDING,'retention_days':7}
    monkeypatch.setattr(service,'ArchiveClient',Setup)
    result=service.configure(store,lambda:config)
    assert result['state']=='enabled'
    raw=store.get_node_setting(service.SETTING)
    assert SECRET not in raw and 'cm_test' not in raw
    assert json.loads(raw)==connection()
    assert store.archive_status()['enabled']


def test_account_or_pause_change_during_publication_prevents_the_next_send(store,monkeypatch):
    item=connection();store.archive_configure(item,store.archive_begin_setup()['intent'])
    store.ingest_span(span('a','request',100))
    config={'node_id':'test-node','api_key':'cm_test','encryption_key':SECRET}
    class GuardedCloud(Cloud):
        def __init__(self,provider,endpoint,**kwargs):super().__init__();self.provider=provider
        def scope(self):self.provider();return super().scope()
        def upload(self,obj):
            config['api_key']='cm_changed'
            self.provider()
            pytest.fail('A changed account uploaded ciphertext')
    monkeypatch.setattr(service,'ArchiveClient',GuardedCloud)
    result=service.tick(store,lambda:config)
    assert result['state']=='paused'
    assert store.archive_pending(item['namespace'])


def test_proxy_failure_does_not_report_successful_pause(monkeypatch,capsys):
    from types import SimpleNamespace
    from routes import local_query
    monkeypatch.setattr(local_query,'local_store_via_daemon',lambda *a,**k:None)
    assert service.command(SimpleNamespace(history_action='pause',as_json=False))==1
    assert 'could not complete' in capsys.readouterr().out


def test_pause_during_enable_supersedes_the_inflight_setup_intent(store,monkeypatch):
    from clawmetry import endpoints
    monkeypatch.setattr(endpoints,'ingest_url',lambda:BINDING['endpoint'])
    config={'node_id':'test-node','api_key':'cm_test','encryption_key':SECRET}
    class PausedSetup:
        def __init__(self,*args):pass
        def consent(self):return 'explicit-intent'
        def enable(self,*args,**kwargs):
            store.archive_pause()
            return {**BINDING,'retention_days':7}
    monkeypatch.setattr(service,'ArchiveClient',PausedSetup)
    from clawmetry.application_archive_transport import ArchiveTransportError
    with pytest.raises(ArchiveTransportError) as error:service.configure(store,lambda:config)
    assert error.value.reason=='local_pause'
    assert store.archive_status()['enabled'] is False
    assert store._fetch('SELECT COUNT(*) FROM application_archive_bindings',[])[0][0]==0


def test_pause_during_upload_preserves_binding_and_explicit_resume(store,monkeypatch):
    item=connection();store.archive_configure(item,store.archive_begin_setup()['intent'])
    store.ingest_span(span('a','request',100))
    config={'node_id':'test-node','api_key':'cm_test','encryption_key':SECRET}
    class PausingCloud(Cloud):
        def __init__(self,provider,*args,**kwargs):super().__init__();self.provider=provider
        def upload(self,obj):
            store.archive_pause();self.provider()
            pytest.fail('A paused publisher sent content')
    monkeypatch.setattr(service,'ArchiveClient',PausingCloud)
    assert service.tick(store,lambda:config)['state']=='paused'
    assert store.archive_changes(item['namespace'])['binding']==BINDING
    store.archive_configure(item,store.archive_begin_setup()['intent'])
    assert store.archive_status()['enabled']


def test_terminal_remote_revocation_remains_paused_on_subsequent_ticks(store,monkeypatch):
    item=connection();store.archive_configure(item,store.archive_begin_setup()['intent'])
    config={'node_id':'test-node','api_key':'cm_test','encryption_key':SECRET}
    class RevokedCloud(Cloud):
        def __init__(self,*args,**kwargs):super().__init__();self.head['status']='revoked'
    monkeypatch.setattr(service,'ArchiveClient',RevokedCloud)
    assert service.tick(store,lambda:config)['state']=='paused'
    assert service.tick(store,lambda:config)['state']=='paused'


def test_pause_during_consent_prevents_the_later_enable_send(store,monkeypatch):
    from clawmetry import endpoints
    from clawmetry.application_archive_transport import ArchiveTransportError
    monkeypatch.setattr(endpoints,'ingest_url',lambda:BINDING['endpoint'])
    config={'node_id':'test-node','api_key':'cm_test','encryption_key':SECRET}
    class DuringConsent:
        def __init__(self,provider,*args):self.provider=provider
        def consent(self):store.archive_pause();return 'stale-intent'
        def enable(self,*args,**kwargs):
            self.provider()
            pytest.fail('A superseded setup enabled its remote epoch')
    monkeypatch.setattr(service,'ArchiveClient',DuringConsent)
    with pytest.raises(ArchiveTransportError) as error:service.configure(store,lambda:config)
    assert error.value.reason=='local_pause'
    assert not store.archive_status()['enabled']


def test_old_worker_cannot_overwrite_a_new_setup_status(store,monkeypatch):
    item=connection();store.archive_configure(item,store.archive_begin_setup()['intent'])
    store.ingest_span(span('a','request',100))
    config={'node_id':'test-node','api_key':'cm_test','encryption_key':SECRET}
    class NewSetup(Cloud):
        def __init__(self,provider,*args,**kwargs):super().__init__();self.provider=provider
        def upload(self,obj):
            store.archive_configure(item,store.archive_begin_setup()['intent'])
            self.provider()
            pytest.fail('An older intent continued publishing')
    monkeypatch.setattr(service,'ArchiveClient',NewSetup)
    assert service.tick(store,lambda:config)['state']=='paused'
    status=store.archive_status()
    assert status['enabled'] and status['status']['state']=='preparing'


def test_status_read_failure_is_unavailable_instead_of_successfully_paused(store,monkeypatch):
    original=store._conn
    class Broken:
        def execute(self,*args,**kwargs):raise RuntimeError('unreadable writer')
    monkeypatch.setattr(store,'_conn',Broken())
    with pytest.raises(RuntimeError,match='unreadable'):store.archive_status()
    monkeypatch.setattr(store,'_conn',original)


def test_pause_preserves_the_acknowledged_epoch_for_a_fresh_explicit_restart(store,monkeypatch):
    from clawmetry import endpoints
    import uuid
    item=connection();store.archive_configure(item,store.archive_begin_setup()['intent']);store.archive_pause()
    config={'node_id':'test-node','api_key':'cm_test','encryption_key':SECRET}
    monkeypatch.setattr(endpoints,'ingest_url',lambda:BINDING['endpoint'])
    class Restart:
        def __init__(self,provider,*args):self.provider=provider
        def consent(self):return 'fresh-explicit-intent'
        def enable(self,*args,**kwargs):
            self.provider()
            assert kwargs['restart'] is True and kwargs['expected_epoch']==BINDING['epoch']
            return {**BINDING,'epoch':str(uuid.uuid4()),'retention_days':7}
    monkeypatch.setattr(service,'ArchiveClient',Restart)
    assert service.configure(store,lambda:config,restart=True)['state']=='enabled'
    current=json.loads(store.get_node_setting(service.SETTING))
    assert current['binding']['epoch']!=BINDING['epoch']
    assert store.archive_status()['enabled']
