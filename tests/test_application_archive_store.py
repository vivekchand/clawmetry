"""Durable journal/outbox boundaries; no model, cloud or user store involved."""
import hashlib
import uuid

import pytest

from tests.test_application_history import store,span  # noqa:F401 isolated DuckDB fixture

NS='a'*64
BINDING={'scope_id':str(uuid.uuid4()),'epoch':str(uuid.uuid4()),'key_version':'d'*64,
         'node_id':'test-node','endpoint':'https://app.clawmetry.com'}


@pytest.fixture(scope='session',autouse=True)
def server():
    yield None


def object_(text):
    data=(text+'0'*28).encode()
    return {'object_id':hashlib.sha256(data).hexdigest(),'ciphertext':data,'expires_at':None}


def prepare(s):
    source=s.archive_begin_capture(NS)
    leaf,root=object_('leaf'),object_('root')
    changes=[{**entry,'record':{'object_id':leaf['object_id'],'minute':1,'summary':{'trace_id':entry['trace_id']}}}
             for entry in source['changes']]
    position=max((entry['position'] for entry in source['changes']),default=source['source_position'])
    publication=s.archive_prepare_publication(NS,capture_id=source['capture_id'],source_position=position,root_id=root['object_id'],
        objects=[leaf,root],changes=changes,directories=[])
    return publication,leaf,root,position


def ready(s,publication,obj):
    s.archive_record_ready(NS,publication,obj['object_id'],{'object_id':obj['object_id'],'generation':'12345678901234567','ready':True,'expires_at':obj['expires_at']})


def receipt(root,revision='1'):
    return {**BINDING,'head_id':root['object_id'],'revision':revision}


def test_source_journal_is_transactional_and_independent_of_wall_clock(store,monkeypatch):
    store.archive_bind(NS,BINDING)
    import clawmetry.local_store as ls
    monkeypatch.setattr(ls.time,'time_ns',lambda:100)
    store.ingest_span(span('a','first',100))
    first=store._fetch('SELECT position FROM application_archive_dirty WHERE trace_id=?',['first'])[0][0]
    monkeypatch.setattr(ls.time,'time_ns',lambda:1)
    store.ingest_span(span('a','first',100,cost_usd=1))
    second=store._fetch('SELECT position FROM application_archive_dirty WHERE trace_id=?',['first'])[0][0]
    assert second>first
    from clawmetry.local_store import _txn
    with pytest.raises(RuntimeError):
        with store._write_lock,_txn(store._conn):
            store._record_application_archive_changes_locked([('app','rollback')])
            raise RuntimeError('source mutation failed')
    assert not store._fetch('SELECT 1 FROM application_archive_dirty WHERE trace_id=?',['rollback'])
    assert store._fetch('SELECT position FROM application_archive_head WHERE singleton=1',[])[0][0]==second


def test_identity_move_records_disappearance_and_destination(store):
    store.archive_bind(NS,BINDING)
    store.ingest_span(span('a','old',100))
    store.ingest_span(span('a','new',200,app='other'))
    changes=store.archive_changes(NS)['changes']
    assert {(c['agent_type'],c['trace_id']) for c in changes}=={('app','old'),('other','new')}
    assert store._fetch('SELECT COUNT(*) FROM application_history_traces WHERE agent_type=? AND trace_id=?',['app','old'])[0][0]==0


def test_prepared_ciphertext_survives_restarts_and_retries_without_drop(store):
    import clawmetry.local_store as ls
    store.ingest_span(span('a','first',100))
    store.archive_bind(NS,BINDING)
    publication,leaf,root,_=prepare(store)
    for _ in range(20):
        store.archive_record_retry(NS,leaf['object_id'])
    before=store.archive_pending(NS)
    assert before['objects'][0]['attempts']==20
    assert before['objects'][-1]['object_id']==root['object_id']
    store.stop(flush=True)
    ls._reset_singleton_for_tests()
    reopened=ls.get_store()
    try:
        after=reopened.archive_pending(NS)
        assert after==before
        assert after['publication_id']==publication
        assert {obj['ciphertext'] for obj in after['objects']}=={leaf['ciphertext'],root['ciphertext']}
    finally:
        reopened.stop(flush=True)
        ls._reset_singleton_for_tests()


