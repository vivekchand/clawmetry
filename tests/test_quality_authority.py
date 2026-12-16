"""Verified OS-owner bootstrap, session and non-generic mutation boundaries.

AC-PHX-FD-101.1: OS-owner sessions and entitlement are independent prerequisites.
AC-PHX-FD-101.9: Scope IDs and generic reads cannot become authoring authority.
"""
import json
import http.client
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from flask import Flask

from clawmetry import quality_auth as qa


@pytest.fixture(scope="session",autouse=True)
def server():
    yield None


@pytest.fixture
def authority(tmp_path,monkeypatch):
    from clawmetry import local_store as ls
    path=tmp_path/"quality.duckdb"
    monkeypatch.setenv("CLAWMETRY_LOCAL_STORE_PATH",str(path))
    monkeypatch.setattr(ls,"DB_PATH",path)
    monkeypatch.setattr(ls,"_writer_owner",True)
    monkeypatch.setattr(ls,"_daemon_registered",lambda:False)
    monkeypatch.setattr(qa,"_authority",None)
    store=ls.LocalStore()
    scope=qa.initialize(path)
    nonce=json.loads((qa.authority_directory(path)/"bootstrap.json").read_text())["nonce"]
    yield store,scope,nonce
    store.stop(flush=True)


def context(authority):
    token=qa.exchange_nonce(authority[2],"http://127.0.0.1:8900")
    return dict(session=token["session"],origin="http://127.0.0.1:8900")


def test_nonce_is_one_use_and_caller_cannot_author_actor(authority):
    ctx=context(authority)
    actor=qa.verify_actor_context(ctx,authority[0])
    assert actor["provenance"]=="local OS account"
    assert all(actor[key]==value for key,value in authority[1].items())
    with pytest.raises(qa.AuthorityError):
        qa.exchange_nonce(authority[2],ctx["origin"])
    with pytest.raises(qa.AuthorityError):
        qa.verify_actor_context(dict(ctx,actor="administrator"),authority[0])


def test_absolute_expiry_origin_restart_and_generation(authority,monkeypatch):
    ctx=context(authority)
    with pytest.raises(qa.AuthorityError):
        qa.verify_actor_context(dict(ctx,origin="http://localhost:8900"),authority[0])
    current=time.time()
    monkeypatch.setattr(qa.time,"time",lambda:current+1801)
    with pytest.raises(qa.AuthorityError):
        qa.verify_actor_context(ctx,authority[0])


def test_same_loopback_gateway_key_does_not_replace_cookie(authority):
    app=Flask(__name__)
    with app.test_request_context("/api/quality/feedback",method="POST",headers={"Origin":"http://localhost","Authorization":"Bearer gateway"},environ_base={"REMOTE_ADDR":"127.0.0.1"}):
        from flask import request
        ctx=qa.browser_context(request)
        with pytest.raises(qa.AuthorityError):
            qa.verify_actor_context(ctx,authority[0])
    for headers in ({"Origin":"https://evil.invalid"},{"Origin":"http://localhost","X-Forwarded-For":"127.0.0.1"},{}):
        with app.test_request_context("/api/quality/feedback",method="POST",headers=headers,environ_base={"REMOTE_ADDR":"127.0.0.1"}):
            from flask import request
            with pytest.raises(qa.AuthorityError):qa.browser_context(request)


@pytest.mark.skipif(os.name=="nt",reason="POSIX permission cases; Windows uses native ACL verification")
def test_private_permissions_and_symlinks_fail_closed(authority,tmp_path):
    path=qa.authority_directory()/"identity.json"
    path.chmod(0o644)
    with pytest.raises(qa.AuthorityError):qa.current_scope(authority[0])
    path.chmod(0o600)
    link=tmp_path/"linked"
    link.symlink_to(path)
    with pytest.raises(qa.AuthorityError):qa.verify_private(link)


@pytest.mark.skipif(os.name!="nt",reason="Requires native Windows owner/DACL APIs")
def test_native_windows_acl_rejects_another_reader(authority,tmp_path):
    import subprocess
    path=tmp_path/"private-auth.json"
    qa._write_private(path,{"test":"not a secret"})
    assert qa.verify_private(path).startswith("windows:")
    subprocess.run(["icacls",str(path),"/grant","*S-1-1-0:(R)"],check=True,capture_output=True)
    with pytest.raises(qa.AuthorityError):
        qa.verify_private(path)


