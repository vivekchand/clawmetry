"""Real Node WebCrypto interoperability for shipped browser quality reads.

AC-PHX-FD-101.9: Browser crypto binds node, key, selectors, scope and leases.
AC-PHX-QPROTO-201.5: Purpose-separated request encryption crosses languages.
AC-PHX-QPROTO-201.4: Browser result binding and expiry are independently checked.
AC-PHX-QPROTO-201.6: Strict selectors and decompression limits fail closed.
"""
import base64
import copy
import gzip
import hashlib
import json
from pathlib import Path
import shutil
import subprocess

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from clawmetry import quality_protocol as qp

ROOT=Path(__file__).resolve().parents[1]
NODE=shutil.which("node")
NOW=1000
KEY="fixture-browser-node-key"
MACHINE="cloud-machine-fixture"
SCOPE={"owner_id":"owner-fixture","node_id":"installation-fixture","generation":"generation-fixture"}
SCRIPT=r"""
const fs=require('node:fs'),vm=require('node:vm');
const {webcrypto}=require('node:crypto');
Object.defineProperty(globalThis,'crypto',{value:webcrypto,configurable:true});
const input=JSON.parse(fs.readFileSync(0,'utf8'));
Date.now=()=>input.now*1000;
vm.runInThisContext(fs.readFileSync(process.argv[1]+'/clawmetry/static/js/node-key.js','utf8'));
vm.runInThisContext(fs.readFileSync(process.argv[1]+'/clawmetry/static/js/quality-protocol.js','utf8'));
(async()=>{
  try {
    let result;
    if(input.operation==='seal')result=await CMQualityProtocol.seal(input.args,input.key,input.node,new Uint8Array(input.nonce));
    else if(input.operation==='open')result=await CMQualityProtocol.openResult(new Uint8Array(Buffer.from(input.blob,'base64')),input.key,input.node,input.fingerprint,input.scope);
    else if(input.operation==='validate')result=await CMQualityProtocol.validateResult(input.envelope,input.key,input.node,input.fingerprint,input.scope);
    else if(input.operation==='normalize')result=CMQualityProtocol.normalizeArgs(input.args);
    else throw Error('Unsupported test operation');
    process.stdout.write(JSON.stringify({ok:true,result}));
  } catch(error) {process.stdout.write(JSON.stringify({ok:false,error:String(error.message)}));}
})().catch(error=>{process.stderr.write(String(error));process.exitCode=1;});
"""


@pytest.fixture(scope="session",autouse=True)
def server():yield None


@pytest.fixture(scope="module",autouse=True)
def node_ready():
    if not NODE:pytest.skip("Node is absent; the browser protocol CI job requires it.")
    major=int(subprocess.check_output([NODE,"--version"],text=True).lstrip("v").split(".")[0])
    assert major>=22,"Browser crypto contract gate requires Node WebCrypto and DecompressionStream."


def js(operation,**values):
    request=dict(operation=operation,now=NOW,key=KEY,node=MACHINE,scope=SCOPE)
    request.update(values)
    process=subprocess.run([NODE,"-e",SCRIPT,str(ROOT)],input=json.dumps(request),text=True,capture_output=True,timeout=15,check=True)
    assert not process.stderr,process.stderr
    return json.loads(process.stdout)


def selectors(**updates):
    result=dict(SCOPE,app_id="support:应用🌱",operation="datasets.get",id="dataset-fixture",version=1)
    result.update(updates)
    return result


class FixtureStore:pass


@pytest.fixture
def envelope(monkeypatch):
    monkeypatch.setattr(qp.time,"time",lambda:NOW)
    from clawmetry import quality_auth
    monkeypatch.setattr(quality_auth,"current_scope",lambda store=None:dict(SCOPE))
    store=FixtureStore()
    config=dict(node_id=MACHINE,api_key="fixture-ingest-key",encryption_key=KEY)
    request=qp.seal_request(selectors(),KEY,MACHINE)
    admission=dict(protocol=qp.PROTOCOL,permission="read:content",node_id=MACHINE,
        owner_hash=hashlib.sha256(config["api_key"].encode()).hexdigest(),fingerprint=request["fingerprint"],query_id="fixture-query",expires_at=NOW+75)
    _,authority=qp._mint_authenticated_read(store,config,request,admission,query_id="fixture-query")
    response=dict(status=200,data=dict(protocol=qp.PROTOCOL,items=[{"id":"example-fixture","input":"真实回答 🌱"}],expiry_verified=True,earliest_source_expiry=NOW+4,valid_until=NOW+15))
    return qp.result_envelope(response,request["fingerprint"],MACHINE,authority,KEY),request["fingerprint"]


def encrypted(value,*,key=KEY,node=MACHINE,compressed=False,plain=None):
    raw=plain if plain is not None else json.dumps(value,ensure_ascii=False,separators=(",",":"),allow_nan=False).encode()
    if compressed:raw=gzip.compress(raw)
    nonce=bytes(range(12))
    transport=base64.urlsafe_b64decode(qp.result_key(key,node))
    return base64.b64encode(nonce+AESGCM(transport).encrypt(nonce,raw,None)).decode()


