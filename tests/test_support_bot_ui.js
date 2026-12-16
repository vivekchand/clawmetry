const fs = require('fs');
const vm = require('vm');
const path = require('path');
const assert = require('assert/strict');
class Element {
  constructor(tag) { this.tag = tag; this.children = []; this.events = {}; this.value = ''; this.disabled = false; this.hidden = false; this.textContent = ''; }
  append(...nodes) { for (const n of nodes) { n.parent = this; this.children.push(n); } }
  replaceChildren(...nodes) { this.children = []; this.append(...nodes); }
  setAttribute(name, value) { this[name] = value; }
  addEventListener(name, callback) { this.events[name] = callback; }
  remove() { this.parent.children = this.parent.children.filter(x => x !== this); }
  focus() {}
  scrollIntoView() {}
  set innerHTML(_) { throw Error('Unsafe HTML write'); }
}
const names = ['message','chat-form','conversation','status','error','send','new-conversation','welcome','model-name','history-note','collector-links'];
const dom = Object.fromEntries(names.map(x => [x, new Element(x)]));
const suggestions = [new Element('button'),new Element('button'),new Element('button')];
let calls = [], pending = null;
const config = {model:'local-model',collectors:[{name:'Phoenix',url:'http://127.0.0.1:16006/v1/traces'},{name:'unsafe',url:'javascript:alert(1)'},{name:'external',url:'https://example.com'}]};
const malicious = '<img src=x onerror=alert(1)>';
const reply = {answer:malicious,model:'real',trace_id:'a'.repeat(32),span_id:'b'.repeat(16),usage:{input_tokens:0},sources:[{url:'javascript:alert(1)',title:malicious},{url:'https://github.com/vivekchand/clawmetry/blob/main/README.md',title:'Readme',id:'D12'}],policy:{decision:'allow',reason:'Read-only tools'},steps:[{name:'search',status:'ok'}]};
function response(data, status=200) { return {ok:status<400,status,json:async()=>data}; }
async function fetch(url, opts) { calls.push({url,opts}); if (url==='/api/config') return response(config); if (url==='/api/conversations') return response({conversation_id:'owned-1'}); if (url==='/api/chat') return new Promise(resolve=>{pending=()=>resolve(response(reply));}); throw Error(url); }
const store = new Map();
const sandbox = {document:{getElementById:id=>dom[id],createElement:tag=>new Element(tag),querySelectorAll:()=>suggestions},sessionStorage:{getItem:k=>store.get(k),setItem:(k,v)=>store.set(k,v),removeItem:k=>store.delete(k)},fetch,URL,AbortController,setTimeout,clearTimeout,console};
const template = fs.readFileSync(path.join(__dirname, '../examples/otel/support-bot/templates/index.html'),'utf8');
// Test-only extraction from our fixed shipped template, never HTML sanitizing.
const scriptPattern = /<script\b[^>]*>([\s\S]*?)<\/script\b[^>]*>/i;
assert.equal('<SCRIPT>case-insensitive extraction</SCRIPT>'.match(scriptPattern)[1], 'case-insensitive extraction');
assert.equal('<script>closing-tag extraction</script\t\n bar>'.match(scriptPattern)[1], 'closing-tag extraction');
const script = template.match(scriptPattern)[1];
vm.runInNewContext(script,sandbox);
const settle = () => new Promise(resolve=>setImmediate(resolve));
function flatten(n) { return [n,...n.children.flatMap(flatten)]; }
(async()=>{
 await settle();
 assert.equal(dom.message.disabled,false);
 assert.equal(dom['collector-links'].children.filter(n=>n.tag==='a').length,1);
 dom.message.value = 'How do I trace a chatbot?';
 const send = dom['chat-form'].events.submit({preventDefault(){}});
 assert.equal(dom.send.disabled,true);
 await dom['chat-form'].events.submit({preventDefault(){}});
 assert.equal(calls.filter(c=>c.url==='/api/chat').length,1);
 pending(); await send;
 assert.equal(dom.send.disabled,false);
 const nodes = flatten(dom.conversation);
 assert(nodes.some(n=>n.textContent===malicious));
 assert(!nodes.some(n=>n.tag==='img'));
 assert(nodes.some(n=>n.textContent==='0'));
 assert(nodes.some(n=>n.textContent==='Not reported'));
 assert.equal(nodes.filter(n=>n.tag==='a').length,1);
 assert(nodes.some(n=>n.tag==='a' && n.textContent==='[D12] Readme'));
 const sent = calls.find(c=>c.url==='/api/chat');
 assert.equal(sent.opts.credentials,'same-origin');
 assert.deepEqual(JSON.parse(sent.opts.body),{conversation_id:'owned-1',message:'How do I trace a chatbot?'});
 console.log('PASS: initialized chat, duplicate prevention, same-origin cookies, safe answer/source rendering, unsafe link rejection, zero-vs-unknown usage.');
})().catch(err=>{console.error(err);process.exitCode=1;});
