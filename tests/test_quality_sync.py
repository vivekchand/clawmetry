"""Actual daemon dispatch and existing retention worker, with isolated services.

AC-PHX-QPROTO-201.2: Only admitted heartbeat work mints a process proof.
AC-PHX-QPROTO-201.3: No unauthorized generic query fallback.
AC-PHX-QPROTO-201.5: Capability descriptors do not expose source content.
AC-PHX-QPROTO-201.4: Pending reads obey current ownership/expiry.
AC-PHX-QPROTO-201.7: Reuse maintenance workers and encrypted bounded results.
"""
import ast
import hashlib
from pathlib import Path

import pytest
from clawmetry import quality_protocol as qp, sync
from tests.test_quality_protocol import KEY, NODE, SCOPE, args, admit

@pytest.fixture(scope='session',autouse=True)
def server():yield None

class Store:
    def __init__(self):self.calls=[]
    def query_quality_review(self, **kwargs):
        authority=kwargs.pop('read_authority')
        assert authority.verify(self)==SCOPE
        assert kwargs['operation']=='datasets.get'
        self.calls.append(kwargs)
        return {'status':200,'data':{'protocol':qp.PROTOCOL,'dataset':{'id':'dataset1'},
            'expiry_verified':True,'earliest_source_expiry':1008,'valid_until':1015}}

@pytest.fixture
def isolated(monkeypatch):
    from clawmetry import quality_auth, local_store
    monkeypatch.setattr(qp.time,'time',lambda:1000)
    store=Store()
    monkeypatch.setattr(quality_auth,'current_scope',lambda actual=None:dict(SCOPE))
    monkeypatch.setattr(local_store,'get_store',lambda **kwargs:store)
    config=dict(node_id=NODE,api_key='cm_fixture_node_only',encryption_key=KEY)
    posts=[]
    monkeypatch.setattr(sync,'_post',lambda path,body,token,**kwargs:posts.append((path,body,token)))
    return store,config,posts


def pending(config):
    env=qp.seal_request(args(),KEY,NODE)
    return dict(id='q_fixture',shape='quality_review',args=env,cache_key='quality_review:fixture',
                quality_authorization=admit(config,env))


def test_actual_pending_dispatch_passes_opaque_authority_and_seals_response(isolated):
    store,config,posts=isolated
    query=pending(config)
    sync._dispatch_pending_queries(config,[query])
    assert len(store.calls)==len(posts)==1
    path,body,token=posts[0]
    assert path=='/ingest/cache' and token==config['api_key'] and body['ttl']==15
    assert body['quality_lease']['valid_until']==1008
    result=sync.decrypt_payload(body['blob'],qp.result_key(KEY,NODE))
    response=qp.validate_result(result,query['args']['fingerprint'],NODE,KEY,SCOPE)
    assert response['data']['dataset']['id']=='dataset1'
    assert 'dataset1' not in body['blob']
    assert body['quality_lease']['scope_epoch']==qp.scope_epoch(KEY,NODE,SCOPE)


@pytest.mark.parametrize('bad',['missing-admission','expired','wrong-owner','wrong-node','ciphertext','write','fake-proof'])
def test_unverified_pending_work_never_calls_store_or_posts(isolated,bad):
    store,config,posts=isolated
    query=pending(config)
    if bad=='missing-admission':query.pop('quality_authorization')
    if bad=='expired':query['quality_authorization']['expires_at']=999
    if bad=='wrong-owner':query['quality_authorization']['owner_hash']='other'
    if bad=='wrong-node':query['quality_authorization']['node_id']='other'
    if bad=='ciphertext':query['args']['blob']='A'*100
    if bad=='write':query['quality_authorization']['permission']='write:quality'
    if bad=='fake-proof':query['args'].update(authorized=True,read_authority=dict(SCOPE))
    sync._dispatch_pending_queries(config,[query])
    assert not store.calls and not posts


def test_public_heartbeat_descriptor_contains_only_opaque_epochs(isolated,monkeypatch):
    from clawmetry import quality_bridge, extensions
    store,config,_=isolated
    monkeypatch.setattr(quality_bridge,'entitled',lambda:True)
    monkeypatch.setattr(extensions,'handler_count',lambda event:1)
    public=qp.descriptor(store,config,public=True)
    assert set(public)=={'protocol','enabled','key_epoch','scope_epoch'}
    assert not set(SCOPE.values()).intersection(public.values())
    private=qp.descriptor(store,config)
    assert private['scope']==SCOPE
    monkeypatch.setattr(quality_bridge,'entitled',lambda:False)
    assert qp.descriptor(store,config)['enabled'] is False


@pytest.mark.parametrize('days',[None,7])
def test_existing_retention_worker_emits_maintenance_even_when_unlimited(isolated,monkeypatch,days):
    import logging,os
    from clawmetry import extensions,retention
    store,_,_=isolated
    events=[]
    store.prune_events_by_age=lambda days:{'deleted_rows':0}
    monkeypatch.setattr(retention,'resolve',lambda **kwargs:{'effective_days':days})
    monkeypatch.setattr(extensions,'emit',lambda event,payload:events.append((event,payload)))
    monkeypatch.setattr(sync.time,'sleep',lambda duration:None)
    class Stop:
        stopped=False
        def is_set(self):return self.stopped
        def wait(self,**kwargs):self.stopped=True
    tree=ast.parse(Path(sync.__file__).read_text())
    worker=next(n for n in ast.walk(tree) if isinstance(n,ast.FunctionDef) and n.name=='_retention_prune_worker')
    namespace={'time':sync.time,'os':os,'log':logging.getLogger(__name__),'_retention_stop':Stop()}
    exec(compile(ast.Module(body=[worker],type_ignores=[]),sync.__file__,'exec'),namespace)
    namespace['_retention_prune_worker']()
    assert events==[('quality.maintenance',{'store':store})]
