"""Actual browser crypto/reader over isolated acknowledged Python publications."""
import base64,json,subprocess
from pathlib import Path
import pytest
from clawmetry.application_archive_builder import prepare
from tests.test_application_archive_builder import commit,NS,SECRET,BINDING
from tests.test_application_history import store,span  # noqa:F401

SCRIPT=Path(__file__).parents[1]/'clawmetry/static/js/application-archive-reader.js'

@pytest.fixture(scope='session',autouse=True)
def server():yield None


def browser(objects,head,cases,*,binding=BINDING):
    program=r'''
    const fs=require('node:fs'),path=require('node:path');
    global.window=global;global.crypto=require('node:crypto').webcrypto;
    const directory=path.dirname(process.argv[1]);
    ['node-key.js','application-archive-protocol.js','application-archive-reader.js'].forEach(name=>eval(fs.readFileSync(path.join(directory,name),'utf8')));
    Date.now=()=>200000;
    (async()=>{
      const v=JSON.parse(fs.readFileSync(0,'utf8')),results=[],calls=[];
      let activeCase=null,activeScope=null;const baseCipher=await CMApplicationArchiveProtocol.create(v.secret,v.binding.node_id,v.binding);
      const c=Object.assign({},baseCipher,{indexKey:async parts=>{const answer=await baseCipher.indexKey(parts);if(activeCase&&activeCase.advance_on_cursor&&parts[0]==='cursor')Date.now=()=>activeCase.advance_on_cursor*1000;return answer;}});
      const reader=CMApplicationArchiveReader.create(c,async id=>{calls.push(id);if(activeCase&&id===activeCase.advance_on_object)Date.now=()=>activeCase.advance_to*1000;if(activeCase&&activeCase.change_head)activeScope.head_id=activeCase.change_head;if(!v.objects[id])throw new Error('Removed archive page');return new Uint8Array(Buffer.from(v.objects[id],'base64'));});
      for(const row of v.cases){
        if(row.now)Date.now=()=>row.now*1000;
        activeCase=row;activeScope=Object.assign({head_id:v.head},row.scope||{});
        let args=Object.assign({agent_type:'app',since_ms:100000,until_ms:200000,view:'traces',limit:50},row.args||{});
        if(row.cursor_from!==undefined)args.cursor=results[row.cursor_from].data.next_cursor;
        try{results.push({ok:true,data:row.discover?await reader.applications(activeScope):await reader.query(args,activeScope,row.aborted?AbortSignal.abort():undefined)});}
        catch(error){results.push({ok:false,message:error.message});}
      }
      console.log(JSON.stringify({results,calls}));
    })().catch(error=>{console.error(error);process.exit(1);});
    '''
    payload={'secret':SECRET,'binding':binding,'head':head,'objects':{k:base64.b64encode(v).decode() for k,v in objects.items()},'cases':cases}
    result=subprocess.run(['node','-e',program,str(SCRIPT)],input=json.dumps(payload),capture_output=True,text=True,check=True,timeout=30)
    return json.loads(result.stdout)


def publication(store,rows,*,days=7,now=200,batch=8):
    store.archive_bind(NS,BINDING)
    store.ingest_spans_batch(rows)
    store._conn.execute("INSERT OR REPLACE INTO application_history_state VALUES ('conversation_backfill_complete','1')")
    objects={};head=None
    for _ in range(100):
        prepare(store,NS,SECRET,retention_days=days,now=now,batch_size=batch)
        pending=store.archive_pending(NS)
        objects.update({o['object_id']:o['ciphertext'] for o in pending['objects']})
        head=pending['root_id'];commit(store)
        if not store.archive_changes(NS)['changes']:break
    return objects,head


