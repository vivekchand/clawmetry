/* Model usage for the selected custom application. No background poller. */
(function() {
  'use strict';
  var state={picker:null,controller:null,generation:0,args:null,items:[],cursor:null};
  function node(tag,text,cls) {var el=document.createElement(tag);if(text!==undefined)el.textContent=text;if(cls)el.className=cls;return el;}
  function count(value) {if(value==null)return 'Not reported';try{return BigInt(value).toLocaleString();}catch(_){return String(value);}}
  function usd(value) {
    if(value==null)return 'Not reported';
    var number=Number(value);
    return '$'+(number===0?'0.00':number<.0001?number.toExponential(4):number.toLocaleString(undefined,{minimumFractionDigits:2,maximumFractionDigits:6}));
  }
  function cell(value,money) {return value.state==='known'?(money?usd(value.value):count(value.value)):
    ({missing:'Not reported',invalid:'Invalid value',conflict:'Conflicting values',not_applicable:'Not applicable'}[value.state]||'Unavailable');}
  function button(text,handler) {var el=node('button',text,'refresh-btn');el.type='button';el.addEventListener('click',handler);return el;}
  function table(headers,rows) {
    var wrap=node('div',undefined,'app-costs-table'),table=node('table',undefined,'usage-table'),head=node('thead'),tr=node('tr');
    headers.forEach(function(text){tr.append(node('th',text));});head.append(tr);table.append(head);
    var body=node('tbody');rows.forEach(function(values){var row=node('tr');values.forEach(function(value){var td=node('td');if(value instanceof Node)td.append(value);else td.textContent=value;row.append(td);});body.append(row);});
    table.append(body);wrap.append(table);return wrap;
  }
  function heading(box,text) {box.append(node('h3',text));}
  function render(data) {
    var box=document.getElementById('app-costs-results');box.replaceChildren();
    var coverage=document.getElementById('app-costs-coverage');
    var status=document.getElementById('app-costs-status');
    status.hidden=data.total_is_complete!==false;
    status.textContent=data.truncated?'Partial totals: choose a narrower period to see all recorded calls.':
      (data.invalid_records||data.invalid_times||data.uncertain_operations)?'Some captured operations could not be included. Open coverage details before using these totals.':
      'Usage capture began '+new Date(data.activated_ms).toLocaleString()+'. Earlier calls in this period may be unavailable.';
    coverage.textContent=(window.CLOUD_MODE?'From the connected machine. ':'From this machine. ')+
      'As of '+new Date(data.as_of_ms).toLocaleString()+'. '+
      new Date(data.period.since_ms).toLocaleString()+' to '+new Date(data.period.until_ms).toLocaleString()+' (end excluded). '+
      (data.truncated?'Partial totals: narrow the date range. ':'')+
      (data.invalid_times?data.invalid_times+' calls have no valid start time and are excluded. ':'')+
      (data.invalid_records?data.invalid_records+' records could not be read. ':'')+
      (data.uncertain_operations?data.uncertain_operations+' operations have invalid or conflicting model-call declarations and are excluded. ':'')+
      (data.activated_ms?'Validated usage capture began '+new Date(data.activated_ms).toLocaleString()+'. Earlier calls may be unavailable. ':'Update the collector and send new model calls to capture validated usage. ')+
      'Reported USD comes from your application. No price estimate is included. This is not an invoice.';
    var summary=node('div',undefined,'app-costs-summary');
    [[count(data.totals.operations),'Recorded model calls'],[count(data.totals.derived_total),'Known tokens'],
      [usd(data.totals.reported_usd),'Reported USD']].forEach(function(pair){var el=node('div');el.append(node('strong',pair[0]),node('span',pair[1]));summary.append(el);});box.append(summary);
    box.append(node('p',data.totals.usage_missing+' calls lack complete token usage. '+data.totals.money_missing+' calls lack a valid reported cost. Known totals exclude missing, invalid and conflicting values.','app-costs-note'));
    if(!data.total) {box.append(node('p','No recorded model calls match this period and these filters. Choose another period or send model operations with GenAI or OpenInference attributes.','app-history-empty'));return;}
    heading(box,'Models in this period');
    box.append(table(['Model / provider','Calls','Input tokens','Output tokens','Cache reads','Cache writes','Reported USD'],data.models.map(function(row){return [
      (row.model||'Model not reported')+' / '+(row.provider||'Provider not reported'),count(row.operations),count(row.input),count(row.output),count(row.cache_read),count(row.cache_write),usd(row.reported_usd)];})));
    if(data.model_rows_limited)box.append(node('p','Showing the 200 largest model/provider groups. Use a model filter to inspect another group.','app-costs-note'));
    heading(box,'Daily usage (UTC)');
    box.append(table(['Day','Calls','Known tokens','Reported USD'],data.daily.map(function(row){return [row.day,count(row.operations),count(row.derived_total),usd(row.reported_usd)];})));
    heading(box,'Model calls');
    box.append(node('p','Each row is one captured model operation. Open request shows its current trace, which can include updates made after these totals.','app-costs-note'));
    box.append(table(['Started','Model','Input / output','Reported USD','Duration','Request'],state.items.map(function(row){
      var models=row.models,model=['response_model','requested_model','model'].map(function(key){return models[key].state==='known'?models[key].value:null;}).find(function(value){return value!==null;});
      var name=node('span',model||'Not reported');name.title='Requested: '+(models.requested_model.value||'Not reported')+'; reported response: '+(models.response_model.value||'Not reported');
      return [new Date(Number(BigInt(row.start_ns.value)/1000000n)).toLocaleString(),name,cell(row.usage.input,false)+' / '+cell(row.usage.output,false),cell(row.reported_usd,true),
        row.duration_ns.state==='known'?(Number(row.duration_ns.value)/1e6).toLocaleString(undefined,{maximumFractionDigits:3})+' ms':'Unknown',
        button('Open request',function(){switchTab('tracing');if(window.cmApplicationHistory)window.cmApplicationHistory.cancel();viewTrace(row.trace_id);})];
    })));
    if(state.cursor)box.append(button('Load more calls',function(){load(true);}));
  }
  function initialize() {
    if(state.picker)return;
    state.picker=window.cmTimeRangePicker.mount(document.getElementById('app-costs-period'),{name:'application-costs',showLive:true,liveLabel:'Now (last 15 minutes)',calendarRanges:true,initial:'today',onChange:function(){load();}});
    document.getElementById('app-costs-refresh').addEventListener('click',function(){load();});
    document.getElementById('app-costs-filter').addEventListener('click',function(){load();});
  }
  async function load(more) {
    if(document.hidden||_cmCurrentTab!=='usage')return;
    initialize();var app=_cmRuntimeFilter(),generation=++state.generation;
    if(state.controller)state.controller.abort();state.controller=new AbortController();
    var box=document.getElementById('app-costs-results');
    box.replaceChildren(node('p',window.CLOUD_MODE?'Requesting recorded usage from this machine. Keep the collector connected.':'Loading recorded model usage…','app-history-empty'));
    document.getElementById('app-costs-coverage').textContent='';
    document.getElementById('app-costs-status').hidden=true;
    if(!more) {
      var range=state.picker.getRange(),now=Date.now();
      state.args={agent_type:app,view:'costs',limit:50,since_ms:range.mode==='live'?now-15*60000:Date.parse(range.since),until_ms:range.mode==='live'?now:Date.parse(range.until)};
      ['model','provider','conversation'].forEach(function(key){var value=document.getElementById('app-costs-'+key).value;if(value)state.args[key==='conversation'?'conversation_id':key]=value;});
      state.items=[];state.cursor=null;
    }
    var args=Object.assign({},state.args);if(more)args.cursor=state.cursor;
    try {
      var response=await fetch('/api/local/application-history?'+new URLSearchParams(args),{signal:state.controller.signal});var data=await response.json();
      if(generation!==state.generation||app!==_cmRuntimeFilter()||_cmCurrentTab!=='usage')return;
      if(!response.ok||data.available===false||data.refresh_required||!data.totals)throw new Error(data.message||'Update the collector and refresh to load model usage.');
      state.items=more?state.items.concat(data.items):data.items;state.cursor=data.next_cursor;render(data);
    } catch(error) {
      if(generation!==state.generation||error.name==='AbortError')return;
      box.replaceChildren(node('p',error.message||'Costs could not be loaded. Reconnect this machine and refresh.','app-history-empty'));
      var guide=node('a','Open the application integration guide');
      guide.href='https://github.com/vivekchand/clawmetry/blob/main/docs/AI_APPLICATIONS.md#inspect-model-usage-and-reported-cost';
      guide.target='_blank';guide.rel='noopener noreferrer';box.append(guide);
    }
  }
  function cancel(){state.generation++;if(state.controller)state.controller.abort();}
  document.addEventListener('visibilitychange',function(){if(document.hidden)cancel();});
  window.cmApplicationCosts={load:load,cancel:cancel};
})();
