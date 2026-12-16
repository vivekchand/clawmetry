/* Local authoring workspace. No timers, model calls, or background polling. */
(function () {
  'use strict';
  var nonce = new URLSearchParams(location.hash.slice(1)).get('quality-bootstrap');
  if (nonce) history.replaceState(null, '', location.pathname + location.search + '#evals');
  var state = {app: '', epoch: 0, dataset: null, target: null, configs: [], producer: null, session: null, readonly: !!(window.CLOUD_MODE || window.CLOUD_TOKEN)};
  var host, status, body, preview, scope, busy = false, running = null;
  var pending = new Set(), boundContext;
  function context() {
    var node=window.CLOUD_NODE_ID || '', account=window.CLOUD_TOKEN || '', key='';
    try { key=localStorage.getItem('cm-enc-key-'+node+'-'+account.slice(0,16)) || ''; } catch(e) {}
    return JSON.stringify([typeof _cmRuntimeFilter==='function'?_cmRuntimeFilter():'',!!window.CLOUD_MODE,node,account,key]);
  }
  function contextChanged() {
    if(!host) return;
    var current=context();
    if(boundContext !== undefined && boundContext !== current) {
      if(JSON.stringify(JSON.parse(boundContext).slice(1))!==JSON.stringify(JSON.parse(current).slice(1))) {
        state.session=null;var authority=document.getElementById('qw-authority');if(authority)authority.textContent='';
      }
      state.readonly=!!(window.CLOUD_MODE || window.CLOUD_TOKEN);
      reset(); state.app=''; scope.value='';
      host.querySelectorAll('input:not([type=hidden]),textarea').forEach(function(input){input.value='';});
      message('The application, computer, account, or key changed. Open the selected application again.');
    }
    boundContext=current;
  }
  function valid(epoch, identity) { contextChanged(); return epoch===state.epoch && identity===context(); }
  async function bounded(operation, hostedRead) {
    var controller=new AbortController(), timeout;
    var cancel;
    var stopped=new Promise(function(resolve,reject){cancel=function(){controller.abort();reject(Error('The review scope changed. Open the selected application again.'));};});
    pending.add(cancel);
    try {
      return await Promise.race([operation(controller.signal),stopped,new Promise(function(resolve,reject){
        timeout=setTimeout(function(){reject(Error(hostedRead ? 'This machine did not answer. Check the collector connection and refresh.' : 'The collector response timed out. The change may have saved. Retry the same draft to check its result.'));controller.abort();},hostedRead ? 75000 : 15000);
      })]);
    } finally { clearTimeout(timeout);pending.delete(cancel); }
  }
  function managed() { if(state.readonly && typeof window.CMQualityValidateManaged==='function')window.CMQualityValidateManaged(); }
  function el(tag, text, parent) {
    managed();
    var node = document.createElement(tag); if(['button','input','textarea','select'].includes(tag)) node.disabled = busy; if (text !== undefined) node.textContent = text;
    if (parent) parent.appendChild(node); return node;
  }
  function data(value, parent) { var p = el('pre', JSON.stringify(value, null, 2), parent); p.tabIndex = 0; return p; }
  function message(value) { status.textContent = value; }
  function failureMessage(result, statusCode, setup) {
    if (result && typeof result.message === 'string' && result.message.trim()) return result.message;
    if (statusCode === 402) return 'Quality review is unavailable with this plan or license. Check your plan and license in Settings.';
    if (setup) return 'Local review authorization is required. Run clawmetry quality on this machine and open its setup link.';
    return 'The collector could not complete this request. Check its connection and try again.';
  }
  function button(label, fn, parent) {
    var epoch=state.epoch,identity=context();
    var b = el('button', label, parent); b.type = 'button'; b.addEventListener('click', function () { if(b.closest('#qw-controls') || valid(epoch,identity)) run(b, fn); }); return b;
  }
  async function run(control, fn) {
    contextChanged(); if (busy) return;
    var ticket={epoch:state.epoch,identity:context()}; running=ticket;
    busy = true; host.setAttribute('aria-busy', 'true');
    host.querySelectorAll('button,input,textarea,select').forEach(function (b) { b.disabled = true; });
    try { await fn(); } catch (e) { if(valid(ticket.epoch,ticket.identity)) message(e.message || 'This request failed. Try again.'); }
    finally { if(running===ticket) { running=null; busy = false; host.removeAttribute('aria-busy'); host.querySelectorAll('button,input,textarea,select').forEach(function (b) { b.disabled = false; }); } }
  }
  function clearPreview() { preview.replaceChildren(); preview.hidden=true; }
  function reset() {
    pending.forEach(function(cancel){cancel();}); pending.clear(); running=null; busy=false;
    host.removeAttribute('aria-busy');host.querySelectorAll('button,input,textarea,select').forEach(function(control){control.disabled=false;});
    state.epoch++; state.dataset = null; state.target = null; state.configs = []; state.producer = null;
    body.replaceChildren(); clearPreview();
  }
  function appRequired() { if (!state.app || state.app === 'all') throw Error('Select one application before reviewing its work.'); }
  async function api(path, method, value, etag, holder) {
    contextChanged(); appRequired();
    if (method !== 'GET' && (state.readonly || !state.session)) throw Error('Local review authorization is required. Run clawmetry quality on this machine and open its setup link.');
    var epoch = state.epoch, identity=context(), app = state.app, headers = {};
    if (method === 'GET' && state.readonly) {
      if (typeof window.CMQualityRead !== 'function') throw Error('Encrypted quality reads are unavailable for this node. Open the local dashboard to review saved work.');
      var managed=await bounded(function(signal){return window.CMQualityRead(path, {app_id:app,signal:signal});},true);
      if(!valid(epoch,identity) || app!==state.app) throw Error('The review scope changed. Refresh saved records.');
      if(typeof window.CMQualityValidateManaged==='function')window.CMQualityValidateManaged();
      return managed;
    }
    if (method !== 'GET') {
      headers['Content-Type'] = 'application/json';
      // Preserve the key for an identical retry after an uncertain response.
      var signature = JSON.stringify([path, method, value, etag]);
      if (!holder.key || holder.signature !== signature) { holder.key = crypto.randomUUID(); holder.signature = signature; }
      headers['Idempotency-Key'] = holder.key;
      if (etag) headers['If-Match'] = etag;
    }
    var packet=await bounded(async function(signal) {
    var response = await fetch('/api/quality/' + path + (path.includes('?') ? '&' : '?') + 'app_id=' + encodeURIComponent(app), {
      method: method, signal:signal, credentials: 'same-origin', headers: headers, body: method === 'GET' ? undefined : JSON.stringify(value)
    });
    return {response:response,result:await response.json()};
    });
    var response=packet.response,result=packet.result;
    if (!valid(epoch,identity) || app !== state.app) throw Error('The application changed. Open the selected application again.');
    if (!response.ok) {
      if ([412, 428, 409].includes(response.status)) clearPreview();
      throw Error(failureMessage(result, response.status, false) + ([412, 428].includes(response.status) ? ' Refresh the record and review your draft again.' : ''));
    }
    if (method !== 'GET') { holder.key = null; holder.signature = null; }
    if (response.headers.get('ETag')) result.etag = response.headers.get('ETag');
    return result;
  }
  function get(path) { return api(path, 'GET'); }
  function form(title, fields, label, action, parent) {
    var epoch=state.epoch,identity=context();
    var f = el('form', undefined, parent || body); el('h4', title, f); var inputs = {}, receipt = {};
    fields.forEach(function (field) {
      var wrap = el('label', field.label, f), input;
      if (field.options) {
        input = el('select', undefined, wrap);
        field.options.forEach(function (o) { var opt = el('option', typeof o === 'string' ? o : o.label, input); opt.value = typeof o === 'string' ? o : o.value; });
      } else input = el(field.multiline ? 'textarea' : 'input', undefined, wrap);
      input.name = field.name; if(input.tagName === 'INPUT') input.type = field.type || 'text'; input.required = !!field.required;
      if (field.type === 'number') { input.step = 'any'; if (field.min !== undefined) input.min = field.min; }
      if (field.value !== undefined) input.value = field.value;
      if (field.max) input.maxLength = field.max;
      inputs[field.name] = input;
    });
    var submit = el('button', label, f); submit.type = 'submit';
    f.addEventListener('submit', function (e) { e.preventDefault(); if(!f.closest('#qw-controls') && !valid(epoch,identity))return; run(submit, function () {
      var values = {}; Object.keys(inputs).forEach(function (k) { values[k] = inputs[k].value; });
      return action(values, receipt, f);
    }); });
    return {element: f, inputs: inputs};
  }
  function json(value, fallback) {
    var parsed = value.trim() ? JSON.parse(value) : fallback;
    function validate(item) { if(typeof item === 'number' && !Number.isFinite(item)) throw Error('Use finite JSON numbers.'); if(item && typeof item === 'object') Object.values(item).forEach(validate); }
    validate(parsed); return parsed;
  }
  function names(value) { return value.split(',').map(function (v) { return v.trim(); }).filter(Boolean); }
  var producerLabels = {human:'Human',code:'Code',llm:'AI model (LLM)',agent:'Agent',decision:'Decision'};
  function producerContract(value) {
    if(!value || value.schema!=='owner-declared/1' || value.create_default!=='human' || value.update_omission!=='preserve' || value.attribution!=='owner-declared') return null;
    var kinds=value.source_kinds;
    if(!Array.isArray(kinds) || !kinds.length || kinds.length>5 || !kinds.includes('human') || new Set(kinds).size!==kinds.length || kinds.some(function(kind){return typeof kind!=='string' || !Object.prototype.hasOwnProperty.call(producerLabels,kind);})) return null;
    return kinds.slice();
  }
  function producerInfo(row,parent) {
    row=row || {};var payload=row.payload;
    if(!payload || typeof payload!=='object' || Array.isArray(payload)){el('p','Producer details are unavailable.',parent);el('p','Recorded actor: '+(typeof row.actor==='string' && row.actor ? row.actor : 'Unavailable'),parent);return;}
    var kind=payload.source_kind,basis=payload.source_kind_attribution;
    el('p','Recorded producer: '+(typeof kind==='string' && Object.prototype.hasOwnProperty.call(producerLabels,kind) ? producerLabels[kind] : 'Unknown label'),parent);
    el('p',basis==='owner-declared' ? 'Declared by a local reviewer. Producer identity and execution are not verified.' : basis===undefined || basis==='legacy-default' ? 'Legacy or unverified label. No explicit producer declaration was recorded.' : 'Unknown label basis. Producer identity and execution are not verified.',parent);
    el('p','Recorded actor: '+(typeof row.actor==='string' && row.actor ? row.actor : 'Unavailable'),parent);
    el('p','Recorded provenance: '+(typeof payload.provenance==='string' && payload.provenance ? payload.provenance : 'Unavailable'),parent);
  }
  function section(title, parent) { var s = el('section', undefined, parent || body); el('h3', title, s); return s; }
  function review(title, result, commit, after) {
    clearPreview(); el('h3', title, preview);
    el('p', 'Review the exact content and scope below. A changed or expired preview requires a new review.', preview);
    data(result.preview, preview); el('p', 'Preview expires: ' + new Date(result.expires_at * 1000).toLocaleString(), preview);
    var receipt = {};
    var label = el('label', undefined, preview), check = el('input', undefined, label); check.type = 'checkbox';
    label.appendChild(document.createTextNode(' I confirm this exact preview and scope.'));
    button(title === 'Review permanent erasure' ? 'Permanently erase reviewed copies' : 'Confirm reviewed action', async function () {
      if (!check.checked) throw Error('Confirm the exact preview before continuing.');
      if (Date.now() >= result.expires_at * 1000) { clearPreview(); throw Error('The preview expired. Preview the action again.'); }
      var saved = await commit(receipt); clearPreview(); message('The reviewed action was saved.'); if (after) await after(saved);
    }, preview);
    preview.hidden = false; preview.scrollIntoView({block: 'nearest'});
  }
  async function load() {
    appRequired(); body.replaceChildren(); clearPreview();
    var results = await Promise.all([get('datasets'), get('annotation-configs'), get('feedback')]);
    managed();
    state.producer = producerContract(results[2].feedback_producer);
    state.configs = results[1].items || [];
    if (state.readonly) message('Saved local reviews. Author changes on your local machine.');
    message(state.readonly ? 'Saved local reviews for '+state.app+'. Author changes on your local machine.' : 'Reviewing ' + state.app + '. Saved records retain their actor, version, and expiry.');
    var layout = el('div', undefined, body); layout.className = 'qw-ledger';
    var index = section('Datasets', layout), detail = section('Selected version', layout); detail.id = 'qw-dataset';
    el('p', 'Choose a dataset to inspect its retained versions and examples.', detail);
    var datasetList=el('div',undefined,index);
    function datasetRows(rows) { rows.forEach(function(row){button((row.payload || {}).name || row.id+' ('+row.state+')',function(){return openDataset(row.id);},datasetList);}); }
    datasetRows(results[0].items || []);
    if(!results[0].items.length) el('p','Create a dataset to collect examples from observed work.',datasetList);
    moreButton('More datasets','datasets',results[0].next_cursor,datasetList,function(page){datasetRows(page.items);});
    if(!state.readonly) form('Create dataset', [{name:'name',label:'Name',required:true,max:256}, {name:'expiry',label:'Retention in days',type:'number',min:1,value:7,required:true}], 'Create dataset', async function (v,r) {
      var saved = await api('datasets','POST',{name:v.name,expiry_days:Number(v.expiry)},null,r); await load(); await openDataset(saved.id);
    }, index);
    renderConfigurations(results[1]); renderFeedback(results[2]);
    if (state.target && !state.readonly) renderTarget();
  }
  async function openDataset(id, version) {
    var path = 'datasets/' + encodeURIComponent(id);
    var result = await get(path + (version ? '?version=' + version : ''));
    var row = result.dataset; state.dataset = row;
    var panel = document.getElementById('qw-dataset'); panel.replaceChildren(); clearPreview();
    el('h3', row.payload.name + ' · Version ' + row.revision, panel);
    el('p', 'Expires: ' + new Date(row.expires_at * 1000).toLocaleString() + '. Source copies can expire earlier.', panel);
    data({id:row.id,revision:row.revision,actor:row.actor,state:row.state,splits:row.payload.splits}, panel);
    form('Read a retained version', [{name:'version',label:'Version number',type:'number',min:1,value:row.revision,required:true}], 'Open version', function(v) { return openDataset(id,Number(v.version)); }, panel);
    button('Refresh current version', function () { return openDataset(id); }, panel);
    var examples = el('div', undefined, panel);
    async function examplePage(cursor) {
      var response = await get(path + '/examples?version=' + row.revision + (cursor ? '&cursor=' + encodeURIComponent(cursor) : ''));
      response.items.forEach(function (example) {
        var item = el('details', undefined, examples); el('summary', example.id + ' · Revision ' + example.revision + ' · ' + example.state, item); data(example, item);
        if (example.payload && !state.readonly) {
          exampleForm('Edit example', example.payload, async function(v,r) { await api(path+'/examples/'+encodeURIComponent(example.id),'PATCH',v,row.etag,r); await openDataset(id); }, item);
          var receipt = {}; button('Remove from current version', async function () {
            review('Review example removal', {expires_at:Date.now()/1000+300,preview:{example_id:example.id,version:row.revision,older_versions_retained:true}}, function(r) { return api(path+'/examples/'+encodeURIComponent(example.id),'DELETE',{confirmation:true},row.etag,r); }, function(){ return openDataset(id); });
          },item);
          erasureForm('example',example.id,example.etag,path,item);
        }
      });
      if (response.next_cursor) {var next=button('More examples',async function(){await examplePage(response.next_cursor);next.remove();},examples);}
    }
    await examplePage();
    if(!state.readonly) {
    form('Rename dataset', [{name:'name',label:'Name',value:row.payload.name,required:true,max:256}], 'Save name', async function(v,r) { await api(path,'PATCH',v,row.etag,r); await openDataset(id); },panel);
    exampleForm('Add manual example', {}, async function(v,r) { await api(path+'/examples','POST',v,row.etag,r); await openDataset(id); },panel);
    form('Named splits', [{name:'splits',label:'Split membership as JSON: {"regression":["example ID"]}',multiline:true,value:JSON.stringify(row.payload.splits,null,2),required:true}], 'Save split version', async function(v,r) { await api(path+'/splits','PUT',{splits:json(v.splits,{})},row.etag,r); await openDataset(id); },panel);
    form('Import examples', [{name:'format',label:'File format',options:['jsonl','csv']},{name:'content',label:'File content (maximum 500 rows and 1 MiB)',multiline:true,required:true,max:1048576}], 'Preview import', async function(v,r) {
      var response = await api(path+'/import/preview','POST',v,row.etag,r);
      review('Review import',response,function(receipt) { return api(path+'/import/commit','POST',{preview_token:response.preview_token},row.etag,receipt); },function(){return openDataset(id);});
    },panel);
    }
    ['jsonl','csv'].forEach(function(format){ button('Export version '+row.revision+' as '+format.toUpperCase(),async function(){
      var page = await get(path+'/export?version='+row.revision+'&format='+format), chunks=[page.content], manifest=page.manifest;
      while (page.next_cursor) { page=await get(path+'/export?version='+row.revision+'&format='+format+'&cursor='+encodeURIComponent(page.next_cursor)); chunks.push(format==='csv' ? page.content.slice(page.content.indexOf('\n')+1) : page.content); if(chunks.length>200) throw Error('The export exceeded its page limit.'); }
      download(chunks.join(''),id+'-v'+row.revision+'.'+format,'text/plain'); download(JSON.stringify(manifest,null,2),id+'-v'+row.revision+'-manifest.json','application/json');
      message('Export downloaded. Downloads cannot be recalled by later erasure.');
    },panel); });
    if(!state.readonly) erasureForm('dataset',id,row.etag,path,panel);
    if (state.target && !state.readonly) renderCapture(panel,row,path);
  }
  function download(value,name,type) { managed(); var url=URL.createObjectURL(new Blob([value],{type:type})),a=el('a'); a.href=url;a.download=name;a.click();URL.revokeObjectURL(url); }
  function exampleForm(title, value, save, parent) {
    form(title,[{name:'input',label:'Input as JSON',multiline:true,value:JSON.stringify(value.input === undefined ? '' : value.input,null,2),required:true}, {name:'reference_output',label:'Reference output as JSON (optional)',multiline:true,value:JSON.stringify(value.reference_output === undefined ? null : value.reference_output)}, {name:'observed_output',label:'Observed output as JSON (optional)',multiline:true,value:JSON.stringify(value.observed_output === undefined ? null : value.observed_output)}, {name:'metadata',label:'Metadata as JSON',multiline:true,value:JSON.stringify(value.metadata || {})}, {name:'splits',label:'Split names, separated by commas',value:(value.splits || []).join(',')}], 'Save example version',function(v,r){return save({input:json(v.input,null),reference_output:json(v.reference_output,null),observed_output:json(v.observed_output,null),metadata:json(v.metadata,{}),splits:names(v.splits)},r);},parent);
  }
  function erasureForm(kind,id,etag,path,parent) {
    var details=el('details',undefined,parent);el('summary','Permanent erasure',details);
    el('p','Removal keeps older versions. Permanent erasure removes managed copies across retained versions. Downloads cannot be recalled.',details);
    form('Preview permanent erasure',[{name:'reason',label:'Reason for erasure',required:true,max:8192}], 'Review affected copies',async function(v,r){
      var result=await api(path+'/erasure/preview','POST',{kind:kind,id:id,reason:v.reason},etag,r);
      review('Review permanent erasure',result,function(receipt){return api(path+'/erasure/commit','POST',{preview_token:result.preview_token,confirmation:true},etag,receipt);},async function(saved){ reset();await load();data(await get('erasures/'+encodeURIComponent(saved.id)),body); });
    },details);
  }
  function renderConfigurations(result) {
    var area=section('Annotation configurations');
    function rows(items) { items.forEach(function(row){var d=el('details',undefined,area);el('summary',(row.payload || {}).name+' · Revision '+row.revision,d);data(row,d);button('Read configuration history',async function(){await historyPage('annotation-configs/'+row.id,d);},d);
      if(row.payload && !state.readonly) configForm('Revise configuration',row.payload,async function(v,r){await api('annotation-configs/'+row.id,'PATCH',v,row.etag,r);await load();},d);
    });
    }
    rows(result.items || []);
    moreButton('More configurations','annotation-configs',result.next_cursor,area,function(page){state.configs.push.apply(state.configs,page.items);rows(page.items);host.querySelectorAll('select[name=config_id]').forEach(function(select){page.items.forEach(function(row){if(row.payload){var option=el('option',row.payload.name+' · Revision '+row.revision,select);option.value=row.id;}});});});
    if(!state.readonly) configForm('Create configuration',{},async function(v,r){await api('annotation-configs','POST',v,null,r);await load();},area);
  }
  function configForm(title,value,save,parent) {
    form(title,[{name:'name',label:'Name',required:true,value:value.name || ''},{name:'score_min',label:'Minimum score (optional)',type:'number',value:value.score_min == null ? '' : value.score_min},{name:'score_max',label:'Maximum score (optional)',type:'number',value:value.score_max == null ? '' : value.score_max},{name:'labels',label:'Allowed labels, separated by commas',value:(value.labels || []).join(',')}],'Save configuration',function(v,r){var b={name:v.name,labels:names(v.labels)};if(v.score_min!==''||v.score_max!==''){if(v.score_min===''||v.score_max==='')throw Error('Supply both score limits.');b.score_min=Number(v.score_min);b.score_max=Number(v.score_max);}return save(b,r);},parent);
  }
  function moreButton(label,path,cursor,parent,append) {
    if(!cursor)return;
    var next=button(label,async function(){var page=await get(path+'?cursor='+encodeURIComponent(cursor));append(page);next.remove();moreButton(label,path,page.next_cursor,parent,append);},parent);
  }
  async function historyPage(path,parent,cursor) {
    var result=await get(path+(cursor?'?cursor='+encodeURIComponent(cursor):''));
    if(!cursor){var prior=parent.querySelector('.qw-history');if(prior)prior.remove();var container=el('div',undefined,parent);container.className='qw-history';parent=container;}
    if(path.startsWith('feedback/')) (result.items || []).forEach(function(row){producerInfo(row,parent);});
    data(result.items,parent);
    if(result.next_cursor) {var next=button('More revisions',async function(){await historyPage(path,parent,result.next_cursor);next.remove();},parent);}
  }
  function renderFeedback(result) {
    var area=section('Saved feedback');
    function rows(items) {
    if(!result.items.length) el('p','Open a recorded trace and choose Review this work to add source-linked feedback.',area);
    items.forEach(function(row){var d=el('details',undefined,area);el('summary',row.id+' · Revision '+row.revision+(row.source_revised?' · Source changed':''),d);producerInfo(row,d);data(row,d);button('Read verdict history',async function(){await historyPage('feedback/'+row.id,d);},d);
      if(row.payload && !state.readonly) {
        feedbackForm(row.payload.target,row,d);
        erasureForm('feedback',row.id,row.etag,'datasets/'+encodeURIComponent(row.id),d);
        form('Retract feedback',[{name:'reason',label:'Reason for retraction',required:true,max:8192}],'Retract current verdict',async function(v,r){await api('feedback/'+row.id,'DELETE',v,row.etag,r);await load();},d);
      }
    });
    }
    rows(result.items);
    moreButton('More feedback','feedback',result.next_cursor,area,function(page){rows(page.items);});
  }
  function feedbackForm(target,row,parent) {
    if(!state.configs.length){el('p','Create an annotation configuration before recording a verdict.',parent);return;}
    var p=row ? row.payload : {};
    if(row && !state.producer && p.source_kind!=='human') {el('p','Upgrade the collector before revising this producer label.',parent);return;}
    var options=state.configs.filter(function(c){return c.payload;}).map(function(c){return {value:c.id,label:c.payload.name+' · Revision '+c.revision};});
    if(!options.length) { el('p','No retained configuration is available. Create a configuration first.',parent); return; }
    el('p',state.producer ? 'Choose who or what produced the judgment. This label does not verify identity or execution.' : 'This collector uses the legacy Human label. Automated feedback needs a newer collector.',parent);
    var producerOptions=[{value:'',label:row?'Keep recorded producer':'Choose producer'}].concat((state.producer || ['human']).map(function(kind){return {value:kind,label:producerLabels[kind]};}));
    form(row?'Revise verdict':'Record verdict',[{name:'source_kind',label:row?'Producer label (optional)':'Producer',options:producerOptions,value:'',required:!row},{name:'config_id',label:'Configuration',options:options,value:p.config_id || options[0].value},{name:'score',label:'Numeric score (optional)',type:'number',value:p.score == null?'':p.score},{name:'label',label:'Configured label (optional)',value:p.label || ''},{name:'explanation',label:'Explanation',multiline:true,value:p.explanation || '',max:8192}].concat(row?[{name:'reason',label:'Reason for revision',required:true,max:8192},{name:'confirmation',label:'If the source changed, type REVIEWED to confirm its new revision'}]:[]),'Save verdict',async function(v,r){
      var c=state.configs.find(function(c){return c.id===v.config_id;}),value={target:target,config_id:c.id,config_revision:c.revision,explanation:v.explanation};
      if(state.producer && v.source_kind)value.source_kind=v.source_kind;
      if(v.score!=='')value.score=Number(v.score);if(v.label!=='')value.label=v.label;
      if(row){value.reason=v.reason;value.confirm_source_revision=v.confirmation==='REVIEWED';}
      await api('feedback'+(row?'/'+row.id:''),row?'PATCH':'POST',value,row && row.etag,r);await load();
    },parent);
  }
  function renderTarget() {
    var area=section('Review selected work');data(state.target,area);
    var receipt={};button('Preview source and ownership binding',async function(){
      var result=await api('sources/preview','POST',{target:state.target},null,receipt);
      state.target=result.preview.target;
      review('Review source ownership',result,function(r){return api('sources/bind','POST',{target:result.preview.target,preview_token:result.preview_token,confirmation:true},null,r);},async function(){await load();});
    },area);
    feedbackForm(state.target,null,area);
    el('p','Select a dataset above to capture this source after binding it to this ownership generation.',area);
  }
  function renderCapture(parent,row,path) {
    form('Capture selected work',[{name:'fields',label:'Fields to copy, separated by commas: input, observed_output, documents',value:'input, observed_output, documents',required:true},{name:'reference_output',label:'Reference output as JSON (optional)',multiline:true},{name:'splits',label:'Split names, separated by commas'}],'Preview capture',async function(v,r){
      var result=await api(path+'/capture/preview','POST',{target:state.target,fields:names(v.fields),reference_output:json(v.reference_output,null),splits:names(v.splits)},row.etag,r);
      review('Review capture',result,function(receipt){return api(path+'/capture/commit','POST',{preview_token:result.preview_token},row.etag,receipt);},function(){return openDataset(row.id);});
    },parent);
  }
  function conversation(span) {
    span=span || {};
    var keys=['gen_ai.conversation.id','traceloop.association.properties.thread_id','session.id','conversation.id','openclaw.session_id','session_id'];
    function usable(value){return typeof value==='string' && value.trim() && Array.from(value).length<=1024 && !/\[(?:email|phone|card|iban|national_id|REDACTED[^\]]*|WITHHELD[^\]]*)\]/i.test(value);}
    if(usable(span.conversation_id) && typeof span.conversation_source==='string' && /^(span|resource):/.test(span.conversation_source) && keys.includes(span.conversation_source.split(':').slice(1).join(':')))return span.conversation_id;
    var attrs=span.attributes || {},resource=(span.source_metadata || {}).resource || {};
    for(var key of keys)for(var values of [attrs,resource])if(usable(values[key]))return values[key];
    return null;
  }
  window.CMQualityContextChanged=contextChanged;
  window.CMQualityExpire = function () {
    if (!host) return; reset(); state.session = null;
    message('Saved content expired or was erased. Refresh saved records to request a verified current read.');
  };
  window.CMQuality = {
    contextChanged:contextChanged,
    fromTrace: function(kind) {
      var trace=window._traceData,spanId=window._traceActiveSpanId,cache=(window._traceSpanCache || {})[spanId],span=cache && (cache.span || cache);
      if(!trace) return;
      var target={kind:kind,trace_id:trace.trace_id};
      if(kind==='span'||kind==='document')target.span_id=spanId;
      if(kind==='session') {var cid=conversation(span);if(!cid){message('This operation has no recorded conversation identity.');return;}target={kind:'session',conversation_id:cid};}
      if(kind==='document'){target.document_index=Number(document.getElementById('qw-document-index').value);}
      reset();state.target=target;state.app=typeof _cmRuntimeFilter==='function'?_cmRuntimeFilter():'';scope.value=state.app;state.target=target;
      if(typeof switchTab==='function')switchTab('evals');
      run(null,async function(){await load();document.getElementById('quality-workspace').scrollIntoView();});
    },
    load: function(){return run(null,load);}
  };
  document.addEventListener('DOMContentLoaded',async function(){
    host=document.getElementById('quality-workspace');status=document.getElementById('qw-status');body=document.getElementById('qw-body');preview=document.getElementById('qw-preview');scope=document.getElementById('qw-app');boundContext=context();
    document.addEventListener('change',contextChanged);window.addEventListener('storage',contextChanged);window.addEventListener('focus',contextChanged);document.addEventListener('visibilitychange',contextChanged);
    host.addEventListener('click',contextChanged,true);host.addEventListener('submit',contextChanged,true);
    form('Choose application',[{name:'app',label:'Application service name',required:true}], 'Open review workspace',async function(v){reset();state.app=v.app;scope.value=v.app;await run(null,load);},document.getElementById('qw-controls'));
    button('Use selected application',async function(){var app=typeof _cmRuntimeFilter==='function'?_cmRuntimeFilter():'';reset();state.app=app;scope.value=app;await run(null,load);},document.getElementById('qw-controls'));
    document.getElementById('qw-refresh').addEventListener('click',function(){run(null,load);});
    if(state.readonly){message('Author reviews on your local machine. Hosted mutation transport is not available.');return;}
    try {
      var exchanged=!!nonce;
      var authEpoch=state.epoch,authContext=context();
      var setup=await bounded(async function(signal){var response=await fetch('/api/quality/session',{method:nonce?'POST':'GET',credentials:'same-origin',headers:nonce?{'Content-Type':'application/json'}:{},signal:signal,body:nonce?JSON.stringify({nonce:nonce}):undefined});return {response:response,session:await response.json()};});nonce=null;
      if(!valid(authEpoch,authContext))return;
      var response=setup.response,session=setup.session;if(!response.ok)throw Error(failureMessage(session,response.status,true));
      if (exchanged) {
        var verified=await bounded(async function(signal){var response=await fetch('/api/quality/session',{credentials:'same-origin',signal:signal});return {ok:response.ok,status:response.status,data:await response.json()};});
        if(!valid(authEpoch,authContext))return;
        if(!verified.ok) throw Error(failureMessage(verified.data,verified.status,true));
        session=verified.data;
      }
      state.session=session;message('Local review session ready.');
      var authority=document.getElementById('qw-authority');if(authority) authority.textContent='Verified local review scope: '+JSON.stringify(session);
    } catch(e){message(e.message);}
  });
}());
