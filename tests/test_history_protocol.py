import base64
import json
from pathlib import Path
import subprocess

import pytest

from clawmetry.history_protocol import open_request, seal_request, validate_envelope


@pytest.fixture(scope="session", autouse=True)
def server():
    """Isolated store/protocol checks never boot the installed gateway."""
    yield None

ARGS = dict(agent_type="support_é", since_ms=0, until_ms=2000000000000, view="traces",
            conversation_id="会話", trace_id=None, span_id=None, cursor=None, limit=50)
KEY = base64.urlsafe_b64encode(bytes(range(32))).decode()


def test_sealed_request_opaque_and_scope_bound():
    env = seal_request(ARGS, KEY, "node")
    assert open_request(env, KEY, "node") == ARGS
    assert ARGS["agent_type"] not in json.dumps(env)
    assert ARGS["conversation_id"] not in json.dumps(env)
    with pytest.raises(ValueError):
        open_request(env, KEY, "other-node")
    with pytest.raises(ValueError):
        open_request(env, "wrong-key", "node")
    altered = dict(env, fingerprint="0" * 64)
    with pytest.raises(ValueError):
        open_request(altered, KEY, "node")
    with pytest.raises(ValueError):
        validate_envelope(dict(env, agent_type="leak"))


def test_python_browser_crypto_vector():
    script = Path(__file__).parents[1] / "clawmetry/static/js/history-protocol.js"
    code = """
      globalThis.crypto = require('node:crypto').webcrypto;
      require(process.argv[1]);
      CMHistoryProtocol.seal(JSON.parse(process.argv[2]), process.argv[3], 'node',
        new Uint8Array(12)).then(value => process.stdout.write(JSON.stringify(value)));
    """
    result = subprocess.run(["node", "-e", code, str(script), json.dumps(ARGS), KEY],
                            capture_output=True, text=True, check=True)
    expected = seal_request(ARGS, KEY, "node", nonce=bytes(12))
    assert json.loads(result.stdout) == expected
    assert open_request(json.loads(result.stdout), KEY, "node") == ARGS


def test_browser_verifies_result_binding():
    from clawmetry.sync import encrypt_payload
    from clawmetry.history_protocol import result_envelope
    script = Path(__file__).parents[1] / "clawmetry/static/js/history-protocol.js"
    blob = encrypt_payload(result_envelope({"items": ["actual"]}, "f" * 64, "node"), KEY, compress=True)
    code = """
      globalThis.crypto = require('node:crypto').webcrypto;
      require(process.argv[1]);
      const raw = new Uint8Array(Buffer.from(process.argv[2], 'base64'));
      (async () => {
        const good = await CMHistoryProtocol.openResult(raw, process.argv[3], 'node', 'f'.repeat(64));
        let refused = false;
        try { await CMHistoryProtocol.openResult(raw, process.argv[3], 'other', 'f'.repeat(64)); }
        catch (_) { refused = true; }
        process.stdout.write(JSON.stringify({good,refused}));
      })().catch(e=>{process.stderr.write(String(e));process.exit(1);});
    """
    result = subprocess.run(["node", "-e", code, str(script), blob, KEY],
                            capture_output=True, text=True, check=True)
    assert json.loads(result.stdout) == {"good": {"items": ["actual"]}, "refused": True}
