"""Sealed historical query arguments; the relay sees only opaque routing data."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

PROTOCOL = "application-history/1"
MAX_ENVELOPE_BYTES = 16384


def _key(value):
    # Match the existing node key normalization without importing sync's engine.
    try:
        raw = base64.urlsafe_b64decode(value + "==")
        if len(raw) in (16, 24, 32):
            return raw
    except (ValueError, TypeError):
        pass
    return hashlib.sha256(value.encode()).digest()


def _canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"), allow_nan=False).encode()


def _mac_key(key, node_id):
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None,
                info=("clawmetry/" + PROTOCOL + "/mac/" + node_id).encode()).derive(_key(key))


def _fingerprint(args, key, node_id):
    return hmac.new(_mac_key(key, node_id), _canonical(args), hashlib.sha256).hexdigest()


def validate_envelope(envelope):
    if not isinstance(envelope, dict) or set(envelope) != {"protocol", "fingerprint", "blob"}:
        raise ValueError("Refresh this history view with an updated client.")
    if envelope["protocol"] != PROTOCOL:
        raise ValueError("Update this node to view application history.")
    if not isinstance(envelope["fingerprint"], str) or not re.fullmatch(r"[a-f0-9]{64}", envelope["fingerprint"]):
        raise ValueError("Refresh this history view.")
    blob = envelope["blob"]
    if not isinstance(blob, str) or not 40 <= len(blob) <= MAX_ENVELOPE_BYTES or not re.fullmatch(r"[A-Za-z0-9_-]+={0,2}", blob):
        raise ValueError("Refresh this history view.")
    return envelope


def seal_request(args, key, node_id, nonce=None):
    from clawmetry.application_history import validate_args
    normalized = validate_args(args)
    fp = _fingerprint(normalized, key, node_id)
    nonce = nonce if nonce is not None else secrets.token_bytes(12)
    aad = _canonical([PROTOCOL, node_id, fp])
    ciphertext = AESGCM(_key(key)).encrypt(nonce, _canonical(normalized), aad)
    return dict(protocol=PROTOCOL, fingerprint=fp,
                blob=base64.urlsafe_b64encode(nonce + ciphertext).decode().rstrip("="))


def open_request(envelope, key, node_id):
    from clawmetry.application_history import validate_args
    env = validate_envelope(envelope)
    aad = _canonical([PROTOCOL, node_id, env["fingerprint"]])
    try:
        encoded = env["blob"]
        blob = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
        raw = AESGCM(_key(key)).decrypt(blob[:12], blob[12:], aad)
        args = validate_args(json.loads(raw))
        if not hmac.compare_digest(env["fingerprint"], _fingerprint(args, key, node_id)):
            raise ValueError("fingerprint")
        return args
    except Exception:
        # Never log decrypted args or ciphertext validation internals.
        raise ValueError("The history request could not be verified. Refresh and try again.") from None


def result_envelope(data, fingerprint, node_id):
    return dict(history_binding=dict(protocol=PROTOCOL, node_id=node_id,
                                    fingerprint=fingerprint), data=data)