@pytest.mark.parametrize("key",[KEY,"éclair🔐",base64.urlsafe_b64encode(bytes(range(16))).decode().rstrip("="),base64.urlsafe_b64encode(bytes(range(32))).decode()+"==legacy", "a"*43+"==ignored"])
def test_node_seal_python_open_and_deterministic_ciphertext(key):
    args=selectors();nonce=list(range(12))
    result=js("seal",args=args,nonce=nonce,key=key)
    assert result["ok"],result
    assert result["result"]==qp.seal_request(args,key,MACHINE,bytes(nonce))
    assert qp.open_request(result["result"],key,MACHINE)==qp.validate_args(args)


@pytest.mark.parametrize("compressed",[False,True])
def test_python_result_opens_in_node_with_same_binding(envelope,compressed):
    value,fingerprint=envelope
    opened=js("open",blob=encrypted(value,compressed=compressed),fingerprint=fingerprint)
    assert opened["ok"],opened
    assert opened["result"]["response"]==value["data"]
    assert opened["result"]["binding"]==value["quality_binding"]
    assert opened["result"]["binding"]["valid_until"]==NOW+4


@pytest.mark.parametrize("changed",["node","key","fingerprint","scope","key_epoch","scope_epoch","generation","protocol"])
def test_result_cannot_cross_node_key_scope_or_fingerprint(envelope,changed):
    value,fingerprint=envelope
    options={"fingerprint":fingerprint};value=copy.deepcopy(value)
    if changed=="node":options["node"]="another-machine"
    elif changed=="key":options["key"]="rotated-browser-key"
    elif changed=="fingerprint":options["fingerprint"]="0"*64
    elif changed=="scope":options["scope"]=dict(SCOPE,owner_id="another-owner")
    elif changed=="generation":value["quality_binding"]["scope"]["generation"]="changed-generation"
    elif changed=="protocol":value["quality_binding"]["protocol"]="application-history/1"
    else:value["quality_binding"][changed]="0"*64
    assert not js("open",blob=encrypted(value),**options)["ok"]


@pytest.mark.parametrize("binding",[{"valid_until":NOW},{"issued_at":NOW+6},{"valid_until":NOW+16},{"issued_at":NOW-16,"valid_until":NOW-1}])
def test_expired_future_or_extended_lease_is_refused(envelope,binding):
    value,fingerprint=envelope;value=copy.deepcopy(value)
    value["quality_binding"].update(binding)
    assert not js("open",blob=encrypted(value),fingerprint=fingerprint)["ok"]


def test_tampered_ciphertext_invalid_utf8_and_gzip_bomb_are_bounded(envelope):
    value,fingerprint=envelope
    raw=bytearray(base64.b64decode(encrypted(value)));raw[-1]^=1
    assert not js("open",blob=base64.b64encode(raw).decode(),fingerprint=fingerprint)["ok"]
    assert not js("open",blob=encrypted(None,plain=b'\xff'),fingerprint=fingerprint)["ok"]
    bomb=encrypted(None,plain=b"x"*(qp.MAX_RESULT_BYTES+1),compressed=True)
    assert len(bomb)<4096
    refused=js("open",blob=bomb,fingerprint=fingerprint)
    assert not refused["ok"] and "limit" in refused["error"]
    assert not js("open",blob=base64.b64encode(bytes(qp.MAX_RESULT_BYTES+129)).decode(),fingerprint=fingerprint)["ok"]


def test_default_head_dataset_get_and_explicit_version_examples_export_agree():
    head=selectors();head.pop("version")
    normalized=js("normalize",args=head)
    assert normalized["ok"],normalized
    assert normalized["result"]==qp.validate_args(head)
    for operation in ("examples.list","export.page"):
        missing=dict(head,operation=operation)
        assert not js("normalize",args=missing)["ok"]
        with pytest.raises(ValueError):qp.validate_args(missing)
        explicit=dict(missing,version=2)
        assert js("normalize",args=explicit)["result"]==qp.validate_args(explicit)


@pytest.mark.parametrize("bad",[{"operation":"datasets.create"},{"authorized":True},{"limit":True},{"limit":101},{"version":0},{"version":1.5},{"cursor":"x"*4097},{"format":"csv"}])
def test_strict_browser_and_python_selectors_reject_same_invalid_inputs(bad):
    args=selectors(**bad)
    assert not js("normalize",args=args)["ok"]
    with pytest.raises(ValueError):qp.validate_args(args)


def test_lease_is_sampled_after_asynchronous_key_derivation(envelope):
    value,fingerprint=envelope
    script=SCRIPT.replace('(async()=>{', '''(async()=>{
      const normalize=CMNodeKey.normalize;
      CMNodeKey.normalize=async function(value){const raw=await normalize(value);input.now+=10;return raw;};
    ''')
    request=dict(operation='validate',now=NOW,key=KEY,node=MACHINE,scope=SCOPE,
                 envelope=value,fingerprint=fingerprint)
    process=subprocess.run([NODE,'-e',script,str(ROOT)],input=json.dumps(request),text=True,
                           capture_output=True,timeout=15,check=True)
    result=json.loads(process.stdout)
    assert result['ok'] is False
    assert 'expired' in result['error'].lower()
