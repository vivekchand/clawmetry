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
      require(require('node:path').join(require('node:path').dirname(process.argv[1]),'node-key.js'));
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
    from clawmetry.history_protocol import result_envelope, result_key
    script = Path(__file__).parents[1] / "clawmetry/static/js/history-protocol.js"
    blob = encrypt_payload(result_envelope({"items": ["actual"]}, "f" * 64, "node"), result_key(KEY), compress=True)
    code = """
      globalThis.crypto = require('node:crypto').webcrypto;
      require(require('node:path').join(require('node:path').dirname(process.argv[1]),'node-key.js'));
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


def test_shared_browser_key_normalization_matches_established_python_decoder():
    """Deterministic padding/noise corpus includes accepted legacy node keys."""
    import random
    from clawmetry.history_protocol import _key
    rng = random.Random(20261201)
    values = ['clé 🔑', 'a', 'AAAA=', '====', '==AA==more', '\x00\x7f']
    for size in (16, 24, 32):
        base = base64.urlsafe_b64encode(bytes(range(size))).decode()
        values.extend([base, base.rstrip('='), '!' + base, '=' + base, base + 'extra'])
        for _ in range(120):
            value = base
            for _ in range(rng.randrange(1, 8)):
                at = rng.randrange(len(value) + 1)
                value = value[:at] + rng.choice(['=', '==', '!', ' ', '\n', '\x00', 'é', '_', 'A']) + value[at:]
            values.append(value)
    script = Path(__file__).parents[1] / 'clawmetry/static/js/node-key.js'
    code = """
      globalThis.crypto=require('node:crypto').webcrypto;require(process.argv[1]);
      const values=JSON.parse(require('node:fs').readFileSync(0,'utf8'));
      Promise.all(values.map(async v=>Buffer.from(await CMNodeKey.normalize(v)).toString('hex')))
        .then(v=>process.stdout.write(JSON.stringify(v)));
    """
    result = subprocess.run(['node', '-e', code, str(script)], input=json.dumps(values),
                            capture_output=True, text=True, check=True, timeout=10)
    assert json.loads(result.stdout) == [_key(value).hex() for value in values]


def test_node_key_helper_is_served_before_history_crypto():
    root = Path(__file__).parents[1]
    template = (root / 'dashboard.py').read_text()
    assert template.index("filename='js/node-key.js'") < template.index("filename='js/history-protocol.js'")


def test_protocol_normalization_is_pinned_independently_of_python_version():
    from clawmetry.history_protocol import _key, result_key
    for size in (16, 24, 32):
        raw=bytes(range(size))
        key=base64.urlsafe_b64encode(raw).decode()
        assert _key('!'+key)==raw
        assert _key(key.rstrip('='))==raw
        if size in (16,32):
            assert _key(key+'ignored')==raw
        assert _key(result_key('!'+key))==raw


@pytest.mark.parametrize('key',['!AAECAwQFBgcICQoLDA0ODw==',
                              'AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8=ignored'])
def test_history_result_uses_versioned_key_with_existing_sync_cipher(key):
    from clawmetry.history_protocol import result_envelope, result_key
    from clawmetry.sync import encrypt_payload
    script=Path(__file__).parents[1]/'clawmetry/static/js/history-protocol.js'
    blob=encrypt_payload(result_envelope({'items':['recorded']},'f'*64,'node'),result_key(key),compress=True)
    code="""
      globalThis.crypto=require('node:crypto').webcrypto;
      require(require('node:path').join(require('node:path').dirname(process.argv[1]),'node-key.js'));
      require(process.argv[1]);
      CMHistoryProtocol.openResult(new Uint8Array(Buffer.from(process.argv[2],'base64')),
        process.argv[3],'node','f'.repeat(64)).then(v=>process.stdout.write(JSON.stringify(v)));
    """
    result=subprocess.run(['node','-e',code,str(script),blob,key],capture_output=True,text=True,check=True,timeout=10)
    assert json.loads(result.stdout)=={'items':['recorded']}