def test_read_scope_rejects_other_generation_and_commands(authority):
    from clawmetry.quality_bridge import dispatch
    from routes.local_query import _coerce_args
    scope=qa.current_scope(authority[0])
    with pytest.raises(qa.AuthorityError):qa.verify_read_scope(dict(scope,generation="other"),authority[0])
    with pytest.raises(ValueError):
        _coerce_args("quality_review",dict(scope,app_id="support",operation="datasets.create"))
    assert dispatch(authority[0],"datasets.create",{},read=True,scope=scope)["status"]==400


def test_read_ids_and_lookalike_objects_never_authorize(authority):
    scope=qa.current_scope(authority[0])
    class Lookalike:
        def verify(self,store):return scope
    for candidate in (scope,Lookalike(),None):
        with pytest.raises(qa.AuthorityError):
            qa.verify_read_scope(candidate,authority[0])
    reader=qa.LocalReadAuthority(context(authority),authority[0])
    assert qa.verify_read_scope(reader,authority[0])==scope
    assert authority[0].query_quality_review(**scope,app_id="support")["status"]==403


def test_local_read_authority_rechecks_expiry(authority,monkeypatch):
    reader=qa.LocalReadAuthority(context(authority),authority[0])
    now=time.time()
    monkeypatch.setattr(qa.time,"time",lambda:now+1801)
    with pytest.raises(qa.AuthorityError):
        qa.verify_read_scope(reader,authority[0])


def test_private_route_requires_actual_daemon_token_and_flag(authority,monkeypatch):
    from clawmetry import local_server,local_store
    from clawmetry.quality_bridge import install_daemon_route
    app=Flask(__name__);install_daemon_route(app)
    monkeypatch.setattr(local_server,"_token",None)
    client=app.test_client()
    assert client.post("/__quality__/command",json={"operation":"auth.scope"}).status_code==401
    monkeypatch.setattr(local_server,"_token","private-test-token")
    monkeypatch.setattr(local_store,"_writer_owner",False)
    assert client.post("/__quality__/command",json={"operation":"auth.scope"},headers={"Authorization":"Bearer private-test-token"}).status_code==401


def test_bootstrap_url_uses_fragment_and_rejects_remote(authority):
    url=qa.bootstrap_url(db_path=os.environ["CLAWMETRY_LOCAL_STORE_PATH"])
    assert "?" not in url and "#quality-bootstrap=" in url
    with pytest.raises(qa.AuthorityError):qa.bootstrap_url("https://example.com")


def test_valid_cookie_is_independent_of_gateway_header(authority):
    ctx=context(authority)
    app=Flask(__name__)
    with app.test_request_context("/api/quality/feedback",base_url=ctx["origin"],method="POST",
            headers={"Origin":ctx["origin"],"Authorization":"Bearer gateway", "Cookie":qa.COOKIE+"="+ctx["session"]},
            environ_base={"REMOTE_ADDR":"127.0.0.1"}):
        from flask import request
        assert qa.verify_actor_context(qa.browser_context(request),authority[0])["provenance"]=="local OS account"


@pytest.mark.parametrize("raw",[b'{"id":"a","id":"b"}',b'{"score":NaN}',b'{"score":Infinity}',b'['*22+b'0'+b']'*22])
def test_strict_json_rejects_ambiguous_or_unbounded_values(raw):
    from clawmetry.quality_bridge import request_json
    app=Flask(__name__)
    with app.test_request_context("/",method="POST",data=raw,content_type="application/json"):
        from flask import request
        with pytest.raises(ValueError):request_json(request)


def test_database_identity_and_writer_flag_are_rechecked(authority,monkeypatch):
    from clawmetry import local_store
    ctx=context(authority)
    monkeypatch.setattr(local_store,"_writer_owner",False)
    with pytest.raises(qa.AuthorityError):qa.verify_actor_context(ctx,authority[0])


def test_rotating_bootstrap_does_not_invalidate_existing_actor(authority):
    ctx=context(authority)
    qa.rotate_nonce()
    fresh=json.loads((qa.authority_directory()/"bootstrap.json").read_text())["nonce"]
    assert fresh!=authority[2]
    assert qa.verify_actor_context(ctx,authority[0])["actor"]
    assert qa.exchange_nonce(fresh,ctx["origin"])["session"]


