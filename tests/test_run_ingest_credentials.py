"""The credentials the custom ingest document gives must work off this machine.

AC-RUN-INGEST-AUTH-001. ``docs/CUSTOM_RUNTIME_INGEST.md`` names the shared
``X-ClawMetry-Token`` and a scoped ``x-clawmetry-key`` for ``/api/v1/runs/*``.
``dashboard._check_auth`` refused both for a non-loopback caller before the
route ran, so the documented remote push never worked.

Every case drives the real ``_check_auth`` in front of the real OSS run
blueprint (the 402 stub), from a non-loopback peer. Reaching the route is
therefore a 402; being refused by the gate is a 401 or 403.
"""
from __future__ import annotations

import importlib
import os
import sys

import pytest

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

REMOTE = {"REMOTE_ADDR": "203.0.113.9"}
RUNS = "/api/v1/runs"
SECRET = "s3cret-ingest-token"


@pytest.fixture
def keys(monkeypatch, tmp_path):
    monkeypatch.setenv("CLAWMETRY_API_KEYS_PATH", str(tmp_path / "api_keys.json"))
    import clawmetry.apikeys as mod
    importlib.reload(mod)
    return mod


@pytest.fixture
def client(keys, monkeypatch):
    import dashboard as _d
    from routes.runtime_ingest import bp_runtime_ingest
    from flask import Flask, jsonify

    monkeypatch.setattr(_d, "GATEWAY_TOKEN", "", raising=False)
    monkeypatch.delenv("CLAWMETRY_INGEST_TOKEN", raising=False)
    app = Flask(__name__)
    app.before_request(_d._check_auth)
    app.register_blueprint(bp_runtime_ingest)

    @app.route("/api/other", methods=["GET", "POST"])
    def other():
        return jsonify({"reached": True})

    @app.route("/api/v1/runsx", methods=["POST"])
    def lookalike():
        return jsonify({"reached": True})

    @app.route("/api/planted", methods=["POST"])
    def planted():
        from flask import request
        from clawmetry import run_ingest_gate
        return jsonify({"raw": request.environ.get(run_ingest_gate.ENVIRON_MARK),
                        "kind": run_ingest_gate.verified(request)})

    @app.route("/api/v1/runs/<rid>/mark", methods=["POST"])
    def mark(rid):
        from flask import request
        from clawmetry import run_ingest_gate
        return jsonify({"kind": run_ingest_gate.verified(request)})

    return app.test_client()


def _post(client, path=RUNS, headers=None, **environ):
    base = dict(REMOTE)
    base.update(environ)
    return client.post(path, json={"runtime": "x"}, headers=headers or {}, environ_base=base)


REACHED_STUB = 402


def test_a_remote_caller_with_no_credential_is_still_refused(client):
    resp = _post(client)
    assert resp.status_code == 401


def test_the_documented_shared_token_reaches_the_route(client, monkeypatch):
    monkeypatch.setenv("CLAWMETRY_INGEST_TOKEN", SECRET)
    resp = _post(client, headers={"X-ClawMetry-Token": SECRET})
    assert resp.status_code == REACHED_STUB, resp.data
    for path in (RUNS + "/run_1/events", RUNS + "/run_1/end"):
        assert _post(client, path, headers={"X-ClawMetry-Token": SECRET}).status_code == REACHED_STUB
    got = client.get(RUNS + "/run_1", headers={"X-ClawMetry-Token": SECRET}, environ_base=REMOTE)
    assert got.status_code == REACHED_STUB


@pytest.mark.parametrize("presented", ["wrong", SECRET + "x", SECRET[:-1], SECRET.upper(), "s3cret-ingest-tokén"])
def test_a_wrong_shared_token_is_refused(client, monkeypatch, presented):
    monkeypatch.setenv("CLAWMETRY_INGEST_TOKEN", SECRET)
    resp = _post(client, headers={"X-ClawMetry-Token": presented.encode("utf-8").decode("latin-1")})
    assert resp.status_code == 401, resp.data
    assert SECRET not in resp.get_data(as_text=True)


def test_a_token_sent_when_none_is_configured_is_refused(client):
    resp = _post(client, headers={"X-ClawMetry-Token": SECRET})
    assert resp.status_code == 401
    assert "CLAWMETRY_INGEST_TOKEN" in resp.get_json()["message"]


@pytest.mark.parametrize("configured", ["", "   "])
def test_an_empty_configured_token_never_matches_an_empty_header(client, monkeypatch, configured):
    monkeypatch.setenv("CLAWMETRY_INGEST_TOKEN", configured)
    for presented in ("", "   "):
        assert _post(client, headers={"X-ClawMetry-Token": presented}).status_code == 401


