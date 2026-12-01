"""Per-send egress checks, opaque bytes, bounded responses and redirect refusal."""
import io
import json
from http.server import BaseHTTPRequestHandler,HTTPServer
import threading
import uuid

import pytest
from clawmetry.application_archive_transport import ArchiveClient,ArchiveTransportError
from clawmetry.application_archive_protocol import key_version


@pytest.fixture(scope='session',autouse=True)
def server():
    yield None


@pytest.fixture
def transport(monkeypatch):
    from clawmetry import config,sync,endpoints
    monkeypatch.setattr(config,'cloud_egress_enabled',lambda value:bool(value.get('api_key')))
    monkeypatch.setattr(sync,'content_egress_permitted',lambda key,path:bool(key))
    monkeypatch.delenv('CLAWMETRY_OFFLINE',raising=False)
    current={'node_id':'test-node','api_key':'cm_test','encryption_key':'test-secret','endpoint':'https://archive.test'}
    monkeypatch.delenv('CLAWMETRY_ENDPOINT',raising=False)
    monkeypatch.delenv('CLAWMETRY_INGEST_URL',raising=False)
    monkeypatch.setattr(endpoints,'_config_endpoint',lambda:current['endpoint'])
    binding={'scope_id':str(uuid.uuid4()),'epoch':str(uuid.uuid4()),'node_id':'test-node',
             'key_version':key_version('test-secret','test-node'),'endpoint':'https://archive.test'}
    class Opener:
        calls=[]
        data=b'{}'
        def open(self,request,timeout):
            self.calls.append(request)
            return io.BytesIO(self.data)
    opener=Opener();opener.calls=[]
    return ArchiveClient(lambda:dict(current),binding['endpoint'],binding=binding,opener=opener),current,opener


def test_egress_source_and_key_are_revalidated_before_every_send(transport,monkeypatch):
    client,current,opener=transport
    assert client.scope()=={}
    for key,value in [('api_key',''),('encryption_key',''),('node_id','different'),('encryption_key','different')]:
        original=current[key];current[key]=value
        with pytest.raises(ArchiveTransportError):client.scope()
        current[key]=original
    for offline in ('1',' true ','YES','on'):
        monkeypatch.setenv('CLAWMETRY_OFFLINE',offline)
        with pytest.raises(ArchiveTransportError):client.scope()
    assert len(opener.calls)==1


def test_ciphertext_and_original_expiry_are_the_only_uploaded_body(transport):
    import hashlib
    client,current,opener=transport
    blob=b'opaque encrypted page'*4
    obj={'ciphertext':blob,'object_id':hashlib.sha256(blob).hexdigest(),'expires_at':1234567890}
    client.upload(obj)
    request=opener.calls[0]
    assert request.data==blob
    assert request.get_header('X-archive-expires-at')=='1234567890'
    assert request.get_header('Authorization')=='Bearer cm_test'
    assert current['encryption_key'].encode() not in request.data
    opener.data=b'x'*65537
    with pytest.raises(ArchiveTransportError):client.scope()


def test_consent_is_never_refreshed_implicitly_after_a_conflict(transport):
    import urllib.error
    client,current,opener=transport
    def conflict(request,timeout):
        opener.calls.append(request)
        raise urllib.error.HTTPError(request.full_url,409,'conflict',{},io.BytesIO(b'private diagnostic'))
    opener.open=conflict
    with pytest.raises(ArchiveTransportError) as error:
        client.enable('test-node',client.binding['key_version'],consent_version=str(uuid.uuid4()),restart=True)
    assert error.value.status==409 and len(opener.calls)==1
    assert 'diagnostic' not in str(error.value)
    assert opener.calls[0].full_url.endswith('/enable')