def test_concurrent_nonce_exchange_has_one_winner(authority):
    from concurrent.futures import ThreadPoolExecutor
    def exchange(_):
        try:
            return bool(qa.exchange_nonce(authority[2],"http://localhost")["session"])
        except qa.AuthorityError:
            return False
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(exchange,range(2)))==[False,True]


def test_missing_authority_file_fails_closed_without_raw_os_error(authority):
    ctx=context(authority)
    (qa.authority_directory()/"identity.json").unlink()
    with pytest.raises(qa.AuthorityError):
        qa.verify_actor_context(ctx,authority[0])


def test_transport_does_not_send_proof_to_unverified_discovery(authority,tmp_path,monkeypatch):
    from routes import local_query
    from clawmetry import quality_bridge as bridge
    path=tmp_path/"untrusted-discovery.json"
    path.write_text(json.dumps({"db_path":os.environ["CLAWMETRY_LOCAL_STORE_PATH"],"port":1234,"token":"malicious"}))
    if os.name=="nt":
        import subprocess
        subprocess.run(["icacls",str(path),"/grant","*S-1-1-0:(R)"],check=True,capture_output=True)
    else:
        path.chmod(0o644)
    monkeypatch.setattr(local_query,"_DISCOVERY_PATH",str(path))
    def forbidden(*args,**kwargs):
        pytest.fail("A proof was sent before OS ownership was verified.")
    monkeypatch.setattr(http.client,"HTTPConnection",forbidden)
    assert bridge.daemon_request("auth.exchange",{"nonce":authority[2],"origin":"http://localhost"})["status"]==503


@pytest.fixture
def owned_transport(authority,tmp_path,monkeypatch):
    """Disposable actual loopback endpoints; no installed collector is used."""
    from routes import local_query
    path=tmp_path/"owned-transport.json"
    monkeypatch.setattr(local_query,"_DISCOVERY_PATH",str(path))
    servers=[]
    def endpoint(status=200,body=b'{"status":200,"data":{"ready":true}}',location=None):
        calls=[]
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):self.answer()
            def do_GET(self):self.answer()
            def answer(self):
                raw=self.rfile.read(int(self.headers.get("Content-Length","0")))
                calls.append({"method":self.command,"path":self.path,
                              "authorization":self.headers.get("Authorization"),"body":raw})
                if status is None:
                    self.close_connection=True
                    return
                self.send_response(status)
                self.send_header("Content-Type","application/json")
                self.send_header("Content-Length",str(len(body)))
                if location:self.send_header("Location",location)
                self.end_headers()
                try:self.wfile.write(body)
                except (BrokenPipeError,ConnectionResetError):pass
            def log_message(self,*args):pass
        server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
        thread=threading.Thread(target=lambda:server.serve_forever(poll_interval=0.01),daemon=True)
        thread.start();servers.append((server,thread))
        return server.server_port,calls
    def discover(port,token="owned-transport-token",**fields):
        qa._write_private(path,{"db_path":os.environ["CLAWMETRY_LOCAL_STORE_PATH"],
                                "port":port,"token":token,**fields})
    yield endpoint,discover
    for server,thread in servers:
        server.shutdown();thread.join(timeout=2);server.server_close()
        assert not thread.is_alive()


def test_owned_loopback_transport_posts_fixed_path_and_closes(owned_transport,monkeypatch):
    from clawmetry import quality_bridge as bridge
    endpoint,discover=owned_transport
    port,calls=endpoint(body=b'{"status":201,"data":{"id":"accepted"},"etag":"v1"}')
    discover(port)
    actual=http.client.HTTPConnection
    closed=[];created=[]
    class ObservedConnection(actual):
        def __init__(self,host,connection_port,**kwargs):
            created.append((host,connection_port,kwargs.get("timeout")))
            super().__init__(host,connection_port,**kwargs)
        def close(self):
            closed.append(True)
            super().close()
    monkeypatch.setattr(http.client,"HTTPConnection",ObservedConnection)
    result=bridge.daemon_request("datasets.create",{"app_id":"support"},context={"session":"owner-proof"})
    assert result=={"status":201,"data":{"id":"accepted"},"etag":"v1"}
    assert created==[("127.0.0.1",port,15)]
    assert closed and len(calls)==1
    assert calls[0]["method"]=="POST" and calls[0]["path"]=="/__quality__/command"
    assert calls[0]["authorization"]=="Bearer owned-transport-token"
    assert json.loads(calls[0]["body"])["context"]=={"session":"owner-proof"}


