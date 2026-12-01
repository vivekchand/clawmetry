"""Executing daemon publication state machine on isolated DuckDB and ciphertext."""
import time

import pytest
from clawmetry.application_archive_publisher import advance
from clawmetry.application_archive_transport import ArchiveTransportError
from tests.test_application_archive_builder import NS,SECRET,BINDING
from tests.test_application_history import store,span  # noqa:F401


@pytest.fixture(scope='session',autouse=True)
def server():
    yield None


class Cloud:
    def __init__(self):
        self.head={**BINDING,'head_id':None,'revision':'0','status':'active'}
        self.objects={};self.uploads=[];self.publications=[];self.retirements=[]
        self.fail_upload=False;self.fail_publish=False;self.scope_reads=0
    def scope(self):
        self.scope_reads+=1
        return dict(self.head)
    def upload(self,obj):
        self.uploads.append(obj['ciphertext'])
        self.objects.setdefault(obj['object_id'],dict(obj))
        if self.fail_upload:
            self.fail_upload=False;raise ArchiveTransportError(503)
        return {'object_id':obj['object_id'],'generation':'1234567890','expires_at':obj['expires_at'],'ready':True}
    def publish(self,object_id,expected_revision):
        assert expected_revision==self.head['revision'] and object_id in self.objects
        self.head.update(head_id=object_id,revision=str(int(expected_revision)+1))
        self.publications.append(object_id)
        if self.fail_publish:
            self.fail_publish=False;raise ArchiveTransportError(503)
        return dict(self.head)
    def retire(self,object_id,after_revision):
        assert object_id!=self.head['head_id'] and int(after_revision)<=int(self.head['revision'])
        self.objects.pop(object_id,None);self.retirements.append(object_id)
        return {'object_id':object_id,'removed':True}


def seeded(store,count=5):
    now=int(time.time())
    store.archive_bind(NS,BINDING)
    store.ingest_spans_batch([span(str(i),f'request-{i}',now-10+i,cid='conversation') for i in range(count)])
    return now


def test_partial_upload_does_not_advance_and_idle_cycles_do_not_publish_new_roots(store):
    now=seeded(store);cloud=Cloud()
    result=advance(store,NS,SECRET,cloud,retention_days=7,now=now,max_uploads=2)
    assert result['state']=='uploading' and store.archive_changes(NS)['source_position']==0
    assert cloud.head['head_id'] is None
    for _ in range(10):
        result=advance(store,NS,SECRET,cloud,retention_days=7,now=now)
        if result['state']=='idle':break
    assert result['state']=='idle'
    assert store.archive_pending(NS) is None and not store.archive_changes(NS)['changes']
    assert len(cloud.publications)==2  # default4thenremaining1
    count=len(cloud.publications)
    assert advance(store,NS,SECRET,cloud,retention_days=7,now=now)['state']=='idle'
    assert len(cloud.publications)==count and cloud.retirements


def test_ambiguous_upload_retries_exact_ciphertext_then_lost_root_ack_reconciles(store):
    now=seeded(store,1);cloud=Cloud();cloud.fail_upload=True
    assert advance(store,NS,SECRET,cloud,retention_days=7,now=now)['state']=='waiting'
    pending=store.archive_pending(NS)
    failed=next(obj for obj in pending['objects'] if obj['attempts'])
    assert advance(store,NS,SECRET,cloud,retention_days=7,now=now)['state']=='waiting'
    retry_at=failed['next_try']+1
    cloud.fail_publish=True
    assert advance(store,NS,SECRET,cloud,retention_days=7,now=retry_at)['state']=='waiting'
    assert cloud.uploads.count(failed['ciphertext'])==2
    assert len(cloud.publications)==1 and store.archive_pending(NS)
    result=advance(store,NS,SECRET,cloud,retention_days=7,now=retry_at)
    assert result['state']=='idle' and store.archive_pending(NS) is None
    assert len(cloud.publications)==1 and store.archive_changes(NS)['source_position']>0


def test_revoked_scope_pauses_without_enabling_or_publishing_anything(store):
    now=seeded(store,1);cloud=Cloud();cloud.head['status']='revoked'
    result=advance(store,NS,SECRET,cloud,retention_days=7,now=now)
    assert result['state']=='paused' and not cloud.uploads and not cloud.publications
    with pytest.raises(ValueError):store.archive_changes(NS)
    assert advance(store,NS,SECRET,cloud,retention_days=7,now=now)['state']=='paused'
    assert cloud.scope_reads==1


