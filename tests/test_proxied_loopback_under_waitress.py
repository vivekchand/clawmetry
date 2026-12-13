"""A reverse proxy on the same host must not be read as a local caller.

`is_direct_loopback_request` refuses a loopback peer that carries a
forwarded header. waitress removes `X-Forwarded-For` and `Forwarded` by
default before the application runs, so under the shipped server that rule
never fired. These tests run the real server, not a test client, because a
test client delivers every header and hides the defect.
"""
import ast
import json
import os
import socket
import threading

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
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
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
    server, port = _serve({})
    try:
        seen = _ask(port, ["X-Forwarded-For: 203.0.113.9"])
    finally:
        server.close()
    assert seen["xff"] is False and seen["direct"] is True


def test_the_dashboard_starts_the_server_with_the_shared_options():
    tree = ast.parse(open(os.path.join(ROOT, "dashboard.py"), encoding="utf-8").read())
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Name) and n.func.id == "serve"]
    assert calls, "dashboard.py no longer calls waitress serve()"
    for call in calls:
        spread = [k.value for k in call.keywords if k.arg is None]
        assert any(isinstance(v, ast.Name) and v.id == "WAITRESS_PROXY_OPTIONS"
                   for v in spread), "serve() must pass **WAITRESS_PROXY_OPTIONS"
    assert WAITRESS_PROXY_OPTIONS == {"clear_untrusted_proxy_headers": False}
