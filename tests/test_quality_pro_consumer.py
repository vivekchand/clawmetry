"""Public consumer checks against an installed compatible Pro plugin.

These are synthetic API fixtures, not operator or Phoenix parity evidence.
Only absence of the optional package skips this file. The private wheel CI
must require that package and entitlement before running this same suite.

AC-PHX-FD-101.2: Exact retained targets and explicit owner-confirmed binding.
AC-PHX-FD-101.3: Pinned configuration/feedback revisions and zero scores.
AC-PHX-FD-101.4: Immutable datasets, authored references and confirmed capture.
AC-PHX-FD-101.5: Atomic import errors, canonical versioned exports and cursors.
AC-PHX-FD-101.6: Real daemon transactions, stale edits, durable retry and restart.
AC-PHX-FD-101.7: Current privacy, exact source expiry and managed erasure leases.
AC-PHX-FD-101.8: Bounded fields/pages and explicit unavailable representations.
AC-PHX-FOR-101.1: Installed plugin API accepts declared kinds or rejects unsupported fields.
AC-PHX-FOR-101.2: Default/basis and omitted revisions preserve genuine legacy behavior.
AC-PHX-FOR-101.3: Existing ETag/reason/history/retraction contracts remain active.
AC-PHX-FOR-101.4: Real verified local actor is independent of the producer label.
AC-PHX-FOR-101.8: The same consumer runs against installed old/new package pairs.
"""
import json
import threading
import time
import uuid
from urllib.parse import urlsplit

import pytest
from flask import Flask
from werkzeug.serving import make_server


@pytest.fixture(scope="session",autouse=True)
def server():yield None


@pytest.fixture
def consumer(tmp_path,monkeypatch):
    pro=pytest.importorskip("clawmetry_pro",reason="Optional ClawMetry Pro package is absent.")
    from clawmetry import local_store as ls,local_server,quality_auth as qa,extensions
    from clawmetry.entitlements import get_entitlement
    from routes import local_query
    from routes.quality import bp_quality
    assert get_entitlement().allows_feature("eval_suite"),"Installed-Pro consumer gate requires eval_suite entitlement readiness."
    path=tmp_path/"consumer.duckdb"
    discovery=tmp_path/"query.json"
    monkeypatch.setenv("CLAWMETRY_LOCAL_STORE_PATH",str(path))
    monkeypatch.setenv("CLAWMETRY_OTLP_CONTENT","full")
    monkeypatch.setattr(ls,"DB_PATH",path)
    monkeypatch.setattr(ls,"_writer_owner",True)
    monkeypatch.setattr(ls,"_daemon_registered",lambda:False)
    monkeypatch.setattr(local_server,"DISCOVERY_PATH",discovery)
    monkeypatch.setattr(local_server,"_token",uuid.uuid4().hex)
    monkeypatch.setattr(local_query,"_DISCOVERY_PATH",discovery)
    monkeypatch.setattr(qa,"_authority",None)
    monkeypatch.setattr(extensions,"_registry",{})
    monkeypatch.setattr(pro,"LOADED",False)
    pro.register_all()
    store=ls.LocalStore()
    monkeypatch.setattr(ls,"_store_rw",store)
    qa.initialize(path)
    daemon=make_server("127.0.0.1",0,local_server._make_app(),threaded=True)
    local_server._write_discovery_file(daemon.server_port,local_server.get_token())
    thread=threading.Thread(target=daemon.serve_forever,daemon=True);thread.start()
    app=Flask(__name__);app.register_blueprint(bp_quality)
    client=app.test_client()
    def authorize():
        link=qa.bootstrap_url("http://localhost",path)
        nonce=urlsplit(link).fragment.removeprefix("quality-bootstrap=")
        result=client.post("/api/quality/session",json={"nonce":nonce},headers={"Origin":"http://localhost"})
        assert result.status_code==200,result.get_json()
        assert "HttpOnly" in result.headers["Set-Cookie"]
    authorize()
    def call(method,tail,body=None,etag=None,key=None,**query):
        headers={"Origin":"http://localhost","Idempotency-Key":key or uuid.uuid4().hex}
        if etag:headers["If-Match"]=etag
        return client.open("/api/quality/"+tail,method=method,json=body,headers=headers,query_string={"app_id":"consumer-app",**query})
    def restart():
        nonlocal store
        store.stop(flush=True)
        store=ls.LocalStore()
        monkeypatch.setattr(ls,"_store_rw",store)
        qa.initialize(path);authorize();call.store=store
    call.store,call.restart=store,restart
    assert call("GET","datasets").status_code==200,"Installed Pro must provide the quality implementation; an unavailable plugin must fail this gate."
    yield call
    daemon.shutdown();thread.join(timeout=5);daemon.server_close()
    store.stop(flush=True)


def result(response,status=200):
    assert response.status_code==status,response.get_json()
    value=response.get_json()
    assert value["protocol"]=="quality-review/1"
    assert response.headers["ETag"]==value["etag"]
    return value


