"""Writer capture -> encrypted pages -> ready receipts -> durable root checkpoint."""
import uuid
import pytest
from clawmetry.application_archive_builder import prepare
from clawmetry.application_archive_protocol import ArchiveCipher,key_version
from tests.test_application_history import store,span  # noqa:F401

NS='a'*64
SECRET='builder-test-key'
BINDING={'scope_id':str(uuid.uuid4()),'epoch':str(uuid.uuid4()),'key_version':key_version(SECRET,'test-node'),
         'node_id':'test-node','endpoint':'https://app.clawmetry.com'}


@pytest.fixture(scope='session',autouse=True)
def server():
    yield None


def commit(store):
    pending=store.archive_pending(NS)
    for obj in pending['objects']:
        store.archive_record_ready(NS,pending['publication_id'],obj['object_id'],
            {'object_id':obj['object_id'],'generation':'1234567890','expires_at':obj['expires_at'],'ready':True})
    store.archive_commit_publication(NS,pending['publication_id'],{**BINDING,'head_id':pending['root_id'],
                                     'revision':str(int(pending['expected_revision'])+1)})
    return pending


def test_builder_roundtrips_a_scoped_conversation_and_current_headers(store):
    store.archive_bind(NS,BINDING)
    store.ingest_spans_batch([span('a','first',100,cid='talk',input={'text':'question'}),
                             span('b','second',170,cid='talk',model='recorded-model',tokens_input=13)])
    publication=prepare(store,NS,SECRET,retention_days=7,now=200)
    pending=store.archive_pending(NS)
    assert pending['publication_id']==publication
    assert len(pending['objects'])<=12
    c=ArchiveCipher(SECRET,'test-node',BINDING)
    root=next(o for o in pending['objects'] if o['object_id']==pending['root_id'])
    catalog=c.open('catalog',root['object_id'],root['ciphertext'],now=200)['data']
    assert catalog['entries'][0]['value']['agent_type']=='app'
    assert catalog['metadata']['source']=='encrypted_archive'
    for obj in pending['objects']:
        assert b'question' not in obj['ciphertext'] and b'recorded-model' not in obj['ciphertext']
    commit(store)
    record=store.archive_record(NS,'app','second')
    assert record['summary']['conversation_id']=='talk'
    assert record['summary']['tokens_input']==13
    assert record['summary']['cost_usd'] is None
    assert store.archive_changes(NS)['changes']==[]


def test_late_move_replaces_old_minute_and_preserves_original_trace_expiry(store):
    store.archive_bind(NS,BINDING)
    store.ingest_span(span('a','first',100,output={'text':'before'}))
    prepare(store,NS,SECRET,retention_days=7,now=200);first=commit(store)
    old=store.archive_record(NS,'app','first')
    store.ingest_span(span('a','first',300,output={'text':'after'}))
    prepare(store,NS,SECRET,retention_days=7,now=400);second=commit(store)
    new=store.archive_record(NS,'app','first')
    assert old['minute']==1 and new['minute']==5
    assert new['expires_at']==300+7*86400
    assert store.archive_directory(NS,['requests','app','1','root']) is None
    assert store.archive_directory(NS,['requests','app','5','root'])
    retired={r[0] for r in store._fetch('SELECT object_id FROM application_archive_retirements',[])}
    assert old['object_id'] in retired and first['root_id'] in retired
    assert new['object_id'] not in retired and second['root_id'] not in retired


def test_quiet_archive_expiry_enqueues_once_and_removes_all_directory_references(store):
    store.archive_bind(NS,BINDING)
    store.ingest_span(span('a','first',100))
    prepare(store,NS,SECRET,retention_days=7,now=200);commit(store)
    expiry=100+7*86400
    assert store.archive_expire(NS,now=expiry)==1
    assert store.archive_expire(NS,now=expiry)==0
    prepare(store,NS,SECRET,retention_days=7,now=expiry+1)
    pending=store.archive_pending(NS)
    assert len(pending['objects'])==1
    commit(store)
    assert store.archive_record(NS,'app','first') is None
    assert not store._fetch("SELECT 1 FROM application_archive_directories WHERE partition_key<>'[\"catalog\",\"root\"]'",[])


def test_large_capture_never_advances_over_unprepared_source_changes(store):
    store.archive_bind(NS,BINDING)
    store.ingest_spans_batch([span(str(i),f'request-{i}',100+i) for i in range(5)])
    prepare(store,NS,SECRET,retention_days=7,now=200)
    assert len(store.archive_changes(NS)['changes'])==5
    commit(store)
    assert len(store.archive_changes(NS)['changes'])==1


def test_expired_pending_bytes_are_retired_without_skipping_source_changes(store):
    store.archive_bind(NS,BINDING)
    store.ingest_span(span('a','first',100))
    prepare(store,NS,SECRET,retention_days=7,now=200)
    pending=store.archive_pending(NS)
    remote={**BINDING,'head_id':None,'revision':'0'}
    assert store.archive_abandon_expired(NS,remote,now=300) is False
    assert store.archive_abandon_expired(NS,remote,now=100+7*86400+1) is True
    assert store.archive_pending(NS) is None
    assert store.archive_changes(NS)['source_position']==0
    assert store.archive_changes(NS)['changes'][0]['trace_id']=='first'
    retired={row[0] for row in store._fetch('SELECT object_id FROM application_archive_retirements',[])}
    assert retired=={obj['object_id'] for obj in pending['objects']}
    assert store.archive_begin_retirement(NS)['object_id'] in retired