def test_quiet_retirement_backlog_keeps_short_cleanup_cadence(store):
    now=seeded(store,1);cloud=Cloud()
    assert advance(store,NS,SECRET,cloud,retention_days=7,now=now)['state']=='published'
    with store._write_lock:
        for number in range(12):
            oid=f'{number:064x}'
            store._conn.execute('INSERT INTO application_archive_retirements(namespace,object_id,after_revision) VALUES (?,?,?)',[NS,oid,'1'])
            store._conn.execute("INSERT INTO application_archive_ready(namespace,object_id,generation,state) VALUES (?,?,?,'ready')",[NS,oid,'1234567890'])
    result=advance(store,NS,SECRET,cloud,retention_days=7,now=now)
    assert result['state']=='removing' and result['delay']==5 and len(cloud.retirements)==8
    assert advance(store,NS,SECRET,cloud,retention_days=7,now=now)['state']=='idle'
    assert len(cloud.retirements)==12


def test_changed_cap_rebuilds_only_unpublished_graph_and_preserves_acknowledged_baseline(store):
    now=seeded(store,1)
    class CohortCloud(Cloud):
        def upload(self,obj):
            days=self.head['retention_days']
            if obj['object_id'] not in self.objects and (obj['expires_at'] is None or obj['expires_at']>now+days*86400+30):
                raise ArchiveTransportError(409,reason='retention_reprepare',retention_days=days)
            return super().upload(obj)
    cloud=CohortCloud();cloud.head['retention_days']=90
    assert advance(store,NS,SECRET,cloud,retention_days=90,now=now)['state']=='published'
    baseline=store.archive_record(NS,'app','request-0')
    original_head=cloud.head['head_id']
    store.ingest_span(span('new','new-request',now))
    assert advance(store,NS,SECRET,cloud,retention_days=90,now=now,max_uploads=1)['state']=='uploading'
    old_pending=store.archive_pending(NS)
    cloud.head['retention_days']=7
    result=advance(store,NS,SECRET,cloud,retention_days=90,now=now)
    assert result['state']=='preparing' and store.archive_pending(NS) is None
    assert cloud.head['head_id']==original_head and store.archive_record(NS,'app','request-0')==baseline
    result=advance(store,NS,SECRET,cloud,retention_days=90,now=now)
    assert result['state']=='published'
    assert store.archive_record(NS,'app','request-0')==baseline
    assert store.archive_record(NS,'app','new-request')['expires_at']==now+7*86400
    assert baseline['object_id'] in cloud.objects
    assert cloud.head['head_id']!=old_pending['root_id']


def test_quiet_shorter_directories_renew_without_extending_old_trace_admissions(store):
    from clawmetry.application_archive_protocol import ArchiveCipher
    now=seeded(store,1);cloud=Cloud();cloud.head['retention_days']=90
    assert advance(store,NS,SECRET,cloud,retention_days=90,now=now)['state']=='published'
    old=store.archive_record(NS,'app','request-0')
    cloud.head['retention_days']=7
    store.ingest_span(span('new','new-request',now))
    assert advance(store,NS,SECRET,cloud,retention_days=90,now=now)['state']=='published'
    # Quiet expiry rewrites the catalog under the new admission limit, while
    # the earlier trace keeps its original absolute receipt.
    for future in (now+7*86400+2,now+14*86400+4):
        for _ in range(12):
            result=advance(store,NS,SECRET,cloud,retention_days=90,now=future,budget_seconds=15)
            if result['state']=='idle':break
        assert result['state']=='idle'
        assert store.archive_record(NS,'app','request-0')==old
        root=cloud.objects[cloud.head['head_id']]
        envelope=ArchiveCipher(SECRET,BINDING['node_id'],BINDING).open('catalog',root['object_id'],root['ciphertext'],now=future)
        assert envelope['expires_at']>future and old['expires_at']>future
        assert envelope['data']['metadata']['caught_up']
    assert old['object_id'] in cloud.objects