def create(c):return result(c("POST","datasets",{"name":"Consumer fixtures","expiry_days":1}),201)


def bind(c,start=None):
    c.store.ingest_span(dict(agent_type="consumer-app",trace_id="fixture-trace",span_id="fixture-span",name="unit fixture",start_ts=start or time.time(),end_ts=time.time()+1,input="unit fixture input",output="unit fixture incorrect output"))
    target={"kind":"span","trace_id":"fixture-trace","span_id":"fixture-span"}
    preview=result(c("POST","sources/preview",{"target":target}))
    result(c("POST","sources/bind",{"target":preview["preview"]["target"],"preview_token":preview["preview_token"],"confirmation":True}))
    return target


def test_installed_pro_versions_atomic_import_and_restart(consumer):
    c=consumer;key=uuid.uuid4().hex;body={"name":"Durable dataset","expiry_days":1}
    d=result(c("POST","datasets",body,key=key),201)
    c.restart()
    assert result(c("POST","datasets",body,key=key),201)==d
    assert c("POST","datasets",dict(body,name="changed"),key=key).status_code==409
    row=result(c("POST","datasets/"+d["id"]+"/examples",{"input":"original","reference_output":"authored","splits":["test"]},etag=d["etag"]),201)
    edited=result(c("PATCH","datasets/"+d["id"]+"/examples/"+row["id"],{"input":"edited","splits":["train"]},etag=row["dataset_etag"]))
    old=result(c("GET","datasets/"+d["id"]+"/export",version=2,format="jsonl"))
    assert json.loads(old["content"])["input"]=="original"
    assert c("PATCH","datasets/"+d["id"],{"name":"stale"},etag=d["etag"]).status_code==412
    bad=c("POST","datasets/"+d["id"]+"/import/preview",{"format":"jsonl","content":'{"input":"one"}\n{bad}'},etag=edited["dataset_etag"])
    assert bad.status_code==400 and bad.get_json()["rows"][0]["row"]==2
    before=result(c("GET","datasets/"+d["id"]))["dataset"]["revision"]
    assert before==3
    preview=result(c("POST","datasets/"+d["id"]+"/import/preview",{"format":"jsonl","content":'{"input":"=SUM(1,2)"}\n{"input":"two"}'},etag=edited["dataset_etag"]))
    imported=result(c("POST","datasets/"+d["id"]+"/import/commit",{"preview_token":preview["preview_token"]},etag=edited["dataset_etag"]),201)
    assert imported["revision"]==4 and imported["imported"]==2
    page=result(c("GET","datasets/"+d["id"]+"/examples",version=4,limit=1))
    assert page["next_cursor"] and len(page["items"])==1
    assert c("GET","datasets/"+d["id"]+"/examples",version=3,limit=1,cursor=page["next_cursor"]).status_code==400
    assert c("POST","datasets/"+d["id"]+"/examples",{"input":"x"*65537},etag=imported["etag"]).status_code==413


def test_installed_pro_feedback_capture_and_exact_retention(consumer,monkeypatch):
    c=consumer;c.store.set_node_setting("retention_days",1)
    target=bind(c,time.time()-86400+30)
    d=create(c)
    config=result(c("POST","annotation-configs",{"name":"Correctness","score_min":0,"score_max":1}),201)
    verdict=result(c("POST","feedback",{"target":target,"config_id":config["id"],"config_revision":1,"score":0,"explanation":"unit fixture failure"}),201)
    result(c("PATCH","feedback/"+verdict["id"],{"score":1,"reason":"unit fixture review"},etag=verdict["etag"]))
    history=result(c("GET","feedback/"+verdict["id"]))["items"]
    assert [row["payload"]["score"] for row in history]==[0,1]
    assert [row["included_in_current_rollup"] for row in history]==[False,True]
    preview=result(c("POST","datasets/"+d["id"]+"/capture/preview",{"target":target,"fields":["input","observed_output"],"reference_output":"authored fixture reference"},etag=d["etag"]))
    captured=result(c("POST","datasets/"+d["id"]+"/capture/commit",{"preview_token":preview["preview_token"]},etag=d["etag"]),201)
    rows=result(c("GET","datasets/"+d["id"]+"/examples"))
    assert rows["items"][0]["payload"]["reference_output"]=="authored fixture reference"
    assert rows["items"][0]["payload"]["provenance"]["observed_output_is_reference"] is False
    assert rows["expiry_verified"] is True and rows["valid_until"]<=rows["earliest_source_expiry"]
    now=time.time();monkeypatch.setattr(time,"time",lambda:now+31)
    rows=result(c("GET","datasets/"+d["id"]+"/examples"))["items"]
    assert rows==[{"id":captured["id"],"revision":1,"state":"unavailable"}]


