/* Bounded encrypted archive queries; the cloud never receives application filters. */
(function(root) {
  'use strict';
  var PROTOCOL='application-history/1',MAX_PAGES=128,MAX_BYTES=16*1024*1024,MAX_ROWS=10000,MAX_DECODED=16*1024*1024,MAX_ROW_BYTES=8*1024*1024;
  function fail() { throw new Error('This archive is incomplete, expired or changed. Refresh its history.'); }
  function hex(value) { return Array.from(new TextEncoder().encode(value),function(n){return n.toString(16).padStart(2,'0');}).join(''); }
  function selectionMillisecond(start) {
    var value=Math.floor(start*1000);
    if((value+1)/1000<=start)value++;
    if(value/1000>start)value--;
    return value;
  }
  function timeKey(t) {
    var data=new ArrayBuffer(8);new DataView(data).setFloat64(0,t.sort_start_ts,false);
    return t.selection_ms.toString(16).padStart(16,'0')+':'+Array.from(new Uint8Array(data),function(n){return n.toString(16).padStart(2,'0');}).join('')+':'+hex(t.trace_id);
  }
  function validate(raw) {
    var a=Object.assign({},raw);a.limit=Math.max(1,Math.min(100,Math.trunc(Number(a.limit))||50));
    if (typeof a.agent_type!=='string'||!a.agent_type||Array.from(a.agent_type).length>256 ||
        !Number.isSafeInteger(a.since_ms)||!Number.isSafeInteger(a.until_ms)||a.since_ms<0||a.until_ms<=a.since_ms||a.until_ms>8640000000000000 ||
        ['traces','sessions','trace_detail','span_detail'].indexOf(a.view)<0) fail();
    ['conversation_id','trace_id','span_id','cursor'].forEach(function(key) {
      if (a[key]!==null && a[key]!==undefined && (typeof a[key]!=='string'||Array.from(a[key]).length>(key==='cursor'?2048:key==='conversation_id'?1024:256))) fail();
      a[key]=a[key]||null;
    });
    if ((a.view==='trace_detail'||a.view==='span_detail')&&!a.trace_id || a.view==='span_detail'&&!a.span_id) fail();
    return a;
  }
  function sessions(traces) {
    var rows=new Map();
    traces.slice().reverse().forEach(function(t) {
      if (!t.conversation_id) return;
      var s=rows.get(t.conversation_id);
      if (!s) {s={conversation_id:t.conversation_id,title:t.title,start_ms:t.start_ms,last_ms:t.start_ms,trace_count:0,span_count:0,error_count:0,cost_usd:null,token_count:null};rows.set(t.conversation_id,s);}
      s.last_ms=Math.max(s.last_ms,t.start_ms);s.start_ms=Math.min(s.start_ms,t.start_ms);s.trace_count++;
      ['span_count','error_count'].forEach(function(key){s[key]+=t[key]||0;});
      ['cost_usd','token_count'].forEach(function(key){if(t[key]!==null && t[key]!==undefined)s[key]=(s[key]||0)+t[key];});
    });
    return Array.from(rows.values()).sort(function(a,b){return b.last_ms-a.last_ms || (a.conversation_id<b.conversation_id?1:-1);});
  }
  function create(cipher,loadObject) {
    var snapshots=new Map();
    async function query(raw,scope,signal) {
      var selectedHead=scope.head_id;
      var a=validate(raw),now=Date.now()/1000,stable=[a.agent_type,a.since_ms,a.until_ms,a.view,a.conversation_id,a.trace_id,a.span_id,a.limit];
      var digest=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',new TextEncoder().encode(JSON.stringify(stable)))),function(n){return n.toString(16).padStart(2,'0');}).join('');
      var fingerprint=await cipher.indexKey(['query',digest]),deadline=Date.now()+60000;
      var lease=Infinity,pages=0,bytes=0,decodedBytes=0,rowBytes=0,expiredRecords=0,loaded=new Map(),seen=new Set(),capped=false;
      function check() {if(signal&&signal.aborted)throw new DOMException('History loading was cancelled.','AbortError');if(Date.now()>deadline)throw new Error('This archive range is too large to load now. Choose a shorter date range.');}
      async function page(kind,id,depth) {
        check();if(depth>16||typeof id!=='string'||!/^[a-f0-9]{64}$/.test(id))fail();
        var identity=kind+':'+id;if(loaded.has(identity))return loaded.get(identity);
        if (++pages>MAX_PAGES)throw new Error('This archive range needs too many pages. Choose a shorter date range.');
        var data=await loadObject(id,signal);check();
        if (!(data instanceof Uint8Array)||data.byteLength>4*1024*1024 || (bytes+=data.byteLength)>MAX_BYTES)throw new Error('This archive range is too large. Choose a shorter date range.');
        var value=await cipher.open(kind,id,data);check();
        decodedBytes+=new TextEncoder().encode(JSON.stringify(value.data)).byteLength;
        if(decodedBytes>MAX_DECODED)throw new Error('This archive range has too much recorded content. Choose a shorter date range.');
        if(value.expires_at!==null)lease=Math.min(lease,value.expires_at);
        loaded.set(identity,value.data);return value.data;
      }
      async function scan(kind,id,lower,upper,visit,depth) {
        check();depth=depth||0;var identity=kind+':'+id;
        if(seen.has(identity))fail();seen.add(identity);
        var body=await page(kind,id,depth);
        if(typeof body.leaf!=='boolean')fail();var rows=body.leaf?body.entries:body.children;
        if(!Array.isArray(rows)||rows.length>(body.leaf?128:64))fail();
        var previous=null;
        rows.forEach(function(row){if(!row||typeof row.key!=='string'||row.key.length>4096||previous!==null&&row.key<=previous)fail();previous=row.key;});
        for(var i=rows.length-1;i>=0;i--) {
          var row=rows[i],lo=i?rows[i-1].key:null;
          if(body.leaf) {
            if((lower===null||row.key>=lower)&&(upper===null||row.key<upper))if(await visit(row)===false)return false;
          } else if((lower===null||row.key>=lower)&&(upper===null||lo===null||lo<upper)) {
            if(await scan(kind,row.object_id,lower,upper,visit,depth+1)===false)return false;
          }
        }
        return true;
      }
      async function lookup(kind,id,key) {
        var found=null;await scan(kind,id,key,key+'\u0000',function(row){if(row.key===key)found=row.value;return false;});return found;
      }
      for(var entry of snapshots)if(entry[1].expires<=now)snapshots.delete(entry[0]);
      if(a.cursor) {
        var token;
        try{token=JSON.parse(a.cursor);}catch(_){fail();}
        var snapshot=Array.isArray(token)?snapshots.get(token[0]):null;
        if(!snapshot||!Array.isArray(token)||token.length!==4||snapshot.fingerprint!==fingerprint||token[1]!==snapshot.root||selectedHead!==snapshot.root||!Number.isSafeInteger(token[2])||token[2]<0 ||
            token[3]!==await cipher.indexKey(['cursor',fingerprint,token[0],token[1],String(token[2])])) {
          return {protocol:PROTOCOL,items:[],refresh_required:true,message:'This archived history page changed or expired. Refresh to continue.'};
        }
        return result(snapshot,token[2]);
      }
      if(!selectedHead)return {protocol:PROTOCOL,available:false,message:'This machine has not acknowledged an encrypted history upload yet.'};
      var catalog=await page('catalog',selectedHead,0),meta=catalog.metadata;
      if(!meta||!Number.isSafeInteger(meta.as_of_ms))fail();
      var app=await lookup('catalog',selectedHead,await cipher.indexKey(['application',a.agent_type]));
      var records=[];
      var selectionUntil=Math.min(a.until_ms,253402300800000);
      if(app && a.since_ms<selectionUntil) {
        if(app.agent_type!==a.agent_type||app.kind!=='application')fail();
        var sinceDate=new Date(a.since_ms).toISOString().slice(0,10),untilDate=new Date(selectionUntil-1).toISOString().slice(0,10);
        await scan('application',app.object_id,sinceDate,untilDate+'\u0000',async function(day) {
          if(!/^\d{4}-\d{2}-\d{2}$/.test(day.key)||!day.value||day.value.kind!=='day')fail();
          var lower=Math.floor(a.since_ms/60000).toString(16).padStart(16,'0'),upper=(Math.floor((selectionUntil-1)/60000)+1).toString(16).padStart(16,'0');
          return scan('day',day.value.object_id,lower,upper,async function(minute) {
            if(!minute.value||minute.value.kind!=='index')fail();
            return scan('index',minute.value.object_id,a.since_ms.toString(16).padStart(16,'0')+':',selectionUntil.toString(16).padStart(16,'0')+':',function(row) {
              var record=row.value,t=record&&record.summary;
              if(!t||t.agent_type!==a.agent_type||!Number.isSafeInteger(t.start_ms)||!Number.isSafeInteger(t.selection_ms)||typeof t.sort_start_ts!=='number'||!Number.isFinite(t.sort_start_ts)||selectionMillisecond(t.sort_start_ts)!==t.selection_ms||typeof t.trace_id!=='string' || row.key!==timeKey(t))fail();
              if(record.expires_at!==null && (typeof record.expires_at!=='number'||!Number.isFinite(record.expires_at)))fail();
              if(record.expires_at!==null && record.expires_at<=now){expiredRecords++;return;}
              if(a.conversation_id&&t.conversation_id!==a.conversation_id)return;
              if(a.trace_id&&t.trace_id!==a.trace_id)return;
              var size=new TextEncoder().encode(JSON.stringify(t)).byteLength;
              if(records.length>=MAX_ROWS||rowBytes+size>MAX_ROW_BYTES){capped=true;return false;}
              rowBytes+=size;records.push(record);
              if(record.expires_at!==null)lease=Math.min(lease,record.expires_at);
            });
          });
        });
      }
      if(a.view==='trace_detail'||a.view==='span_detail') {
        if(!records.length)return {protocol:PROTOCOL,available:false,message:'This request is outside the acknowledged archive range or has expired.'};
        var detail=await page('trace',records[0].object_id,0);
        if(!detail.summary||detail.summary.agent_type!==a.agent_type||detail.summary.trace_id!==a.trace_id)fail();
        if(lease<=Date.now()/1000)fail();
        if(a.view==='span_detail') {
          if(!Array.isArray(detail.spans)||detail.spans.length>128)fail();
          var span=detail.spans.find(function(row){return row.span_id===a.span_id && row.trace_id===a.trace_id && row.agent_type===a.agent_type;});
          return {protocol:PROTOCOL,available:!!span,span:span||null,source:'encrypted_archive',coverage:detail.coverage,archive_expires_at:lease===Infinity?null:lease,
            message:'Showing recorded content from the acknowledged archive. Missing or limited content cannot be recovered here.'};
        }
        if(!detail.detail||detail.detail.trace_id!==a.trace_id)fail();
        return Object.assign({},detail.detail,{retrieval_source:'encrypted_archive',archive_expires_at:lease===Infinity?null:lease,
          message:'Showing the acknowledged archive. More recent operations may still be on the source machine.'});
      }
      var traces=records.map(function(record){return record.summary;}),items=a.view==='sessions'?sessions(traces):traces;
      var snapshot={identity:crypto.randomUUID(),fingerprint:fingerprint,items:items,meta:meta,root:selectedHead,truncated:capped,ungrouped:traces.filter(function(t){return !t.conversation_id;}).length,
        lease:lease,expired:expiredRecords,expires:Math.min(now+300,lease)};
      snapshots.set(snapshot.identity,snapshot);while(snapshots.size>2)snapshots.delete(snapshots.keys().next().value);
      return result(snapshot,0);
      async function result(snapshot,offset) {
        check();if(snapshot.expires<=Date.now()/1000)fail();
        var end=offset+a.limit,complete=!snapshot.truncated&&snapshot.meta.seed_complete===true&&snapshot.meta.caught_up===true&&!snapshot.meta.timestamp_coverage_limited&&!snapshot.expired;
        if(a.view==='sessions'||a.conversation_id)complete=complete&&snapshot.meta.conversation_backfill_complete===true;
        var nextCursor=end<snapshot.items.length?JSON.stringify([snapshot.identity,snapshot.root,end,await cipher.indexKey(['cursor',fingerprint,snapshot.identity,snapshot.root,String(end)])]):null;
        check();if(snapshot.expires<=Date.now()/1000)fail();
        return {protocol:PROTOCOL,items:snapshot.items.slice(offset,end),total:snapshot.items.length,total_is_complete:complete,
          as_of_ms:snapshot.meta.as_of_ms,next_cursor:nextCursor,
          truncated:snapshot.truncated,expired_requests:snapshot.expired,ungrouped_traces:snapshot.ungrouped,period:{since_ms:a.since_ms,until_ms:a.until_ms,semantics:'trace_start'},
          source:'encrypted_archive',retrieval_source:'encrypted_archive',totals_scope:'selected_period',agent_type:a.agent_type,view:a.view,conversation_id:a.conversation_id,
          history_index_complete:snapshot.meta.seed_complete===true,conversation_backfill_complete:snapshot.meta.conversation_backfill_complete===true,
          archive_expires_at:snapshot.lease===Infinity?null:snapshot.lease,
          message:snapshot.expired?'Some requests in this range have expired. Showing the remaining acknowledged history.':'Showing acknowledged encrypted history. More recent work may still be on the source machine.'};
      }
    }
    async function applications(scope,signal) {
      var selectedHead=scope.head_id,items=[],pages=0,bytes=0,lease=Infinity,visited=new Set(),meta=null;
      if(!selectedHead)return {items:[],available:false,message:'This machine has not acknowledged an archive yet.'};
      async function walk(id,depth) {
        if(signal&&signal.aborted)throw new DOMException('History loading was cancelled.','AbortError');
        if(depth>16||++pages>128||visited.has(id)||typeof id!=='string'||!/^[a-f0-9]{64}$/.test(id))fail();visited.add(id);
        var raw=await loadObject(id,signal);if(!(raw instanceof Uint8Array))fail();
        bytes+=raw.byteLength;if(bytes>16*1024*1024)fail();
        var envelope=await cipher.open('catalog',id,raw),body=envelope.data;
        bytes+=new TextEncoder().encode(JSON.stringify(body)).byteLength;if(bytes>16*1024*1024)fail();
        if(envelope.expires_at!==null)lease=Math.min(lease,envelope.expires_at);
        if(id===selectedHead)meta=body.metadata;
        if(typeof body.leaf!=='boolean')fail();var rows=body.leaf?body.entries:body.children;
        if(!Array.isArray(rows)||rows.length>(body.leaf?128:64))fail();
        var last=null;
        for(var row of rows) {
          if(!row||typeof row.key!=='string'||last!==null&&row.key<=last)fail();last=row.key;
          if(body.leaf) {
            var value=row.value;
            if(!value||value.kind!=='application'||typeof value.agent_type!=='string'||Array.from(value.agent_type).length>256 || row.key!==await cipher.indexKey(['application',value.agent_type]))fail();
            if(items.length>=1000)throw new Error('This archive has too many applications to list at once. Open a known application from its saved link.');
            items.push({agent_type:value.agent_type});
          } else await walk(row.object_id,depth+1);
        }
      }
      await walk(selectedHead,0);
      if(lease<=Date.now()/1000)fail();
      if(signal&&signal.aborted)throw new DOMException('History loading was cancelled.','AbortError');
      return {items:items,as_of_ms:meta&&meta.as_of_ms,archive_expires_at:lease===Infinity?null:lease};
    }
    return {query:query,applications:applications};

  }
  root.CMApplicationArchiveReader={create:create};
})(typeof window!=='undefined'?window:globalThis);
