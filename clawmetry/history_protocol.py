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
    # Protocol normalization legacy-base64-v1: freeze the established CPython
    # 3.12 permissive behavior. binascii changed padding semantics in 3.14;
    # interpreter upgrades must not change a protocol's cryptographic identity.
    try:
        source = (value + "==").encode("ascii").translate(bytes.maketrans(b"-_", b"+/"))
        alphabet = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
        clean = bytearray()
        quad = pads = 0
        for char in source:
            if char == 61:
                if quad >= 2:
                    pads += 1
                    if quad + pads >= 4:
                        break
                continue
            if char not in alphabet:
                continue
            pads = 0
            clean.append(char)
            quad = (quad + 1) % 4
        if quad == 1:
            raise ValueError("Invalid key encoding.")
        raw = base64.b64decode(bytes(clean) + b"=" * (-len(clean) % 4), validate=True)
        if len(raw) in (16, 24, 32):
            return raw
    except (ValueError, TypeError, UnicodeError):
        pass
    return hashlib.sha256(value.encode()).digest()


def result_key(value):
    """Canonical transport key prevents sync's runtime decoder changing identity."""
    return base64.urlsafe_b64encode(_key(value)).decode()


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
