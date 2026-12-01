"""Execute encrypted archive compression boundaries in actual Chromium.

Node 20 does not implement WHATWG single-member gzip semantics (nodejs/node#58247).
This guard uses the browser itself as an independent interoperability check.
Only isolated, explicit fixture keys/data are involved; no application files.
"""
import base64
import gzip
import json

import pytest
from tests.test_application_archive_protocol import cipher,forged_compressed,NODE,SCRIPT


@pytest.fixture(scope='session',autouse=True)
def server():
    yield None


def test_actual_chromium_rejects_noncanonical_archive_compression(_shared_chromium):
    c,binding=cipher()
    document={'protocol':'application-archive/1','node_id':NODE,
        'scope_id':binding['scope_id'],'epoch':binding['epoch'],
        'key_version':binding['key_version'],'kind':'trace','expires_at':None,'data':{'id':'one'}}
    raw=json.dumps(document).encode()
    compressed=gzip.compress(raw,mtime=0)
    cases=[(compressed,True),(compressed+gzip.compress(b''),False),
        (gzip.compress(b'')+compressed,False),
        (compressed+b'\0',False),(compressed+compressed,False),
        (gzip.compress(raw.replace(b'"one"',b'NaN')),False)]
    payload=[]
    for value,expected in cases:
        obj=forged_compressed(c,value)
        payload.append({'id':obj['object_id'],'blob':base64.b64encode(obj['ciphertext']).decode(),'expected':expected})
    context=_shared_chromium.new_context()
    page=context.new_page()
    try:
        context.route('http://127.0.0.1/archive-protocol-check',lambda route:route.fulfill(
            status=200,content_type='text/html',body='<!doctype html><title>Isolated archive decoder check</title>'))
        page.goto('http://127.0.0.1/archive-protocol-check')
        for path in (SCRIPT.with_name('node-key.js'),SCRIPT):
            page.add_script_tag(content=path.read_text())
        results=page.evaluate("""async ({binding,node,cases})=>{
            const reader=await CMApplicationArchiveProtocol.create('archive-test-secret',node,binding);
            const results=[];
            for(const item of cases){
                try{
                    const data=await reader.open('trace',item.id,Uint8Array.from(atob(item.blob),c=>c.charCodeAt(0)),100);
                    results.push({ok:true,id:data.data.id});
                }catch(_){results.push({ok:false});}
            }
            return results;
        }""",{'binding':binding,'node':NODE,'cases':payload})
        assert [row['ok'] for row in results]==[row['expected'] for row in payload]
        assert results[0]['id']=='one'
    finally:
        context.close()
