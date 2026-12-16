"""Sealed quality reads and process-local authority; never a mutation token.

The only production mint caller is the authenticated heartbeat response handler.
Raw dictionaries, matching scope IDs and loopback are not authority.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
import re
import secrets
import threading
import time
import weakref

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from clawmetry.history_protocol import _key as normalize_key

PROTOCOL = 'quality-review/1'
MAX_ENVELOPE_BYTES = 16384
MAX_ARGS_BYTES = 8192
MAX_RESULT_BYTES = 1024 * 1024
ADMISSION_SECONDS = 75
LEASE_SECONDS = 15
CLOCK_TOLERANCE = 5
MANAGED_QUARANTINE = ADMISSION_SECONDS + LEASE_SECONDS + CLOCK_TOLERANCE
READS = frozenset({'capabilities', 'configs.list', 'feedback.list', 'datasets.list',
                  'datasets.get', 'examples.list', 'export.page', 'erasures.get'})
_SCOPE_KEYS = ('owner_id', 'node_id', 'generation')
_MINT = object()
_fences = weakref.WeakKeyDictionary()
_fence_lock = threading.Lock()


def _canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(',', ':'), allow_nan=False).encode()


def _derive(key, node, purpose):
    if not isinstance(node, str) or not 1 <= len(node) <= 256:
        raise ValueError('Choose a connected machine.')
    if not isinstance(key, str) or not key or len(key) > 4096:
        raise ValueError('Choose the machine encryption key.')
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None,
                info=('clawmetry/' + PROTOCOL + '/' + purpose + '/' + node).encode()).derive(normalize_key(key))


def key_epoch(key, node):
    return hmac.new(_derive(key, node, 'epoch'), b'key-epoch', hashlib.sha256).hexdigest()


def scope_epoch(key, node, scope):
    return hmac.new(_derive(key, node, 'epoch'), _canonical(_scope(scope)), hashlib.sha256).hexdigest()


def result_key(key, node):
    return base64.urlsafe_b64encode(_derive(key, node, 'result')).decode()


def _scope(value):
    if not isinstance(value, dict) or set(value) != set(_SCOPE_KEYS):
        raise ValueError('Choose the current quality workspace.')
    if any(not isinstance(value[k], str) or not 1 <= len(value[k]) <= 256 for k in _SCOPE_KEYS):
        raise ValueError('Choose the current quality workspace.')
    return {key: value[key] for key in _SCOPE_KEYS}


def validate_args(raw):
    allowed = set(_SCOPE_KEYS) | {'app_id', 'operation', 'id', 'version', 'cursor', 'limit', 'format'}
    if not isinstance(raw, dict) or set(raw) - allowed:
        raise ValueError('Send a supported quality read request.')
    result = _scope({key: raw.get(key) for key in _SCOPE_KEYS})
    app, operation = raw.get('app_id'), raw.get('operation')
    if (not isinstance(app, str) or not app.strip() or len(app) > 256
            or not isinstance(operation, str) or operation not in READS):
        raise ValueError('Choose an application and a supported quality read.')
    result.update(app_id=app, operation=operation)
    limit = raw.get('limit', 50)
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError('Choose a page size from 1 to 100.')
    result['limit'] = limit
    for key, maximum in [('id', 256), ('cursor', 4096)]:
        if key in raw:
            if not isinstance(raw[key], str) or not 1 <= len(raw[key]) <= maximum:
                raise ValueError('Refresh this quality view.')
            result[key] = raw[key]
    if operation in {'datasets.get', 'examples.list', 'export.page', 'erasures.get'} and not result.get('id'):
        raise ValueError('Choose the feedback, dataset or erasure record.')
    if 'version' in raw:
        if type(raw['version']) is not int or not 1 <= raw['version'] <= 2147483647:
            raise ValueError('Choose a recorded dataset version.')
        result['version'] = raw['version']
    if operation in {'examples.list', 'export.page'} and 'version' not in result:
        raise ValueError('Choose an explicit recorded dataset version.')
    if 'format' in raw:
        if operation != 'export.page' or not isinstance(raw['format'], str) or raw['format'] not in {'csv', 'jsonl'}:
            raise ValueError('Choose JSONL or CSV for this export.')
        result['format'] = raw['format']
    if len(_canonical(result)) > MAX_ARGS_BYTES:
        raise ValueError('The quality request exceeds its size limit.')
    return result


def _fingerprint(args, key, node):
    return hmac.new(_derive(key, node, 'mac'), _canonical(args), hashlib.sha256).hexdigest()


def validate_envelope(envelope):
    if not isinstance(envelope, dict) or set(envelope) != {'protocol', 'fingerprint', 'blob'}:
        raise ValueError('Refresh this quality view with an updated client.')
    if envelope['protocol'] != PROTOCOL:
        raise ValueError('Update this machine to read its quality workspace.')
    fp, blob = envelope['fingerprint'], envelope['blob']
    if not isinstance(fp, str) or not re.fullmatch('[a-f0-9]{64}', fp):
        raise ValueError('Refresh this quality view.')
    if (not isinstance(blob, str) or not 40 <= len(blob) <= MAX_ENVELOPE_BYTES
            or not re.fullmatch(r'[A-Za-z0-9_-]+={0,2}', blob)):
        raise ValueError('The quality request exceeds its size limit or is invalid.')
    return envelope


def _strict_json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('Duplicate request fields are not supported.')
            result[key] = value
        return result
    def reject_constant(value):
        raise ValueError('Use finite JSON numbers.')
    value = json.loads(raw, object_pairs_hook=pairs, parse_constant=reject_constant)
    # This rejects exponent overflow too, before any projection/normalization.
    _canonical(value)
    return value


def seal_request(args, key, node, nonce=None):
    args = validate_args(args)
    fingerprint = _fingerprint(args, key, node)
    nonce = secrets.token_bytes(12) if nonce is None else nonce
    if not isinstance(nonce, bytes) or len(nonce) != 12:
        raise ValueError('Use a 12-byte encryption nonce.')
    aad = _canonical([PROTOCOL, node, fingerprint])
    sealed = AESGCM(_derive(key, node, 'request')).encrypt(nonce, _canonical(args), aad)
    envelope = dict(protocol=PROTOCOL, fingerprint=fingerprint,
                    blob=base64.urlsafe_b64encode(nonce + sealed).decode().rstrip('='))
    return validate_envelope(envelope)


def open_request(envelope, key, node):
    try:
        env = validate_envelope(envelope)
        blob = base64.urlsafe_b64decode(env['blob'] + '=' * (-len(env['blob']) % 4))
        if len(blob) > MAX_ARGS_BYTES + 28:
            raise ValueError('size')
        raw = AESGCM(_derive(key, node, 'request')).decrypt(blob[:12], blob[12:],
                    _canonical([PROTOCOL, node, env['fingerprint']]))
        if len(raw) > MAX_ARGS_BYTES:
            raise ValueError('size')
        args = validate_args(_strict_json(raw))
        if not hmac.compare_digest(env['fingerprint'], _fingerprint(args, key, node)):
            raise ValueError('fingerprint')
        return args
    except Exception:
        # Never log plaintext content, selectors or crypto internals.
        raise ValueError('This quality request could not be verified. Refresh and try again.') from None


# Account API keys are machine-issued opaque bearers. These SHA256 values are
# existing lookup/configuration fingerprints, not stored password verifiers.
# Payload encryption keys are derived separately with purpose-separated HKDF.
def _config_binding(config):
    return hashlib.sha256(_canonical([config.get('node_id'),
        hashlib.sha256(str(config.get('api_key', '')).encode()).hexdigest(),
        key_epoch(config.get('encryption_key'), config.get('node_id'))])).hexdigest()


class ReadAuthority:
    """An expiring in-process capability, not a serializable API credential."""
    __slots__ = ('_scope', '_store', '_config', '_binding', '_expires')

    def __init__(self, token=None, *, store=None, config=None, scope=None, expires=None):
        if token is not _MINT:
            raise TypeError('Read authority requires authenticated heartbeat admission.')
        self._scope = _scope(scope)
        self._store = weakref.ref(store)
        self._config = config
        self._binding = _config_binding(config)
        self._expires = expires

    def verify(self, store):
        from clawmetry.quality_auth import current_scope, AuthorityError
        if (self._store() is not store or time.time() >= self._expires
                or self._binding != _config_binding(self._config)
                or current_scope(store) != self._scope):
            raise AuthorityError('Quality access changed. Refresh this workspace.')
        return dict(self._scope)


def _mint_authenticated_read(store, config, envelope, admission, *, query_id):
    """Private seam called only from the authenticated heartbeat response path.

    The cloud creates admission after fresh node/content authorization; it is
    never accepted from a local route, sealed args, or a generic method body.
    """
    expected = {'protocol', 'permission', 'node_id', 'owner_hash', 'fingerprint', 'query_id', 'expires_at'}
    if not isinstance(admission, dict) or set(admission) != expected:
        raise ValueError('This quality read has no verified admission.')
    expires = admission.get('expires_at')
    now = time.time()
    if (admission['protocol'] != PROTOCOL or admission['permission'] != 'read:content'
            or admission['node_id'] != config.get('node_id')
            or admission['owner_hash'] != hashlib.sha256(str(config.get('api_key', '')).encode()).hexdigest()
            or admission['query_id'] != query_id or not isinstance(query_id, str) or not query_id
            or admission['fingerprint'] != envelope.get('fingerprint')
            or type(expires) not in (int, float) or not math.isfinite(expires)
            or not now < expires <= now + ADMISSION_SECONDS + CLOCK_TOLERANCE):
        raise ValueError('This quality read admission expired or changed.')
    args = open_request(envelope, config.get('encryption_key'), config.get('node_id'))
    from clawmetry.quality_auth import current_scope
    scope = current_scope(store)
    if _scope({key: args[key] for key in _SCOPE_KEYS}) != scope:
        raise ValueError('This quality workspace belongs to another ownership generation.')
    authority = ReadAuthority(_MINT, store=store, config=config, scope=scope, expires=expires)
    return args, authority


def result_envelope(response, fingerprint, node, authority, key):
    scope = authority.verify(authority._store())
    if not isinstance(response, dict) or not isinstance(response.get('data'), dict):
        raise ValueError('The collector returned an invalid quality page.')
    data = response['data']
    now = time.time()
    # Errors carry no original plugin payload, prompts or backend diagnostics.
    # They still have a bounded authenticated lease, so a failed read returns a
    # useful result rather than leaving the hosted viewer waiting for a blob.
    status = response.get('status')
    if type(status) is int and 400 <= status <= 599:
        message = ('Quality access changed. Refresh this workspace.' if status == 403 else
                   'This quality record expired or changed. Refresh this workspace.' if status in (404, 409, 410, 412) else
                   'Quality review is unavailable on this collector. Check its connection and update it.')
        data = dict(protocol=PROTOCOL, message=message, expiry_verified=True,
                    earliest_source_expiry=0, valid_until=now + LEASE_SECONDS)
        response = dict(status=status, data=data)
    if data.get('expiry_verified') is not True or 'earliest_source_expiry' not in data:
        raise ValueError('The quality content expiry could not be verified.')
    source_expiry = data['earliest_source_expiry']
    lease = data.get('valid_until')
    if type(lease) not in (int, float) or not math.isfinite(lease):
        raise ValueError('The quality content lease could not be verified.')
    deadline = min(now + LEASE_SECONDS, lease, authority._expires)
    if type(source_expiry) not in (int, float) or not math.isfinite(source_expiry) or source_expiry < 0:
        raise ValueError('The quality source expiry could not be verified.')
    if source_expiry:
        deadline = min(deadline, source_expiry)
    if deadline <= now:
        raise ValueError('This quality page expired. Refresh the workspace.')
    result = dict(quality_binding=dict(protocol=PROTOCOL, node_id=node, fingerprint=fingerprint,
        key_epoch=key_epoch(key, node), scope_epoch=scope_epoch(key, node, scope),
        scope=scope, issued_at=now, valid_until=deadline), data=response)
    if len(_canonical(result)) > MAX_RESULT_BYTES:
        raise ValueError('The quality page exceeds its response limit.')
    return result


def validate_result(result, fingerprint, node, key, scope):
    if not isinstance(result, dict) or set(result) != {'quality_binding', 'data'}:
        raise ValueError('The quality result could not be verified.')
    binding = result['quality_binding']
    if (not isinstance(binding, dict) or binding.get('protocol') != PROTOCOL
            or binding.get('node_id') != node or binding.get('fingerprint') != fingerprint
            or binding.get('scope') != _scope(scope) or binding.get('key_epoch') != key_epoch(key, node)
            or binding.get('scope_epoch') != scope_epoch(key, node, scope)):
        raise ValueError('The machine, key or quality workspace changed. Refresh this view.')
    now = time.time()
    issued, until = binding.get('issued_at'), binding.get('valid_until')
    if (type(issued) not in (int, float) or type(until) not in (int, float)
            or not math.isfinite(issued) or not math.isfinite(until)
            or issued > now + CLOCK_TOLERANCE or not now < until <= issued + LEASE_SECONDS):
        raise ValueError('This quality page expired. Refresh this view.')
    return result['data']


def managed_read_deadline(store, scope):
    """Unknown replicas receive a fixed conservative fence once per live store."""
    identity = _canonical(_scope(scope))
    with _fence_lock:
        values = _fences.setdefault(store, {})
        if identity not in values:
            values[identity] = time.time() + MANAGED_QUARANTINE
        return values[identity]


def invalidate_managed_reads(store, scope):
    identity = _canonical(_scope(scope))
    with _fence_lock:
        values = _fences.setdefault(store, {})
        values[identity] = max(values.get(identity, 0), time.time() + MANAGED_QUARANTINE)
        return values[identity]


def descriptor(store, config, *, public=False):
    """Capability discovery; opaque epochs on heartbeat, scope only encrypted."""
    unavailable = dict(protocol=PROTOCOL, enabled=False,
        message='Connect a current collector with quality review enabled.')
    try:
        from clawmetry.quality_auth import current_scope
        from clawmetry.quality_bridge import entitled
        from clawmetry.extensions import handler_count
        if not entitled() or not handler_count('quality.read'):
            return unavailable
        scope = current_scope(store)
        key, node = config.get('encryption_key'), config.get('node_id')
        result = dict(protocol=PROTOCOL, enabled=True, key_epoch=key_epoch(key, node),
                      scope_epoch=scope_epoch(key, node, scope))
        if not public:
            result['scope'] = scope
        return result
    except Exception:
        return unavailable
