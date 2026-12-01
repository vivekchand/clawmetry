"""APP-2/3: actual local application work -> HTTP receiver -> DuckDB -> trace API.

The sample is a deterministic classifier, not a model-provider integration.
"""
import importlib.util
import json
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from flask import Flask
from werkzeug.serving import make_server


@pytest.fixture(scope="session", autouse=True)
def server():
    """These tests own their receiver and never boot the installed dashboard."""
    yield None


@pytest.fixture
def receiver(tmp_path, monkeypatch):
    import dashboard as d
    import routes.local_query as lq
    from clawmetry import local_store as ls
    from routes.meta import bp_otel
    from routes.tracing import bp_tracing

    monkeypatch.setenv("CLAWMETRY_LOCAL_STORE_PATH", str(tmp_path / "app.duckdb"))
    monkeypatch.setenv("CLAWMETRY_OTLP_CONTENT", "metadata")
    monkeypatch.setattr(ls, "DB_PATH", tmp_path / "app.duckdb")
    monkeypatch.setattr(ls, "_daemon_registered", lambda *a, **k: False)
    monkeypatch.setattr(lq, "_read_discovery", lambda: None)
    store = ls.LocalStore()
    monkeypatch.setattr(ls, "get_store", lambda read_only=False: store)
    d._otlp_seen_ids.clear()
    d._otlp_seen_order.clear()
    app = Flask(__name__)
    app.register_blueprint(bp_otel)
    app.register_blueprint(bp_tracing)
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", app.test_client(), store
    finally:
        server.shutdown()
        thread.join(timeout=3)
        store.stop(flush=True)
        d._otlp_seen_ids.clear()
        d._otlp_seen_order.clear()


def assert_trace(client, store, result, runtime):
    assert result["category"] == "billing"
    trace_id = result["trace_id"]
    rows = store.query_spans(trace_id=trace_id)
    assert len(rows) == 2
    assert {r["agent_type"] for r in rows} == {runtime}
    assert all(not r.get("model") and not r.get("tokens_input") for r in rows)
    sessions = store._fetch("SELECT session_id FROM sessions WHERE agent_type = ?", [runtime])
    assert len(sessions) == 1
    response = client.get("/api/trace/" + trace_id)
    assert response.status_code == 200
    detail = response.get_json()
    assert detail["source"] == "spans"
    assert len(detail["root_span_ids"]) == 1
    root = detail["root_span_ids"][0]
    child = next(s for s in detail["spans"] if s["name"] == "predict category")
    assert child["parent_span_id"] == root
    listing = client.get("/api/traces?runtime=" + runtime).get_json()
    assert any(t["trace_id"] == trace_id for t in listing["traces"])
    summary=next(t for t in listing["traces"] if t["trace_id"] == trace_id)
    assert summary["tokens_recorded"] is False
    assert summary["cost_recorded"] is False
    assert client.get("/api/traces?runtime=absent_app").get_json()["traces"] == []


def test_http_starter_runs_and_is_queryable(receiver):
    url, client, store = receiver
    path = Path(__file__).parents[1] / "examples/otel/custom-app/http_app.py"
    result = subprocess.run([sys.executable, str(path), "--endpoint", url + "/v1/traces"],
                            capture_output=True, text=True, timeout=15, check=True)
    from clawmetry.custom_operations import application_key
    assert_trace(client, store, json.loads(result.stdout), application_key("support-classifier-http"))


def test_lightweight_python_sdk_reaches_trace_api(receiver):
    url, client, store = receiver
    path = Path(__file__).parents[1] / "clawmetry/trace.py"
    spec = importlib.util.spec_from_file_location("live_custom_tracer", path)
    ct = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ct)
    ct.init(app="support-classifier-sdk", endpoint=url + "/v1/traces")
    with ct.span("handle request") as root:
        with ct.span("predict category"):
            message = "My invoice failed"
            category = "billing" if "invoice" in message else "general"
    assert ct.flush(5)
    assert_trace(client, store, {"category": category, "trace_id": root._trace_id}, "support_classifier_sdk")