def test_acknowledgement_is_bound_and_cannot_advance_before_every_object(store):
    store.ingest_span(span('a','first',100))
    store.archive_bind(NS,BINDING)
    publication,leaf,root,position=prepare(store)
    for bad in (None,{}, {'ready':True,'object_id':leaf['object_id'],'generation':'0'},
                {'ready':True,'object_id':'e'*64,'generation':'1'}):
        with pytest.raises(ValueError):
            store.archive_record_ready(NS,publication,leaf['object_id'],bad)
    ready(store,publication,root)
    with pytest.raises(ValueError):
        store.archive_commit_publication(NS,publication,receipt(root))
    assert store.archive_changes(NS)['source_position']==0
    assert store.archive_pending(NS) is not None
    ready(store,publication,leaf)
    for key,value in (('scope_id',str(uuid.uuid4())),('epoch',str(uuid.uuid4())),('key_version','b'*64),('revision','2'),('head_id','c'*64)):
        with pytest.raises(ValueError):
            store.archive_commit_publication(NS,publication,{**receipt(root),key:value})
    store.archive_commit_publication(NS,publication,receipt(root))
    assert store.archive_pending(NS) is None
    assert store.archive_changes(NS)['source_position']==position
    assert store.archive_changes(NS)['changes']==[]
    assert store._fetch('SELECT object_id FROM application_archive_records',[])[0][0]==leaf['object_id']


def test_new_revision_stays_pending_after_older_publication_commits(store):
    store.ingest_span(span('a','first',100))
    store.archive_bind(NS,BINDING)
    publication,leaf,root,old=prepare(store)
    store.ingest_span(span('a','first',100,cost_usd=9))
    ready(store,publication,leaf);ready(store,publication,root)
    store.archive_commit_publication(NS,publication,receipt(root))
    pending=store.archive_changes(NS)['changes']
    assert len(pending)==1 and pending[0]['position']>old
    assert pending[0]['trace_id']=='first'


def test_preparation_cannot_skip_a_source_revision_or_publish_unprepared_directory(store):
    store.ingest_spans_batch([span('a','first',100),span('b','second',100)])
    store.archive_bind(NS,BINDING)
    capture=store.archive_begin_capture(NS)
    changes=capture['changes']
    root=object_('root')
    with pytest.raises(ValueError,match='captured source'):
        store.archive_prepare_publication(NS,capture_id=capture['capture_id'],source_position=changes[-1]['position'],root_id=root['object_id'],
            objects=[root],changes=[{**changes[-1],'record':None}],directories=[])
    with pytest.raises(ValueError,match='directory'):
        store.archive_prepare_publication(NS,capture_id=capture['capture_id'],source_position=changes[-1]['position'],root_id=root['object_id'],
            objects=[root],changes=[{**entry,'record':None} for entry in changes],
            directories=[{'partition':['catalog'],'body':{},'object_id':'c'*64}])
    assert store.archive_pending(NS) is None


def test_revoked_binding_cannot_resume_or_accept_an_old_ready_response(store):
    store.ingest_span(span('a','first',100))
    store.archive_bind(NS,BINDING)
    publication,leaf,root,_=prepare(store)
    store.archive_revoke_binding(NS)
    with pytest.raises(ValueError):
        store.archive_bind(NS,BINDING)
    with pytest.raises(ValueError):
        ready(store,publication,leaf)
    with pytest.raises(ValueError):
        store.archive_commit_publication(NS,publication,receipt(root))
    assert store.archive_pending(NS) is not None  # not silently discarded


