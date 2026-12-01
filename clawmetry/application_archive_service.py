"""Explicit archive setup and a bounded daemon publisher, using its one writer."""
from __future__ import annotations

import hashlib
import json
import logging
import threading
import time

from clawmetry.application_archive_transport import ArchiveClient,ArchiveTransportError
from clawmetry.application_archive_protocol import key_version

SETTING='application_archive.connection'
STATUS='application_archive.status'
INTENT='application_archive.setup_intent'
LAST='application_archive.last_connection'
_log=logging.getLogger(__name__)
_started=False
_start_lock=threading.Lock()


def account_fingerprint(token):
    """Domain-separated local identity for a high-entropy API token, not a password verifier."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    if not isinstance(token,str) or not token or len(token)>4096:
        raise ValueError('Reconnect this machine before enabling history.')
    return HKDF(algorithm=hashes.SHA256(),length=32,salt=None,
                info=b'clawmetry/archive/auth-binding/v1').derive(token.encode()).hex()


def namespace(binding):
    return hashlib.sha256(json.dumps(binding,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def configure(store,config_provider,*,restart=False):
    """Called only by a fresh CLI/settings enable intent, never by the worker."""
    from clawmetry.endpoints import ingest_url
    setup=store.archive_begin_setup()
    if not isinstance(setup,dict) or not setup.get('intent'):raise ValueError('The collector did not acknowledge a fresh setup intent.')
    initial=config_provider()
    account=account_fingerprint(initial.get('api_key'))
    node=initial.get('node_id');version=key_version(initial.get('encryption_key'),node)
    endpoint=ingest_url()
    def current():
        if store.get_node_setting(INTENT)!=setup['intent']:raise ArchiveTransportError(reason='local_pause')
        value=config_provider()
        if (account_fingerprint(value.get('api_key'))!=account or value.get('node_id')!=node
                or key_version(value.get('encryption_key'),node)!=version):raise ArchiveTransportError(409)
        return value
    client=ArchiveClient(current,endpoint)
    previous=store.get_node_setting(SETTING) or store.get_node_setting(LAST)
    old=json.loads(previous) if previous else None
    epoch=old['binding']['epoch'] if restart and old else None
    if old and restart and (old['binding']['node_id']!=node or old['binding']['endpoint']!=endpoint):
        raise ValueError('This restart belongs to another machine or destination. Reconnect its original destination first.')
    consent=client.consent()
    receipt=client.enable(node,version,consent_version=consent,restart=restart,expected_epoch=epoch)
    current()
    binding={key:receipt[key] for key in ('scope_id','epoch','key_version')}
    binding.update(node_id=node,endpoint=endpoint)
    if binding['key_version']!=version:raise ValueError('The archive destination did not acknowledge this machine key.')
    connection={'binding':binding,'namespace':namespace(binding),'account_hash':account}
    result=store.archive_configure(connection,setup['intent'],receipt=receipt)
    if result!={'configured':True,'namespace':connection['namespace']}:
        raise ValueError('The collector did not acknowledge archive setup. Start or update it, then enable history again.')
    return {'state':'enabled','message':'Encrypted history publishing is enabled. Coverage appears after upload acknowledgement.',
            'retention_days':receipt.get('retention_days')}


def tick(store,config_provider):
    raw=store.get_node_setting(SETTING)
    if not raw:return {'state':'paused','delay':60,'message':'Encrypted history publishing is paused on this machine.'}
    intent=store.get_node_setting(INTENT)
    try:
        connection=json.loads(raw);binding=connection['binding'];selected=connection['namespace']
        if namespace(binding)!=selected:raise ValueError('Archive setup changed.')
        def current():
            # Recheck persisted consent and the source before EVERY HTTP send.
            if store.get_node_setting(SETTING)!=raw or store.get_node_setting(INTENT)!=intent:raise ArchiveTransportError(reason='local_pause')
            active=store.archive_changes(selected,limit=1)
            if active['binding']!=binding:raise ArchiveTransportError(409)
            value=config_provider()
            if account_fingerprint(value.get('api_key'))!=connection['account_hash']:
                raise ArchiveTransportError(409)
            return value
        from clawmetry.application_archive_publisher import advance
        result=advance(store,selected,config_provider().get('encryption_key'),ArchiveClient(current,binding['endpoint'],binding=binding),retention_days=None)
    except Exception:
        _log.warning('Encrypted history publishing is waiting. Recorded work remains on this machine.')
        result={'state':'waiting','delay':60,'message':'Encrypted history could not advance. Check the connection and enable it again if the machine or account changed.'}
    store.archive_record_status(raw,intent,{**result,'checked_at_ms':round(time.time()*1000)})
    return result


def start(store,config_provider):
    global _started
    with _start_lock:
        if _started:return
        _started=True
    def loop():
        while True:
            try:delay=tick(store,config_provider).get('delay',60)
            except Exception:
                _log.warning('Encrypted history maintenance will retry.')
                delay=60
            time.sleep(max(5,min(60,float(delay))))
    threading.Thread(target=loop,name='application-archive',daemon=True).start()


def _command(args):
    """Use the authenticated daemon proxy; never open a second writer."""
    from routes.local_query import local_store_via_daemon
    class Writer:
        def get_node_setting(self,key):return local_store_via_daemon('get_node_setting',key=key)
        def archive_begin_setup(self):return local_store_via_daemon('archive_begin_setup')
        def archive_configure(self,connection,intent,receipt=None):return local_store_via_daemon('archive_configure',connection=connection,intent=intent,receipt=receipt)
        def pause(self):return local_store_via_daemon('archive_pause')
        def status(self):return local_store_via_daemon('archive_status')
    writer=Writer()
    if args.history_action=='enable':
        from clawmetry.sync import load_config
        result=configure(writer,load_config,restart=args.restart)
    elif args.history_action=='pause':
        if writer.pause()!={'configured':True,'enabled':False}:raise ValueError('The collector did not acknowledge this pause. Start or update it, then retry.')
        result={'state':'paused','message':'Publishing is paused. Previously uploaded history keeps its original expiry. Account data removal deletes retained cloud history.'}
    else:
        status=writer.status()
        if not isinstance(status,dict) or status.get('configured') is not True:raise ValueError('The collector is unavailable. Start or update it to check archived history.')
        result=status['status'] or {'state':'preparing','message':'Encrypted history has not published from this machine yet.'}
        if not status['enabled']:result={'state':'paused','message':'Encrypted history publishing is paused on this machine.'}
    if getattr(args,'as_json',False):print(json.dumps(result,sort_keys=True))
    else:print(result['message'])
    return 0


def command(args):
    try:return _command(args)
    except Exception:
        print('Encrypted history could not complete this change. Check that the collector is running, cloud sync is connected, and this machine still has access. Retry explicit setup after an account or key change.')
        return 1