def test_redirect_cannot_forward_an_archive_credential(transport):
    client,current,_=transport
    reached=[]
    class Destination(BaseHTTPRequestHandler):
        def do_GET(self):
            reached.append(True);self.send_response(200);self.end_headers();self.wfile.write(b'{}')
        def log_message(self,*args):pass
    destination=HTTPServer(('127.0.0.1',0),Destination)
    class Redirect(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302);self.send_header('Location',f'http://127.0.0.1:{destination.server_port}/target');self.end_headers()
        def log_message(self,*args):pass
    redirect=HTTPServer(('127.0.0.1',0),Redirect)
    threads=[threading.Thread(target=instance.serve_forever,daemon=True) for instance in (destination,redirect)]
    for thread in threads:thread.start()
    try:
        current['endpoint']=f'http://127.0.0.1:{redirect.server_port}'
        direct=ArchiveClient(lambda:dict(current),current['endpoint'])
        with pytest.raises(ArchiveTransportError) as error:direct.consent()
        assert error.value.status==302 and not reached
    finally:
        for instance in (destination,redirect):instance.shutdown();instance.server_close()
        for thread in threads:thread.join(timeout=2)


def test_live_destination_change_never_sends_to_the_previously_enabled_host(transport):
    client,current,opener=transport
    current['endpoint']='https://new-private-destination.test'
    with pytest.raises(ArchiveTransportError):client.scope()
    assert not opener.calls


@pytest.mark.parametrize('bad',['../../../../../unrelated-resource','A'*64,'a'*63,'a'*64+'?token=other'])
def test_opaque_object_id_is_validated_before_request_construction(transport,bad):
    client,current,opener=transport
    with pytest.raises(ValueError):client.retire(bad,'0')
    with pytest.raises(ValueError):client.publish(bad,'0')
    assert not opener.calls


@pytest.mark.parametrize('bad',['-1','01','1e3','1'*19,1,None])
def test_publication_revision_is_a_bounded_canonical_string(transport,bad):
    client,current,opener=transport
    with pytest.raises(ValueError):client.publish('a'*64,bad)
    assert not opener.calls


def test_only_bounded_known_retention_conflict_metadata_is_exposed(transport):
    import urllib.error
    client,current,opener=transport
    def conflict(request,timeout):
        body=json.dumps({'reason':'retention_reprepare','current_retention_days':7,'message':'untrusted upstream text'}).encode()
        raise urllib.error.HTTPError(request.full_url,409,'conflict',{},io.BytesIO(body))
    opener.open=conflict
    with pytest.raises(ArchiveTransportError) as error:client.scope()
    assert error.value.reason=='retention_reprepare' and error.value.retention_days==7
    assert 'upstream' not in str(error.value)


def test_only_known_capacity_reason_crosses_the_transport_boundary(transport):
    import urllib.error
    client,current,opener=transport
    for payload,expected in [(b'{"reason":"archive_capacity","message":"arbitrary sensitive provider text"}','archive_capacity'),
                             (b'{"reason":"anything_else","message":"arbitrary sensitive provider text"}',None)]:
        def limited(request,timeout):
            raise urllib.error.HTTPError(request.full_url,429,'limited',{},io.BytesIO(payload))
        opener.open=limited
        with pytest.raises(ArchiveTransportError) as error:client.scope()
        assert error.value.reason==expected and error.value.status==429
        assert 'sensitive' not in str(error.value)



@pytest.mark.parametrize('status,payload',[
    (429,b'{"reason":"retention_reprepare","current_retention_days":7}'),
    (409,b'{"reason":"archive_capacity"}'),
])
def test_known_reasons_do_not_cross_their_http_status_binding(transport,status,payload):
    import urllib.error
    client,current,opener=transport
    def wrong_status(request,timeout):
        raise urllib.error.HTTPError(request.full_url,status,'wrong reason status',{},io.BytesIO(payload))
    opener.open=wrong_status
    with pytest.raises(ArchiveTransportError) as error:client.scope()
    assert error.value.reason is None and error.value.retention_days is None