def test_http_starter_through_wsgi_and_duckdb(tmp_path, monkeypatch):
    """Hermetic transport check; socket-level starter tests above run in CI."""
    import io

    import dashboard as d
    import routes.local_query as lq
    from clawmetry import local_store as ls
    from routes.meta import bp_otel
    from routes.tracing import bp_tracing
    path = Path(__file__).parents[1] / "examples/otel/custom-app/http_app.py"
    spec = importlib.util.spec_from_file_location("custom_http_app", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(ls, "DB_PATH", tmp_path / "hermetic.duckdb")
    monkeypatch.setattr(ls, "_daemon_registered", lambda *a, **k: False)
    monkeypatch.setattr(lq, "_read_discovery", lambda: None)
    store = ls.LocalStore()
    monkeypatch.setattr(ls, "get_store", lambda read_only=False: store)
    app = Flask(__name__)
    app.register_blueprint(bp_otel)
    app.register_blueprint(bp_tracing)
    def transport(request, timeout):
        response = app.test_client().post("/v1/traces", data=request.data, content_type="application/json")
        assert response.status_code == 200, response.get_json()
        return io.BytesIO(response.data)
    monkeypatch.setattr(module.urllib.request, "urlopen", transport)
    d._otlp_seen_ids.clear()
    d._otlp_seen_order.clear()
    try:
        result = module.run("http://receiver/v1/traces", "support-classifier-http", "My invoice failed")
        from clawmetry.custom_operations import application_key
        assert_trace(app.test_client(), store, result, application_key("support-classifier-http"))
    finally:
        store.stop(flush=True)
        d._otlp_seen_ids.clear()
        d._otlp_seen_order.clear()


def test_event_summaries_expose_identity_for_hosted_scope():
    from routes.tracing import _summarize_trace
    assert _summarize_trace('claude_code:request', [])['agent_type'] == 'claude_code'
    assert _summarize_trace('bare-session', [])['agent_type'] == 'openclaw'


def test_hosted_trace_card_explains_the_bounded_sync_window():
    source=(Path(__file__).parents[1] / 'clawmetry/static/js/app.js').read_text()
    function=source.split('async function loadTracing()',1)[1].split('\nfunction traceListFilter',1)[0]
    body={'available':True,'traces':[],'coverage':{'snapshot_window':True}}
    script='''
const window=global; let nodes={'trace-list':{style:{},innerHTML:''},'trace-coverage':{hidden:true,textContent:''}};
const document={getElementById:id=>nodes[id]};
const tracingShowList=()=>{},_cmRuntimeFilter=()=> 'custom_app';
const t=(key,args,fallback)=>fallback,escHtml=value=>value;
const fetch=async()=>({json:async()=>(BODY)});
async function loadTracing()FUNCTION
loadTracing().then(()=>console.log(JSON.stringify(nodes)));
'''.replace('BODY',json.dumps(body)).replace('FUNCTION',function)
    result=subprocess.run(['node','-e',script],capture_output=True,text=True,check=True,timeout=10)
    nodes=json.loads(result.stdout)
    assert nodes['trace-coverage']['hidden'] is False
    assert 'recently synced' in nodes['trace-coverage']['textContent']
    assert 'recent sync' in nodes['trace-list']['innerHTML']
    assert 'once your agent runs' not in nodes['trace-list']['innerHTML']


def test_custom_app_navigation_is_restricted_and_restores_native_visibility():
    source=(Path(__file__).parents[1] / 'clawmetry/static/js/app.js').read_text()
    block=source.split('var _CM_RT_CAPS =',1)[1].split('// Called from _cmApplyRuntimeScopeNote.',1)[0]
    script='''
const window=global; let selected='app_a',_cmCurrentTab='overview';
const _cmRuntimeFilter=()=>selected,_cmIsOtlpRuntime=rt=>rt.startsWith('app_');
const switchTab=name=>{_cmCurrentTab=name;};
function item(tab,display='') { let attributes={'data-tab':tab};return {style:{display},
 getAttribute:key=>attributes[key],hasAttribute:key=>key in attributes,
 setAttribute:(key,value)=>{attributes[key]=value},removeAttribute:key=>{delete attributes[key]}}; }
let nodes=['tracing','inventory','overview','setup','memory','guard','future-native-tab'].map(name=>item(name));
let gated=item('plan-feature','none');nodes.push(gated);
let workspace=false;
const document={documentElement:{classList:{toggle:(name,on)=>{workspace=on}}},getElementById:()=>null,querySelectorAll:query=>query.includes('[data-tab]')?nodes:nodes.filter(node=>query.includes('data-tab="'+node.getAttribute('data-tab')+'"'))};
var _CM_RT_CAPS =BLOCK
_cmApplyRuntimeTabVisibility();
const custom=nodes.filter(n=>n.style.display!=='none').map(n=>n.getAttribute('data-tab'));
const firstTab=_cmCurrentTab,customWorkspace=workspace;
selected='openclaw';_cmApplyRuntimeTabVisibility();
console.log(JSON.stringify({custom,firstTab,customWorkspace,workspace,restored:nodes.find(n=>n.getAttribute('data-tab')==='setup').style.display,gated:gated.style.display}));
'''.replace('BLOCK',block)
    result=subprocess.run(['node','-e',script],capture_output=True,text=True,check=True,timeout=10)
    state=json.loads(result.stdout)
    assert state['customWorkspace'] is True and state['workspace'] is False
    assert state['custom']==['tracing','inventory']
    assert state['firstTab']=='tracing'
    assert state['restored']=='' and state['gated']=='none'


@pytest.mark.parametrize('detail',[False,True])
def test_late_trace_response_cannot_overwrite_another_application(detail):
    source=(Path(__file__).parents[1] / 'clawmetry/static/js/app.js').read_text()
    if detail:
        function='async function viewTrace'+source.split('async function viewTrace',1)[1].split('\nfunction tracingSwitchView',1)[0]
        invocation="viewTrace('a')"
        second="viewTrace('b')"
    else:
        function='async function loadTracing()'+source.split('async function loadTracing()',1)[1].split('\nfunction traceListFilter',1)[0]
        invocation='loadTracing()'
        second=invocation
    script='''
const window=global; let selected='app_a',pending=[];
const _cmRuntimeFilter=()=>selected;
const document={getElementById:id=>id==='trace-detail-meta'?null:({style:{},innerHTML:'',hidden:true,textContent:''})};
const tracingShowList=()=>{},tracingSwitchView=()=>{},_renderTraceRows=()=>{},t=(key,args,fallback)=>fallback,escHtml=value=>value;
const fetch=()=>new Promise(resolve=>pending.push(resolve));
FUNCTION
(async()=>{
const a=FIRST; selected='app_b';const b=SECOND;
const body=id=>({available:true,trace_id:id,summary:{},traces:[{trace_id:id}]});
pending[1]({json:async()=>body('b')});await b;
pending[0]({json:async()=>body('a')});await a;
console.log(JSON.stringify({list:window._allTraces,detail:window._traceData}));
})();
'''.replace('FUNCTION',function).replace('FIRST',invocation).replace('SECOND',second)
    result=subprocess.run(['node','-e',script],capture_output=True,text=True,check=True,timeout=10)
    state=json.loads(result.stdout)
    assert (state['detail']['trace_id'] if detail else state['list'][0]['trace_id'])=='b'


def test_generic_app_inventory_has_unknown_usage_and_observed_status(tmp_path, monkeypatch):
    from clawmetry import local_store as ls
    from clawmetry import sync
    monkeypatch.setattr(ls,'DB_PATH',tmp_path/'usage.duckdb')
    store=ls.LocalStore()
    try:
        store.put_span(span={'span_id':'a'*16,'trace_id':'b'*32,'agent_type':'generic_app',
                             'service_name':'generic-app','name':'predict','start_ts':1,'end_ts':2})
        summary={}
        sync._merge_otlp_apps_into_summary(summary,store)
        assert summary['generic_app']['tokens_recorded'] is False
        assert summary['generic_app']['cost_recorded'] is False
        inventory,_=sync._build_agent_inventory(summary,{}, {}, {}, {}, [], {}, 'test-node')
        [app]=inventory['agents']
        assert app['tokensKnown'] is False and app['costKnown'] is False
    finally:
        store.stop(flush=True)
    source=(Path(__file__).parents[1]/'clawmetry/static/js/app.js').read_text()
    live='function _invLive(a)'+source.split('function _invLive(a)',1)[1].split('\nasync function _invFetchData',1)[0]
    script=live+"\nconsole.log(JSON.stringify(_invLive({otlp:true,liveKnown:true,liveWorking:10})));"
    result=subprocess.run(['node','-e',script],capture_output=True,text=True,check=True,timeout=10)
    state=json.loads(result.stdout)
    assert state['key']=='observed' and state['sessions']==0
    assert 'not whether' in state['tip']


def _trace_encoding_helpers(source):
    return '\n'.join(line for line in source.splitlines()
                     if any(line.startswith('function '+name+'(') for name in ('escHtml','escAttr','attrJsStr')))


@pytest.mark.parametrize('known,total,expected',[(False,0,'Not reported'),(True,0,'>0</span>'),(True,46,'>46</span>'),(True,1500,'1.5K')])
def test_trace_list_distinguishes_missing_usage_from_explicit_zero(known,total,expected):
    source=(Path(__file__).parents[1]/'clawmetry/static/js/app.js').read_text()
    function='function _renderTraceRows()'+source.split('function _renderTraceRows()',1)[1].split('\nfunction tracingShowList',1)[0]
    row={'trace_id':'a','tokens_recorded':known,'total_tokens':total,'cost_recorded':False}
    script='''
const window=global,box={innerHTML:''};window._allTraces=[ROW];
const document={getElementById:()=>box},_traceFmtDur=()=>'';
FUNCTION
_renderTraceRows();console.log(JSON.stringify(box.innerHTML));
'''.replace('ROW',json.dumps(row)).replace('FUNCTION',_trace_encoding_helpers(source)+'\n'+function)
    result=subprocess.run(['node','-e',script],capture_output=True,text=True,check=True,timeout=10)
    html=json.loads(result.stdout)
    assert expected in html
    if not known:assert '0.0K' not in html
    if known:assert html.count('Not reported')==1


def test_local_trace_detail_validates_app_scope_and_alias_collisions(receiver):
    _,client,store=receiver
    for trace_id,runtime in [('a'*32,'custom_a'),('b'*32,'claude_code'),('c'*32,'dsh'),('d'*32,'deepseek_harness')]:
        store.put_span(span={'span_id':trace_id[:16],'trace_id':trace_id,'agent_type':runtime,
                             'service_name':runtime,'name':'request','start_ts':1,'end_ts':2})
    assert client.get('/api/trace/'+'a'*32+'?runtime=custom_b').status_code==404
    assert client.get('/api/trace/'+'a'*32+'?runtime=custom_a').status_code==200
    assert client.get('/api/trace/'+'a'*32+'?runtime=all').status_code==200
    assert client.get('/api/trace/'+'b'*32+'?runtime=claude-code').status_code==200
    assert client.get('/api/trace/'+'d'*32+'?runtime=dsh').status_code==404
    assert client.get('/api/trace/'+'c'*32+'?runtime=dsh').status_code==200
    listing=client.get('/api/traces?runtime=dsh').get_json()
    assert {row['agent_type'] for row in listing['traces']}=={'dsh'}


def test_local_event_trace_detail_validates_scope(receiver,monkeypatch):
    _,client,_=receiver
    import routes.tracing as tracing
    monkeypatch.setattr(tracing,'_events_for',lambda **kw:[{'event_type':'model.completed','ts':1,'data':{}}])
    assert client.get('/api/trace/claude_code:request?runtime=custom_a').status_code==404
    assert client.get('/api/trace/claude_code:request?runtime=claude-code').status_code==200


def test_async_harness_navigation_cannot_reappear_for_a_custom_app():
    source=(Path(__file__).parents[1]/'clawmetry/static/js/app.js').read_text()
    function='function _cmRefreshHarnessNav()'+source.split('function _cmRefreshHarnessNav()',1)[1].split('// Eagerly fetch templates',1)[0]
    script='''
let selected='app_a',nav={style:{display:''}};
const document={getElementById:()=>nav},_cmRuntimeFilter=()=>selected,_cmIsOtlpRuntime=rt=>rt==='app_a';
FUNCTION
_cmRefreshHarnessNav();let custom=nav.style.display;selected='openclaw';_cmRefreshHarnessNav();
console.log(JSON.stringify({custom,native:nav.style.display}));
'''.replace('FUNCTION',function)
    result=subprocess.run(['node','-e',script],capture_output=True,text=True,check=True,timeout=10)
    assert json.loads(result.stdout)=={'custom':'none','native':''}


def test_trace_span_renders_small_positive_usage_without_rounding_to_zero():
    source = (Path(__file__).parents[1] / 'clawmetry/static/js/app.js').read_text()
    function = source.split('function _traceRenderTreeGantt(spans, roots)', 1)[1].split('\nfunction _traceRenderWaterfall', 1)[0]
    script = """
const window={_traceCollapsed:{}},el={innerHTML:''};
const document={getElementById:()=>el};
const _traceColor=()=>'',_traceCost=s=>s.cost||0,_traceTokens=s=>s.tokens||0;
const _traceIcon=()=>'',_traceFmtDur=()=>'';
HELPERS
function _traceRenderTreeGantt(spans, roots)FUNCTION
_traceRenderTreeGantt([{span_id:'a',name:'generate answer',start_ms:0,duration_ms:2,tokens:46}],['a']);
console.log(el.innerHTML);
""".replace('FUNCTION',function).replace('HELPERS',_trace_encoding_helpers(source))
    result=subprocess.run(['node','-e',script],capture_output=True,text=True,check=True,timeout=10)
    assert '>46</span>' in result.stdout
    assert '0.0K' not in result.stdout



def test_custom_app_workspace_hides_late_native_alerts_without_mutating_them():
    import re
    source=(Path(__file__).parents[1] / 'clawmetry/static/css/dashboard.css').read_text()
    for element in ('alert-banner','connector-down-banner','anomaly-engine-banner','alerts-bell-btn','cm-waiting-strip-bar'):
        pattern=r'html\.cm-app-workspace\s+#'+element+r'(?=[\s,{])[^}]*display:\s*none\s*!important'
        assert re.search(pattern,source,re.S),element


def test_resource_conversations_reach_history_without_merging_applications(receiver):
    import time
    _, client, store = receiver
    now=time.time_ns()
    def resource(service,conversation,trace_seeds):
        attrs=[{'key':'service.name','value':{'stringValue':service}}]
        if conversation: attrs.append({'key':'gen_ai.conversation.id','value':{'stringValue':conversation}})
        return {'resource':{'attributes':attrs},'scopeSpans':[{'spans':[
            {'traceId':seed*32,'spanId':seed*16,'name':'handle request',
             'startTimeUnixNano':str(now),'endTimeUnixNano':str(now+1000000)}
            for seed in trace_seeds]}]}
    response=client.post('/v1/traces',json={'resourceSpans':[
        resource('assistant-a','thread-42',['1','2']),
        resource('assistant-b','thread-42',['3']),
        resource('assistant-a',None,['4']),
    ]})
    assert response.status_code==200
    args=dict(since_ms=0,until_ms=2000000000000,view='sessions')
    first=store.query_application_history(agent_type='assistant_a',**args)
    second=store.query_application_history(agent_type='assistant_b',**args)
    assert first['items'][0]['trace_count']==2
    assert second['items'][0]['trace_count']==1
    assert first['items'][0]['conversation_id']=='thread-42'
    assert first['ungrouped_traces']==1
    raw=store._fetch('SELECT conversation_source FROM spans WHERE span_id=?',['1'*16])
    assert raw[0][0]=='resource:gen_ai.conversation.id'