def test_sessions_period_boundaries_nullable_usage_and_selected_content_use_one_contract(store):
    objects,head=publication(store,[span('a','first',100,cid='conversation',input={'text':'question'}),
        span('b','first',210,output={'text':'answer'},token_count=12,cost_usd=.03),
        span('c','second',170,cid='conversation'),span('d','ungrouped',180),
        span('e','other',190,app='other-app',cid='conversation')])
    cases=[{}, {'args':{'view':'sessions'}}, {'args':{'view':'trace_detail','trace_id':'first'}},
           {'args':{'view':'span_detail','trace_id':'first','span_id':'b'}}, {'args':{'agent_type':'missing'}}]
    result=browser(objects,head,cases)['results']
    assert all(r['ok'] for r in result)
    traces=result[0]['data'];assert [r['trace_id'] for r in traces['items']]==['ungrouped','second','first']
    assert traces['items'][0]['cost_usd'] is None
    session=result[1]['data'];assert len(session['items'])==1 and session['items'][0]['trace_count']==2
    assert session['items'][0]['token_count']==12 and session['ungrouped_traces']==1
    assert session['total_is_complete']
    detail=result[2]['data'];assert detail['summary']['span_count']==2 and detail['summary']['duration_ms']==111000
    assert detail['coverage']['detail_is_current'] is False
    assert result[3]['data']['span']['output']=={'text':'answer'}
    assert result[4]['data']['items']==[] and result[4]['data']['total_is_complete']


def test_fractional_limit_rounds_and_cursors_bind_query_root_and_expiry(store):
    objects,head=publication(store,[span(str(i),f'request-{i}',110+i) for i in range(4)])
    result=browser(objects,head,[{'args':{'limit':1.9}},{'args':{'limit':1.9},'cursor_from':0},
        {'args':{'limit':1.9,'conversation_id':'other'},'cursor_from':0},
        {'args':{'limit':1.9},'scope':{'head_id':'b'*64},'cursor_from':0},
        {'args':{'limit':1.9},'cursor_from':0,'now':600}])['results']
    assert result[0]['data']['items'][0]['trace_id']=='request-3'
    assert result[1]['data']['items'][0]['trace_id']=='request-2'
    assert all(r['data']['refresh_required'] for r in result[2:])


def test_maximum_conversation_ids_work_and_expired_or_missing_paths_are_unavailable(store):
    cid='🤖'*1024
    objects,head=publication(store,[span('a','request',110,cid=cid)])
    result=browser(objects,head,[{'args':{'view':'sessions','conversation_id':cid}}, {'now':110+7*86400}])['results']
    assert result[0]['ok'] and result[0]['data']['items'][0]['conversation_id']==cid
    assert result[1]['ok'] and result[1]['data']['expired_requests']==1
    assert result[1]['data']['total_is_complete'] is False
    objects.pop(store.archive_directory(NS,['days','app','root'])['object_id'])
    assert not browser(objects,head,[{}])['results'][0]['ok']


def test_split_indexes_are_sorted_and_range_scoped_without_fetching_trace_bodies(store,monkeypatch):
    import clawmetry.application_archive_index as index
    monkeypatch.setattr(index,'LEAF_LIMIT',3);monkeypatch.setattr(index,'BRANCH_LIMIT',3)
    objects,head=publication(store,[span(str(i),f'request-{i}',100+i) for i in range(36)])
    result=browser(objects,head,[{'args':{'since_ms':115000,'until_ms':125000}}])
    assert result['results'][0]['ok']
    assert [r['trace_id'] for r in result['results'][0]['data']['items']]==[f'request-{i}' for i in range(24,14,-1)]
    trace_ids={r[0] for r in store._fetch('SELECT object_id FROM application_archive_records',[])}
    assert not trace_ids.intersection(result['calls'])
    assert len(result['calls'])<20