def test_bounded_seed_discovers_retained_pre_upgrade_traces(store):
    store.ingest_spans_batch([span(str(n),str(n),100+n) for n in range(3)])
    # Emulate an upgrade where summaries predate archive dirty tracking.
    with store._write_lock:
        store._conn.execute('DELETE FROM application_archive_dirty')
    for _ in range(3):
        result=store.archive_seed(limit=1)
        assert result=={'complete':False,'scanned':1}
    assert store.archive_seed(limit=1)=={'complete':True,'scanned':0}
    store.archive_bind(NS,BINDING)
    assert len(store.archive_changes(NS)['changes'])==3
    assert store.archive_seed(limit=1)=={'complete':True,'scanned':0}


def test_unprepared_record_reference_cannot_advance_checkpoint(store):
    store.ingest_span(span('a','first',100));store.archive_bind(NS,BINDING)
    capture=store.archive_begin_capture(NS)
    root,leaf=object_('root'),object_('never uploaded leaf')
    change={**capture['changes'][0],'record':{'object_id':leaf['object_id'],'minute':1}}
    with pytest.raises(ValueError,match='unprepared or unacknowledged'):
        store.archive_prepare_publication(NS,capture_id=capture['capture_id'],source_position=capture['cutoff_position'],
            root_id=root['object_id'],objects=[root],changes=[change],directories=[])
    assert store.archive_pending(NS) is None
    assert store.archive_changes(NS)['source_position']==0
    # An acknowledgement in another binding cannot satisfy this namespace.
    with store._write_lock:
        store._conn.execute('INSERT INTO application_archive_ready(namespace,object_id,generation) VALUES (?,?,?)',['b'*64,leaf['object_id'],'1'])
    with pytest.raises(ValueError,match='unprepared or unacknowledged'):
        store.archive_prepare_publication(NS,capture_id=capture['capture_id'],source_position=capture['cutoff_position'],
            root_id=root['object_id'],objects=[root],changes=[change],directories=[])


def test_capture_ticket_rejects_invented_identity_and_wrong_cutoff(store):
    store.ingest_span(span('a','first',100));store.archive_bind(NS,BINDING)
    capture=store.archive_begin_capture(NS)
    root=object_('root')
    changes=[{**entry,'record':None} for entry in capture['changes']]
    for wrong_changes,cutoff in ((changes+[{'agent_type':'invented','trace_id':'invented','position':1,'record':None}],1),
                                 (changes,0)):
        with pytest.raises(ValueError):
            store.archive_prepare_publication(NS,capture_id=capture['capture_id'],source_position=cutoff,
                root_id=root['object_id'],objects=[root],changes=wrong_changes,directories=[])
    assert store.archive_changes(NS)['source_position']==0


def test_prior_acknowledgement_reuse_preserves_expiry(store):
    import time
    store.ingest_span(span('a','first',100));store.archive_bind(NS,BINDING)
    capture=store.archive_begin_capture(NS)
    expiry=time.time()+3600
    leaf,root=object_('leaf lifecycle'),object_('root lifecycle')
    leaf['expires_at']=expiry
    changes=[{**capture['changes'][0],'record':{'object_id':leaf['object_id'],'minute':1,'expires_at':expiry}}]
    publication=store.archive_prepare_publication(NS,capture_id=capture['capture_id'],source_position=capture['cutoff_position'],
        root_id=root['object_id'],objects=[leaf,root],changes=changes,directories=[])
    with pytest.raises(ValueError,match='expiry'):
        store.archive_record_ready(NS,publication,leaf['object_id'],{'object_id':leaf['object_id'],'ready':True,'generation':'1','expires_at':expiry+1})
    ready(store,publication,leaf);ready(store,publication,root)
    store.archive_commit_publication(NS,publication,receipt(root))
    store.ingest_span(span('a','first',100,cost_usd=1))
    captured=store.archive_begin_capture(NS)
    fresh_root=object_('fresh root lifecycle')
    changes=[{**captured['changes'][0],'record':{'object_id':leaf['object_id'],'minute':1,'expires_at':expiry+1}}]
    with pytest.raises(ValueError,match='unprepared or unacknowledged'):
        store.archive_prepare_publication(NS,capture_id=captured['capture_id'],source_position=captured['cutoff_position'],
            root_id=fresh_root['object_id'],objects=[fresh_root],changes=changes,directories=[])
    changes[0]['record']['expires_at']=expiry
    second=store.archive_prepare_publication(NS,capture_id=captured['capture_id'],source_position=captured['cutoff_position'],
        root_id=fresh_root['object_id'],objects=[fresh_root],changes=changes,directories=[])
    ready(store,second,fresh_root)
    store.archive_commit_publication(NS,second,receipt(fresh_root,'2'))
    assert store._fetch('SELECT object_id FROM application_archive_records',[])[0][0]==leaf['object_id']
    assert leaf['object_id'] not in {row[0] for row in store._fetch('SELECT object_id FROM application_archive_retirements',[])}


