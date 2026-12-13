"""Execute the actual vanilla replay renderer with a minimal inert DOM."""
import shutil
import subprocess
from pathlib import Path

import pytest


def test_replay_partial_notice_and_pagination_use_the_actual_renderer(tmp_path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("The renderer execution check requires Node")
    app = Path(__file__).resolve().parents[1] / "clawmetry/static/js/app.js"
    script = tmp_path / "replay-render.cjs"
    script.write_text(r'''
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(process.argv[2], 'utf8');
const start = source.indexOf('(function _cmReplayTree()');
const end = source.indexOf('})();',start)+5;
const calls=[];
let resolve;
const context={window:{},URLSearchParams,fetch:(url)=>{
  calls.push(url);return new Promise(done=>{resolve=done;});
}};
vm.createContext(context);vm.runInContext(source.slice(start,end),context);
const api=context.window._cmReplayTree;
const button={dataset:{replayPage:'next'},disabled:false};
const mount={innerHTML:'',contains:value=>value===button,querySelectorAll:()=>[button]};
const page={session_id:'owned/session',runtime:'openclaw',row_count:1,turns:[],workflows:[],
  mode:null,
  coverage:{content_complete:false},truncated:true,next_cursor:{after_ts:1,after_span_id:'owned&span'}};
const click={target:{closest:()=>button},preventDefault:()=>{}};
(async()=>{
  api.renderTree(page,mount);
  assert.equal(calls.length,0);
  assert(mount.innerHTML.includes('data-note="content-partial"'));
  assert(mount.innerHTML.includes('Some event content could not be captured or safely shown.'));
  api.renderTree(page,mount,{home:page,name:'owned branch'});
  assert(mount.innerHTML.includes('data-note="content-partial"'));
  api.renderTree(page,mount);
  const pending=mount.onclick(click);
  assert.equal(calls.length,1);
  assert(calls[0].includes('owned%2Fsession'));
  assert(calls[0].includes('after_span_id=owned%26span'));
  await mount.onclick(click);assert.equal(calls.length,1);
  resolve({ok:true,json:async()=>({...page,mode:{permission:'plan'},coverage:{content_complete:true},truncated:false,next_cursor:null})});
  await pending;
  assert(!mount.innerHTML.includes('data-note="content-partial"'));
  assert(mount.innerHTML.includes('Previous events'));
  assert(mount.innerHTML.includes('>plan</div>'));
  button.disabled=false;button.dataset.replayPage='previous';
  const previous=mount.onclick(click);
  const earlier={...page};
  resolve({ok:true,json:async()=>earlier});await previous;
  assert.equal(earlier.mode,null);
  assert(!mount.innerHTML.includes('>plan</div>'));
  button.disabled=false;button.dataset.replayPage='next';
  const stale=mount.onclick(click);
  api.renderTree(null,mount);
  resolve({ok:true,json:async()=>page});await stale;
  assert.equal(mount.innerHTML,'');
})().catch(error=>{console.error(error);process.exitCode=1;});
''')
    result = subprocess.run([node, str(script), str(app)], capture_output=True,
                            text=True, timeout=15, check=False)
    assert result.returncode == 0, result.stderr
