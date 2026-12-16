/* Sealed quality reads. Scope selectors never grant read or write authority. */
(function(root) {
  'use strict';
  var protocol='quality-review/1', encoder=new TextEncoder(), MAX=1024*1024;
  var scopeKeys=['owner_id','node_id','generation'];
  var operations=new Set(['capabilities','configs.list','feedback.list','datasets.list','datasets.get','examples.list','export.page','erasures.get']);
  function canonical(value) {
    if(value===null || typeof value!=='object')return JSON.stringify(value);
    if(Array.isArray(value))return '['+value.map(canonical).join(',')+']';
    return '{'+Object.keys(value).sort().map(function(key){return JSON.stringify(key)+':'+canonical(value[key]);}).join(',')+'}';
  }
  function string(value,max) {return typeof value==='string' && Array.from(value).length>0 && Array.from(value).length<=max;}
  function scope(value) {
    if(!value || typeof value!=='object' || Array.isArray(value) || Object.keys(value).sort().join(',')!==scopeKeys.slice().sort().join(','))throw Error('Choose the current quality workspace.');
    var result={};scopeKeys.forEach(function(key){if(!string(value[key],256))throw Error('Choose the current quality workspace.');result[key]=value[key];});return result;
  }
  function normalizeArgs(raw) {
    if(!raw || typeof raw!=='object' || Array.isArray(raw))throw Error('Choose a supported quality read.');
    var allowed=new Set(scopeKeys.concat(['app_id','operation','id','version','cursor','limit','format']));
    if(Object.keys(raw).some(function(key){return !allowed.has(key);}))throw Error('This quality request contains unsupported fields.');
    var result=scope({owner_id:raw.owner_id,node_id:raw.node_id,generation:raw.generation});
    if(!string(raw.app_id,256)||!raw.app_id.trim()||!operations.has(raw.operation))throw Error('Choose an application and supported quality read.');
    result.app_id=raw.app_id;result.operation=raw.operation;result.limit=raw.limit===undefined?50:raw.limit;
    if(!Number.isInteger(result.limit)||result.limit<1||result.limit>100)throw Error('Choose a page size from 1 to 100.');
    ['id','cursor'].forEach(function(key){if(raw[key]!==undefined){if(!string(raw[key],key==='id'?256:4096))throw Error('Refresh this quality view.');result[key]=raw[key];}});
    if(['datasets.get','examples.list','export.page','erasures.get'].includes(result.operation)&&!result.id)throw Error('Choose the quality record.');
    if(raw.version!==undefined){if(!Number.isInteger(raw.version)||raw.version<1||raw.version>2147483647)throw Error('Choose a recorded dataset version.');result.version=raw.version;}
    if(['examples.list','export.page'].includes(result.operation)&&result.version===undefined)throw Error('Choose an explicit recorded dataset version.');
    if(raw.format!==undefined){if(result.operation!=='export.page'||!['csv','jsonl'].includes(raw.format))throw Error('Choose JSONL or CSV for this export.');result.format=raw.format;}
    if(encoder.encode(canonical(result)).length>8192)throw Error('The quality request exceeds its size limit.');return result;
  }
  function b64(raw) {var text='';raw.forEach(function(value){text+=String.fromCharCode(value);});return btoa(text).replace(/\+/g,'-').replace(/\//g,'_').replace(/=+$/,'');}
  async function derived(secret,node,purpose) {
    if(!string(secret,4096)||!string(node,256)||!root.CMNodeKey)throw Error('Unlock an updated machine to read its quality workspace.');
    var raw=await root.CMNodeKey.normalize(secret);
    var material=await crypto.subtle.importKey('raw',raw,'HKDF',false,['deriveBits']);
    return new Uint8Array(await crypto.subtle.deriveBits({name:'HKDF',hash:'SHA-256',salt:new Uint8Array(),info:encoder.encode('clawmetry/'+protocol+'/'+purpose+'/'+node)},material,256));
  }
  async function mac(raw,text) {
    var key=await crypto.subtle.importKey('raw',raw,{name:'HMAC',hash:'SHA-256'},false,['sign']);
    var signed=new Uint8Array(await crypto.subtle.sign('HMAC',key,encoder.encode(text)));
    return Array.from(signed,function(value){return value.toString(16).padStart(2,'0');}).join('');
  }
  async function keyEpoch(secret,node) {return mac(await derived(secret,node,'epoch'),'key-epoch');}
  async function scopeEpoch(secret,node,value) {return mac(await derived(secret,node,'epoch'),canonical(scope(value)));}
  async function seal(raw,secret,node,nonce) {
    var args=normalizeArgs(raw),plain=encoder.encode(canonical(args));
    var fingerprint=await mac(await derived(secret,node,'mac'),canonical(args));
    var key=await crypto.subtle.importKey('raw',await derived(secret,node,'request'),'AES-GCM',false,['encrypt']);
    var iv=nonce||crypto.getRandomValues(new Uint8Array(12));
    if(!(iv instanceof Uint8Array)||iv.length!==12)throw Error('Use a 12-byte encryption nonce.');
    var encrypted=new Uint8Array(await crypto.subtle.encrypt({name:'AES-GCM',iv:iv,additionalData:encoder.encode(canonical([protocol,node,fingerprint]))},key,plain));
    var combined=new Uint8Array(12+encrypted.length);combined.set(iv);combined.set(encrypted,12);
    var envelope={protocol:protocol,fingerprint:fingerprint,blob:b64(combined)};
    if(envelope.blob.length>16384)throw Error('The quality request exceeds its size limit.');return envelope;
  }
  async function limited(stream) {
    var reader=stream.getReader(),parts=[],size=0;
    try {while(true){var next=await reader.read();if(next.done)break;size+=next.value.byteLength;if(size>MAX){await reader.cancel();throw Error('The quality page exceeds its content limit.');}parts.push(next.value);}}
    finally {reader.releaseLock();}
    var value=new Uint8Array(size),offset=0;parts.forEach(function(part){value.set(part,offset);offset+=part.length;});return value;
  }
  async function validateResult(envelope,secret,node,fingerprint,currentScope) {
    var binding=envelope&&envelope.quality_binding;
    if(!binding||binding.protocol!==protocol||binding.node_id!==node||binding.fingerprint!==fingerprint
      ||canonical(binding.scope)!==canonical(scope(currentScope))||binding.key_epoch!==await keyEpoch(secret,node)
      ||binding.scope_epoch!==await scopeEpoch(secret,node,currentScope))throw Error('The machine, key or quality workspace changed. Refresh this view.');
    // Key derivation may suspend across expiry. Sample after every awaited
    // binding check, immediately before accepting managed content.
    var now=Date.now()/1000;
    if(!Number.isFinite(binding.issued_at)||!Number.isFinite(binding.valid_until)||binding.issued_at>now+5
      ||binding.valid_until<=now||binding.valid_until>binding.issued_at+15)throw Error('This quality page expired. Refresh this view.');
    if(!envelope.data||typeof envelope.data!=='object')throw Error('The quality result could not be verified.');
    return {response:envelope.data,binding:binding};
  }
  async function openResult(raw,secret,node,fingerprint,currentScope) {
    if(!(raw instanceof Uint8Array)||raw.length<28||raw.length>MAX+128)throw Error('The encrypted quality page exceeds its limit.');
    var key=await crypto.subtle.importKey('raw',await derived(secret,node,'result'),'AES-GCM',false,['decrypt']);
    var plain=new Uint8Array(await crypto.subtle.decrypt({name:'AES-GCM',iv:raw.slice(0,12)},key,raw.slice(12)));
    if(plain[0]===31&&plain[1]===139)plain=await limited(new Blob([plain]).stream().pipeThrough(new DecompressionStream('gzip')));
    if(plain.length>MAX)throw Error('The quality page exceeds its content limit.');
    return validateResult(JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(plain)),secret,node,fingerprint,currentScope);
  }
  root.CMQualityProtocol={protocol:protocol,normalizeArgs:normalizeArgs,seal:seal,keyEpoch:keyEpoch,scopeEpoch:scopeEpoch,openResult:openResult,validateResult:validateResult,readLimited:limited};
})(typeof window!=='undefined'?window:globalThis);
