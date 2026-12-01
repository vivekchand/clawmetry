"""Bounded archive HTTP transport; explicit opt-in is enforced by its caller."""
from __future__ import annotations

import json
import os
import re
import math
import urllib.error
import urllib.parse
import urllib.request

from clawmetry.application_archive_protocol import key_version,MAX_OBJECT_BYTES

_API='/api/cloud/application-archives'
_HASH=re.compile(r'^[a-f0-9]{64}$')
_NODE=re.compile(r'^[A-Za-z0-9_.:+-]{1,200}$')
_REV=re.compile(r'^(0|[1-9][0-9]{0,17})$')


def _valid(value,pattern):
    if not isinstance(value,str) or not pattern.fullmatch(value):
        raise ValueError('Invalid opaque archive request identity.')
    return value


class ArchiveTransportError(Exception):
    def __init__(self,status=0,*,reason=None,retention_days=None):
        self.status=status
        self.reason=reason
        self.retention_days=retention_days
        super().__init__('Encrypted history could not complete its request. Try again shortly.')


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None


class ArchiveClient:
    def __init__(self,config_provider,endpoint,*,binding=None,opener=None):
        self.config_provider=config_provider
        self.endpoint=endpoint.rstrip('/')
        parts=urllib.parse.urlsplit(self.endpoint)
        if (parts.scheme not in ('http','https') or not parts.hostname or parts.username or parts.password
                or parts.path not in ('','/') or parts.query or parts.fragment
                or (parts.scheme=='http' and parts.hostname not in ('127.0.0.1','localhost','::1'))):
            raise ValueError('Choose a secure archive destination.')
        self.binding=dict(binding) if binding else None
        self.opener=opener or urllib.request.build_opener(_NoRedirect())

    def _config(self):
        from clawmetry.config import cloud_egress_enabled
        from clawmetry.endpoints import ingest_url
        from clawmetry.sync import content_egress_permitted
        config=self.config_provider()
        if ingest_url()!=self.endpoint:raise ArchiveTransportError(409)
        if (not cloud_egress_enabled(config) or os.environ.get('CLAWMETRY_OFFLINE','').strip().lower() in {'1','true','yes','on'}
                or not content_egress_permitted(config.get('encryption_key'),_API)):
            raise ArchiveTransportError()
        _valid(config.get('node_id'),_NODE)
        token=config.get('api_key')
        if not isinstance(token,str) or len(token)>4096 or any(ord(c)<32 or ord(c)==127 for c in token):
            raise ArchiveTransportError()
        if self.binding:
            if (self.binding.get('node_id')!=config.get('node_id') or self.binding.get('endpoint')!=self.endpoint
                    or self.binding.get('key_version')!=key_version(config['encryption_key'],config['node_id'])):
                raise ArchiveTransportError(409)
        return config

    def _send(self,method,path,*,body=None,headers=None):
        config=self._config()  # every network operation rechecks live egress/key/source state
        if not path.startswith(_API+'/') and path!=_API:
            raise ValueError('Invalid archive request.')
        if body is not None and (not isinstance(body,bytes) or len(body)>MAX_OBJECT_BYTES):
            raise ValueError('The encrypted archive page exceeds its request limit.')
        request=urllib.request.Request(self.endpoint+path,data=body,method=method,
            headers={'Authorization':'Bearer '+config['api_key'],'Accept':'application/json',**(headers or {})})
        try:
            with self.opener.open(request,timeout=15) as response:
                value=response.read(65537)
                if len(value)>65536:raise ArchiveTransportError(413)
                result=json.loads(value)
                if not isinstance(result,dict):raise ArchiveTransportError()
                return result
        except urllib.error.HTTPError as error:
            code=error.code;reason=None;days=None
            try:
                if code in (409,429):
                    raw=error.read(4097)
                    value=json.loads(raw) if len(raw)<=4096 else {}
                    if code==429 and isinstance(value,dict) and value.get('reason')=='archive_capacity':
                        reason='archive_capacity'
                    candidate=value.get('current_retention_days') if isinstance(value,dict) else None
                    if code==409 and isinstance(value,dict) and value.get('reason')=='retention_reprepare' and type(candidate) is int and 1<=candidate<=3650:
                        reason='retention_reprepare';days=candidate
            except Exception:
                pass
            finally:error.close()
            raise ArchiveTransportError(code,reason=reason,retention_days=days) from None
        except (OSError,ValueError,TypeError):
            raise ArchiveTransportError() from None

    def consent(self):
        return self._send('GET',_API+'/consent')['consent_version']

    def enable(self,node_id,version,*,consent_version,restart=False,expected_epoch=None):
        # Never fetch new consent or retry a conflict automatically. This call
        # belongs to a fresh explicit user intent in CLI/settings.
        _valid(node_id,_NODE);_valid(version,_HASH)
        from uuid import UUID
        if not isinstance(consent_version,str) or str(UUID(consent_version))!=consent_version:
            raise ValueError('Refresh archive consent before enabling it.')
        if type(restart) is not bool:raise ValueError('Invalid archive consent.')
        if expected_epoch is not None and (not isinstance(expected_epoch,str) or str(UUID(expected_epoch))!=expected_epoch):
            raise ValueError('Invalid archive epoch.')
        body=json.dumps({'node_id':node_id,'key_version':version,'consent_version':consent_version,
                         'restart':restart,'expected_epoch':expected_epoch}).encode()
        return self._send('POST',_API+'/enable',body=body,headers={'Content-Type':'application/json'})

    def _path(self):
        if not self.binding:raise ArchiveTransportError()
        from uuid import UUID
        scope=str(UUID(self.binding['scope_id']));epoch=str(UUID(self.binding['epoch']))
        return _API+'/'+scope+'/'+epoch

    def scope(self):
        return self._send('GET',self._path().rsplit('/',1)[0])

    def upload(self,obj):
        from hashlib import sha256
        data=obj['ciphertext'];oid=_valid(obj['object_id'],_HASH)
        expiry=obj['expires_at']
        if expiry is not None and (type(expiry) not in (int,float) or not math.isfinite(expiry)):
            raise ValueError('Invalid archive expiry.')
        if not isinstance(data,bytes) or sha256(data).hexdigest()!=oid:
            raise ValueError('The prepared archive page changed.')
        return self._send('PUT',self._path()+'/objects/'+oid,body=data,
            headers={'Content-Type':'application/octet-stream','X-Archive-Expires-At':'none' if obj['expires_at'] is None else str(obj['expires_at'])})

    def publish(self,object_id,expected_revision):
        _valid(object_id,_HASH);_valid(expected_revision,_REV)
        body=json.dumps({'object_id':object_id,'expected_revision':expected_revision}).encode()
        return self._send('POST',self._path()+'/publish',body=body,headers={'Content-Type':'application/json'})

    def retire(self,object_id,after_revision):
        _valid(object_id,_HASH);_valid(after_revision,_REV)
        body=json.dumps({'after_revision':after_revision}).encode()
        return self._send('DELETE',self._path()+'/objects/'+object_id,body=body,headers={'Content-Type':'application/json'})
