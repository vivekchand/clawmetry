/* Match the established Python node-key decoding, including legacy padding.
 * Reference: CPython 3.12 Modules/binascii.c, a2b_base64(strict_mode=False).
 * Do not use this permissive compatibility decoder for protocol envelopes.
 */
(function(root) {
  'use strict';
  var encoder=new TextEncoder();
  async function normalize(value) {
    try {
      if (typeof value!=='string' || /[^\x00-\x7f]/.test(value)) throw new Error('ascii');
      var source=value.replace(/-/g,'+').replace(/_/g,'/')+'==';
      var clean='',quad=0,pads=0;
      for (var i=0;i<source.length;i++) {
        var c=source[i];
        if (c==='=') {
          if (quad>=2 && quad+(++pads)>=4) break;
          continue;
        }
        if (!/[A-Za-z0-9+/]/.test(c)) continue;
        pads=0;clean+=c;quad=(quad+1)%4;
      }
      if (quad===1) throw new Error('length');
      clean+='='.repeat((4-clean.length%4)%4);
      var raw=atob(clean);
      if ([16,24,32].includes(raw.length)) return Uint8Array.from(raw,function(c){return c.charCodeAt(0);});
    } catch (_) {}
    return new Uint8Array(await crypto.subtle.digest('SHA-256',encoder.encode(value)));
  }
  root.CMNodeKey={normalize:normalize};
})(typeof window!=='undefined'?window:globalThis);