@pytest.mark.parametrize("status,body",[
    (None,b''),
    (401,b'{"status":200,"data":{"must_not_accept":true}}'),
    (500,b'{"status":200,"data":{"must_not_accept":true}}'),
    (200,b'x'*(1024*1024+1)),(200,b'not-json'),
    (200,b'{"status":true,"data":{}}'),(200,b'{"status":200,"data":[]}'),
    (200,b'{"status":200,"data":{},"etag":"bad\\r\\nheader"}'),
    (200,b'{"status":200,"data":'+b'['*1100+b'0'+b']'*1100+b'}'),
])
def test_owned_loopback_transport_rejects_bad_http_and_bounded_results(owned_transport,monkeypatch,status,body):
    from clawmetry import quality_bridge as bridge
    endpoint,discover=owned_transport
    port,calls=endpoint(status=status,body=body);discover(port)
    closed=[]
    class ObservedConnection(http.client.HTTPConnection):
        def close(self):
            closed.append(True)
            super().close()
    monkeypatch.setattr(http.client,"HTTPConnection",ObservedConnection)
    assert bridge.daemon_request("datasets.list",{"app_id":"support"})==bridge.UNAVAILABLE
    assert len(calls)==1 and closed


def test_owned_transport_accepts_exact_response_byte_limit(owned_transport):
    from clawmetry import quality_bridge as bridge
    endpoint,discover=owned_transport
    prefix,suffix=b'{"status":200,"data":{"padding":"',b'"}}'
    body=prefix+b'x'*(bridge.MAX_BYTES-len(prefix)-len(suffix))+suffix
    assert len(body)==bridge.MAX_BYTES
    port,calls=endpoint(body=body);discover(port)
    result=bridge.daemon_request("datasets.list",{"app_id":"support"})
    assert result["status"]==200 and len(result["data"]["padding"])==bridge.MAX_BYTES-len(prefix)-len(suffix)
    assert len(calls)==1


@pytest.mark.parametrize("status",[301,302,303,307,308])
def test_owned_transport_never_follows_redirect_or_forwards_proof(owned_transport,status):
    from clawmetry import quality_bridge as bridge
    endpoint,discover=owned_transport
    other_port,other_calls=endpoint()
    port,calls=endpoint(status=status,location=f"http://127.0.0.1:{other_port}/steal-proof")
    discover(port)
    result=bridge.daemon_request("auth.exchange",{"nonce":"private-owner-nonce"})
    assert other_calls==[],"A redirect destination received the owner's authorization header."
    assert result==bridge.UNAVAILABLE and len(calls)==1


def test_owned_transport_ignores_proxy_environment(owned_transport,monkeypatch):
    from clawmetry import quality_bridge as bridge
    import urllib.request
    endpoint,discover=owned_transport
    proxy_port,proxy_calls=endpoint(body=b'{"status":200,"data":{"proxy":true}}')
    port,calls=endpoint();discover(port)
    for key in ("HTTP_PROXY","http_proxy","ALL_PROXY","all_proxy"):
        monkeypatch.setenv(key,f"http://127.0.0.1:{proxy_port}")
    for key in ("NO_PROXY","no_proxy"):monkeypatch.setenv(key,"")
    monkeypatch.setattr(urllib.request,"_opener",None)
    assert bridge.daemon_request("auth.exchange",{"nonce":"private-owner-nonce"})=={"status":200,"data":{"ready":True}}
    assert len(calls)==1 and proxy_calls==[]