def test_a_valid_ingest_key_reaches_the_route(client, keys):
    _, plaintext = keys.create("ci", ["write:ingest"], [])
    resp = _post(client, headers={"x-clawmetry-key": plaintext})
    assert resp.status_code == REACHED_STUB, resp.data


def test_a_revoked_or_unknown_ingest_key_is_refused(client, keys):
    record, plaintext = keys.create("ci", ["write:ingest"], [])
    keys.revoke(record["id"])
    assert _post(client, headers={"x-clawmetry-key": plaintext}).status_code == 401
    assert _post(client, headers={"x-clawmetry-key": "cmk_not_a_key"}).status_code == 401


def test_a_read_key_is_forbidden_not_let_through(client, keys):
    _, plaintext = keys.create("ui", ["read:metrics"], ["http://localhost:3000"])
    assert _post(client, headers={"x-clawmetry-key": plaintext}).status_code == 403


def test_a_bad_key_is_not_rescued_by_a_good_token(client, keys, monkeypatch):
    monkeypatch.setenv("CLAWMETRY_INGEST_TOKEN", SECRET)
    resp = _post(client, headers={"x-clawmetry-key": "cmk_not_a_key", "X-ClawMetry-Token": SECRET})
    assert resp.status_code == 401


def test_the_credentials_open_only_the_run_paths(client, keys, monkeypatch):
    monkeypatch.setenv("CLAWMETRY_INGEST_TOKEN", SECRET)
    _, plaintext = keys.create("ci", ["write:ingest"], [])
    for headers in ({"X-ClawMetry-Token": SECRET}, {"x-clawmetry-key": plaintext}):
        for path in ("/api/other", "/api/v1/runsx", "/api/v1/runtimes/x",
                     "/api/v1//runs", "/api/v1/RUNS", "/api/v1/runs;x"):
            assert _post(client, path, headers=headers).status_code == 401, path
        assert client.get("/api/other", headers=headers, environ_base=REMOTE).status_code == 401


def test_a_cross_origin_browser_write_is_still_refused_with_a_valid_credential(client, monkeypatch):
    monkeypatch.setenv("CLAWMETRY_INGEST_TOKEN", SECRET)
    resp = _post(client, headers={"X-ClawMetry-Token": SECRET, "Origin": "https://evil.example"})
    assert resp.status_code == 403
    assert resp.get_json()["crossOriginBlocked"] is True


def test_a_client_cannot_claim_the_verified_mark(client, monkeypatch):
    for headers in (
        {"clawmetry.ingest_credential": "key"},
        {"Clawmetry-Ingest-Credential": "key"},
        {"X-Clawmetry-Ingest-Credential": "token"},
    ):
        assert _post(client, RUNS + "/r/mark", headers=headers).status_code == 401
    # Loopback is let in by the usual rule; it still carries no mark, and a
    # mark planted in the environ by something upstream is discarded.
    local = client.post(RUNS + "/r/mark", json={}, environ_base={
        "REMOTE_ADDR": "127.0.0.1", "clawmetry.ingest_credential": "key"})
    assert local.status_code == 200
    assert local.get_json() == {"kind": None}
    # ...and on a path that is not a run path at all.
    other = client.post("/api/planted", json={}, environ_base={
        "REMOTE_ADDR": "127.0.0.1", "clawmetry.ingest_credential": "key"})
    assert other.get_json() == {"raw": None, "kind": None}


def test_the_route_can_tell_which_credential_was_verified(client, keys, monkeypatch):
    monkeypatch.setenv("CLAWMETRY_INGEST_TOKEN", SECRET)
    _, plaintext = keys.create("ci", ["write:ingest"], [])
    assert _post(client, RUNS + "/r/mark", headers={"X-ClawMetry-Token": SECRET}).get_json() == {"kind": "token"}
    assert _post(client, RUNS + "/r/mark", headers={"x-clawmetry-key": plaintext}).get_json() == {"kind": "key"}


def test_the_gateway_bearer_still_works_and_loopback_needs_nothing(client, monkeypatch):
    import dashboard as _d
    monkeypatch.setattr(_d, "GATEWAY_TOKEN", "gw-token")
    assert _post(client, headers={"Authorization": "Bearer gw-token"}).status_code == REACHED_STUB
    assert _post(client, headers={"Authorization": "Bearer nope"}).status_code == 401
    assert _post(client, REMOTE_ADDR="127.0.0.1").status_code == REACHED_STUB
    rebound = client.post(RUNS, json={}, headers={"Host": "evil.example"},
                          environ_base={"REMOTE_ADDR": "127.0.0.1"})
    assert rebound.status_code == 401