def test_correction_after_capture_stays_pending_and_old_references_retire_durably(store):
    store.ingest_span(span('a','first',100));store.archive_bind(NS,BINDING)
    first,old_leaf,old_root,_=prepare(store)
    ready(store,first,old_leaf);ready(store,first,old_root)
    store.archive_commit_publication(NS,first,receipt(old_root))
    store.ingest_span(span('a','first',100,cost_usd=1))
    capture=store.archive_begin_capture(NS)
    store.ingest_span(span('a','first',100,cost_usd=2))
    leaf,root=object_('changed leaf'),object_('changed root')
    change={**capture['changes'][0],'record':{'object_id':leaf['object_id'],'minute':1}}
    second=store.archive_prepare_publication(NS,capture_id=capture['capture_id'],source_position=capture['cutoff_position'],
        root_id=root['object_id'],objects=[leaf,root],changes=[change],directories=[])
    ready(store,second,leaf);ready(store,second,root)
    store.archive_commit_publication(NS,second,receipt(root,'2'))
    assert store.archive_changes(NS)['changes'][0]['position']>capture['cutoff_position']
    retired={row[0] for row in store._fetch('SELECT object_id FROM application_archive_retirements',[])}
    assert retired=={old_leaf['object_id'],old_root['object_id']}
    # The retirement intent is in the same commit as the changed reference,
    # before exact prepared ciphertext is removed from the local outbox.
    assert store.archive_pending(NS) is None
    assert store._fetch('SELECT COUNT(*) FROM application_archive_retirements',[])[0][0]==2


def test_payload_capture_matches_source_ticket_and_survives_later_change(store):
    store.ingest_span(span('a','first',100,input={'message':'before'},output={'reply':'answer'}))
    store.archive_bind(NS,BINDING)
    captured=store.archive_begin_capture(NS,with_payload=True)
    store.ingest_span(span('a','first',100,input={'message':'after'},cost_usd=7))
    trace=captured['traces'][0]
    assert trace['spans'][0]['input']=={'message':'before'}
    assert trace['summary']['cost_usd'] is None
    assert trace['change']==captured['changes'][0]
    assert store.archive_changes(NS)['changes'][0]['position']>captured['cutoff_position']


def test_payload_capture_is_bounded_and_exposes_omissions(store):
    from clawmetry.application_archive_capture import MAX_SPANS
    store.ingest_spans_batch([span(str(i),'first',100+i,input={'body':'x'*40000}) for i in range(MAX_SPANS+3)])
    store.archive_bind(NS,BINDING)
    captured=store.archive_begin_capture(NS,with_payload=True)['traces'][0]
    assert len(captured['spans'])==MAX_SPANS
    assert captured['coverage']['truncated'] is True
    assert captured['coverage']['content_limited'] is True
    assert all('Unavailable' in row['input'] for row in captured['spans'])
    assert captured['summary']['span_count']==MAX_SPANS+3


def test_capture_decodes_after_releasing_writer_lock(store,monkeypatch):
    import clawmetry.application_archive_capture as module
    original=module.decode
    observed=[]
    def decode(raw):
        acquired=store._write_lock.acquire(blocking=False)
        observed.append(acquired)
        if acquired:store._write_lock.release()
        return original(raw)
    monkeypatch.setattr(module,'decode',decode)
    store.ingest_span(span('a','first',100))
    store.archive_bind(NS,BINDING)
    store.archive_begin_capture(NS,with_payload=True)
    assert observed==[True]