@pytest.mark.parametrize("fields",[
    {"port":True},{"port":False},{"port":"1234"},{"port":1234.5},{"port":0},
    {"port":65536},{"port":None},{"port":[]},{"port":{}},
    {"token":None},{"token":True},{"token":[]},{"token":{}},{"token":""},
    {"token":"x"*257},{"token":"bad\r\nAuthorization: stolen"},
    {"token":"bad\x00token"},{"token":"bad token"},{"token":"private\u2603"},
    {"db_path":"another-database.duckdb"},
])
def test_transport_rejects_invalid_discovery_before_connection(owned_transport,monkeypatch,fields):
    from clawmetry import quality_bridge as bridge
    _endpoint,discover=owned_transport
    values={"port":1234,"token":"valid-token",**fields}
    discover(**values)
    class ForbiddenConnection(http.client.HTTPConnection):
        def __init__(self,*args,**kwargs):
            pytest.fail("Unverified discovery constructed a connection carrying owner proof.")
    monkeypatch.setattr(http.client,"HTTPConnection",ForbiddenConnection)
    assert bridge.daemon_request("auth.exchange",{"nonce":"private-owner-nonce"})==bridge.UNAVAILABLE


def test_daemon_discovery_is_os_owner_protected_before_use(authority,tmp_path,monkeypatch):
    from clawmetry import local_server
    path=tmp_path/"discovery.json"
    monkeypatch.setattr(local_server,"DISCOVERY_PATH",path)
    local_server._write_discovery_file(1234,"not-a-real-token")
    assert qa._read_private(path)["token"]=="not-a-real-token"


def test_generic_quality_http_and_method_routes_do_not_trust_loopback(authority):
    from routes.local_query import bp_local_query
    app=Flask(__name__);app.register_blueprint(bp_local_query)
    client=app.test_client()
    scope=dict(authority[1],app_id="support",operation="datasets.list")
    assert client.post("/api/local/query",json={"shape":"quality_review","args":scope}).status_code==403
    assert client.post("/__local_query__/query_quality_review",json={"kwargs":scope}).status_code==401


def test_public_bootstrap_cookie_mutation_and_restart(authority,monkeypatch):
    from clawmetry import quality_bridge as bridge,local_server,local_store,extensions
    from routes.quality import bp_quality
    monkeypatch.setattr(bridge,"entitled",lambda:True)
    monkeypatch.setattr(local_server,"_token","private-test-token")
    monkeypatch.setattr(local_store,"get_store",lambda **kwargs:authority[0])
    daemon=Flask("quality-daemon");bridge.install_daemon_route(daemon)
    private=daemon.test_client()
    def proxy(operation,args=None,context=None,*,read=False,scope=None):
        return private.post("/__quality__/command",json=dict(operation=operation,args=args or {},
            context=context,read=read,scope=scope),headers={"Authorization":"Bearer private-test-token"}).get_json()
    monkeypatch.setattr(bridge,"daemon_request",proxy)
    seen=[]
    def engine(name,payload,default=None):
        seen.append((name,payload))
        return {"status":201,"data":{"id":"feedback-one"},"etag":"revision-one"}
    monkeypatch.setattr(extensions,"call",engine)
    dashboard=Flask("quality-dashboard");dashboard.register_blueprint(bp_quality)
    client=dashboard.test_client();headers={"Origin":"http://localhost"}
    exchange=client.post("/api/quality/session",json={"nonce":authority[2]},headers=headers)
    assert exchange.status_code==200
    assert "session" not in exchange.get_json()
    cookie=exchange.headers["Set-Cookie"]
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie and "Path=/api/quality" in cookie
    assert "no-store"==exchange.headers["Cache-Control"]
    assert client.post("/api/quality/session",json={"nonce":authority[2]},headers=headers).status_code==403
    mutation=client.post("/api/quality/feedback?app_id=support",json={"score":1},
        headers=dict(headers,Authorization="Bearer ordinary-gateway",**{"If-Match":"old-revision","Idempotency-Key":"retry-one"}))
    assert mutation.status_code==201 and mutation.headers["ETag"]=="revision-one"
    operation,payload=seen[-1]
    assert operation=="quality.command" and payload["operation"]=="feedback.create"
    assert payload["args"]["app_id"]=="support"
    assert payload["context"]["if_match"]=="old-revision"
    assert payload["context"]["idempotency_key"]=="retry-one"
    assert qa.verify_actor_context(payload["context"],authority[0])["owner_id"]==authority[1]["owner_id"]
    assert client.get("/api/quality/session",headers={"Referer":"http://localhost/"}).status_code==200
    assert client.get("/api/quality/datasets?app_id=support",headers={"Referer":"http://localhost/"}).status_code==201
    name,payload=seen[-1]
    assert name=="quality.read"
    assert type(payload["scope"]) is qa.LocalReadAuthority
    assert qa.verify_read_scope(payload["scope"],authority[0])==authority[1]
    assert client.get("/api/quality/datasets/one/export?app_id=support&version=2&format=csv",
        headers={"Referer":"http://localhost/"}).status_code==201
    assert seen[-1][1]["args"]["format"]=="csv"
    # A collector restart preserves identity but invalidates in-memory proof.
    qa.initialize(os.environ["CLAWMETRY_LOCAL_STORE_PATH"])
    assert client.post("/api/quality/feedback?app_id=support",json={},headers=headers).status_code==403


