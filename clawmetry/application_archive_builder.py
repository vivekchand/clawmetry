"""Prepare immutable encrypted pages from one coherent writer capture."""
from __future__ import annotations

from datetime import datetime, timezone
import math
import struct
import time

from clawmetry.application_archive_index import OrderedPages
from clawmetry.application_archive_protocol import ArchiveCipher


def selection_millisecond(start):
    # Compare against the same double boundaries used by connected SQL.
    # Multiplication alone can put an exact millisecond just below its integer.
    value=math.floor(start*1000)
    if (value+1)/1000<=start:value+=1
    if value/1000>start:value-=1
    return value


def _summary(raw):
    value=dict(raw)
    start=value.pop('start_ts')
    end=value.pop('end_ts')
    if end is not None and (not isinstance(end,(int,float)) or not math.isfinite(end)):end=None
    value['start_ms']=round(start*1000)
    value['selection_ms']=selection_millisecond(start)
    value['sort_start_ts']=start if start else 0.0
    value['duration_ms']=max(0,round((end-start)*1000)) if end is not None else None
    for key,item in value.items():
        if isinstance(item,float) and not math.isfinite(item):value[key]=None
    return value


def request_key(summary):
    return f"{summary.get('selection_ms',summary['start_ms']):016x}:"+struct.pack('>d',summary.get('sort_start_ts',summary['start_ms']/1000)).hex()+':'+summary['trace_id'].encode('utf-8').hex()


def renewal_before(now,retention_days):
    """Leave time for bounded online renewal without extending trace receipts."""
    return now+min(6*3600,retention_days*8640) if retention_days is not None else now+6*3600


def prepare(store,namespace,secret,*,retention_days,now=None,batch_size=4,return_metrics=False):
    """No network. Failed preparation leaves source revisions pending.

    Directory reads use the acknowledged local baseline. A concurrent capture
    replaces the ticket; a competing publication changes its remote revision.
    Either invalidates durable preparation instead of publishing a mixed baseline.
    """
    now=time.time() if now is None else now
    if retention_days is not None and (type(retention_days) is not int or retention_days<=0):
        raise ValueError('Choose a valid archive retention period.')
    source=store.archive_begin_capture(namespace,limit=max(1,min(8,int(batch_size))),with_payload=True,
                                       renew_before=renewal_before(now,retention_days))
    binding=source['binding']
    cipher=ArchiveCipher(secret,binding['node_id'],binding)
    expiry=None if retention_days is None else math.floor(now+retention_days*86400)
    objects=[];directories=[];changes=[];trees={}
    def tree(prefix,kind):
        key=tuple(prefix)
        if key not in trees:
            trees[key]=OrderedPages(prefix,kind,lambda partition:store.archive_directory(namespace,partition))
        return trees[key]
    previous_meta=dict(tree(['catalog'],'catalog')._node('root').get('metadata',{}))
    affected=set();affected_days=set();affected_apps=set();invalid_timestamps=0
    for renewal in source['renewals']:
        prefix=renewal['prefix']
        if prefix[0]=='requests' and len(prefix)==3:
            selected=tree(prefix,'index');affected.add((prefix[1],int(prefix[2])))
        elif prefix[0]=='minutes' and len(prefix)==3:
            selected=tree(prefix,'day');affected_days.add((prefix[1],prefix[2]))
        elif prefix[0]=='days' and len(prefix)==2:
            selected=tree(prefix,'application');affected_apps.add(prefix[1])
        elif prefix==['catalog']:
            selected=tree(prefix,'catalog')
        else:
            raise ValueError('The archive renewal directory is invalid.')
        selected.renew_path(renewal['path'],now)
    for captured in source['traces']:
        change=captured['change'];app=change['agent_type'];trace=change['trace_id']
        old=store.archive_record(namespace,app,trace)
        if old:
            minute=old['minute'];affected.add((app,minute))
            selected=tree(['requests',app,str(minute)],'index')
            selected.prune_key(request_key(old['summary']),now)
            selected.set(request_key(old['summary']),None)
        raw=captured['summary'];record=None
        if raw and (type(raw.get('start_ts')) not in (int,float) or not math.isfinite(raw['start_ts']) or not 0<=raw['start_ts']<253402300800):
            raw=None;invalid_timestamps+=1
        if raw:
            summary=_summary(raw)
            trace_expiry=None if retention_days is None else min(math.floor(raw['start_ts']+retention_days*86400),expiry)
            if trace_expiry is None or trace_expiry>now:
                minute=summary['selection_ms']//60000
                from clawmetry.application_history import format_trace_detail
                from clawmetry.application_archive_capture import FIELDS
                headers=[{key:row.get(key) for key in FIELDS} for row in captured['spans']]
                coverage={**captured['coverage'],'connected_node':False,'detail_is_current':False}
                data={'summary':summary,'spans':captured['spans'],'coverage':coverage,
                      'detail':format_trace_detail(headers,raw,trace,coverage=coverage,now=now)}
                obj=cipher.seal('trace',data,expires_at=trace_expiry)
                objects.append(obj)
                record={'object_id':obj['object_id'],'expires_at':trace_expiry,'minute':minute,'summary':summary}
                affected.add((app,minute))
                selected=tree(['requests',app,str(minute)],'index')
                selected.prune_key(request_key(summary),now)
                selected.set(request_key(summary),record)
        changes.append({**change,'record':record})
    def seal(selected,*,meta=None,keep_empty=False):
        if selected.empty() and not keep_empty:
            directories.extend(selected.discard())
            return None
        result=selected.seal(cipher,expiry,metadata=meta)
        objects.extend(result['objects']);directories.extend(result['directories'])
        return {'object_id':result['object_id'],'kind':selected.kind}
    for app,minute in sorted(affected):
        reference=seal(tree(['requests',app,str(minute)],'index'))
        date=datetime.fromtimestamp(minute*60,timezone.utc).strftime('%Y-%m-%d')
        selected=tree(['minutes',app,date],'day')
        selected.set(f'{minute:016x}',reference)
        affected_days.add((app,date))
    for app,date in sorted(affected_days):
        reference=seal(tree(['minutes',app,date],'day'))
        tree(['days',app],'application').set(date,reference)
        affected_apps.add(app)
    catalog=tree(['catalog'],'catalog')
    for app in sorted(affected_apps):
        reference=seal(tree(['days',app],'application'))
        catalog.set(cipher.index_key('application',app),{**reference,'agent_type':app} if reference else None)
    root=seal(catalog,meta={'as_of_ms':round(now*1000),'source_position':source['cutoff_position'],
              'seed_complete':bool(source['seed_complete']),
              'conversation_backfill_complete':bool(source['conversation_backfill_complete']),
              'caught_up':bool(source['seed_complete'] and source['cutoff_position']>=source['source_head_position']),
              'retention_days':retention_days,
              'omitted_invalid_timestamps':invalid_timestamps,
              'timestamp_coverage_limited':bool(invalid_timestamps or previous_meta.get('timestamp_coverage_limited')),
              'source':'encrypted_archive','content_message':'Only acknowledged recorded operations are archived.'},keep_empty=True)
    publication=store.archive_prepare_publication(namespace,capture_id=source['capture_id'],
        source_position=source['cutoff_position'],root_id=root['object_id'],objects=objects,changes=changes,directories=directories)
    if return_metrics:
        return {'publication_id':publication,'capture_ms':source['capture_ms'],'batch_size':len(changes),
                'prepared_bytes':sum(len(obj['ciphertext']) for obj in objects),'object_count':len(objects)}
    return publication
