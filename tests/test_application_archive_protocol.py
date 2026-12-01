"""Python publisher/browser Web Crypto interoperability and bounded decoding."""
import base64
import gzip
import hashlib
import json
from pathlib import Path
import subprocess
import uuid

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import pytest

from clawmetry.application_archive_protocol import ArchiveCipher,key_version,MAX_JSON_BYTES,MAGIC

NODE='test-node'
SCOPE=str(uuid.uuid4())
EPOCH=str(uuid.uuid4())
SCRIPT=Path(__file__).parents[1]/'clawmetry/static/js/application-archive-protocol.js'


@pytest.fixture(scope='session',autouse=True)
def server():
    yield None


def cipher(secret='archive-test-secret'):
    binding={'scope_id':SCOPE,'epoch':EPOCH,'key_version':key_version(secret,NODE)}
    return ArchiveCipher(secret,NODE,binding),binding


def browser(secret,binding,obj,*,kind='trace',node=NODE,now=100,parts=None,swap=None):
    harness=r'''
      const fs=require('node:fs');
      global.window=global;global.crypto=require('node:crypto').webcrypto;
      require(require('node:path').join(require('node:path').dirname(process.argv[1]),'node-key.js'));
      eval(fs.readFileSync(process.argv[1],'utf8'));
      (async()=>{
        const v=JSON.parse(fs.readFileSync(0,'utf8'));
        try {
          const c=await CMApplicationArchiveProtocol.create(v.secret,v.node,v.binding);
          const input=new Uint8Array(Buffer.from(v.blob,'base64'));
          const pending=c.open(v.kind,v.object_id,input,v.now);
          if (v.swap) queueMicrotask(()=>input.set(Buffer.from(v.swap,'base64')));
          const data=await pending;
          const index=await c.indexKey(v.parts || ['application','聊天']);
          console.log(JSON.stringify({ok:true,data,index}));
        } catch(error) {console.log(JSON.stringify({ok:false,message:error.message}));}
      })().catch(error=>{console.error(error);process.exit(1);});
    '''
    value={'secret':secret,'node':node,'binding':binding,'kind':kind,'now':now,
           'object_id':obj['object_id'],'blob':base64.b64encode(obj['ciphertext']).decode(),
           'parts':parts,'swap':base64.b64encode(swap).decode() if swap else None}
    result=subprocess.run(['node','-e',harness,str(SCRIPT)],input=json.dumps(value),capture_output=True,text=True,check=True,timeout=10)
    return json.loads(result.stdout)


@pytest.mark.parametrize('secret',['archive-test-secret','clé 🔑','🤖'*3000,base64.urlsafe_b64encode(bytes(range(16))).decode(),
                                    base64.urlsafe_b64encode(bytes(range(24))).decode(),base64.urlsafe_b64encode(bytes(range(32))).decode()])
def test_actual_python_ciphertext_opens_with_browser_crypto(secret):
    c,binding=cipher(secret)
    obj=c.seal('trace',{'trace_id':'actual-id','title':'助手 🤖','tokens':None},expires_at=1000,nonce=b'0123456789ab')
    assert c.open('trace',obj['object_id'],obj['ciphertext'],now=100)['data']['tokens'] is None
    result=browser(secret,binding,obj)
    assert result['ok'] is True
    assert result['data']['data']=={'trace_id':'actual-id','title':'助手 🤖','tokens':None}
    assert result['index']==c.index_key('application','聊天')
    assert b'actual-id' not in obj['ciphertext']


def test_reencrypting_changes_cipher_identity_but_retry_reuses_prepared_bytes():
    c,_=cipher()
    first=c.seal('trace',{'trace_id':'id'},expires_at=None)
    second=c.seal('trace',{'trace_id':'id'},expires_at=None)
    assert first['ciphertext']!=second['ciphertext'] and first['object_id']!=second['object_id']
    assert hashlib.sha256(first['ciphertext']).hexdigest()==first['object_id']


