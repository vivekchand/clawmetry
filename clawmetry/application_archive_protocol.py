"""Bounded encrypted archive pages shared with the browser reader.

Uses the node key's established normalization, then domain-separated HKDF keys.
Only immutable ciphertext hashes and lifecycle metadata leave the machine.
"""
from __future__ import annotations

import gzip
import hashlib
import hmac
import json
import math
import re
import secrets
import time
import uuid
import zlib

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from clawmetry.history_protocol import _key
from clawmetry.application_archive_limits import ArchivePreparationBudgetError

PROTOCOL='application-archive/1'
MAGIC=b'CMAR1'
MAX_OBJECT_BYTES=4*1024*1024
MAX_JSON_BYTES=3*1024*1024
KINDS=frozenset({'catalog','application','day','minute','index','trace'})
_HEX=re.compile(r'^[a-f0-9]{64}$')


def _canonical(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()


def _data(value):
    # Escape arbitrary recorded Unicode into valid UTF-8 JSON, including a
    # malformed surrogate received from a nonconforming instrumentation client.
    return json.dumps(value,ensure_ascii=True,sort_keys=True,separators=(',',':'),allow_nan=False).encode()


def _derive(secret,node_id,purpose):
    if not isinstance(secret,str) or not 1<=len(secret)<=4096:
        raise ValueError('Unlock this machine with its archive key.')
    if not isinstance(node_id,str) or not re.fullmatch(r'[A-Za-z0-9_.:+-]{1,200}',node_id):
        raise ValueError('Choose a valid archived machine.')
    return HKDF(algorithm=hashes.SHA256(),length=32,salt=None,
                info=('clawmetry/'+PROTOCOL+'/'+purpose+'/'+node_id).encode()).derive(_key(secret))


def key_version(secret,node_id):
    return hmac.new(_derive(secret,node_id,'identity'),b'key-version',hashlib.sha256).hexdigest()


class ArchiveCipher:
    def __init__(self,secret,node_id,binding):
        self.node_id=node_id
        self.key_version=key_version(secret,node_id)
        try:
            self.scope_id=str(uuid.UUID(binding['scope_id']))
            self.epoch=str(uuid.UUID(binding['epoch']))
            if (self.scope_id!=binding['scope_id'] or self.epoch!=binding['epoch']
                    or binding['key_version']!=self.key_version):
                raise ValueError('binding')
        except (ValueError,TypeError,KeyError,AttributeError):
            raise ValueError('This archive needs the key used by its publishing machine.') from None
        self._content=_derive(secret,node_id,'content/'+self.scope_id+'/'+self.epoch)
        self._index=_derive(secret,node_id,'index/'+self.scope_id+'/'+self.epoch)

    def index_key(self,*parts):
        if not parts or any(not isinstance(part,str) or len(part)>1024 for part in parts):
            raise ValueError('Invalid encrypted archive index.')
        return hmac.new(self._index,_canonical([self.scope_id,self.epoch,*parts]),hashlib.sha256).hexdigest()

    def _aad(self,kind):
        if kind not in KINDS:
            raise ValueError('Unsupported archive page.')
        return _canonical([PROTOCOL,self.node_id,self.scope_id,self.epoch,self.key_version,kind])

    def seal(self,kind,data,*,expires_at,nonce=None):
        if not isinstance(data,dict):
            raise ValueError('Archive pages must contain a structured document.')
        if expires_at is not None and (isinstance(expires_at,bool) or not isinstance(expires_at,(int,float)) or not math.isfinite(expires_at)):
            raise ValueError('Invalid archive expiry.')
        raw=_data({'protocol':PROTOCOL,'node_id':self.node_id,'scope_id':self.scope_id,
                   'epoch':self.epoch,'key_version':self.key_version,'kind':kind,
                   'expires_at':expires_at,'data':data})
        if len(raw)>MAX_JSON_BYTES:
            raise ArchivePreparationBudgetError('The archive page exceeds its uncompressed limit.')
        nonce=secrets.token_bytes(12) if nonce is None else nonce
        if not isinstance(nonce,bytes) or len(nonce)!=12:
            raise ValueError('Invalid archive nonce.')
        blob=MAGIC+nonce+AESGCM(self._content).encrypt(nonce,gzip.compress(raw,mtime=0),self._aad(kind))
        if len(blob)>MAX_OBJECT_BYTES:
            raise ArchivePreparationBudgetError('The archive page exceeds its encrypted limit.')
        return {'object_id':hashlib.sha256(blob).hexdigest(),'ciphertext':blob,'expires_at':expires_at}

    def open(self,kind,object_id,blob,*,now=None):
        try:
            if (not isinstance(object_id,str) or not _HEX.fullmatch(object_id) or not isinstance(blob,bytes)
                    or not 33<=len(blob)<=MAX_OBJECT_BYTES or blob[:5]!=MAGIC
                    or not hmac.compare_digest(hashlib.sha256(blob).hexdigest(),object_id)):
                raise ValueError('object')
            compressed=AESGCM(self._content).decrypt(blob[5:17],blob[17:],self._aad(kind))
            decoder=zlib.decompressobj(16+zlib.MAX_WBITS)
            raw=decoder.decompress(compressed,MAX_JSON_BYTES+1)
            if len(raw)>MAX_JSON_BYTES or not decoder.eof or decoder.unconsumed_tail or decoder.unused_data:
                raise ValueError('compression')
            def reject_constant(_value):
                raise ValueError('Non-JSON numeric constant.')
            value=json.loads(raw,parse_constant=reject_constant)
            if (not isinstance(value,dict) or set(value)!={'protocol','node_id','scope_id','epoch','key_version','kind','expires_at','data'}
                    or value['protocol']!=PROTOCOL or value['node_id']!=self.node_id or value['scope_id']!=self.scope_id
                    or value['epoch']!=self.epoch or value['key_version']!=self.key_version or value['kind']!=kind
                    or not isinstance(value['data'],dict)):
                raise ValueError('binding')
            expiry=value['expires_at']
            if expiry is not None and (isinstance(expiry,bool) or not isinstance(expiry,(int,float)) or not math.isfinite(expiry)
                                       or expiry<=(time.time() if now is None else now)):
                raise ValueError('expiry')
            return value
        except Exception:
            raise ValueError('This archived page could not be verified or has expired. Refresh its history.') from None
