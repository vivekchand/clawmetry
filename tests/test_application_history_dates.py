"""Calendar presets use local dates, including 23/25-hour days."""
import json
import os
from pathlib import Path
import subprocess

import pytest



@pytest.fixture(scope="session", autouse=True)
def server():
    """Isolated store/protocol checks never boot the installed gateway."""
    yield None

@pytest.mark.parametrize('day,expected_hours', [('2026-03-30T12:00:00Z',23),('2026-10-26T12:00:00Z',25)])
def test_yesterday_respects_dst(day, expected_hours):
    script=Path(__file__).parents[1]/'clawmetry/static/js/time-range-picker.js'
    code="""
      global.window=global;
      require(process.argv[1]);
      const range=cmTimeRangePicker.buildRange('calendar',{day:'yesterday',now:process.argv[2]});
      console.log(JSON.stringify({range,hours:(Date.parse(range.until)-Date.parse(range.since))/3600000,
        startHour:new Date(range.since).getHours(),endHour:new Date(range.until).getHours()}));
    """
    result=subprocess.run(['node','-e',code,str(script),day],env={**os.environ,'TZ':'Europe/Amsterdam'},
                          capture_output=True,text=True,check=True)
    value=json.loads(result.stdout)
    assert value['hours']==expected_hours
    assert value['startHour']==value['endHour']==0
    assert value['range']['label']=='Yesterday'


def test_otel_operation_title_is_not_invented_as_a_user_message():
    script=Path(__file__).parents[1]/'clawmetry/static/js/app.js'
    code="""
      const fs=require('node:fs'),vm=require('node:vm');
      const source=fs.readFileSync(process.argv[1],'utf8');
      const fn=source.match(/^function _traceExtractMessages\\b[\\s\\S]*?^\\}/m)[0];
      const context={window:{_traceData:{source:'spans',summary:{title:'predict'}}}};
      vm.createContext(context);vm.runInContext(fn,context);
      const missing=context._traceExtractMessages({kind:'llm'},null);
      const input=context._traceExtractMessages({kind:'llm'},{input:'sensor value',output:'0.9'});
      const chat=context._traceExtractMessages({kind:'llm'},{input:[{role:'user',content:'Question'}]});
      console.log(JSON.stringify({missing,input,chat}));
    """
    result=subprocess.run(['node','-e',code,str(script)],capture_output=True,text=True,check=True)
    value=json.loads(result.stdout)
    assert value['missing']==[]
    assert value['input']==[{'role':'input','text':'sensor value'},{'role':'output','text':'0.9'}]
    assert value['chat']==[{'role':'user','text':'Question'}]


def test_direct_list_navigation_cancels_detail_and_invalidates_old_payloads():
    script=Path(__file__).parents[1]/'clawmetry/static/js/application-history.js'
    code="""
      global.window=global;let aborted=false;
      window._traceRequestGeneration=7;window._traceData={trace_id:'old'};
      window._traceSpanCache={old:'payload'};
      window._traceDetailController={abort:()=>aborted=true};
      global._cmRuntimeFilter=()=> 'app';
      global.document={getElementById:()=>null};global.tracingShowList=()=>{};
      require(process.argv[1]);
      cmApplicationHistory.load().then(()=>console.log(JSON.stringify({aborted,
        generation:window._traceRequestGeneration,data:window._traceData,cache:window._traceSpanCache})));
    """
    result=subprocess.run(['node','-e',code,str(script)],capture_output=True,text=True,check=True)
    assert json.loads(result.stdout)=={'aborted':True,'generation':8,'data':None,'cache':{}}