def test_renewal_repairs_expiring_child_path_even_when_current_catalog_is_fresh(store):
    from clawmetry.application_archive_protocol import ArchiveCipher
    now=int(time.time())//60*60+20
    store.archive_bind(NS,BINDING)
    store.ingest_span(span('a','request-0',now-10))
    cloud=Cloud();cloud.head['retention_days']=90
    assert advance(store,NS,SECRET,cloud,retention_days=90,now=now)['state']=='published'
    original=store.archive_record(NS,'app','request-0')
    cloud.head['retention_days']=7
    # Rewrite its directory, but leave the previously admitted detail untouched.
    store.ingest_span(span('b','brief',now+10))
    assert advance(store,NS,SECRET,cloud,retention_days=7,now=now+10)['state']=='published'
    # At day three another application refreshes only its own lookup chain.
    later=now+3*86400
    store.ingest_span(span('c','other',later,app='other-app'))
    assert advance(store,NS,SECRET,cloud,retention_days=7,now=later)['state']=='published'
    before=store.archive_directory(NS,['requests','app',str(original['minute']),'root'])['object_id']
    future=now+7*86400+20
    for _ in range(12):
        result=advance(store,NS,SECRET,cloud,retention_days=7,now=future,budget_seconds=15)
        if result['state']=='idle':break
    assert result['state']=='idle'
    selected=store.archive_directory(NS,['requests','app',str(original['minute']),'root'])
    assert selected['object_id']!=before
    cipher=ArchiveCipher(SECRET,BINDING['node_id'],BINDING)
    # Every current directory, including old children behind a newer catalog,
    # must remain decryptable at this time. The old detail is never resealed.
    import json
    kinds={'catalog':'catalog','days':'application','minutes':'day','requests':'index'}
    for oid,partition in store._fetch('SELECT object_id,partition_key FROM application_archive_directories WHERE namespace=?',[NS]):
        obj=cloud.objects[oid]
        cipher.open(kinds[json.loads(partition)[0]],oid,obj['ciphertext'],now=future)
    assert store.archive_record(NS,'app','request-0')==original
    assert original['object_id'] in cloud.objects


def test_conversation_preparation_completion_publishes_without_a_trace_change_or_expiry(store):
    from clawmetry.application_archive_protocol import ArchiveCipher
    now=seeded(store,1);cloud=Cloud();cloud.head['retention_days']=None
    store._conn.execute("INSERT OR REPLACE INTO application_history_state VALUES ('conversation_backfill_complete','0')")
    assert advance(store,NS,SECRET,cloud,retention_days=None,now=now)['state']=='published'
    original=store.archive_record(NS,'app','request-0')
    store._conn.execute("INSERT OR REPLACE INTO application_history_state VALUES ('conversation_backfill_complete','1')")
    assert not store.archive_changes(NS)['changes']
    assert advance(store,NS,SECRET,cloud,retention_days=None,now=now)['state']=='published'
    head=cloud.objects[cloud.head['head_id']]
    metadata=ArchiveCipher(SECRET,'test-node',BINDING).open('catalog',cloud.head['head_id'],head['ciphertext'],now=now)['data']['metadata']
    assert metadata['conversation_backfill_complete'] is True
    assert store.archive_record(NS,'app','request-0')==original
    assert advance(store,NS,SECRET,cloud,retention_days=None,now=now)['state']=='idle'


def test_capacity_wait_preserves_exact_outbox_consent_and_acknowledged_baseline(store):
    now=seeded(store,1);cloud=Cloud()
    assert advance(store,NS,SECRET,cloud,retention_days=7,now=now)['state']=='published'
    old=store.archive_changes(NS)
    store.ingest_span(span('a','new-request',now))
    original=cloud.upload
    def full(obj):raise ArchiveTransportError(429,reason='archive_capacity')
    cloud.upload=full
    result=advance(store,NS,SECRET,cloud,retention_days=7,now=now)
    assert result['state']=='waiting' and result['delay']==60 and 'allowance' in result['message']
    pending=store.archive_pending(NS)
    assert pending and any(obj['next_try']>=now for obj in pending['objects'])
    assert store.archive_changes(NS)['root_id']==old['root_id']
    assert store.archive_changes(NS)['remote_revision']==old['remote_revision']
    cloud.upload=original
    retry_at=max(obj['next_try'] for obj in pending['objects'])+1
    assert advance(store,NS,SECRET,cloud,retention_days=7,now=retry_at)['state']=='published'
    assert not store.archive_pending(NS)