def test_fractional_start_boundaries_match_connected_raw_time_selection(store):
    objects,head=publication(store,[span('a','just-before-next-minute',119.9996),span('b','just-before-lower-bound',110.0009)])
    result=browser(objects,head,[{'args':{'since_ms':119999,'until_ms':120000}},
        {'args':{'since_ms':110001,'until_ms':110002}}])['results']
    assert [t['trace_id'] for t in result[0]['data']['items']]==['just-before-next-minute']
    assert result[1]['data']['items']==[]
    for i,bounds in enumerate(((119999,120000),(110001,110002))):
        local=store.query_application_history(agent_type='app',since_ms=bounds[0],until_ms=bounds[1],view='traces')
        assert [t['trace_id'] for t in local['items']]==[t['trace_id'] for t in result[i]['data']['items']]


def test_exact_fractional_time_order_and_session_title_match_connected_history(store):
    objects,head=publication(store,[span('a','z-earlier',110.0001,cid='conversation',name='earliest title'),
                                  span('b','a-later',110.0009,cid='conversation',name='later title')])
    result=browser(objects,head,[{}, {'args':{'view':'sessions'}}])['results']
    local=store.query_application_history(agent_type='app',since_ms=100000,until_ms=200000,view='traces')
    assert [t['trace_id'] for t in result[0]['data']['items']]==[t['trace_id'] for t in local['items']]==['a-later','z-earlier']
    assert result[1]['data']['items'][0]['title']=='earliest title'


def test_catalog_discovery_does_not_depend_on_live_snapshots_and_head_is_captured(store):
    objects,head=publication(store,[span('a','first',110),span('b','second',120),span('c','other',130,app='other-app')])
    result=browser(objects,head,[{'discover':True},{'args':{'limit':1},'change_head':'f'*64}])['results']
    assert {r['agent_type'] for r in result[0]['data']['items']}=={'app','other-app'}
    assert result[1]['ok']
    assert json.loads(result[1]['data']['next_cursor'])[1]==head


def test_expiry_during_detail_download_rejects_the_whole_required_lookup_chain(store):
    from clawmetry.application_archive_protocol import ArchiveCipher
    objects,head=publication(store,[span('a','request',110,output={'text':'answer'})])
    cipher=ArchiveCipher(SECRET,'test-node',BINDING)
    root=cipher.open('catalog',head,objects[head],now=200)['data']
    short_root=cipher.seal('catalog',root,expires_at=201)
    objects[short_root['object_id']]=short_root['ciphertext']
    detail=store.archive_record(NS,'app','request')['object_id']
    for view in ('trace_detail','span_detail'):
        result=browser(objects,short_root['object_id'],[{'args':{'view':view,'trace_id':'request','span_id':'a'},
            'advance_on_object':detail,'advance_to':202}])['results'][0]
        assert not result['ok'] and 'expired' in result['message']


def test_expired_cursor_cannot_attach_to_a_replacement_snapshot_under_the_same_head(store):
    objects,head=publication(store,[span(str(i),f'old-{i}',110+i) for i in range(3)],days=90)
    store.ingest_span(span('new','short-newest',180))
    prepare(store,NS,SECRET,retention_days=7,now=200,batch_size=8)
    pending=store.archive_pending(NS);objects.update({o['object_id']:o['ciphertext'] for o in pending['objects']});head=pending['root_id'];commit(store)
    future=180+7*86400
    # The catalog has not expired, but the shortest detail receipt has.
    result=browser(objects,head,[{'args':{'limit':1}}, {'args':{'limit':1},'now':future},
        {'args':{'limit':1},'cursor_from':0}])['results']
    assert result[0]['data']['items'][0]['trace_id']=='short-newest'
    assert result[1]['data']['items'][0]['trace_id']=='old-2'
    assert result[2]['data']['refresh_required']


def test_half_open_date_membership_uses_raw_time_across_utc_midnight(store):
    objects,head=publication(store,[span('a','before-midnight',86399.9996),span('b','after-midnight',86400.0001)],now=86410)
    result=browser(objects,head,[{'args':{'since_ms':86399999,'until_ms':86400000}},
        {'args':{'since_ms':86400000,'until_ms':86400001}}])['results']
    assert [t['trace_id'] for t in result[0]['data']['items']]==['before-midnight']
    assert [t['trace_id'] for t in result[1]['data']['items']]==['after-midnight']


