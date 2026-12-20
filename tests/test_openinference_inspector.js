/* Exercise actual inspector functions with recorded tool/media/document data. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('clawmetry/static/js/app.js', 'utf8');
const start = source.indexOf('function _traceExtractMessages(');
const end = source.indexOf('function _traceSpanFilter(', start);
const pane = {innerHTML: ''};
let fetches = 0;
const full = {input: [{role:'user', content:'How does tracing work?'}], output: [
  {role:'assistant', content:[{type:'text', text:'Checking documentation'},
    {type:'image', image:{url:'https://example.invalid/private'}}],
   tool_calls:[{id:'one', function:{name:'search_docs',arguments:'{"q":"traces"}'}}]},
  {role:'tool', tool_call_id:'one', content:'Found documentation'}],
  attributes:{'retrieval.documents.0.document.content':'<img src=x onerror=alert(1)>',
              'retrieval.documents.0.document.url':'javascript:alert(1)',
              'retrieval.documents.0.document.score':0.75},
  links:[{trace_id:'linked-trace',span_id:'linked-operation'}],
  source_metadata:{resource:{'service.name':'support-bot','untrusted':'<script>unsafe()</script>'},
    scope:{name:'example-instrumentor',version:'1'}}};
const context = {window:{_traceData:{source:'spans',spans:[{span_id:'span'}]},_traceActiveSpanId:'span',_traceSpanCache:{span:full}},
  document:{getElementById:()=>pane}, fetch:()=>{fetches++;},
  escHtml: text=>String(text).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;')};
vm.createContext(context);
vm.runInContext(source.slice(start,end),context);
const messages = context._traceExtractMessages({kind:'llm'},full);
assert(messages.some(m=>m.role==='tool_call' && m.text.includes('search_docs')));
assert(messages.some(m=>m.role==='tool_result' && m.text.includes('one')));
assert(messages.some(m=>m.role==='assistant' && m.text==='Checking documentation'));
assert(messages.some(m=>m.role==='recorded_content' && m.text.includes('example.invalid')));

// OTLP detail can carry a block list under "contents". Keep roles and block order.
const blocks = context._traceExtractMessages({kind:'llm'}, {
  input: [{role:'user', contents:[{type:'text', text:'Which train?'}, 'After 8 AM.']}],
  output: [{role:'assistant', content:'', contents:[{type:'text', text:'Route 4.'}]}]
});
assert.deepEqual(Array.from(blocks, m => [m.role, m.text]), [
  ['user', 'Which train?'], ['user', 'After 8 AM.'], ['assistant', 'Route 4.']
]);
for (const primary of [{content:'Primary'}, {content:[{text:'Primary'}]}, {text:'Primary'}]) {
  const mixed = context._traceExtractMessages({kind:'llm'}, {
    input: [{role:'user', ...primary, contents:[{text:'Alternate'}]}]
  });
  assert.deepEqual(Array.from(mixed, m => m.text), ['Primary']);
}

context._traceSpanRenderDocuments();
assert(pane.innerHTML.includes('&lt;img'));
assert(!pane.innerHTML.includes('<img'));
assert(!pane.innerHTML.includes('href='));
assert(pane.innerHTML.includes('0.75'));
context._traceSpanRenderBlob('links');
assert(pane.innerHTML.includes('linked-operation'));
context._traceSpanRenderBlob('source_metadata');
assert(pane.innerHTML.includes('example-instrumentor'));
assert(pane.innerHTML.includes('&lt;script&gt;'));
assert(!pane.innerHTML.includes('<script>'));
assert.equal(fetches,0);
for (let index=1;index<=256;index++) full.attributes['retrieval.documents.'+index+'.document.id']='doc'+index;
context._traceSpanRenderDocuments();
assert(pane.innerHTML.includes('Additional documents exceed the display limit'));
console.log('OpenInference inspector assertions passed');