def test_many_small_compressed_fields_have_a_running_expansion_budget():
    import json
    import tracemalloc
    from clawmetry.application_archive_capture import decode,FIELDS,BLOBS
    from clawmetry.ccr import compress
    raw=json.dumps('\U0001f600'*8180,ensure_ascii=False).encode()
    packed=compress(raw,force=True)
    headers={key:None for key in FIELDS}
    headers.update(trace_id='trace',agent_type='app',name='recorded',start_ts=100.,end_ts=101.)
    rows=[tuple({**headers,'span_id':str(i)}[key] for key in FIELDS)+(packed,)*len(BLOBS)+(False,)*len(BLOBS) for i in range(128)]
    captured=[{'change':{'agent_type':'app','trace_id':'trace','position':1},'summary':None,'rows':rows,'truncated':False}]
    tracemalloc.start()
    try:
        result=decode(captured)
        _,peak=tracemalloc.get_traced_memory()
    finally:tracemalloc.stop()
    assert result[0]['coverage']['content_limited'] is True
    assert len(json.dumps(result).encode())<2*1024*1024
    # Previously147MB despite just43.5KiB stored bytes. Wide headroom above
    # current2.7MB catches retaining all expanded fields before the final guard.
    assert peak<20*1024*1024


def test_wide_unicode_headers_cannot_block_a_trace_publication(store):
    import json
    from clawmetry.application_archive_protocol import MAX_JSON_BYTES
    wide='\U0001f600'*512
    fields={key:wide for key in ('agent_id','session_id','service_name','name','status_message','model','tool_name')}
    store.ingest_spans_batch([span(str(i),'wide',100+i,**fields) for i in range(128)])
    store.archive_bind(NS,BINDING)
    captured=store.archive_begin_capture(NS,with_payload=True)['traces'][0]
    assert captured['coverage']['truncated'] is True
    assert 0<len(captured['spans'])<128
    assert captured['summary']['span_count']==128
    assert len(json.dumps(captured,ensure_ascii=True).encode())<MAX_JSON_BYTES


def test_journal_starts_only_after_opt_in_and_continues_locally_while_revoked(store):
    store.ingest_span(span('a','before-opt-in',100))
    assert store._fetch('SELECT COUNT(*) FROM application_archive_dirty',[])[0][0]==0
    assert store._fetch('SELECT position FROM application_archive_head WHERE singleton=1',[])[0][0]==0
    store.archive_bind(NS,BINDING)
    assert [c['trace_id'] for c in store.archive_changes(NS)['changes']]==['before-opt-in']
    store.ingest_span(span('b','after-opt-in',200))
    assert len(store.archive_changes(NS)['changes'])==2
    store.archive_revoke_binding(NS)
    position=store._fetch('SELECT position FROM application_archive_head WHERE singleton=1',[])[0][0]
    store.ingest_span(span('c','after-revocation',300))
    assert store._fetch('SELECT position FROM application_archive_head WHERE singleton=1',[])[0][0]>position
    with pytest.raises(ValueError):store.archive_changes(NS)


def test_new_binding_rescans_activity_recorded_while_last_archive_was_revoked(store):
    store.archive_bind(NS,BINDING)
    store.ingest_span(span('a','old',200,app='zapp'))
    while not store.archive_seed()['complete']:pass
    store.archive_revoke_binding(NS)
    store.ingest_span(span('b','gap-before-cursor',100,app='aapp'))
    next_binding={**BINDING,'epoch':str(uuid.uuid4())}
    store.archive_bind('b'*64,next_binding)
    while not store.archive_seed()['complete']:pass
    changes=store.archive_changes('b'*64)['changes']
    assert {row['trace_id'] for row in changes}=={'old','gap-before-cursor'}
