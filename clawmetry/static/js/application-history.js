/* Sessions and dated requests within the existing Tracing workspace. */
(function() {
  'use strict';
  var state = {app:null, view:'traces', conversation:null, whole:false, generation:0,
    items:[], cursor:null, args:null, picker:null, controller:null};
  function element(tag, text, className) {
    var node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (className) node.className = className;
    return node;
  }
  function button(text, handler) {
    var node = element('button', text, 'refresh-btn'); node.type = 'button';
    node.addEventListener('click', handler); return node;
  }
  function endpoint(args) {
    var params = new URLSearchParams();
    Object.keys(args).forEach(function(key) { if (args[key] !== null && args[key] !== undefined) params.set(key, args[key]); });
    return '/api/local/application-history?' + params.toString();
  }
  function period() {
    var range = state.picker.getRange(), now = Date.now();
    if (state.whole) return {since_ms:0, until_ms:now};
    if (range.mode === 'live') return {since_ms:now - 15*60000, until_ms:now};
    return {since_ms:Date.parse(range.since), until_ms:Date.parse(range.until)};
  }
  function initialize() {
    var host = document.getElementById('application-history-controls');
    if (!host) return;
    host.hidden = false;
    if (!state.picker) {
      state.picker = window.cmTimeRangePicker.mount(document.getElementById('app-history-period'), {
        name:'application-history', showLive:true, liveLabel:'Now (last 15 minutes)', calendarRanges:true,
        initial:'today', onChange:function() { state.conversation=null; state.whole=false; load(); }
      });
      document.getElementById('app-history-traces').addEventListener('click', function() { state.view='traces'; state.conversation=null; state.whole=false; load(); });
      document.getElementById('app-history-sessions').addEventListener('click', function() { state.view='sessions'; state.conversation=null; state.whole=false; load(); });
    }
    var timezone = Intl.DateTimeFormat().resolvedOptions().timeZone || 'Local timezone';
    document.getElementById('app-history-timezone').textContent = timezone;
    ['traces','sessions'].forEach(function(view) {
      var btn = document.getElementById('app-history-' + view);
      btn.setAttribute('aria-pressed', String(state.view === view));
    });
    var context = document.getElementById('app-history-session-context');
    context.replaceChildren(); context.hidden = !state.conversation;
    if (state.conversation) {
      context.append(element('span', 'Session ' + state.conversation + (state.whole ? ' · All retained requests' : ' · Requests in selected period')));
      if (!state.whole) context.append(button('Open whole conversation', function() { state.whole=true; load(); }));
      context.append(button('Back to sessions', function() { state.view='sessions'; state.conversation=null; state.whole=false; load(); }));
    }
  }
  function money(value) { return value === null || value === undefined ? 'Not reported' : '$' + Number(value).toFixed(value < .01 ? 4 : 3); }
  function usage(value) { return value === null || value === undefined ? 'Not reported' : Number(value).toLocaleString(); }
  function render(data) {
    var box = document.getElementById('trace-list');
    box.style.cssText = 'padding:0;overflow:hidden;'; box.replaceChildren();
    var head = element('div', undefined, 'app-history-heading');
    head.append(element('strong', state.view === 'sessions' ? 'Sessions in this period' : 'Requests in this period'));
    head.append(element('span', data.total + (data.total_is_complete === false ? '+ recorded results' : ' recorded results')));
    box.append(head);
    if (!state.items.length) {
      var text = state.view === 'sessions'
        ? 'No grouped conversations in this period. Send gen_ai.conversation.id or session.id to connect requests. Requests without an ID remain in Traces.'
        : 'No recorded requests in this period. Choose another date or check that the application is sending traces.';
      box.append(element('p', text, 'app-history-empty'));
    }
    state.items.forEach(function(row) {
      var node = element('button', undefined, 'app-history-row'); node.type='button';
      var title = element('span', undefined, 'app-history-story');
      title.append(element('strong', row.title || (state.view === 'sessions' ? row.conversation_id : row.trace_id)));
      title.append(element('small', new Date(state.view === 'sessions' ? row.last_ms : row.start_ms).toLocaleString()));
      if (state.view === 'sessions') title.append(element('small', row.conversation_id));
      var stats = element('span', undefined, 'app-history-stats');
      var values = state.view === 'sessions'
        ? [[row.trace_count + ' requests','In selected period'], [usage(row.token_count),'Tokens'], [money(row.cost_usd),'Recorded cost']]
        : [[row.span_count + ' operations', row.duration_ms == null ? 'Duration unavailable' : _traceFmtDur(row.duration_ms)],
           [usage(row.token_count),'Tokens'], [money(row.cost_usd), row.model || (row.model_count > 1 ? row.model_count + ' models' : 'Model not reported')]];
      values.forEach(function(pair) { var stat=element('span'); stat.append(element('b', pair[0]), element('small', pair[1])); stats.append(stat); });
      node.append(title,stats);
      node.addEventListener('click', function() {
        if (state.view === 'sessions') { state.conversation=row.conversation_id; state.view='traces'; state.whole=false; load(); }
        else viewTrace(row.trace_id);
      });
      box.append(node);
    });
    if (state.cursor) {
      var footer = element('div', undefined, 'app-history-heading');
      footer.append(button('Load more', function() { load(true); })); box.append(footer);
    }
    var coverage = document.getElementById('trace-coverage');
    coverage.hidden=false;
    var text = (data.retrieval_source === 'encrypted_archive' ? 'Saved encrypted history · As of ' : data.retrieval_source === 'query_cache' ? 'Cached answer from the machine · As of ' : (window.CLOUD_MODE ? 'From the connected machine · As of ' : 'From this machine · As of ')) + new Date(data.as_of_ms).toLocaleString() + '. ';
    text += new Date(data.period.since_ms).toLocaleString() + ' to ' + new Date(data.period.until_ms).toLocaleString() + ' (end excluded). ';
    text += state.whole ? 'Whole retained conversation. ' : 'Totals cover the selected period. ';
    if (data.truncated) text += 'Partial results: narrow the date range for complete totals. ';
    if (!data.history_index_complete) text += 'Older trace summaries are still being prepared. ';
    if (!data.conversation_backfill_complete) text += 'Older conversation IDs are still being checked. ';
    if (data.ungrouped_traces) text += data.ungrouped_traces + ' requests have no confirmed conversation ID. ';
    if (data.retrieval_source === 'encrypted_archive') {
      text += data.message + ' ';
      if (data.archive_expires_at) text += 'This lookup path is available until ' + new Date(data.archive_expires_at*1000).toLocaleString() + ' unless removed earlier. ';
    }
    text += 'Earlier or uncaptured data may be unavailable. Refresh to check for new activity.';
    coverage.textContent=text;
  }
  async function load(more) {
    // Every return to the list (including date/session controls) invalidates
    // both the detail request and its selected-operation payload requests.
    if (window._traceDetailController) window._traceDetailController.abort();
    window._traceRequestGeneration = (window._traceRequestGeneration || 0) + 1;
    window._traceData = null;
    window._traceSpanCache = Object.create(null);
    var app = _cmRuntimeFilter();
    if (state.app !== app) { state.app=app; state.view='traces'; state.conversation=null; state.whole=false; }
    var generation=++state.generation;
    if (state.controller) state.controller.abort();
    state.controller=new AbortController();
    initialize(); tracingShowList();
    var box=document.getElementById('trace-list');
    if (!box) return;
    var oldCoverage=document.getElementById('trace-coverage');
    if (oldCoverage) { oldCoverage.hidden=true; oldCoverage.textContent=''; }
    box.replaceChildren(element('p', window.CLOUD_MODE ? 'Loading saved history or requesting the connected machine. This can take up to a minute.' : 'Loading retained history…', 'app-history-empty'));
    if (!more) {
      state.items=[];
      state.args=Object.assign({agent_type:app, view:state.view, conversation_id:state.conversation, limit:50}, period());
      state.cursor=null;
    }
    var args=Object.assign({},state.args,{cursor:more ? state.cursor : null});
    try {
      var response=await fetch(endpoint(args), {signal:state.controller.signal});
      var data=await response.json();
      if (generation !== state.generation || app !== _cmRuntimeFilter() || _cmCurrentTab !== 'tracing') return;
      if (!response.ok || data.available === false || data.refresh_required || !Array.isArray(data.items)) {
        box.replaceChildren(element('p', data.message || 'History could not be loaded. Check the collector and refresh.', 'app-history-empty'));
        return;
      }
      state.items=more ? state.items.concat(data.items) : data.items;
      state.cursor=data.next_cursor; render(data);
    } catch (error) {
      if (generation !== state.generation || app !== _cmRuntimeFilter() || error.name === 'AbortError') return;
      box.replaceChildren(element('p','History could not be loaded. Keep the collector running and refresh.', 'app-history-empty'));
    }
  }
  window.cmApplicationHistory = {load:load, cancel:function(){state.generation++;if(state.controller)state.controller.abort();}, detailUrl:function(traceId,spanId) {
    var row=state.items.find(function(item){return item.trace_id===traceId;});
    var start=row && Number.isSafeInteger(row.start_ms) ? row.start_ms : null;
    return endpoint({agent_type:_cmRuntimeFilter(), view:spanId ? 'span_detail' : 'trace_detail', trace_id:traceId,
      span_id:spanId || null, since_ms:start===null?0:Math.max(0,start-1), until_ms:start===null?8640000000000000:start+1, limit:50});
  }};
})();
