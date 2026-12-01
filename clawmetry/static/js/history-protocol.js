/* Sealed application-history queries. No filters or conversation IDs reach the relay. */
(function(root) {
  'use strict';
  var protocol = 'application-history/1';
  var encoder = new TextEncoder();
  function canonical(value) {
    if (value === null || typeof value !== 'object') return JSON.stringify(value);
    if (Array.isArray(value)) return '[' + value.map(canonical).join(',') + ']';
    return '{' + Object.keys(value).sort().map(function(key) {
      return JSON.stringify(key) + ':' + canonical(value[key]);
    }).join(',') + '}';
  }
  function bytes(value) {
    return Uint8Array.from(atob(value.replace(/-/g, '+').replace(/_/g, '/')), function(c) { return c.charCodeAt(0); });
  }
  function base64(value) {
    return btoa(String.fromCharCode.apply(null, value)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  }
  async function keyBytes(value) {
    try { var raw = bytes(value); if ([16,24,32].indexOf(raw.length) >= 0) return raw; } catch (_) {}
    return new Uint8Array(await crypto.subtle.digest('SHA-256', encoder.encode(value)));
  }
  async function seal(args, secret, node, nonce) {
    var raw = await keyBytes(secret);
    var material = await crypto.subtle.importKey('raw', raw, 'HKDF', false, ['deriveKey']);
    var macKey = await crypto.subtle.deriveKey({name:'HKDF', hash:'SHA-256', salt:new Uint8Array(),
      info:encoder.encode('clawmetry/' + protocol + '/mac/' + node)}, material,
      {name:'HMAC', hash:'SHA-256', length:256}, false, ['sign']);
    var plain = encoder.encode(canonical(args));
    var mac = new Uint8Array(await crypto.subtle.sign('HMAC', macKey, plain));
    var fingerprint = Array.from(mac, function(b) { return b.toString(16).padStart(2, '0'); }).join('');
    var key = await crypto.subtle.importKey('raw', raw, {name:'AES-GCM'}, false, ['encrypt']);
    var iv = nonce || crypto.getRandomValues(new Uint8Array(12));
    var encrypted = new Uint8Array(await crypto.subtle.encrypt({name:'AES-GCM', iv:iv,
      additionalData:encoder.encode(canonical([protocol, node, fingerprint]))}, key, plain));
    var combined = new Uint8Array(iv.length + encrypted.length);
    combined.set(iv); combined.set(encrypted, iv.length);
    return {protocol:protocol, fingerprint:fingerprint, blob:base64(combined)};
  }
  async function openResult(raw, secret, node, fingerprint) {
    var key = await crypto.subtle.importKey('raw', await keyBytes(secret), {name:'AES-GCM'}, false, ['decrypt']);
    var plain = new Uint8Array(await crypto.subtle.decrypt({name:'AES-GCM', iv:raw.slice(0,12)}, key, raw.slice(12)));
    if (plain[0] === 31 && plain[1] === 139) {
      plain = new Uint8Array(await new Response(new Blob([plain]).stream().pipeThrough(new DecompressionStream('gzip'))).arrayBuffer());
    }
    var envelope = JSON.parse(new TextDecoder().decode(plain));
    var binding = envelope.history_binding;
    if (!binding || binding.protocol !== protocol || binding.node_id !== node || binding.fingerprint !== fingerprint) {
      throw new Error('This history response did not match the request. Refresh and try again.');
    }
    return envelope.data;
  }
  root.CMHistoryProtocol = {protocol:protocol, seal:seal, openResult:openResult};
})(typeof window !== 'undefined' ? window : globalThis);
