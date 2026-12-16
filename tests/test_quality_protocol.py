"""Encrypted read boundaries; fixtures contain no real account/content.

AC-PHX-QPROTO-201.1: Purpose-separated, strict encrypted selectors.
AC-PHX-QPROTO-201.2: Process-local authority cannot come from JSON.
AC-PHX-QPROTO-201.3: Authority expiry and no command permission.
AC-PHX-QPROTO-201.4: Scope/key/fingerprint and freshness leases.
AC-PHX-QPROTO-201.6: Strict request bounds.
AC-PHX-QPROTO-201.8: Stable conservative managed-copy fences.
"""
import copy
import hashlib
import json

import pytest
from clawmetry import quality_protocol as qp

class FixtureStore:
    pass

KEY='private-fixture-key'
NODE='cloud-node'
SCOPE={'owner_id':'installation-owner','node_id':'installation-node','generation':'generation1'}

@pytest.fixture(scope='session',autouse=True)
def server():yield None

@pytest.fixture
def context(monkeypatch):
    monkeypatch.setattr(qp.time,'time',lambda:1000)
    import clawmetry.quality_auth as auth
    monkeypatch.setattr(auth,'current_scope',lambda store=None:dict(SCOPE))
    return FixtureStore(),dict(node_id=NODE,api_key='cm_fixture_node_only',encryption_key=KEY)

def args(**extra):
    return dict(SCOPE,app_id='app:standalone',operation='datasets.get',id='dataset1',version=1,**extra)

def admit(config,envelope,**extra):
    return dict(protocol=qp.PROTOCOL,permission='read:content',node_id=NODE,
        owner_hash=hashlib.sha256(config['api_key'].encode()).hexdigest(),
        fingerprint=envelope['fingerprint'],query_id='q_fixture',expires_at=1075,**extra)

def mint(context,request=None):
    store,config=context
    env=qp.seal_request(request or args(),KEY,NODE)
    opened,authority=qp._mint_authenticated_read(store,config,env,admit(config,env),query_id='q_fixture')
    assert opened==qp.validate_args(request or args())
    return env,authority

def test_sealed_roundtrip_is_private_and_deterministic_identity():
    a=qp.seal_request(args(),KEY,NODE)
    b=qp.seal_request(args(),KEY,NODE)
    assert a['blob']!=b['blob'] and a['fingerprint']==b['fingerprint']
    assert 'dataset1' not in json.dumps(a)
    assert qp.open_request(a,KEY,NODE)==qp.validate_args(args())
    assert qp.key_epoch(KEY,NODE)!=qp.key_epoch(KEY,'other-node')
    assert qp.result_key(KEY,NODE)!=KEY

@pytest.mark.parametrize('bad',[{'operation':'datasets.create'},{'authorized':True},{'limit':True},{'limit':0},{'limit':101},{'version':True},{'version':0},{'version':1.5},{'app_id':''},{'cursor':'x'*4097}])
def test_invalid_args_fail_closed(bad):
    request=args();request.update(bad)
    with pytest.raises(ValueError):qp.seal_request(request,KEY,NODE)

@pytest.mark.parametrize('target',['key','node','fingerprint','blob','protocol'])
def test_ciphertext_and_binding_tamper(target):
    env=qp.seal_request(args(),KEY,NODE)
    key,node=KEY,NODE
    if target=='key':key+='other'
    elif target=='node':node+='other'
    elif target=='fingerprint':env['fingerprint']='f'*64
    elif target=='blob':env['blob']=('A' if env['blob'][0]!='A' else 'B')+env['blob'][1:]
    else:env['protocol']='application-history/1'
    with pytest.raises(ValueError):qp.open_request(env,key,node)

def test_authority_constructor_cannot_accept_serialized_proof(context):
    with pytest.raises(TypeError):qp.ReadAuthority(**SCOPE)
    env,authority=mint(context)
    assert authority.verify(context[0])==SCOPE
    with pytest.raises(TypeError):json.dumps(authority)
    assert not hasattr(qp.ReadAuthority,'from_dict')

@pytest.mark.parametrize('bad',[{'permission':'write:quality'},{'node_id':'other'},{'owner_hash':'other'},{'expires_at':999},{'expires_at':1200},{'fingerprint':'f'*64},{'query_id':'q_other'},{'authorized':True}])
def test_server_admission_must_bind_config_and_request(context,bad):
    store,config=context;env=qp.seal_request(args(),KEY,NODE);admission=admit(config,env);admission.update(bad)
    with pytest.raises(ValueError):qp._mint_authenticated_read(store,config,env,admission,query_id='q_fixture')

