/* Native Web Crypto and bounded single-member gzip archive reader. */
(function() {
  'use strict';
  var PROTOCOL='application-archive/1', MAX_OBJECT=4*1024*1024, MAX_JSON=3*1024*1024;
  var encoder=new TextEncoder(), kinds=new Set(['catalog','application','day','minute','index','trace']);
  function bytes(value) { return encoder.encode(JSON.stringify(value)); }
  function hex(value) { return Array.from(new Uint8Array(value),function(n){return n.toString(16).padStart(2,'0');}).join(''); }
  async function normalized(secret) {
    if (typeof secret!=='string' || !secret.length || Array.from(secret).length>4096) throw new Error('Unlock this machine with its archive key.');
    return window.CMNodeKey.normalize(secret);
  }
  async function derive(secret,node,purpose) {
    if (typeof node!=='string' || !/^[A-Za-z0-9_.:+-]{1,200}$/.test(node)) throw new Error('Choose a valid archived machine.');
    var source=await crypto.subtle.importKey('raw',await normalized(secret),'HKDF',false,['deriveBits']);
    return new Uint8Array(await crypto.subtle.deriveBits({name:'HKDF',hash:'SHA-256',salt:new Uint8Array(),
      info:encoder.encode('clawmetry/'+PROTOCOL+'/'+purpose+'/'+node)},source,256));
  }
  async function mac(key,data) {
    var imported=await crypto.subtle.importKey('raw',key,{name:'HMAC',hash:'SHA-256'},false,['sign']);
    return hex(await crypto.subtle.sign('HMAC',imported,data));
  }
  async function keyVersion(secret,node) { return mac(await derive(secret,node,'identity'),encoder.encode('key-version')); }
  function validBinding(binding) {
    return binding && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(binding.scope_id) &&
      /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(binding.epoch) && /^[a-f0-9]{64}$/.test(binding.key_version);
  }
  async function inflate(compressed) {
    if (typeof DecompressionStream==='undefined') throw new Error('Update this browser to read encrypted archives.');
    var reader=new Blob([compressed]).stream().pipeThrough(new DecompressionStream('gzip')).getReader();
    var chunks=[],size=0;
    try {
      while (true) {
        var next=await reader.read();
        if (next.done) break;
        size+=next.value.byteLength;
        if (size>MAX_JSON) { await reader.cancel(); throw new Error('Archive page exceeds its content limit.'); }
        chunks.push(next.value);
      }
    } finally { reader.releaseLock(); }
    var all=new Uint8Array(size),offset=0;
    chunks.forEach(function(chunk){all.set(chunk,offset);offset+=chunk.byteLength;});
    return all;
  }
  async function create(secret,node,binding) {
    if (!validBinding(binding) || await keyVersion(secret,node)!==binding.key_version) throw new Error('This archive needs the key used by its publishing machine.');
    var selected={scope_id:binding.scope_id,epoch:binding.epoch,key_version:binding.key_version};
    var content=await crypto.subtle.importKey('raw',await derive(secret,node,'content/'+selected.scope_id+'/'+selected.epoch),'AES-GCM',false,['decrypt']);
    var index=await derive(secret,node,'index/'+selected.scope_id+'/'+selected.epoch);
    return {
      indexKey:async function(parts) {
        if (!Array.isArray(parts) || !parts.length || parts.some(function(part){return typeof part!=='string'||Array.from(part).length>1024;})) throw new Error('Invalid encrypted archive index.');
        return mac(index,bytes([selected.scope_id,selected.epoch].concat(parts)));
      },
      open:async function(kind,objectId,input,now) {
        try {
          var source=input instanceof Uint8Array ? input : new Uint8Array(input);
          if (source.byteLength<33 || source.byteLength>MAX_OBJECT) throw new Error('size');
          // Snapshot before the first await so verified identity and decrypted bytes match.
          var blob=new Uint8Array(source);
          if (!kinds.has(kind) || !/^[a-f0-9]{64}$/.test(objectId) || blob.byteLength<33 || blob.byteLength>MAX_OBJECT ||
              new TextDecoder().decode(blob.slice(0,5))!=='CMAR1' || hex(await crypto.subtle.digest('SHA-256',blob))!==objectId) throw new Error('object');
          var compressed=await crypto.subtle.decrypt({name:'AES-GCM',iv:blob.slice(5,17),tagLength:128,
            additionalData:bytes([PROTOCOL,node,selected.scope_id,selected.epoch,selected.key_version,kind])},content,blob.slice(17));
          var raw=await inflate(new Uint8Array(compressed));
          var isize=new DataView(compressed,compressed.byteLength-4).getUint32(0,true);
          if ((raw.byteLength>>>0)!==isize) throw new Error('gzip members');
          var value=JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(raw));
          var keys=['protocol','node_id','scope_id','epoch','key_version','kind','expires_at','data'].sort().join(',');
          if (!value || typeof value!=='object' || Object.keys(value).sort().join(',')!==keys || value.protocol!==PROTOCOL ||
              value.node_id!==node || value.scope_id!==selected.scope_id || value.epoch!==selected.epoch ||
              value.key_version!==selected.key_version || value.kind!==kind || !value.data || typeof value.data!=='object' || Array.isArray(value.data)) throw new Error('binding');
          var expiry=value.expires_at;
          if (expiry!==null && (typeof expiry!=='number' || !Number.isFinite(expiry) || expiry<=(now===undefined?Date.now()/1000:now))) throw new Error('expiry');
          return value;
        } catch (_) { throw new Error('This archived page could not be verified or has expired. Refresh its history.'); }
      }
    };
  }
  window.CMApplicationArchiveProtocol={create:create,keyVersion:keyVersion,protocol:PROTOCOL};
})();
