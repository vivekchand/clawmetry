"""Saved-only boot owns one tracing load and preserves untrusted app identities."""
from html.parser import HTMLParser
from pathlib import Path
import json,subprocess
import pytest

SCRIPT=Path(__file__).parents[1]/'clawmetry/static/js/app.js'

@pytest.fixture(scope='session',autouse=True)
def server():yield None


def test_saved_workspace_boots_once_after_unlock_without_a_live_catalog():
    program=r'''
    const fs=require('node:fs');const source=fs.readFileSync(process.argv[1],'utf8');
    global.window=global;window.CM_ARCHIVE_ONLY=true;var active='all',switches=0,loads=0,fail=true;
    var select={value:'all',innerHTML:''},wrap={style:{}},controls={hidden:true};
    global.document={getElementById:id=>id==='cm-global-runtime'?select:id==='cm-global-runtime-wrap'?wrap:controls};
    global.localStorage={getItem:()=>null};global.t=(key,args,fallback)=>fallback;
    var _CM_RT_LABEL={claude_code:'Claude Code'},_CM_RT_PREFIXES={claude_code:1},_CM_OTLP_RT=Object.create(null),_cmGlobalRtCounts={},_cmFreeRuntimes={},_cmLockedRuntimes={},_cmRunningRuntimes={},_cmCurrentTab='tracing',_cmArchiveBootstrapPromise=null;
    function _cmRuntimeFilter(){return active;}function _cmRuntimeFilterUrlPin(){return null;}function _cmSetRuntimeFilter(value){active=value;}
    function _cmApplyRuntimeTabVisibility(){}function switchTab(name){if(name!=='tracing')throw new Error('Opened live screen');switches++;}
    eval(['escHtml','escAttr'].map(name=>source.split('\n').find(line=>line.startsWith('function '+name+'('))).join('\n'));
    function extract(name){const start=source.search(new RegExp('^(?:async )?function '+name+'\\(','m'));const match=/^(?:async )?function /mg;match.lastIndex=start+1;const next=match.exec(source);return source.slice(start,next?next.index:undefined);}
    eval(['_cmRegisterOtlpRuntime','_cmIsOtlpRuntime','_cmPopulateGlobalRuntime','_cmBootstrapArchivedRuntime'].map(extract).join('\n'));
    const names=['claude_code','助手 " onfocus="window.__proof=1','__proto__','constructor','hasOwnProperty'];
    window.cmLoadArchivedApplications=async()=>{loads++;if(fail)throw new Error('Unlock this archive');return {items:names.map(agent_type=>({agent_type}))};};
    (async()=>{
      try{await _cmBootstrapArchivedRuntime();}catch(error){}
      if(switches!==0)throw new Error('Failed unlock loaded a request');
      fail=false;await Promise.all([_cmBootstrapArchivedRuntime(),_cmBootstrapArchivedRuntime()]);
      console.log(JSON.stringify({loads,switches,html:select.innerHTML,names,active}));
    })().catch(error=>{console.error(error);process.exit(1);});
    '''
    result=subprocess.run(['node','-e',program,str(SCRIPT)],capture_output=True,text=True,check=True,timeout=10)
    value=json.loads(result.stdout)
    assert value['switches']==1 and value['loads']==2
    class Options(HTMLParser):
        def __init__(self):super().__init__(convert_charrefs=True);self.values=[];self.attributes=[]
        def handle_starttag(self,tag,attrs):
            self.attributes.extend(attrs)
            if tag=='option':self.values.append(dict(attrs)['value'])
    parsed=Options();parsed.feed(value['html'])
    assert set(parsed.values)==set(value['names'])
    assert all(key!='onfocus' for key,item in parsed.attributes)
    assert value['active'] in value['names']
