"""Archive work must retain the daemon writer after a stale-discovery restart."""
import ast
import logging
from pathlib import Path


def _startup_blocks():
    source=Path(__file__).parents[1]/'clawmetry'/'sync.py'
    tree=ast.parse(source.read_text())
    daemon=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='run_daemon')
    selected=[]
    for node in daemon.body:
        imports=[n for n in ast.walk(node) if isinstance(n,ast.ImportFrom)]
        if any(any(a.asname in {'_ls_warmup','_local_server','_start_application_archive'} for a in n.names) for n in imports):
            selected.append(node)
    assert len(selected)==3,'Exercise the complete writer/query-server/archive startup composition'
    return daemon,selected


def test_stale_discovery_restart_shares_real_writer_with_archive(tmp_path,monkeypatch):
    from clawmetry import local_store as ls,local_server,application_archive_service
    monkeypatch.setattr(ls,'DB_PATH',tmp_path/'source.duckdb')
    monkeypatch.setattr(ls,'_writer_owner',False)
    monkeypatch.setattr(ls,'_store_rw',None)
    monkeypatch.setattr(ls,'_store_ro',None)
    monkeypatch.setattr(ls,'_store_proxy',None)
    # The former process is gone, but its discovery marker survives an abrupt
    # supervisor restart. Readers must still proxy; this daemon owns the PID lock.
    monkeypatch.setattr(ls,'_daemon_registered',lambda:True)
    received=[];query_writers=[]
    def start_local_server():
        ls.mark_writer_owner()
        query_writers.append(ls.get_store(read_only=False))
        return 12345
    monkeypatch.setattr(local_server,'start',start_local_server)
    monkeypatch.setattr(application_archive_service,'start',lambda store,config:received.append(store))
    _,blocks=_startup_blocks()
    namespace={'log':logging.getLogger(__name__),'_record_sync_progress':lambda *a:None,
               'load_config':lambda:{},'_startup_store':None}
    try:
        exec(compile(ast.Module(body=blocks,type_ignores=[]),'<actual daemon startup>','exec'),namespace)
        assert len(received)==len(query_writers)==1
        assert isinstance(received[0],ls.LocalStore),'Archive retained a stale self-proxy instead of the writer'
        assert received[0] is query_writers[0] is namespace['_startup_store']
        assert received[0].archive_status()=={'configured':True,'enabled':False,'status':None}
    finally:
        if ls._store_rw is not None:ls._store_rw.stop(flush=False)


def test_writer_claim_follows_pid_lock_and_precedes_warmup():
    daemon,_=_startup_blocks()
    calls=[n for n in ast.walk(daemon) if isinstance(n,ast.Call)]
    lock=min(n.lineno for n in calls if isinstance(n.func,ast.Name) and n.func.id=='_acquire_pid_lock')
    claims=[n.lineno for n in calls if isinstance(n.func,ast.Attribute) and n.func.attr=='mark_writer_owner']
    warmup=min(n.lineno for n in calls if isinstance(n.func,ast.Attribute) and isinstance(n.func.value,ast.Name)
               and n.func.value.id=='_ls_warmup' and n.func.attr=='get_store')
    assert len(claims)==1 and lock<claims[0]<warmup