def test_maximum_unicode_trace_identity_survives_ordered_index_encoding(store):
    trace='🤖'*256
    objects,head=publication(store,[span('a',trace,110)])
    result=browser(objects,head,[{}, {'args':{'view':'trace_detail','trace_id':trace}}])['results']
    assert result[0]['data']['items'][0]['trace_id']==trace
    assert result[1]['data']['trace_id']==trace


def test_exact_millisecond_multiplication_drift_matches_connected_sql_boundaries(store):
    objects,head=publication(store,[span('a','integer-ms',128.003)])
    result=browser(objects,head,[{'args':{'since_ms':128003,'until_ms':128004}},
        {'args':{'since_ms':128002,'until_ms':128003}}])['results']
    assert [t['trace_id'] for t in result[0]['data']['items']]==['integer-ms']
    assert result[1]['data']['items']==[]
    for i,bounds in enumerate(((128003,128004),(128002,128003))):
        local=store.query_application_history(agent_type='app',since_ms=bounds[0],until_ms=bounds[1],view='traces')
        assert [t['trace_id'] for t in result[i]['data']['items']]==[t['trace_id'] for t in local['items']]


def test_cursor_mac_wait_cannot_return_a_list_after_its_shortest_path_expires(store):
    from clawmetry.application_archive_protocol import ArchiveCipher
    objects,head=publication(store,[span('a','first',110),span('b','second',120)])
    cipher=ArchiveCipher(SECRET,'test-node',BINDING)
    root=cipher.open('catalog',head,objects[head],now=200)['data']
    short_root=cipher.seal('catalog',root,expires_at=201)
    objects[short_root['object_id']]=short_root['ciphertext']
    result=browser(objects,short_root['object_id'],[{'args':{'limit':1},'advance_on_cursor':202}])['results'][0]
    assert result['ok'] is False and 'expired' in result['message']


def test_traversal_row_output_decoded_and_download_count_budgets_are_enforced():
    fixture=Path(__file__).parent/'fixtures/application_archive/reader-budgets.js'
    result=subprocess.run(['node',str(fixture),str(SCRIPT)],capture_output=True,text=True,check=True,timeout=30)
    rows={row['probe']:row for row in map(json.loads,result.stdout.splitlines())}
    assert rows['rows']['ok'] and rows['rows']['truncated'] and rows['rows']['total']==10000
    assert rows['output']['ok'] and rows['output']['truncated'] and rows['output']['total']<2400
    assert rows['decoded']['ok'] is False and 'too much recorded content' in rows['decoded']['error']
    assert rows['pages']['ok'] is False and rows['pages']['calls']==128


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
    ('', ''),
])
def test_encrypted_selected_content_retains_plain_text_and_json(store, value, expected):
    # The acknowledged archive must retain the same selected content as local reads.
    objects,head=publication(store,[span('content','text-request',110,input=value,output=value)])
    result=browser(objects,head,[{'args':{'view':'span_detail','trace_id':'text-request','span_id':'content'}}])['results'][0]
    assert result['ok']
    detail=result['data']['span']
    assert detail['input']==expected
    assert detail['output']==expected
    assert not result['data']['coverage']['content_limited']


def test_archived_corrupt_utf8_is_unavailable_without_repairing_observed_text(store, monkeypatch):
    monkeypatch.setenv('CLAWMETRY_REDACT', '0')
    objects,head=publication(store,[span('content','text-request',110,input=b'bad \xff UTF8')])
    result=browser(objects,head,[{'args':{'view':'span_detail','trace_id':'text-request','span_id':'content'}}])['results'][0]
    assert result['ok']
    assert result['data']['span']['input']=='[Unavailable: exceeds history content limit]'
    assert result['data']['coverage']['content_limited']
