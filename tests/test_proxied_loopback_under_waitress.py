"""A reverse proxy on the same host must not be read as a local caller.

`is_direct_loopback_request` refuses a loopback peer that carries a
forwarded header. waitress removes `X-Forwarded-For` and `Forwarded` by
default before the application runs, so under the shipped server that rule
never fired (waitress 3.0 and newer; 2.x left the headers alone). These
tests run the real server, not a test client, because a
test client delivers every header and hides the defect.
"""
import ast
import json
import os
import socket
import threading
from importlib import metadata as _metadata

import pytest
import waitress  # a hard dependency: a skip here would hide the defect

from flask import Flask, jsonify, request  # noqa: E402

from clawmetry.request_security import (  # noqa: E402
    WAITRESS_PROXY_OPTIONS,
    is_direct_loopback_request,
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _serve(options):
    app = Flask(__name__)

    @app.route("/probe")
    def probe():
        return jsonify(direct=is_direct_loopback_request(request),
                       xff="X-Forwarded-For" in request.headers,
                       forwarded="Forwarded" in request.headers)

    server = waitress.create_server(app, host="127.0.0.1", port=0, **options)

    def run():
        try:
            server.run()
        except OSError:
            pass  # close() from the test thread ends the select loop this way

    threading.Thread(target=run, daemon=True).start()
    return server, int(server.socket.getsockname()[1])


def _ask(port, extra):
    lines = ["GET /probe HTTP/1.1", "Host: 127.0.0.1:%d" % port,
             "Connection: close"] + list(extra)
    with socket.create_connection(("127.0.0.1", port), timeout=10) as conn:
        conn.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("ascii"))
        raw = b""
        while True:
            chunk = conn.recv(65536)
            if not chunk:
                break
            raw += chunk
    head, _, body = raw.partition(b"\r\n\r\n")
    assert head.startswith(b"HTTP/1.1 200"), head[:80]
    return json.loads(body[body.index(b"{"):body.rindex(b"}") + 1])


@pytest.fixture
def shipped():
    server, port = _serve(WAITRESS_PROXY_OPTIONS)
    yield port
    server.close()


@pytest.mark.parametrize("header", [
    "X-Forwarded-For: 203.0.113.9",
    "Forwarded: for=203.0.113.9",
    "X-Real-IP: 203.0.113.9",
])
def test_a_proxied_request_over_loopback_is_not_a_local_caller(shipped, header):
    assert _ask(shipped, [header])["direct"] is False


def test_a_plain_local_request_is_still_a_local_caller(shipped):
    assert _ask(shipped, [])["direct"] is True


def test_the_server_default_hides_the_forwarded_header():
    """Why the option exists: without it the application never sees the header."""
    major = int(_metadata.version("waitress").split(".")[0])
    if major < 3:
        pytest.skip("waitress 2.x does not remove forwarded headers by default")
    server, port = _serve({})
    try:
        seen = _ask(port, ["X-Forwarded-For: 203.0.113.9"])
    finally:
        server.close()
    assert seen["xff"] is False and seen["direct"] is True


def _server_starts(tree):
    """Every call that starts a waitress server, whatever name it was imported as."""
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "waitress":
            names.update(a.asname or a.name for a in node.names)
    starts = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id in names:
            starts.append(node)
        elif (isinstance(func, ast.Attribute) and func.attr in ("serve", "create_server")
              and isinstance(func.value, ast.Name) and func.value.id == "waitress"):
            starts.append(node)
    return starts


def test_every_dashboard_listener_starts_with_the_shared_options():
    tree = ast.parse(open(os.path.join(ROOT, "dashboard.py"), encoding="utf-8").read())
    starts = _server_starts(tree)
    assert len(starts) >= 2, "expected the main and the OTLP listener"
    for call in starts:
        spread = [k.value for k in call.keywords if k.arg is None]
        assert any(isinstance(v, ast.Name) and v.id == "WAITRESS_PROXY_OPTIONS"
                   for v in spread), "line %d must pass **WAITRESS_PROXY_OPTIONS" % call.lineno
        assert "clear_untrusted_proxy_headers" not in [k.arg for k in call.keywords]
    assert WAITRESS_PROXY_OPTIONS == {"clear_untrusted_proxy_headers": False}


def test_the_otlp_listener_refuses_a_proxied_caller(monkeypatch):
    """The second listener runs the same auth check, so it needs the same start."""
    import dashboard

    monkeypatch.setattr(dashboard, "GATEWAY_TOKEN", "", raising=False)
    server = dashboard._start_otlp_compat_listener(host="127.0.0.1", port=0)
    assert server is not None
    try:
        port = int(server.socket.getsockname()[1])
        statuses = {}
        for name, extra in (("plain", []), ("proxied", ["X-Forwarded-For: 203.0.113.9"])):
            lines = ["GET /api/otel-status HTTP/1.1", "Host: 127.0.0.1:%d" % port,
                     "Connection: close"] + extra
            with socket.create_connection(("127.0.0.1", port), timeout=10) as conn:
                conn.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("ascii"))
                statuses[name] = int(conn.recv(65536).split(b" ", 2)[1])
    finally:
        server.close()
    assert statuses["proxied"] == 401
    assert statuses["plain"] != 401
