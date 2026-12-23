import base64
import hashlib

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

from clawmetry import device_connect as device


@pytest.mark.parametrize("managed", [True, False])
def test_pairing_keeps_secrets_local(managed, capsys, monkeypatch):
    # Known protocol test vector for a random bearer identifier.
    samples = iter(["d" * 43, "t" * 43])

    def sample(size):
        assert size == 32
        return next(samples)

    monkeypatch.setattr(device.secrets, "token_urlsafe", sample)
    starts = []
    waits = []

    def post(url, body):
        if url.endswith("/start"):
            starts.append(body)
            return {"code": "ABCDE-FGHIJ"}, 200
        assert (
            hashlib.sha256(body["device"].encode()).hexdigest()
            == starts[0]["device_hash"]
        )
        if len(waits) == 1:
            return {}, 429
        if len(waits) == 2:
            return {}, 202
        public = serialization.load_der_public_key(
            base64.b64decode(starts[0]["public"])
        )
        sealed = public.encrypt(
            bytes(range(32)),
            padding.OAEP(
                mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None
            ),
        )
        return {
            "node_id": "collector-test",
            "sealed": base64.b64encode(sealed).decode(),
            "mode": starts[0]["mode"],
        }, 200

    cfg = device.authorize("test", post, managed=managed, sleep=waits.append)
    assert waits == [5, 10, 10]
    assert cfg["key_mode"] == ("managed" if managed else "private")
    assert cfg["api_key"] == "cmnode_" + "t" * 43
    assert starts[0]["token_hash"] == (
        "38d233c0706dca906f7a7d35978e2d2e831acf308fe09bddc6b4fe75fab73ea6"
    )
    assert base64.urlsafe_b64decode(cfg["encryption_key"] + "=") == bytes(range(32))
    out = capsys.readouterr().out
    assert "ABCDE-FGHIJ" in out
    for secret in (cfg["api_key"], cfg["encryption_key"]):
        assert secret not in out and secret not in str(starts)


@pytest.mark.parametrize(
    "reply",
    [
        ({}, 410),
        ({"mode": "managed"}, 200),
        ({"mode": "private", "sealed": "invalid"}, 200),
    ],
)
def test_bad_response_cannot_change_private_mode(reply):
    with pytest.raises(SystemExit):
        device.authorize(
            "test",
            lambda url, body: (
                ({"code": "ABCDE-FGHIJ"}, 200) if url.endswith("/start") else reply
            ),
            sleep=lambda _: None,
        )


def test_scoped_egress(monkeypatch):
    from clawmetry import config, sync

    monkeypatch.setattr(config, "is_cloud_disabled", lambda: False)
    assert sync._post("/ingest/logs", {}, "cmnode_example") == {
        "_outside_collector_scope": True
    }


def test_real_transport_keeps_polling_after_pending(monkeypatch):
    from clawmetry.cli import _post_json
    import urllib.request
    import io

    replies = iter(
        [
            b'{"code":"ABCDE-FGHIJ"}',
            b'{"error":"authorization_pending"}',
            b'{"mode":"denied"}',
        ]
    )
    waits = []

    def transport(*a, **kw):
        stream = io.BytesIO(next(replies))
        stream.status = 202 if len(waits) == 1 else 200
        return stream

    monkeypatch.setattr(urllib.request, "urlopen", transport)
    with pytest.raises(SystemExit, match="declined"):
        device.authorize("test", _post_json, sleep=waits.append)
    assert waits == [5, 5]