def test_installed_pro_preview_privacy_and_all_version_erasure(consumer,monkeypatch):
    c=consumer;d=create(c);key=uuid.uuid4().hex
    body={"format":"jsonl","content":'{"input":"private unit fixture"}'}
    result(c("POST","datasets/"+d["id"]+"/import/preview",body,etag=d["etag"],key=key))
    monkeypatch.setenv("CLAWMETRY_OTLP_CONTENT","metadata")
    retry=c("POST","datasets/"+d["id"]+"/import/preview",body,etag=d["etag"],key=key)
    assert retry.status_code==410 and "private unit fixture" not in retry.get_data(as_text=True)
    monkeypatch.setenv("CLAWMETRY_OTLP_CONTENT","full")
    added=result(c("POST","datasets/"+d["id"]+"/examples",{"input":"erase fixture"},etag=d["etag"]),201)
    preview=result(c("POST","datasets/"+d["id"]+"/erasure/preview",{"kind":"dataset","id":d["id"],"reason":"unit fixture erasure"},etag=added["dataset_etag"]))
    assert preview["preview"]["downloads_recalled"] is False
    accepted=result(c("POST","datasets/"+d["id"]+"/erasure/commit",{"preview_token":preview["preview_token"],"confirmation":True},etag=added["dataset_etag"]),202)
    assert accepted["state"]=="pending"
    assert c("GET","datasets/"+d["id"]+"/export",version=1).status_code==410
    assert c("GET","datasets/"+d["id"]+"/export",version=2).status_code==410
    now=time.time();monkeypatch.setattr(time,"time",lambda:now+96)
    assert result(c("GET","erasures/"+accepted["id"]))["state"]=="completed"


@pytest.mark.parametrize("kind",["human","code","llm","agent","decision"])
def test_installed_producer_metadata_or_safe_legacy_api(consumer,kind):
    """UNIT judgments: this test is not actual Human or evaluator evidence."""
    c=consumer;target=bind(c)
    config=result(c("POST","annotation-configs",{"name":"UNIT producer score","score_min":0,"score_max":1}),201)
    body={"target":target,"config_id":config["id"],"config_revision":1,"score":0,"source_kind":kind}
    descriptor=result(c("GET","feedback")).get("feedback_producer")
    if descriptor is None:
        # Verified108 does not accept a producer field; the new UI must omit it.
        assert c("POST","feedback",body).status_code==400
        body.pop("source_kind")
    else:
        assert descriptor=={"schema":"owner-declared/1","source_kinds":["human","code","llm","agent","decision"],"create_default":"human","update_omission":"preserve","attribution":"owner-declared"}
    created=result(c("POST","feedback",body),201)
    first=result(c("GET","feedback/"+created["id"]))["items"][0]
    session=c("GET","session").get_json()
    assert first["actor"]==session["actor"] and first["payload"]["provenance"]==session["provenance"]
    assert first["payload"]["source_kind"]==(kind if descriptor else "human") and first["payload"]["score"]==0
    if descriptor:assert first["payload"]["source_kind_attribution"]=="owner-declared"
    else:assert "source_kind_attribution" not in first["payload"]
    # This is the actual body emitted by an older UI: no producer field.
    changed=result(c("PATCH","feedback/"+created["id"],{"score":1,"reason":"UNIT score-only correction"},etag=created["etag"]))
    history=result(c("GET","feedback/"+created["id"]))["items"]
    assert history[0]["payload"]==first["payload"]
    assert history[1]["payload"]["source_kind"]==first["payload"]["source_kind"]
    assert history[1]["payload"].get("source_kind_attribution")==first["payload"].get("source_kind_attribution")
    assert c("PATCH","feedback/"+created["id"],{"score":0,"reason":"UNIT stale edit"},etag=created["etag"]).status_code==412
    retracted=result(c("DELETE","feedback/"+created["id"],{"reason":"UNIT obsolete verdict"},etag=changed["etag"]))
    final=result(c("GET","feedback/"+created["id"]))["items"][-1]
    assert retracted["revision"]==3 and final["state"]=="retracted"
    assert final["payload"]["source_kind"]==first["payload"]["source_kind"]


def test_installed_feedback_default_and_marker_cannot_be_forged(consumer):
    c=consumer;target=bind(c)
    config=result(c("POST","annotation-configs",{"name":"UNIT legacy score","score_min":0,"score_max":1}),201)
    body={"target":target,"config_id":config["id"],"config_revision":1,"score":0}
    descriptor=result(c("GET","feedback")).get("feedback_producer")
    for key in ("source_kind_attribution","actor","provenance","role"):
        assert c("POST","feedback",dict(body,**{key:"UNIT forged"})).status_code==400
    created=result(c("POST","feedback",body),201)
    row=result(c("GET","feedback/"+created["id"]))["items"][0]
    assert row["payload"]["source_kind"]=="human"
    assert row["payload"].get("source_kind_attribution")==("legacy-default" if descriptor else None)
