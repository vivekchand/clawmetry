"""Execute real renderer functions, then parse HTML and execute event arguments."""
from html.parser import HTMLParser
import json,subprocess
from pathlib import Path
import pytest

SCRIPT=Path(__file__).parents[1]/'clawmetry/static/js/app.js'

@pytest.fixture(scope='session',autouse=True)
def server():yield None


class Attributes(HTMLParser):
    def __init__(self):super().__init__(convert_charrefs=True);self.handlers=[];self.attributes=[];self.tags=[]
    def handle_starttag(self,tag,attrs):
        self.tags.append(tag);self.attributes.extend(attrs)
        self.handlers.extend(value for key,value in attrs if key=='onclick')


def test_trace_views_treat_names_and_identifiers_as_inert_text():
    name='name" onpointerenter="window.__proof=1'
    identities=["id');window.__proof=1;//",'&quot;);window.__proof=1;//','__proto__']
    harness=r'''
    const fs=require('node:fs');const source=fs.readFileSync(process.argv[1],'utf8'),value=JSON.parse(fs.readFileSync(0,'utf8'));
    global.window=global;window._traceCollapsed={};var elements={};global.document={getElementById:id=>elements[id]||(elements[id]={innerHTML:''})};
    eval(['escHtml','escAttr','attrJsStr'].map(name=>source.split('\n').find(line=>line.startsWith('function '+name+'('))).join('\n'));
    global._traceColor=()=> '#fff';global._traceIcon=()=>'';global._traceCost=()=>0;global._traceTokens=()=>0;global._traceFmtDur=()=> '1ms';global.t=(key,args,fallback)=>fallback;
    eval(source.slice(source.indexOf('function _traceRenderTreeGantt('),source.indexOf('// MLflow-style span-detail pane')));
    const html=[];
    for(const id of value.identities){
      const spans=[{span_id:'a'.repeat(16),name:value.name,start_ms:1000,duration_ms:2},{span_id:id,parent_span_id:'a'.repeat(16),name:value.name,start_ms:1001,duration_ms:1}];
      _traceRenderTreeGantt(spans,['a'.repeat(16)]);_traceRenderWaterfall(spans);_traceRenderTree(spans,['a'.repeat(16)]);
      _traceRenderGraph({nodes:[{label:value.name,span_count:1,tokens:2}]});
      html.push(Object.fromEntries(Object.entries(elements).map(([k,v])=>[k,v.innerHTML])));
    }
    console.log(JSON.stringify(html));
    '''
    output=subprocess.run(['node','-e',harness,str(SCRIPT)],input=json.dumps({'name':name,'identities':identities}),text=True,capture_output=True,check=True,timeout=10)
    results=json.loads(output.stdout)
    for identity,views in zip(identities,results):
        for view,markup in views.items():
            parser=Attributes();parser.feed(markup)
            assert all(key not in ('onpointerenter','onerror') for key,value in parser.attributes)
            assert 'script' not in parser.tags and 'img' not in parser.tags
            assert all(value==name for key,value in parser.attributes if key=='title' and value.startswith('name'))
            if view=='trace-graph':continue
            event_program=r'''
            let calls=[],window={__proof:0};const handlers=JSON.parse(require('node:fs').readFileSync(0,'utf8'));
            for(const handler of handlers)new Function('traceShowSpan','_traceGanttToggle','event','window',handler)(id=>calls.push(id),id=>calls.push(id),{stopPropagation(){}},window);
            console.log(JSON.stringify({calls,proof:window.__proof}));
            '''
            run=subprocess.run(['node','-e',event_program],input=json.dumps(parser.handlers),text=True,capture_output=True,check=True,timeout=10)
            evaluated=json.loads(run.stdout)
            assert evaluated['proof']==0
            assert identity in evaluated['calls']