def test_lost_remote_root_ack_is_reconciled_before_expired_publication_rebuild(store):
    store.archive_bind(NS,BINDING)
    store.ingest_span(span('a','first',100))
    prepare(store,NS,SECRET,retention_days=7,now=200)
    pending=store.archive_pending(NS)
    for obj in pending['objects']:
        store.archive_record_ready(NS,pending['publication_id'],obj['object_id'],
            {'object_id':obj['object_id'],'generation':'1234567890','expires_at':obj['expires_at'],'ready':True})
    remote={**BINDING,'head_id':pending['root_id'],'revision':'1'}
    now=201+7*86400
    assert store.archive_abandon_expired(NS,remote,now=now) is True
    current=store.archive_changes(NS)
    assert current['root_id']==pending['root_id'] and current['remote_revision']=='1'
    assert current['source_position']>0  # remote root is a durable acknowledgement
    assert store.archive_record(NS,'app','first') is not None
    assert store.archive_begin_retirement(NS) is None  # pending head still owns its children
    prepare(store,NS,SECRET,retention_days=7,now=now)
    newer=store.archive_pending(NS)
    assert newer['expected_revision']=='1' and newer['root_id']!=pending['root_id']
    assert len(newer['objects'])==1  # expired request never becomes fresh content
    commit(store)
    assert store.archive_changes(NS)['source_position']>0


def test_lost_ack_recovery_keeps_valid_published_requests_while_newer_backlog_drains(store):
    store.archive_bind(NS,BINDING)
    store.ingest_spans_batch([span('a','expires-first',100),span('b','still-valid',200)])
    prepare(store,NS,SECRET,retention_days=7,now=250)
    pending=store.archive_pending(NS)
    for obj in pending['objects']:
        store.archive_record_ready(NS,pending['publication_id'],obj['object_id'],
            {'object_id':obj['object_id'],'generation':'1234567890','expires_at':obj['expires_at'],'ready':True})
    remote={**BINDING,'head_id':pending['root_id'],'revision':'1'}
    store.ingest_spans_batch([span('c','new-c',300),span('d','new-d',400)])
    store.ingest_span(span('b','still-valid',200,cost_usd=7))
    now=100+7*86400+1
    assert store.archive_abandon_expired(NS,remote,now=now) is True
    retained=store.archive_record(NS,'app','still-valid')
    assert retained and retained['expires_at']>now
    prepare(store,NS,SECRET,retention_days=7,now=now,batch_size=2)
    commit(store)
    # The bounded next batch contains C,D. B's newer correction remains pending,
    # and its previously acknowledged record must still be in the current graph.
    assert store.archive_record(NS,'app','still-valid')==retained
    assert 'still-valid' in {row['trace_id'] for row in store.archive_changes(NS)['changes']}
    retired={row[0] for row in store._fetch('SELECT object_id FROM application_archive_retirements',[])}
    assert retained['object_id'] not in retired


def test_unsupported_recorded_time_does_not_permanently_block_valid_history(store):
    store.archive_bind(NS,BINDING)
    store.ingest_spans_batch([span('bad','far-future',1e20),span('good','real-time',100)])
    prepare(store,NS,SECRET,retention_days=7,now=200)
    pending=store.archive_pending(NS)
    c=ArchiveCipher(SECRET,'test-node',BINDING)
    root=next(o for o in pending['objects'] if o['object_id']==pending['root_id'])
    data=c.open('catalog',root['object_id'],root['ciphertext'],now=200)['data']
    assert data['metadata']['omitted_invalid_timestamps']==1
    commit(store)
    assert store.archive_record(NS,'app','real-time')
    assert store.archive_record(NS,'app','far-future') is None
    assert store.archive_changes(NS)['changes']==[]


def test_archive_tree_headers_and_selected_content_share_the_connected_renderer_contract(store):
    store.archive_bind(NS,BINDING)
    store.ingest_span(span('a','request',100,input={'text':'question'},output={'text':'answer'}))
    prepare(store,NS,SECRET,retention_days=7,now=200)
    pending=store.archive_pending(NS)
    obj=next(o for o in pending['objects'] if o['expires_at']==100+7*86400)
    data=ArchiveCipher(SECRET,'test-node',BINDING).open('trace',obj['object_id'],obj['ciphertext'],now=200)['data']
    assert data['detail']['trace_id']=='request'
    assert data['detail']['spans'][0]['detail']==''
    assert data['detail']['spans'][0]['output']==''
    assert data['spans'][0]['input']=={'text':'question'}
    assert data['spans'][0]['output']=={'text':'answer'}
    assert data['detail']['coverage']['detail_is_current'] is False


def test_catalog_split_preserves_acknowledged_timestamp_coverage_limit(store,monkeypatch):
    import clawmetry.application_archive_index as index
    monkeypatch.setattr(index,'LEAF_LIMIT',3)
    store.archive_bind(NS,BINDING)
    store.ingest_span(span('bad','far-future',1e20))
    prepare(store,NS,SECRET,retention_days=7,now=200);commit(store)
    store.ingest_spans_batch([span(str(i),f'request-{i}',110+i,app=f'app-{i}') for i in range(4)])
    prepare(store,NS,SECRET,retention_days=7,now=200,batch_size=8)
    pending=store.archive_pending(NS)
    root=next(o for o in pending['objects'] if o['object_id']==pending['root_id'])
    data=ArchiveCipher(SECRET,'test-node',BINDING).open('catalog',root['object_id'],root['ciphertext'],now=200)['data']
    assert data['leaf'] is False
    assert data['metadata']['timestamp_coverage_limited'] is True