@pytest.mark.parametrize('failure',['hash','ciphertext','kind','epoch','scope','node','key','expiry','magic'])
def test_wrong_scope_tampering_and_expiry_fail_in_both_readers(failure):
    c,binding=cipher()
    obj=c.seal('trace',{'trace_id':'id'},expires_at=1000)
    secret,node,kind='archive-test-secret',NODE,'trace'
    now=100
    if failure=='hash': obj['object_id']='a'*64
    elif failure=='ciphertext':
        obj['ciphertext']=obj['ciphertext'][:-1]+bytes([obj['ciphertext'][-1]^1])
        obj['object_id']=hashlib.sha256(obj['ciphertext']).hexdigest()
    elif failure=='magic':
        obj['ciphertext']=b'WRONG'+obj['ciphertext'][5:]
        obj['object_id']=hashlib.sha256(obj['ciphertext']).hexdigest()
    elif failure=='kind':kind='catalog'
    elif failure in ('epoch','scope'):
        binding={**binding,('scope_id' if failure=='scope' else 'epoch'):str(uuid.uuid4())}
        c=ArchiveCipher(secret,node,binding)
    elif failure=='node':
        node='other-node';binding={**binding,'key_version':key_version(secret,node)}
        c=ArchiveCipher(secret,node,binding)
    elif failure=='key':
        secret='other-secret';binding={**binding,'key_version':key_version(secret,node)}
        c=ArchiveCipher(secret,node,binding)
    else:now=1000
    with pytest.raises(ValueError):c.open(kind,obj['object_id'],obj['ciphertext'],now=now)
    assert browser(secret,binding,obj,kind=kind,node=node,now=now)['ok'] is False


def forged_compressed(c,compressed):
    nonce=b'0123456789ab'
    blob=MAGIC+nonce+AESGCM(c._content).encrypt(nonce,compressed,c._aad('trace'))
    return {'object_id':hashlib.sha256(blob).hexdigest(),'ciphertext':blob}


def test_authenticated_compression_bomb_is_bounded_before_json_parsing():
    c,binding=cipher()
    obj=forged_compressed(c,gzip.compress(b'x'*(MAX_JSON_BYTES+1),mtime=0))
    with pytest.raises(ValueError):c.open('trace',obj['object_id'],obj['ciphertext'],now=100)
    assert browser('archive-test-secret',binding,obj)['ok'] is False


def test_concatenated_gzip_members_and_non_json_constants_are_rejected():
    c,binding=cipher()
    envelope={'protocol':'application-archive/1','node_id':NODE,'scope_id':SCOPE,'epoch':EPOCH,
              'key_version':binding['key_version'],'kind':'trace','expires_at':None,'data':{'id':'one'}}
    raw=json.dumps(envelope).encode()
    for compressed in (gzip.compress(raw)+gzip.compress(b''),gzip.compress(b'')+gzip.compress(raw),
                       gzip.compress(raw.replace(b'"one"',b'NaN'))):
        obj=forged_compressed(c,compressed)
        with pytest.raises(ValueError):c.open('trace',obj['object_id'],obj['ciphertext'],now=100)
        assert browser('archive-test-secret',binding,obj)['ok'] is False


def test_oversized_source_document_is_rejected_before_ciphertext_exists():
    c,_=cipher()
    with pytest.raises(ValueError,match='uncompressed'):
        c.seal('trace',{'body':'x'*MAX_JSON_BYTES},expires_at=None)


@pytest.mark.parametrize('secret',[
    '!'+base64.urlsafe_b64encode(bytes(range(16))).decode(),
    '=='+base64.urlsafe_b64encode(bytes(range(24))).decode()+'trailing',
    base64.urlsafe_b64encode(bytes(range(32))).decode()+'ignored',
    base64.urlsafe_b64encode(bytes(range(16))).decode().replace('AA','A=!=A',1),
])
def test_existing_permissive_node_keys_remain_readable(secret):
    c,binding=cipher(secret)
    obj=c.seal('trace',{'id':'legacy'},expires_at=None)
    assert browser(secret,binding,obj)['ok'] is True


@pytest.mark.parametrize('part',['🤖'*600,'🤖'*1024,'é'*1024,'🤖'*1025])
def test_index_part_limits_match_unicode_codepoints(part):
    c,binding=cipher()
    obj=c.seal('trace',{'id':'one'},expires_at=None)
    result=browser('archive-test-secret',binding,obj,parts=['application',part])
    if len(part)>1024:
        with pytest.raises(ValueError):c.index_key('application',part)
        assert result['ok'] is False
    else:
        assert result['ok'] is True
        assert result['index']==c.index_key('application',part)


def test_browser_snapshots_ciphertext_before_any_async_operation():
    c,binding=cipher()
    envelope={'protocol':'application-archive/1','node_id':NODE,'scope_id':SCOPE,'epoch':EPOCH,
              'key_version':binding['key_version'],'kind':'trace','expires_at':None,'data':{'id':'first'}}
    raw=json.dumps(envelope).encode()
    # Stored gzip blocks guarantee equal length independently of random UUIDs.
    first=forged_compressed(c,gzip.compress(raw,compresslevel=0,mtime=0))
    other=forged_compressed(c,gzip.compress(raw.replace(b'first',b'other'),compresslevel=0,mtime=0))
    assert len(first['ciphertext'])==len(other['ciphertext'])
    result=browser('archive-test-secret',binding,first,swap=other['ciphertext'])
    assert result['ok'] is True
    assert result['data']['data']=={'id':'first'}