def test_authority_rechecks_current_scope_expiry_and_config(context,monkeypatch):
    _,authority=mint(context)
    import clawmetry.quality_auth as auth
    monkeypatch.setattr(auth,'current_scope',lambda store=None:dict(SCOPE,generation='new'))
    with pytest.raises(ValueError):authority.verify(context[0])
    monkeypatch.setattr(auth,'current_scope',lambda store=None:dict(SCOPE))
    context[1]['encryption_key']='rotated'
    with pytest.raises(ValueError):authority.verify(context[0])
    context[1]['encryption_key']=KEY
    monkeypatch.setattr(qp.time,'time',lambda:1076)
    with pytest.raises(ValueError):authority.verify(context[0])

def test_result_lease_is_bounded_by_content_and_authority(context,monkeypatch):
    env,authority=mint(context)
    data={'status':200,'data':{'protocol':qp.PROTOCOL,'items':[{'id':'one'}],
        'expiry_verified':True,'earliest_source_expiry':1004,'valid_until':1015}}
    result=qp.result_envelope(data,env['fingerprint'],NODE,authority,KEY)
    assert result['quality_binding']['valid_until']==1004
    assert qp.validate_result(result,env['fingerprint'],NODE,KEY,SCOPE)['data']['items']==[{'id':'one'}]
    monkeypatch.setattr(qp.time,'time',lambda:1005)
    with pytest.raises(ValueError):qp.validate_result(result,env['fingerprint'],NODE,KEY,SCOPE)

@pytest.mark.parametrize('change',['missing-expiry','unverified-expiry','nonfinite','past','wrong-epoch','wrong-generation'])
def test_result_cannot_extend_or_cross_content_lease(context,change):
    env,authority=mint(context)
    data={'status':200,'data':{'protocol':qp.PROTOCOL,'items':[],
        'expiry_verified':True,'earliest_source_expiry':0,'valid_until':1015}}
    if change=='missing-expiry':data['data'].pop('earliest_source_expiry')
    if change=='unverified-expiry':data['data']['expiry_verified']=False
    if change=='nonfinite':data['data']['valid_until']=float('nan')
    if change=='past':data['data']['earliest_source_expiry']=999
    if change.startswith('wrong-'):
        result=qp.result_envelope(data,env['fingerprint'],NODE,authority,KEY)
        if change=='wrong-epoch':result['quality_binding']['key_epoch']='f'*64
        else:result['quality_binding']['scope']['generation']='new'
        with pytest.raises(ValueError):qp.validate_result(result,env['fingerprint'],NODE,KEY,SCOPE)
    else:
        with pytest.raises(ValueError):qp.result_envelope(data,env['fingerprint'],NODE,authority,KEY)

def test_unknown_managed_replicas_fence_once_then_expire(context,monkeypatch):
    store,_=context
    assert qp.managed_read_deadline(store,SCOPE)==1095
    monkeypatch.setattr(qp.time,'time',lambda:1010)
    assert qp.managed_read_deadline(store,SCOPE)==1095
    assert qp.invalidate_managed_reads(store,SCOPE)==1105
    monkeypatch.setattr(qp.time,'time',lambda:1106)
    assert qp.managed_read_deadline(store,SCOPE)==1105


def test_current_dataset_head_discovery_is_distinct_from_explicit_version_reads():
    current=args();current.pop('version')
    assert 'version' not in qp.open_request(qp.seal_request(current,KEY,NODE),KEY,NODE)
    for operation in ['examples.list','export.page']:
        with pytest.raises(ValueError):qp.seal_request(dict(current,operation=operation),KEY,NODE)


def test_unknown_expiry_is_not_verified_no_expiry(context):
    env,authority=mint(context)
    response={'status':200,'data':{'expiry_verified':True,'earliest_source_expiry':None,'valid_until':1015}}
    with pytest.raises(ValueError):qp.result_envelope(response,env['fingerprint'],NODE,authority,KEY)


def test_read_errors_are_bounded_content_free_authenticated_results(context):
    env,authority=mint(context)
    response={'status':503,'data':{'message':'private provider payload','secret_prompt':'secret body','sql':'SELECT private'}}
    result=qp.result_envelope(response,env['fingerprint'],NODE,authority,KEY)
    text=json.dumps(result)
    assert 'private provider payload' not in text and 'secret body' not in text and 'SELECT private' not in text
    assert result['data']['status']==503
    assert result['data']['data']['message']
    assert result['quality_binding']['valid_until']==1015
