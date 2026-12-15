"""Bounded raw capture on the daemon writer, decoding after its lock is released."""
from __future__ import annotations

import json
import math

MAX_SPANS = 128
MAX_FIELD_BYTES = 32768
MAX_TRACE_STORED_BYTES = 512 * 1024
MAX_TRACE_JSON_BYTES = 2 * 1024 * 1024
FIELDS = ('span_id','trace_id','parent_span_id','agent_type','agent_id','node_id',
          'session_id','service_name','name','kind','status_code','status_message',
          'status','start_ts','end_ts','duration_ms','duration_ns','model','tool_name',
          'cost_usd','token_count','tokens_input','tokens_output','semantic_kind')
BLOBS = ('input','output','attributes','events','links','source_metadata')


def capture_locked(conn, changes):
    """Caller holds the writer lock. SQL never materializes an oversized BLOB.

    Use the writer handle for all reads so journal identities and contents share
    one source boundary. No decoding, encryption, or network in this function.
    """
    from clawmetry.application_history import TRACE_COLUMNS
    captures=[]
    columns=','.join('LEFT('+key+',512) AS '+key if key in FIELDS[:13]+('model','tool_name') else key for key in FIELDS)
    sizes='+'.join('CASE WHEN OCTET_LENGTH('+key+')<=32768 THEN COALESCE(OCTET_LENGTH('+key+'),0) ELSE 0 END' for key in BLOBS)
    content=','.join('CASE WHEN OCTET_LENGTH('+key+')<=32768 AND consumed<=524288 THEN '+key+' ELSE NULL END AS '+key for key in BLOBS)
    limited=','.join('(OCTET_LENGTH('+key+')>32768 OR (consumed>524288 AND '+key+' IS NOT NULL)) AS '+key+'_limited' for key in BLOBS)
    # Fixed local identifiers only; values and limits are bound parameters.
    sql=('WITH chosen AS (SELECT * FROM spans WHERE agent_type=? AND trace_id=? '  # nosec B608 - fixed local columns; all external values bind
         'ORDER BY start_ts,span_id LIMIT ?), bounded AS (SELECT *,SUM('+sizes+') '
         'OVER (ORDER BY start_ts,span_id ROWS UNBOUNDED PRECEDING) AS consumed FROM chosen) '
         'SELECT '+columns+','+content+','+limited+' FROM bounded ORDER BY start_ts,span_id')  # nosec B608 - fixed local columns; request values bind below
    for change in changes:
        args=[change['agent_type'],change['trace_id']]
        summary=conn.execute('SELECT '+','.join(TRACE_COLUMNS)+' FROM application_history_traces '  # nosec B608 - constant column tuple, no external identifiers
                             'WHERE agent_type=? AND trace_id=?',args).fetchone()  # nosec B608 - constant column tuple
        rows=conn.execute(sql,args+[MAX_SPANS+1]).fetchall() if summary else []
        captures.append({'change':dict(change),'summary':dict(zip(TRACE_COLUMNS,summary)) if summary else None,
                         'rows':rows[:MAX_SPANS],'truncated':len(rows)>MAX_SPANS})
    return captures


def decode(captures):
    """Decode capped compressed columns outside the writer boundary."""
    from clawmetry import ccr
    from clawmetry.application_history import decode_span_content
    result=[]
    keys=FIELDS+BLOBS+tuple(key+'_limited' for key in BLOBS)
    for captured in captures:
        item={'change':captured['change'],'summary':captured['summary'],'spans':[],
              'coverage':{'truncated':captured['truncated'],'content_limited':False,
                          'max_operations':MAX_SPANS,'max_field_bytes':MAX_FIELD_BYTES}}
        content_bytes=0
        header_bytes=0
        for raw in captured['rows']:
            span=dict(zip(keys,raw))
            header={key:span[key] for key in FIELDS}
            for key,value in header.items():
                if isinstance(value,float) and not math.isfinite(value):header[key]=None
            size=len(json.dumps(header,ensure_ascii=True,allow_nan=False).encode())
            if header_bytes+size>MAX_TRACE_JSON_BYTES//4:
                item['coverage']['truncated']=True
                item['coverage']['operation_message']='Additional operation headers exceeded the archived request limit.'
                break
            header_bytes+=size
            span.update(header)
            for field in BLOBS:
                value=span[field]
                decoded=ccr.maybe_decompress(value,max_bytes=MAX_FIELD_BYTES)
                limited=bool(span.pop(field+'_limited')) or (value is not None and decoded is None)
                try:
                    parsed=decode_span_content(decoded,allow_text=field in ('input','output'))
                    # Enforce an incremental encoded budget before retaining each
                    # expanded field, not after allocating the whole trace JSON.
                    size=len(json.dumps(parsed,ensure_ascii=True,allow_nan=False).encode())
                    if content_bytes+size>MAX_TRACE_JSON_BYTES//2:
                        parsed=None;limited=True
                    else:
                        content_bytes+=size
                    span[field]=parsed
                except (ValueError,TypeError,UnicodeError,RecursionError,OverflowError):
                    span[field]=None
                    limited=True
                if limited:
                    item['coverage']['content_limited']=True
                    span[field]={'clawmetry.history.content_limited':True} if field=='attributes' else '[Unavailable: exceeds history content limit]'
            for key,value in span.items():
                if isinstance(value,float) and not math.isfinite(value):
                    span[key]=None
            item['spans'].append(span)
        # JSON escaping can expand source bytes. Omit bounded content explicitly,
        # while retaining the complete captured operation headers.
        if len(json.dumps(item,ensure_ascii=True,allow_nan=False).encode())>MAX_TRACE_JSON_BYTES:
            item['coverage']['content_limited']=True
            for span in item['spans']:
                for field in BLOBS:
                    span[field]=None
            item['coverage']['content_message']='Content exceeded the archived request limit. Operation headers remain available.'
        result.append(item)
    return result