# ── independent review of 5f7fafef8d ─────────────────────────────────────────


def test_an_ingest_key_cannot_read_a_run_back(client, keys, monkeypatch):
    """An ingest key can only push. The run read-back returns the session."""
    _, plaintext = keys.create("ci", ["write:ingest"], [])
    for environ in (REMOTE, {"REMOTE_ADDR": "127.0.0.1", "HTTP_X_FORWARDED_FOR": "203.0.113.9"}):
        got = client.get(RUNS + "/run_1", headers={"x-clawmetry-key": plaintext}, environ_base=environ)
        assert got.status_code == 403, (environ, got.data)
        assert "only push" in got.get_json()["message"]
    # The shared token is the whole-install secret and still reads.
    monkeypatch.setenv("CLAWMETRY_INGEST_TOKEN", SECRET)
    got = client.get(RUNS + "/run_1", headers={"X-ClawMetry-Token": SECRET}, environ_base=REMOTE)
    assert got.status_code == REACHED_STUB


@pytest.mark.parametrize("headers", [
    {"X-ClawMetry-Token": "stale"},
    {"x-clawmetry-key": "cmk_not_a_key"},
])
def test_a_local_caller_with_a_stale_credential_still_gets_in(client, headers):
    resp = client.post(RUNS, json={}, headers=headers, environ_base={"REMOTE_ADDR": "127.0.0.1"})
    assert resp.status_code == REACHED_STUB, resp.data


def test_a_local_caller_with_a_valid_key_is_recorded_as_key_verified(client, keys):
    _, plaintext = keys.create("ci", ["write:ingest"], [])
    resp = client.post(RUNS + "/r/mark", json={}, headers={"x-clawmetry-key": plaintext},
                       environ_base={"REMOTE_ADDR": "127.0.0.1"})
    assert resp.get_json() == {"kind": "key"}


def test_a_valid_gateway_bearer_is_not_undone_by_a_wrong_ingest_header(client, monkeypatch):
    import dashboard as _d
    monkeypatch.setattr(_d, "GATEWAY_TOKEN", "gw-token")
    monkeypatch.setenv("CLAWMETRY_INGEST_TOKEN", SECRET)
    ok = _post(client, headers={"Authorization": "Bearer gw-token", "X-ClawMetry-Token": "stale"})
    assert ok.status_code == REACHED_STUB
    bad = _post(client, headers={"Authorization": "Bearer nope", "X-ClawMetry-Token": "stale"})
    assert bad.status_code == 401
    assert "does not match" in bad.get_json()["message"]


def test_a_non_ascii_token_matches_however_the_client_encoded_it(client, monkeypatch):
    secret = "tok\u00e9n-\u00fc"
    monkeypatch.setenv("CLAWMETRY_INGEST_TOKEN", secret)
    as_utf8 = secret.encode("utf-8").decode("latin-1")
    assert _post(client, headers={"X-ClawMetry-Token": as_utf8}).status_code == REACHED_STUB
    assert _post(client, headers={"X-ClawMetry-Token": secret}).status_code == REACHED_STUB
    assert _post(client, headers={"X-ClawMetry-Token": "tok\u00e9n-u"}).status_code == 401


def test_a_revoke_is_never_undone_by_a_key_in_use(keys):
    """touch() and revoke() both rewrite the key file. Unserialised, a touch
    that had read the file wrote it back after the revoke and the key
    verified again (reviewer: 39 of 40 rounds)."""
    import threading
    import clawmetry.ingest_auth as ia
    importlib.reload(ia)
    survived = 0
    for _ in range(25):
        record, plaintext = keys.create("ci", ["write:ingest"], [])
        stop = threading.Event()

        def hammer():
            while not stop.is_set():
                ia.authenticate({ia.HEADER_KEY: plaintext})

        threads = [threading.Thread(target=hammer) for _ in range(4)]
        for t in threads:
            t.start()
        try:
            assert keys.revoke(record["id"]) is True
        finally:
            stop.set()
            for t in threads:
                t.join()
        if keys.verify(plaintext):
            survived += 1
    assert survived == 0


def test_a_revoked_key_is_not_rewritten_by_touch(keys):
    record, plaintext = keys.create("ci", ["write:ingest"], [])
    keys.touch(record["id"])
    assert keys.revoke(record["id"]) is True
    before = open(keys._store_path()).read()
    keys.touch(record["id"])
    assert open(keys._store_path()).read() == before
    assert keys.verify(plaintext) is None