@pytest.mark.parametrize("fields",[{"args":[]},{"read":"yes"},{"operation":[]},{"args":["nonce","origin"]}])
def test_private_transport_rejects_malformed_typed_requests(authority,monkeypatch,fields):
    from clawmetry import quality_bridge as bridge,local_server,local_store
    monkeypatch.setattr(bridge,"entitled",lambda:True)
    monkeypatch.setattr(local_server,"_token","private-test-token")
    monkeypatch.setattr(local_store,"get_store",lambda **kwargs:authority[0])
    app=Flask(__name__);bridge.install_daemon_route(app)
    payload=dict(operation="auth.exchange",args={"nonce":authority[2],"origin":"http://localhost"})
    payload.update(fields)
    result=app.test_client().post("/__quality__/command",json=payload,
        headers={"Authorization":"Bearer private-test-token"})
    assert result.get_json()["status"]==400


def test_private_daemon_token_and_matching_ids_do_not_authorize_read(authority,monkeypatch):
    from clawmetry import quality_bridge as bridge,local_server,local_store
    monkeypatch.setattr(bridge,"entitled",lambda:True)
    monkeypatch.setattr(local_server,"_token","private-test-token")
    monkeypatch.setattr(local_store,"get_store",lambda **kwargs:authority[0])
    app=Flask(__name__);bridge.install_daemon_route(app)
    result=app.test_client().post("/__quality__/command",json=dict(operation="datasets.list",args={"app_id":"support"},
        read=True,scope=authority[1]),headers={"Authorization":"Bearer private-test-token"})
    assert result.get_json()["status"]==403


_PRIVATE_ERROR = "/private/operator/credential-file token=do-not-expose Traceback: private stack"


class _UnsafeAuthorityError(qa.AuthorityError):
    @property
    def public_message(self):return _PRIVATE_ERROR


@pytest.mark.parametrize("error_type",[ValueError,qa.AuthorityError,_UnsafeAuthorityError])
@pytest.mark.parametrize("method,path",[("GET","/api/quality/session"),
    ("POST","/api/quality/session"),("GET","/api/quality/datasets?app_id=support"),
    ("POST","/api/quality/datasets?app_id=support")])
def test_quality_http_never_serializes_unknown_exception_details(monkeypatch,caplog,error_type,method,path):
    from clawmetry import quality_bridge as bridge
    from routes.quality import bp_quality
    monkeypatch.setattr(bridge,"entitled",lambda:True)
    def broken(_request):raise error_type(_PRIVATE_ERROR)
    monkeypatch.setattr(qa,"browser_context",broken)
    app=Flask(__name__);app.register_blueprint(bp_quality)
    response=app.test_client().open(path,method=method,json={"nonce":"fixture-nonce"})
    assert response.status_code in {400,403}
    assert response.is_json and _PRIVATE_ERROR not in response.get_data(as_text=True)
    assert _PRIVATE_ERROR not in caplog.text
    assert caplog.records
    assert response.get_json()["message"]


