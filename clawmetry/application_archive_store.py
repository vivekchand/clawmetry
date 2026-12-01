"""Writer-owned archive journal and exact-ciphertext publication outbox.

No network, encryption or raw runtime file reads happen here. Source changes
share the span transaction; a checkpoint advances only after root publication.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import time
import uuid

from clawmetry.application_archive_limits import ArchivePreparationBudgetError,ArchiveBindingError

_HEX = re.compile(r'^[a-f0-9]{64}$')
MAX_OBJECT_BYTES = 4 * 1024 * 1024
MAX_PREPARED_BYTES = 16 * 1024 * 1024
ARCHIVE_DDL = [
    """CREATE TABLE IF NOT EXISTS application_archive_head (
        singleton INTEGER PRIMARY KEY, store_epoch VARCHAR NOT NULL,
        position BIGINT NOT NULL DEFAULT 0, seed_app VARCHAR NOT NULL DEFAULT '',
        seed_start DOUBLE NOT NULL DEFAULT -1, seed_trace VARCHAR NOT NULL DEFAULT '',
        seed_complete BOOLEAN NOT NULL DEFAULT false
    )""",
    """INSERT INTO application_archive_head(singleton,store_epoch)
        VALUES (1,CAST(uuid() AS VARCHAR)) ON CONFLICT DO NOTHING""",
    """CREATE TABLE IF NOT EXISTS application_archive_dirty (
        agent_type VARCHAR NOT NULL, trace_id VARCHAR NOT NULL, position BIGINT NOT NULL,
        PRIMARY KEY(agent_type,trace_id)
    )""",
    """CREATE TABLE IF NOT EXISTS application_archive_bindings (
        namespace VARCHAR PRIMARY KEY, store_epoch VARCHAR NOT NULL,
        binding_json VARCHAR NOT NULL, status VARCHAR NOT NULL DEFAULT 'active',
        source_position BIGINT NOT NULL DEFAULT 0, root_id VARCHAR,
        remote_revision VARCHAR NOT NULL DEFAULT '0', published_seed_complete BOOLEAN NOT NULL DEFAULT false
    )""",
    """CREATE TABLE IF NOT EXISTS application_archive_publications (
        namespace VARCHAR PRIMARY KEY, publication_id VARCHAR NOT NULL,
        source_position BIGINT NOT NULL, root_id VARCHAR NOT NULL,
        expected_revision VARCHAR NOT NULL, changes_json VARCHAR NOT NULL,
        directories_json VARCHAR NOT NULL, prepared_at DOUBLE NOT NULL, seed_complete BOOLEAN NOT NULL DEFAULT false
    )""",
    """CREATE TABLE IF NOT EXISTS application_archive_outbox (
        namespace VARCHAR NOT NULL, object_id VARCHAR NOT NULL,
        ciphertext BLOB NOT NULL, expires_at DOUBLE, stage VARCHAR NOT NULL DEFAULT 'prepared',
        generation VARCHAR, attempts INTEGER NOT NULL DEFAULT 0, next_try DOUBLE NOT NULL DEFAULT 0,
        PRIMARY KEY(namespace,object_id)
    )""",
    """CREATE TABLE IF NOT EXISTS application_archive_records (
        namespace VARCHAR NOT NULL, agent_type VARCHAR NOT NULL, trace_id VARCHAR NOT NULL,
        minute BIGINT NOT NULL, source_position BIGINT NOT NULL,
        record_json VARCHAR NOT NULL, object_id VARCHAR NOT NULL, expires_at DOUBLE,
        PRIMARY KEY(namespace,agent_type,trace_id)
    )""",
    """CREATE TABLE IF NOT EXISTS application_archive_directories (
        namespace VARCHAR NOT NULL, partition_key VARCHAR NOT NULL,
        object_id VARCHAR NOT NULL, body_json VARCHAR NOT NULL,
        PRIMARY KEY(namespace,partition_key)
    )""",
    """CREATE TABLE IF NOT EXISTS application_archive_edges (
        namespace VARCHAR NOT NULL, tree_json VARCHAR NOT NULL,
        child_page VARCHAR NOT NULL, parent_page VARCHAR NOT NULL,
        PRIMARY KEY(namespace,tree_json,child_page)
    )""",
    """CREATE TABLE IF NOT EXISTS application_archive_ready (
        namespace VARCHAR NOT NULL, object_id VARCHAR NOT NULL,
        generation VARCHAR NOT NULL, expires_at DOUBLE, state VARCHAR NOT NULL DEFAULT 'ready',
        PRIMARY KEY(namespace,object_id)
    )""",
    """CREATE TABLE IF NOT EXISTS application_archive_retirements (
        namespace VARCHAR NOT NULL, object_id VARCHAR NOT NULL,
        after_revision VARCHAR NOT NULL, status VARCHAR NOT NULL DEFAULT 'pending',
        PRIMARY KEY(namespace,object_id)
    )""",
    'CREATE INDEX IF NOT EXISTS application_archive_record_object ON application_archive_records(namespace,object_id)',
    'CREATE INDEX IF NOT EXISTS application_archive_directory_object ON application_archive_directories(namespace,object_id)',
    'CREATE INDEX IF NOT EXISTS application_archive_expiry ON application_archive_records(namespace,expires_at)',
    'ALTER TABLE application_archive_bindings ADD COLUMN IF NOT EXISTS published_seed_complete BOOLEAN DEFAULT false',
    'ALTER TABLE application_archive_publications ADD COLUMN IF NOT EXISTS seed_complete BOOLEAN DEFAULT false',
    'CREATE INDEX IF NOT EXISTS application_archive_ready_expiry ON application_archive_ready(namespace,state,expires_at)',
    'CREATE INDEX IF NOT EXISTS application_archive_record_minute ON application_archive_records(namespace,agent_type,minute)',
]


def _json(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False)


def _hash(value):
    if not isinstance(value,str) or not _HEX.fullmatch(value):
        raise ValueError('Invalid opaque archive identity.')
    return value


def _binding(value):
    if not isinstance(value,dict) or set(value) != {'scope_id','epoch','key_version','node_id','endpoint'}:
        raise ValueError('Archive publication needs its acknowledged binding.')
    for key in ('scope_id','epoch'):
        if str(uuid.UUID(value[key])) != value[key]:
            raise ValueError('Invalid archive binding.')
    _hash(value['key_version'])
    if not isinstance(value['node_id'],str) or not 1 <= len(value['node_id']) <= 200:
        raise ValueError('Invalid archive machine.')
    from urllib.parse import urlsplit
    parts=urlsplit(value['endpoint'])
    if (parts.scheme not in ('http','https') or not parts.hostname or parts.username or parts.password
            or parts.query or parts.fragment or len(value['endpoint'])>2048):
        raise ValueError('Invalid archive destination.')
    return _json(value)


class ApplicationArchiveStoreMixin:
    def _record_application_archive_changes_locked(self,pairs,*,force=False):
        """Caller holds the source write transaction and lock. No wall clock."""
        # After explicit opt-in, keep the coalesced local journal even while
        # uploads are revoked. Fresh authorized resume needs updates/tombstones.
        # Never-configured stores still incur no journal work or network.
        if not force:
            if not hasattr(self,'_archive_tracking'):
                self._archive_tracking=bool(self._conn.execute("SELECT 1 FROM application_archive_bindings LIMIT 1").fetchone())
            if not self._archive_tracking:return
        pairs=sorted(set(pairs))
        if not pairs:
            return
        head=self._conn.execute('UPDATE application_archive_head SET position=position+? '
                                'WHERE singleton=1 RETURNING position',[len(pairs)]).fetchone()[0]
        self._conn.executemany('INSERT INTO application_archive_dirty VALUES (?,?,?) '
                              'ON CONFLICT(agent_type,trace_id) DO UPDATE SET position=excluded.position',
                              [[app,trace,head-len(pairs)+index+1] for index,(app,trace) in enumerate(pairs)])

    def archive_seed(self,limit=500):
        from clawmetry.local_store import _txn
        limit=max(1,min(500,int(limit)))
        with self._write_lock, _txn(self._conn):
            state=self._conn.execute('SELECT seed_app,seed_start,seed_trace,seed_complete '
                                     'FROM application_archive_head WHERE singleton=1').fetchone()
            if state[3]:
                return {'complete':True,'scanned':0}
            prepared=self._conn.execute("SELECT value FROM application_history_state WHERE key='trace_index_complete'").fetchone()
            if not prepared or prepared[0]!='1':
                return {'complete':False,'scanned':0,'history_preparing':True}
            rows=self._conn.execute('SELECT h.agent_type,h.start_ts,h.trace_id,d.position '
                'FROM application_history_traces h LEFT JOIN application_archive_dirty d '
                'ON d.agent_type=h.agent_type AND d.trace_id=h.trace_id '
                'WHERE (h.agent_type,h.start_ts,h.trace_id)>(?,?,?) '
                'ORDER BY h.agent_type,h.start_ts,h.trace_id LIMIT ?',list(state[:3])+[limit]).fetchall()
            self._record_application_archive_changes_locked([(r[0],r[2]) for r in rows if r[3] is None],force=True)
            if rows:
                self._conn.execute('UPDATE application_archive_head SET seed_app=?,seed_start=?,seed_trace=? WHERE singleton=1',list(rows[-1][:3]))
            else:
                self._conn.execute('UPDATE application_archive_head SET seed_complete=true WHERE singleton=1')
            return {'complete':not rows,'scanned':len(rows)}

    def archive_bind(self,namespace,binding):
        from clawmetry.local_store import _txn
        _hash(namespace)
        encoded=_binding(binding)
        with self._write_lock, _txn(self._conn):
            self._archive_bind_locked(namespace,encoded)
        self.archive_seed(limit=500)

    def _archive_bind_locked(self,namespace,encoded,*,allow_resume=False):
        was_tracking=bool(self._conn.execute("SELECT 1 FROM application_archive_bindings LIMIT 1").fetchone())
        epoch=self._conn.execute('SELECT store_epoch FROM application_archive_head WHERE singleton=1').fetchone()[0]
        old=self._conn.execute('SELECT binding_json,status,store_epoch FROM application_archive_bindings WHERE namespace=?',[namespace]).fetchone()
        if old:
            if old[0]!=encoded or (old[1]=='revoked' and not allow_resume) or old[2]!=epoch:
                raise ValueError('This archive binding changed or was revoked. Enable it again explicitly.')
            if old[1]=='active':
                self._archive_tracking=True
                return
        self._conn.execute("UPDATE application_archive_bindings SET status='inactive' WHERE status='active'")
        if old:
            self._conn.execute("UPDATE application_archive_bindings SET status='active' WHERE namespace=?",[namespace])
        else:
            self._conn.execute('INSERT INTO application_archive_bindings(namespace,store_epoch,binding_json) VALUES (?,?,?)',[namespace,epoch,encoded])
        if not was_tracking:
            self._conn.execute("UPDATE application_archive_head SET seed_app='',seed_start=-1,seed_trace='',seed_complete=false WHERE singleton=1")
        self._archive_tracking=True

    def archive_begin_setup(self):
        from clawmetry.application_archive_service import INTENT
        intent=str(uuid.uuid4())
        self.set_node_setting(INTENT,intent)
        return {'intent':intent}

    def archive_configure(self,connection,intent,receipt=None):
        """Explicit local setup receipt, exposed only through authenticated RPC."""
        from clawmetry.application_archive_service import namespace,SETTING,INTENT,STATUS,LAST
        from clawmetry.local_store import _txn
        if not isinstance(connection,dict) or set(connection)!={'binding','namespace','account_hash'}:
            raise ValueError('Refresh encrypted history setup.')
        _binding(connection['binding']);_hash(connection['account_hash'])
        if namespace(connection['binding'])!=connection['namespace']:
            raise ValueError('The archive setup identity did not match.')
        with self._write_lock, _txn(self._conn):
            row=self._conn.execute('SELECT value FROM node_settings WHERE key=?',[INTENT]).fetchone()
            if not row or row[0]!=intent:raise ValueError('History setup was superseded by a newer choice. Enable it again explicitly.')
            old=self._conn.execute('SELECT status,root_id,remote_revision FROM application_archive_bindings WHERE namespace=?',[connection['namespace']]).fetchone()
            resume=bool(old and old[0]=='revoked')
            if resume:
                bound=connection['binding']
                if not isinstance(receipt,dict) or receipt.get('status')!='active' or any(receipt.get(key)!=bound[key] for key in ('scope_id','epoch','key_version')):
                    raise ValueError('Fresh setup must acknowledge the original active archive before it can resume.')
                matches=(receipt.get('head_id')==old[1] and receipt.get('revision')==old[2])
                pending=self._conn.execute('SELECT root_id,expected_revision FROM application_archive_publications WHERE namespace=?',[connection['namespace']]).fetchone()
                if pending and receipt.get('head_id')==pending[0] and receipt.get('revision')==str(int(pending[1])+1):
                    matches=not self._conn.execute("SELECT 1 FROM application_archive_outbox WHERE namespace=? AND stage<>'ready' LIMIT 1",[connection['namespace']]).fetchone()
                if not matches:raise ValueError('The remote archive changed. Inspect it before explicitly replacing it.')
            self._archive_bind_locked(connection['namespace'],_binding(connection['binding']),allow_resume=resume)
            self._conn.execute('INSERT INTO node_settings VALUES (?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at',[SETTING,_json(connection),round(time.time()*1000)])
            self._conn.execute('INSERT INTO node_settings VALUES (?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at',[LAST,_json(connection),round(time.time()*1000)])
            self._conn.execute('INSERT INTO node_settings VALUES (?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at',[STATUS,_json({'state':'preparing','message':'Encrypted history is preparing its first acknowledged publication.','checked_at_ms':round(time.time()*1000)}),round(time.time()*1000)])
        self.archive_seed(limit=500)
        return {'configured':True,'namespace':connection['namespace']}

    def archive_pause(self):
        from clawmetry.application_archive_service import SETTING,INTENT
        from clawmetry.local_store import _txn
        with self._write_lock, _txn(self._conn):
            self._conn.execute('DELETE FROM node_settings WHERE key=?',[SETTING])
            self._conn.execute('INSERT INTO node_settings VALUES (?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at',[INTENT,str(uuid.uuid4()),round(time.time()*1000)])
        return {'configured':True,'enabled':False}

    def archive_record_status(self,connection,intent,status):
        from clawmetry.application_archive_service import SETTING,INTENT,STATUS
        with self._write_lock:
            values=dict(self._conn.execute('SELECT key,value FROM node_settings WHERE key IN (?,?)',[SETTING,INTENT]).fetchall())
            if values.get(SETTING)!=connection or values.get(INTENT)!=intent:return False
            self._conn.execute('INSERT INTO node_settings VALUES (?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at',[STATUS,_json(status),round(time.time()*1000)])
        return True

    def archive_status(self):
        from clawmetry.application_archive_service import SETTING,STATUS
        with self._write_lock:
            values=dict(self._conn.execute('SELECT key,value FROM node_settings WHERE key IN (?,?)',[SETTING,STATUS]).fetchall())
        raw=values.get(STATUS)
        return {'configured':True,'enabled':values.get(SETTING) is not None,
                'status':json.loads(raw) if raw else None}

    def archive_changes(self,namespace,limit=8):
        _hash(namespace)
        rows=self._fetch('SELECT store_epoch,binding_json,status,source_position,root_id,remote_revision,published_seed_complete '
                         'FROM application_archive_bindings WHERE namespace=?',[namespace])
        if not rows or rows[0][2]!='active':
            raise ArchiveBindingError('Archive publication is not active.')
        epoch,binding,_,position,root,revision,published_seed=rows[0]
        current=self._fetch('SELECT store_epoch,position,seed_complete FROM application_archive_head WHERE singleton=1',[])[0]
        if epoch!=current[0]:
            raise ArchiveBindingError('The source store changed. Enable a fresh archive explicitly.')
        changes=self._fetch('SELECT agent_type,trace_id,position FROM application_archive_dirty '
                            'WHERE position>? ORDER BY position LIMIT ?',[position,max(1,min(32,int(limit)))])
        previous=self._fetch("SELECT json_extract_string(body_json,'$.metadata.conversation_backfill_complete') FROM application_archive_directories WHERE namespace=? AND partition_key=?",[namespace,_json(['catalog','root'])]) if root else []
        return {'binding':json.loads(binding),'store_epoch':epoch,'source_position':position,
                'root_id':root,'remote_revision':revision,'seed_complete':current[2],'published_seed_complete':bool(published_seed),
                'source_head_position':current[1],
                'published_conversation_complete':bool(previous and previous[0][0]=='true'),
                'conversation_backfill_complete':dict(self._fetch('SELECT key,value FROM application_history_state',[])).get('conversation_backfill_complete')=='1',
                'changes':[{'agent_type':r[0],'trace_id':r[1],'position':r[2]} for r in changes]}

    def archive_renewals_due(self,namespace,before):
        rows=self._fetch("SELECT 1 FROM application_archive_ready r JOIN application_archive_directories d ON d.namespace=r.namespace AND d.object_id=r.object_id WHERE r.namespace=? AND r.state='ready' AND r.expires_at<=? LIMIT 1",[_hash(namespace),before])
        return bool(rows)

    def _archive_renewals_locked(self,namespace,before,*,limit):
        rows=self._conn.execute("SELECT d.partition_key FROM application_archive_ready r JOIN application_archive_directories d ON d.namespace=r.namespace AND d.object_id=r.object_id WHERE r.namespace=? AND r.state='ready' AND r.expires_at<=? ORDER BY r.expires_at,d.partition_key LIMIT ?",[namespace,before,limit]).fetchall()
        selected=[]
        for row in rows:
            partition=json.loads(row[0])
            if len(partition)<2:continue
            prefix,page=partition[:-1],partition[-1]
            path=[];seen=set()
            while True:
                if page in seen or len(path)>16:raise ValueError('The archive index needs to be rebuilt.')
                seen.add(page);path.append(page)
                if page=='root':break
                parent=self._conn.execute('SELECT parent_page FROM application_archive_edges WHERE namespace=? AND tree_json=? AND child_page=?',[namespace,_json(prefix),page]).fetchone()
                if not parent:raise ValueError('The archive index needs to be rebuilt.')
                page=parent[0]
            selected.append({'prefix':prefix,'path':path})
        return selected

    def archive_begin_capture(self,namespace,limit=4,*,with_payload=False,renew_before=None):
        # A bounded, process-local preparation ticket proves the exact source
        # identities read before encryption. Losing it before durable prepare
        # simply requires a new capture; no checkpoint has moved. The payload
        # capturer uses this same writer boundary for its coherent raw rows.
        with self._write_lock:
            if self._conn.execute('SELECT 1 FROM application_archive_publications WHERE namespace=?',[_hash(namespace)]).fetchone():
                raise ValueError('Resume the pending archive publication first.')
            started=time.perf_counter()
            source=self.archive_changes(namespace,min(8,limit) if with_payload else limit)
            raw_capture=None
            if with_payload:
                from clawmetry.application_archive_capture import capture_locked
                raw_capture=capture_locked(self._conn,source['changes'])
            source['renewals']=self._archive_renewals_locked(namespace,renew_before,limit=2) if with_payload and renew_before is not None else []
            ticket=uuid.uuid4().hex
            captured={**source,'changes':[dict(change) for change in source['changes']]}
            captured['cutoff_position']=max((c['position'] for c in source['changes']),default=source['source_position'])
            captured['issued_at']=time.monotonic()
            if not hasattr(self,'_archive_captures'):
                self._archive_captures={}
            self._archive_captures[namespace]=(ticket,captured)
            while len(self._archive_captures)>4:
                self._archive_captures.pop(next(iter(self._archive_captures)))
            result={**source,'capture_id':ticket,'cutoff_position':captured['cutoff_position'],
                    'capture_ms':round((time.perf_counter()-started)*1000,3)}
        if raw_capture is not None:
            from clawmetry.application_archive_capture import decode
            result['traces']=decode(raw_capture)
        return result

    def archive_prepare_publication(self,namespace,*,capture_id,source_position,root_id,objects,changes,directories):
        from clawmetry.local_store import _txn
        _hash(namespace); _hash(root_id)
        if type(source_position) is not int or source_position<0:
            raise ValueError('Invalid source position.')
        if not isinstance(objects,list) or not objects:
            raise ValueError('Archive preparation needs a bounded object batch.')
        if len(objects)>64:raise ArchivePreparationBudgetError('Archive preparation exceeds its object count limit.')
        prepared={}; total=0
        for item in objects:
            data=item['ciphertext']; oid=_hash(item['object_id']); expiry=item.get('expires_at')
            if (not isinstance(data,bytes) or not 28<=len(data)<=MAX_OBJECT_BYTES
                    or hashlib.sha256(data).hexdigest()!=oid
                    or (expiry is not None and (isinstance(expiry,bool) or not isinstance(expiry,(int,float)) or not math.isfinite(expiry)))):
                raise ValueError('Invalid prepared archive object.')
            if oid in prepared:
                raise ValueError('Duplicate prepared archive object.')
            prepared[oid]=(data,expiry); total+=len(data)
        if root_id not in prepared:raise ValueError('The archive root must belong to this preparation.')
        if total>MAX_PREPARED_BYTES:
            raise ArchivePreparationBudgetError('The archive publication exceeds its preparation budget.')
        if not isinstance(changes,list) or len(changes)>32 or not isinstance(directories,list) or len(directories)>100:
            raise ArchivePreparationBudgetError('Archive reference changes must be bounded.')
        identities={}
        for change in changes:
            app,trace=change.get('agent_type'),change.get('trace_id')
            position=change.get('position')
            if (not isinstance(app,str) or not 1<=len(app)<=256 or not isinstance(trace,str) or not 1<=len(trace)<=256
                    or type(position) is not int or not 0<position<=source_position or (app,trace) in identities):
                raise ValueError('Invalid source change in archive preparation.')
            identities[(app,trace)]=position
            record=change.get('record')
            if record is not None:
                if not isinstance(record,dict) or type(record.get('minute')) is not int:
                    raise ValueError('Invalid archived request index.')
                _hash(record.get('object_id'))
        for directory in directories:
            if not isinstance(directory,dict) or not isinstance(directory.get('partition'),list):
                raise ValueError('Invalid archived directory.')
            if directory.get('body') is None and directory.get('object_id') is None:
                continue
            if not isinstance(directory.get('body'),dict):
                raise ValueError('Invalid archived directory.')
            if _hash(directory.get('object_id')) not in prepared:
                raise ValueError('A changed archive directory must be prepared.')
        encoded_changes=_json(changes); encoded_dirs=_json(directories)
        if len(encoded_changes.encode())+len(encoded_dirs.encode())>MAX_PREPARED_BYTES:
            raise ArchivePreparationBudgetError('The archive reference update exceeds its preparation budget.')
        with self._write_lock, _txn(self._conn):
            binding=self._conn.execute('SELECT status,source_position,remote_revision,store_epoch FROM application_archive_bindings WHERE namespace=?',[namespace]).fetchone()
            head=self._conn.execute('SELECT store_epoch,position FROM application_archive_head WHERE singleton=1').fetchone()
            if (not binding or binding[0]!='active' or binding[3]!=head[0]
                    or not binding[1]<=source_position<=head[1]):
                raise ValueError('Archive preparation no longer matches its source binding.')
            if self._conn.execute('SELECT 1 FROM application_archive_publications WHERE namespace=?',[namespace]).fetchone():
                raise ValueError('Resume the pending archive publication before preparing another.')
            ticket=getattr(self,'_archive_captures',{}).get(namespace)
            captured=ticket[1] if ticket and ticket[0]==capture_id else None
            if (not captured or time.monotonic()-captured['issued_at']>300
                    or captured['store_epoch']!=head[0] or captured['source_position']!=binding[1]
                    or captured['remote_revision']!=binding[2] or captured['cutoff_position']!=source_position
                    or identities!={(c['agent_type'],c['trace_id']):c['position'] for c in captured['changes']}):
                raise ValueError('Archive preparation does not match its captured source changes.')
            for oid in prepared:
                prior=self._conn.execute('SELECT state FROM application_archive_ready WHERE namespace=? AND object_id=?',[namespace,oid]).fetchone()
                if prior and prior[0]!='ready':
                    raise ValueError('An archived page is being retired and cannot be republished.')
            references=set(prepared)
            for change in changes:
                record=change.get('record')
                if record is None:
                    continue
                oid=record['object_id']; expiry=record.get('expires_at'); references.add(oid)
                if oid in prepared:
                    valid=prepared[oid][1]==expiry
                else:
                    prior=self._conn.execute("SELECT expires_at,state FROM application_archive_ready WHERE namespace=? AND object_id=?",[namespace,oid]).fetchone()
                    valid=bool(prior and prior[1]=='ready' and prior[0]==expiry
                               and (expiry is None or expiry>time.time()))
                if not valid:
                    raise ValueError('An archived request references an unprepared or unacknowledged object.')
            references.update(directory['object_id'] for directory in directories if directory.get('object_id'))
            publication=uuid.uuid4().hex
            self._conn.execute('INSERT INTO application_archive_publications(namespace,publication_id,source_position,root_id,expected_revision,changes_json,directories_json,prepared_at,seed_complete) VALUES (?,?,?,?,?,?,?,?,?)',
                [namespace,publication,source_position,root_id,binding[2],encoded_changes,encoded_dirs,time.time(),bool(captured['seed_complete'])])
            self._conn.executemany('INSERT INTO application_archive_outbox(namespace,object_id,ciphertext,expires_at) VALUES (?,?,?,?)',
                                  [[namespace,oid,data,expiry] for oid,(data,expiry) in prepared.items()])
            for oid in references:
                self._conn.execute("DELETE FROM application_archive_retirements WHERE namespace=? AND object_id=? AND status='pending'",[namespace,oid])
            self._archive_captures.pop(namespace,None)
            return publication

    def archive_pending(self,namespace):
        rows=self._fetch('SELECT publication_id,source_position,root_id,expected_revision,seed_complete FROM application_archive_publications WHERE namespace=?',[_hash(namespace)])
        if not rows:
            return None
        result=dict(zip(('publication_id','source_position','root_id','expected_revision','seed_complete'),rows[0]))
        result['objects']=[dict(zip(('object_id','ciphertext','expires_at','stage','generation','attempts','next_try'),row))
            for row in self._fetch('SELECT object_id,ciphertext,expires_at,stage,generation,attempts,next_try '
                                  'FROM application_archive_outbox WHERE namespace=? ORDER BY CASE WHEN object_id=? THEN 1 ELSE 0 END,object_id',
                                  [namespace,result['root_id']])]
        return result

    def archive_record_ready(self,namespace,publication_id,object_id,receipt):
        from clawmetry.local_store import _txn
        _hash(object_id)
        generation=receipt.get('generation') if isinstance(receipt,dict) else None
        if (not isinstance(receipt,dict) or 'expires_at' not in receipt or receipt.get('ready') is not True or receipt.get('object_id')!=object_id
                or not isinstance(generation,str) or not re.fullmatch(r'[1-9][0-9]{0,30}',generation)):
            raise ValueError('The archive object acknowledgement did not match.')
        with self._write_lock, _txn(self._conn):
            active=self._conn.execute("SELECT 1 FROM application_archive_publications p JOIN application_archive_bindings b USING(namespace) "
                                      "WHERE p.namespace=? AND publication_id=? AND b.status='active'",[namespace,publication_id]).fetchone()
            if not active:
                raise ValueError('The archive publication is no longer active.')
            row=self._conn.execute('SELECT expires_at FROM application_archive_outbox WHERE namespace=? AND object_id=?',[namespace,object_id]).fetchone()
            if not row:
                raise ValueError('The acknowledged archive object was not prepared.')
            if receipt['expires_at']!=row[0]:
                raise ValueError('The archive acknowledgement changed the original object expiry.')
            prior=self._conn.execute('SELECT expires_at,state FROM application_archive_ready WHERE namespace=? AND object_id=?',[namespace,object_id]).fetchone()
            if prior and (prior[0]!=row[0] or prior[1]!='ready'):
                raise ValueError('The archive object was retired or its lifecycle changed.')
            self._conn.execute("UPDATE application_archive_outbox SET stage='ready',generation=? WHERE namespace=? AND object_id=?",[generation,namespace,object_id])
            self._conn.execute('INSERT INTO application_archive_ready(namespace,object_id,generation,expires_at) VALUES (?,?,?,?) '
                               'ON CONFLICT(namespace,object_id) DO UPDATE SET generation=excluded.generation',[namespace,object_id,generation,row[0]])

    def archive_record_retry(self,namespace,object_id,delay=30):
        # Failure never discards prepared ciphertext, regardless of attempts.
        delay=max(1,min(300,float(delay)))
        with self._write_lock:
            self._conn.execute('UPDATE application_archive_outbox SET attempts=attempts+1,next_try=? '
                               'WHERE namespace=? AND object_id=?',[time.time()+delay,_hash(namespace),_hash(object_id)])

    def archive_commit_publication(self,namespace,publication_id,receipt):
        from clawmetry.local_store import _txn
        with self._write_lock, _txn(self._conn):
            self._archive_commit_publication_locked(namespace,publication_id,receipt)

    def _archive_commit_publication_locked(self,namespace,publication_id,receipt):
        """Caller holds the writer lock and transaction, including recovery."""
        row=self._conn.execute('SELECT p.source_position,p.root_id,p.expected_revision,p.changes_json,p.directories_json,b.binding_json,b.status,p.seed_complete '
            'FROM application_archive_publications p JOIN application_archive_bindings b USING(namespace) '
            'WHERE p.namespace=? AND publication_id=?',[_hash(namespace),publication_id]).fetchone()
        if not row or row[6]!='active':
            raise ValueError('The archive publication is no longer active.')
        position,root,expected,changes,directories,binding,_,seed_complete=row
        bound=json.loads(binding)
        if (not isinstance(receipt,dict) or receipt.get('head_id')!=root or receipt.get('scope_id')!=bound['scope_id']
                or receipt.get('epoch')!=bound['epoch'] or receipt.get('key_version')!=bound['key_version']
                or receipt.get('revision')!=str(int(expected)+1)):
            raise ValueError('The archive catalog acknowledgement did not match.')
        pending=self._conn.execute("SELECT COUNT(*) FROM application_archive_outbox WHERE namespace=? AND stage<>'ready'",[namespace]).fetchone()[0]
        if pending:
            raise ValueError('Every referenced archive object must acknowledge before publication.')
        superseded=set()
        previous_root=self._conn.execute('SELECT root_id FROM application_archive_bindings WHERE namespace=?',[namespace]).fetchone()[0]
        if previous_root:
            superseded.add(previous_root)
        for change in json.loads(changes):
            app,trace=change['agent_type'],change['trace_id']
            old=self._conn.execute('SELECT object_id FROM application_archive_records WHERE namespace=? AND agent_type=? AND trace_id=?',[namespace,app,trace]).fetchone()
            if old:
                superseded.add(old[0])
            if change.get('record') is not None:
                record=change['record']
                acknowledged=self._conn.execute('SELECT expires_at,state FROM application_archive_ready WHERE namespace=? AND object_id=?',[namespace,record['object_id']]).fetchone()
                if not acknowledged or acknowledged[1]!='ready' or acknowledged[0]!=record.get('expires_at'):
                    raise ValueError('A referenced archive object has no matching acknowledgement.')
            self._conn.execute('DELETE FROM application_archive_records WHERE namespace=? AND agent_type=? AND trace_id=?',[namespace,app,trace])
            if change.get('record') is not None:
                record=change['record']
                self._conn.execute('INSERT INTO application_archive_records VALUES (?,?,?,?,?,?,?,?)',
                    [namespace,app,trace,int(record['minute']),int(change['position']),_json(record),_hash(record['object_id']),record.get('expires_at')])
        for directory in json.loads(directories):
            partition=directory['partition']
            if len(partition)>=2:
                tree_json=_json(partition[:-1]);page=partition[-1]
                self._conn.execute('DELETE FROM application_archive_edges WHERE namespace=? AND tree_json=? AND parent_page=?',[namespace,tree_json,page])
                if directory.get('body') is None:
                    self._conn.execute('DELETE FROM application_archive_edges WHERE namespace=? AND tree_json=? AND child_page=?',[namespace,tree_json,page])
                else:
                    for child in directory['body'].get('children',[]):
                        self._conn.execute('INSERT INTO application_archive_edges VALUES (?,?,?,?) ON CONFLICT(namespace,tree_json,child_page) DO UPDATE SET parent_page=excluded.parent_page',[namespace,tree_json,child['page'],page])
            old=self._conn.execute('SELECT object_id FROM application_archive_directories WHERE namespace=? AND partition_key=?',[namespace,_json(directory['partition'])]).fetchone()
            if old:
                superseded.add(old[0])
            if directory.get('body') is None:
                self._conn.execute('DELETE FROM application_archive_directories WHERE namespace=? AND partition_key=?',
                                   [namespace,_json(directory['partition'])])
                continue
            self._conn.execute('INSERT INTO application_archive_directories VALUES (?,?,?,?) '
                'ON CONFLICT(namespace,partition_key) DO UPDATE SET object_id=excluded.object_id,body_json=excluded.body_json',
                [namespace,_json(directory['partition']),_hash(directory['object_id']),_json(directory['body'])])
        self._conn.execute('UPDATE application_archive_bindings SET source_position=?,root_id=?,remote_revision=?,published_seed_complete=? WHERE namespace=?',
                           [position,root,receipt['revision'],bool(seed_complete),namespace])
        retained={root}
        retained.update(change['record']['object_id'] for change in json.loads(changes) if change.get('record') is not None)
        retained.update(directory['object_id'] for directory in json.loads(directories) if directory.get('object_id'))
        for oid in superseded-retained:
            self._conn.execute('INSERT INTO application_archive_retirements(namespace,object_id,after_revision) VALUES (?,?,?) '
                               'ON CONFLICT DO NOTHING',[namespace,oid,receipt['revision']])
        self._conn.execute('DELETE FROM application_archive_outbox WHERE namespace=?',[namespace])
        self._conn.execute('DELETE FROM application_archive_publications WHERE namespace=?',[namespace])

    def archive_abandon_expired(self,namespace,remote,*,now=None,retention_limit_days=None):
        """Reconcile acknowledged roots, or retire never-published stale bytes.

        A published pending graph becomes the baseline before bounded updates.
        Only its genuinely acknowledged cutoff advances; newer source changes
        remain pending. A never-published outbox never advances the checkpoint.
        """
        from clawmetry.local_store import _txn
        now=time.time() if now is None else now
        with self._write_lock,_txn(self._conn):
            bound=self._conn.execute("SELECT binding_json,root_id,remote_revision FROM application_archive_bindings WHERE namespace=? AND status='active'",[_hash(namespace)]).fetchone()
            pending=self._conn.execute('SELECT root_id,expected_revision,publication_id FROM application_archive_publications WHERE namespace=?',[namespace]).fetchone()
            if not bound or not pending:return False
            binding=json.loads(bound[0])
            if any(remote.get(key)!=binding[key] for key in ('scope_id','epoch','key_version')):
                raise ValueError('The archive recovery acknowledgement did not match.')
            valid=(remote.get('head_id')==bound[1] and remote.get('revision')==pending[1]) or (remote.get('head_id')==pending[0] and remote.get('revision')==str(int(pending[1])+1))
            if not valid:raise ValueError('The remote archive changed. Reconnect its original publisher.')
            objects=self._conn.execute('SELECT object_id,expires_at,generation FROM application_archive_outbox WHERE namespace=?',[namespace]).fetchall()
            expired=any(expiry is not None and expiry<=now for _,expiry,_ in objects)
            reprepare=(type(retention_limit_days) is int and 1<=retention_limit_days<=3650 and
                any(expiry is None or expiry>now+retention_limit_days*86400+30 for _,expiry,_ in objects))
            if not (expired or reprepare):return False
            if remote['head_id']==pending[0]:
                self._archive_commit_publication_locked(namespace,pending[2],remote)
                self._archive_expire_locked(namespace,now,16)
                return True
            after=remote['revision']
            for oid,expiry,generation in objects:
                self._conn.execute('INSERT INTO application_archive_retirements(namespace,object_id,after_revision) VALUES (?,?,?) ON CONFLICT DO NOTHING',[namespace,oid,after])
                self._conn.execute("INSERT INTO application_archive_ready(namespace,object_id,generation,expires_at,state) VALUES (?,?,?,?,'retirement_pending') ON CONFLICT DO NOTHING",[namespace,oid,generation or 'unacknowledged',expiry])
            self._conn.execute('UPDATE application_archive_bindings SET root_id=?,remote_revision=? WHERE namespace=?',[remote['head_id'],remote['revision'],namespace])
            self._conn.execute('DELETE FROM application_archive_outbox WHERE namespace=?',[namespace])
            self._conn.execute('DELETE FROM application_archive_publications WHERE namespace=?',[namespace])
            return True

    def archive_begin_retirement(self,namespace):
        """Fence reference reuse durably before any remote delete."""
        from clawmetry.local_store import _txn
        _hash(namespace)
        with self._write_lock,_txn(self._conn):
            bound=self._conn.execute("SELECT remote_revision,root_id,binding_json FROM application_archive_bindings WHERE namespace=? AND status='active'",[namespace]).fetchone()
            if not bound:return None
            rows=self._conn.execute("SELECT object_id,after_revision FROM application_archive_retirements WHERE namespace=? AND status IN ('pending','retiring') ORDER BY after_revision,object_id LIMIT 32",[namespace]).fetchall()
            for oid,revision in rows:
                if int(revision)>int(bound[0]) or oid==bound[1]:continue
                if self._conn.execute('SELECT 1 FROM application_archive_records WHERE namespace=? AND object_id=? LIMIT 1',[namespace,oid]).fetchone():continue
                if self._conn.execute('SELECT 1 FROM application_archive_directories WHERE namespace=? AND object_id=? LIMIT 1',[namespace,oid]).fetchone():continue
                if self._conn.execute('SELECT 1 FROM application_archive_outbox WHERE namespace=? AND object_id=? LIMIT 1',[namespace,oid]).fetchone():continue
                pending=self._conn.execute('SELECT changes_json,directories_json FROM application_archive_publications WHERE namespace=?',[namespace]).fetchone()
                if pending:
                    references={c['record']['object_id'] for c in json.loads(pending[0]) if c.get('record')}
                    references.update(d['object_id'] for d in json.loads(pending[1]) if d.get('object_id'))
                    if oid in references:continue
                self._conn.execute("UPDATE application_archive_ready SET state='retiring' WHERE namespace=? AND object_id=?",[namespace,oid])
                self._conn.execute("UPDATE application_archive_retirements SET status='retiring' WHERE namespace=? AND object_id=?",[namespace,oid])
                return {'object_id':oid,'after_revision':revision,'binding':json.loads(bound[2])}
        return None

    def archive_finish_retirement(self,namespace,object_id,receipt):
        from clawmetry.local_store import _txn
        if not isinstance(receipt,dict) or receipt.get('removed') is not True or receipt.get('object_id')!=object_id:
            raise ValueError('History removal has not acknowledged this page.')
        with self._write_lock,_txn(self._conn):
            self._conn.execute("UPDATE application_archive_retirements SET status='removed' WHERE namespace=? AND object_id=? AND status='retiring'",[_hash(namespace),_hash(object_id)])
            self._conn.execute("UPDATE application_archive_ready SET state='removed' WHERE namespace=? AND object_id=? AND state='retiring'",[namespace,object_id])

    def archive_record(self,namespace,app,trace):
        rows=self._fetch('SELECT record_json FROM application_archive_records '
                         'WHERE namespace=? AND agent_type=? AND trace_id=?',[_hash(namespace),app,trace])
        return json.loads(rows[0][0]) if rows else None

    def archive_directory(self,namespace,partition):
        rows=self._fetch('SELECT object_id,body_json FROM application_archive_directories '
                         'WHERE namespace=? AND partition_key=?',[_hash(namespace),_json(partition)])
        return {'object_id':rows[0][0],'body':json.loads(rows[0][1])} if rows else None

    def archive_expire(self,namespace,now=None,limit=16):
        """Schedule bounded expiry corrections even when the source is quiet."""
        from clawmetry.local_store import _txn
        with self._write_lock,_txn(self._conn):
            return self._archive_expire_locked(namespace,now,limit)

    def _archive_expire_locked(self,namespace,now,limit):
        rows=self._conn.execute('SELECT r.agent_type,r.trace_id FROM application_archive_records r '
            'LEFT JOIN application_archive_dirty d ON d.agent_type=r.agent_type AND d.trace_id=r.trace_id '
            'WHERE r.namespace=? AND r.expires_at<=? AND (d.position IS NULL OR d.position<=r.source_position) '
            'ORDER BY r.expires_at LIMIT ?',[_hash(namespace),time.time() if now is None else now,max(1,min(32,int(limit)))]).fetchall()
        self._record_application_archive_changes_locked(rows)
        return len(rows)

    def archive_revoke_binding(self,namespace):
        with self._write_lock:
            self._conn.execute("UPDATE application_archive_bindings SET status='revoked' WHERE namespace=?",[_hash(namespace)])
            self._archive_tracking=bool(self._conn.execute("SELECT 1 FROM application_archive_bindings LIMIT 1").fetchone())
