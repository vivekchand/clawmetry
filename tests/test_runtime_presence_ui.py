"""The existing Agents roster must not infer model work from process presence."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest


def test_roster_process_evidence_is_fresh_and_never_a_work_assertion():
    node = shutil.which('node')
    if not node:
        pytest.skip('node is not installed')
    source = (Path(__file__).parents[1] / 'clawmetry/static/js/app.js').read_text()
    start = source.index('function _invLive(')
    end = source.index('\nasync function _invFetchData(', start)
    script = source[start:end] + r'''
const now=Date.now()/1000;
const base={liveKnown:true,liveWorking:0,liveWaiting:0,running:true};
const result={};
for(const [name,extra] of Object.entries({
 fresh:{presence:{state:'present',observed_at:now}},
 stale:{presence:{state:'present',observed_at:now-91}},
 future:{presence:{state:'present',observed_at:now+30}},
 legacy:{},unknown:{presence:{state:'unknown',observed_at:now}},
 work:{liveWorking:1,presence:{state:'unknown',observed_at:now}}
}))result[name]=_invLive({...base,...extra});
console.log(JSON.stringify(result));
'''
    run = subprocess.run([node, '-e', script], capture_output=True, text=True, timeout=20)
    assert run.returncode == 0, run.stderr
    result = json.loads(run.stdout)
    assert result['fresh']['word'] == 'Process observed'
    assert 'does not establish current model work' in result['fresh']['tip']
    assert result['fresh']['sessions'] == 0
    for case in ('stale', 'future', 'legacy', 'unknown'):
        assert result[case]['word'] != 'Process observed'
        assert result[case]['word'] != 'Up, not working'
    # Existing recorded-output evidence remains independent from the probe.
    assert result['work']['word'] == 'Working' and result['work']['sessions'] == 1


def test_roster_row_and_partition_do_not_promote_legacy_or_stale_running():
    node = shutil.which('node')
    if not node:
        pytest.skip('node is not installed')
    source = (Path(__file__).parents[1] / 'clawmetry/static/js/app.js').read_text()
    live = source[source.index('function _invLive('):source.index('\nasync function _invFetchData(')]
    start = source.index('function _invIsRecentlyActive(')
    end = source.index('\n// Node health,', start)
    script = r"""
const window={CLOUD_MODE:true};
const escHtml=String,escAttr=String,_e=String;
const t=(key,args,fallback)=>fallback;
const _invOwnerLabel=()=> 'Owner',_invHasCost=()=>false;
const _invExpandHtml=()=>'',_invAgeWords=()=> '2d ago';
""" + live + source[start:end] + r"""
const now=Date.now()/1000;
const base={agentKey:'claude_code',liveKnown:true,running:true,lastSeenSecs:172800};
const out={};
for(const [name,extra] of Object.entries({
 legacy:{},stale:{presence:{state:'present',observed_at:now-91}},
 future:{presence:{state:'present',observed_at:now+30}},
 fresh:{presence:{state:'present',observed_at:now}}
})){
 const a={...base,...extra};
 out[name]={html:_invRosterRow(a,'all'),active:_invIsRecentlyActive(a)};
}
console.log(JSON.stringify(out));
"""
    run = subprocess.run([node, '-e', script], capture_output=True, text=True, timeout=20)
    assert run.returncode == 0, run.stderr
    result = json.loads(run.stdout)
    for case, row in result.items():
        assert 'Time since the latest recorded session activity.' in row['html']
        assert 'up now' not in row['html'] and 'Only OpenClaw' not in row['html']
        assert row['active'] is (case == 'fresh')


def test_locked_switcher_retains_evidence_and_checks_age_at_render_time():
    node = shutil.which('node')
    if not node:
        pytest.skip('node is not installed')
    source = (Path(__file__).parents[1] / 'clawmetry/static/js/app.js').read_text()
    start = source.index('async function _cmLoadDetectedRuntimes(')
    loader = source[start:source.index('\n// Server-authoritative', start)]
    start = source.index('function _cmPopulateGlobalRuntime(')
    renderer = source[start:source.index('\n// True iff', start)]
    script = r"""
let clock=1000000; Date.now=()=>clock*1000;
let records=[];
const window={CLOUD_MODE:true,__cmSnap:async()=>({detectedRuntimes:records})};
const wrap={style:{}},sel={};
const document={getElementById:id=>id==='cm-global-runtime-wrap'?wrap:sel};
const localStorage={getItem:()=> 'all'};
const _CM_RT_LABEL={codex:'Codex',claude_code:'Claude Code'};
let _cmRunningRuntimes={},_cmGlobalRtCounts={},_cmFreeRuntimes={};
const _cmLockedRuntimes={codex:1,claude_code:1};
const _cmRuntimeFilter=()=> 'all',_cmRuntimeFilterUrlPin=()=>null;
const _cmIsOtlpRuntime=()=>false,_cmApplyRuntimeTabVisibility=()=>{};
const escHtml=String,escAttr=String;
""" + loader + renderer + r"""
(async()=>{
const out={};
for(const [name,extra] of Object.entries({
 fresh:{presence:{state:'present',observed_at:clock}},
 stale:{presence:{state:'present',observed_at:clock-91}},
 future:{presence:{state:'present',observed_at:clock+1}},
 unknown:{presence:{state:'unknown',observed_at:clock}},legacy:{},
 history:{dataPresent:true}
})){
 records=[{name:'claude_code',running:true,...extra}];
 await _cmLoadDetectedRuntimes(); _cmPopulateGlobalRuntime({});out[name]=sel.innerHTML;
}
records=[{name:'claude_code',presence:{state:'present',observed_at:clock}}];
await _cmLoadDetectedRuntimes();clock+=91;_cmPopulateGlobalRuntime({});out.expiredAfterLoad=sel.innerHTML;
console.log(JSON.stringify(out));
})().catch(e=>{console.error(e);process.exit(1)});
"""
    run = subprocess.run([node, '-e', script], capture_output=True, text=True, timeout=20)
    assert run.returncode == 0, run.stderr
    result = json.loads(run.stdout)
    assert 'Process observed' in result['fresh']
    for case in ('stale', 'future', 'unknown', 'legacy', 'expiredAfterLoad'):
        assert 'Current process status unknown' in result[case]
        assert 'Process observed' not in result[case]
    assert 'Saved history found' in result['history']
    assert all('running here' not in html for html in result.values())