@pytest.mark.parametrize("stage",["scope","request","exchange","actor"])
def test_private_quality_errors_do_not_expose_exception_details(authority,monkeypatch,caplog,stage):
    from clawmetry import quality_bridge as bridge,local_store,local_server
    monkeypatch.setattr(bridge,"entitled",lambda:True)
    monkeypatch.setattr(local_server,"_token","private-test-token")
    monkeypatch.setattr(local_store,"get_store",lambda **kwargs:authority[0])
    def denied(*args,**kwargs):raise qa.AuthorityError(_PRIVATE_ERROR)
    operation="auth.scope"
    if stage=="scope":monkeypatch.setattr(qa,"current_scope",denied)
    elif stage=="request":
        def malformed(*args,**kwargs):raise ValueError(_PRIVATE_ERROR)
        monkeypatch.setattr(bridge,"request_json",malformed)
    elif stage=="exchange":
        monkeypatch.setattr(qa,"exchange_nonce",denied)
        operation="auth.exchange"
    else:monkeypatch.setattr(qa,"verify_actor_context",denied)
    app=Flask(__name__);bridge.install_daemon_route(app)
    response=app.test_client().post("/__quality__/command",json=dict(operation=operation,
        args={"nonce":"fixture-nonce","origin":"http://localhost"}),
        headers={"Authorization":"Bearer private-test-token"})
    assert response.is_json and response.get_json()["status"] in {400,403}
    assert _PRIVATE_ERROR not in response.get_data(as_text=True) and _PRIVATE_ERROR not in caplog.text


@pytest.mark.parametrize("reading",[False,True])
def test_dispatch_authority_errors_are_public_domain_messages(authority,monkeypatch,caplog,reading):
    from clawmetry import quality_bridge as bridge
    monkeypatch.setattr(bridge,"entitled",lambda:True)
    def denied(*args,**kwargs):raise qa.AuthorityError(_PRIVATE_ERROR)
    monkeypatch.setattr(qa,"verify_read_scope" if reading else "verify_actor_context",denied)
    result=bridge.dispatch(authority[0],"datasets.list" if reading else "datasets.create",{},read=reading)
    assert result["status"]==403
    assert _PRIVATE_ERROR not in json.dumps(result) and _PRIVATE_ERROR not in caplog.text


@pytest.mark.parametrize("stage",["authority","coercion"])
def test_quality_generic_read_boundary_never_exposes_unknown_exception(monkeypatch,caplog,stage):
    from routes import local_query
    def broken(*args,**kwargs):raise ValueError(_PRIVATE_ERROR)
    if stage=="authority":monkeypatch.setattr(qa,"browser_context",broken)
    else:monkeypatch.setattr(local_query,"_coerce_args",broken)
    app=Flask(__name__);app.register_blueprint(local_query.bp_local_query)
    fields={key:"fixture" for key in ("owner_id","node_id","generation","app_id")}
    response=app.test_client().post("/api/local/query",json={"shape":"quality_review","args":fields})
    assert response.status_code==403 and response.is_json
    assert _PRIVATE_ERROR not in response.get_data(as_text=True) and _PRIVATE_ERROR not in caplog.text


@pytest.mark.parametrize("message",[
    "Your local quality session expired. Run clawmetry quality again.",
    "Quality authority files must be accessible only to their OS owner.",
    "Quality access changed. Refresh this workspace.",
])
def test_known_authority_errors_keep_useful_canonical_messages(monkeypatch,message):
    from clawmetry import quality_bridge as bridge
    from routes.quality import bp_quality
    monkeypatch.setattr(bridge,"entitled",lambda:True)
    def denied(_request):raise qa.AuthorityError(message)
    monkeypatch.setattr(qa,"browser_context",denied)
    app=Flask(__name__);app.register_blueprint(bp_quality)
    response=app.test_client().get("/api/quality/session")
    assert response.status_code==403 and response.get_json()["message"]==message


@pytest.mark.parametrize("body,message",[
    ('{"name":"a","name":"b"}',"Duplicate JSON fields are not supported."),
    ('{"score":NaN}',"Use finite JSON numbers."),
    ('{broken',"Send a valid structured JSON request."),
])
def test_known_quality_request_errors_keep_useful_messages(monkeypatch,body,message):
    from clawmetry import quality_bridge as bridge
    from routes.quality import bp_quality
    monkeypatch.setattr(bridge,"entitled",lambda:True)
    app=Flask(__name__);app.register_blueprint(bp_quality)
    response=app.test_client().post("/api/quality/datasets?app_id=support",data=body,
        content_type="application/json",headers={"Origin":"http://localhost"})
    assert response.status_code==400 and response.get_json()["message"]==message
