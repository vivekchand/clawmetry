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
    start = source.index('function _invDoing(')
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
}))result[name]=_invDoing({...base,...extra});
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
