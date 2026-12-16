"""Typed quality transport. Mutation operations never enter generic read RPC."""
from __future__ import annotations

import hmac
import http.client
import json
import logging
from pathlib import Path

READS = frozenset({"configs.list", "feedback.list", "datasets.list", "datasets.get", "examples.list", "export.page", "capabilities", "erasures.get"})
COMMANDS = frozenset({"configs.create", "configs.update", "feedback.create", "feedback.update", "feedback.retract",
    "datasets.create", "datasets.rename", "examples.manual", "examples.edit", "examples.remove", "splits.set",
    "capture.preview", "capture.commit", "import.preview", "import.commit", "erasure.preview", "erasure.commit",
    "sources.preview", "sources.bind"})
MAX_BYTES = 1024*1024
UNAVAILABLE = {"status":503, "data":{"error":"quality_unavailable", "message":"Start the collector with ClawMetry Pro to use local quality authoring."}}
log = logging.getLogger(__name__)
_REQUEST_PUBLIC_MESSAGES = {
    "invalid_request":"The quality request could not be validated. Check the fields and retry.",
    "too_large":"The quality request exceeds its size limit.",
    "duplicate_fields":"Duplicate JSON fields are not supported.",
    "nonfinite":"Use finite JSON numbers.",
    "too_deep":"The quality request is nested too deeply.",
    "invalid_json":"Send a valid structured JSON request.",
    "reads_only":"Quality review only supports declared reads.",
    "read_scope":"Choose the quality owner, node, generation and application.",
}


class QualityRequestError(ValueError):
    """Server-authored validation codes with canonical public messages."""
    def __init__(self,code):
        self.code=code if isinstance(code,str) and code in _REQUEST_PUBLIC_MESSAGES else "invalid_request"
        super().__init__(_REQUEST_PUBLIC_MESSAGES[self.code])

    @property
    def public_message(self):
        return request_error_message(self)


def request_error_message(error):
    if type(error) is QualityRequestError and isinstance(error.code,str):
        return _REQUEST_PUBLIC_MESSAGES.get(error.code,_REQUEST_PUBLIC_MESSAGES["invalid_request"])
    log.warning("Quality request validation failed (%s).",type(error).__name__[:64])
    return _REQUEST_PUBLIC_MESSAGES["invalid_request"]


def _valid_result(result):
    return (isinstance(result,dict) and type(result.get("status")) is int and
            100<=result["status"]<=599 and isinstance(result.get("data"),dict) and
            ("etag" not in result or isinstance(result["etag"],str) and len(result["etag"])<=256
             and "\r" not in result["etag"] and "\n" not in result["etag"]))


def request_json(request, limit=MAX_BYTES):
    raw=request.stream.read(limit+1)
    if len(raw)>limit:
        raise QualityRequestError("too_large")
    def pairs(items):
        result={}
        for key,value in items:
            if key in result:raise QualityRequestError("duplicate_fields")
            result[key]=value
        return result
    def constant(value):
        raise QualityRequestError("nonfinite")
    try:
        value=json.loads(raw,object_pairs_hook=pairs,parse_constant=constant)
        def depth(item,level=0):
            if level>20:raise QualityRequestError("too_deep")
            if isinstance(item,dict):
                for child in item.values():depth(child,level+1)
            elif isinstance(item,list):
                for child in item:depth(child,level+1)
        depth(value)
        return value
    except QualityRequestError:
        raise
    except (UnicodeError,RecursionError,ValueError):
        raise QualityRequestError("invalid_json") from None


def entitled():
    from clawmetry.entitlements import get_entitlement
    return get_entitlement().allows_feature("eval_suite")


def dispatch(store, operation, args, context=None, *, read=False, scope=None):
    from clawmetry import local_store, extensions
    from clawmetry.quality_auth import verify_actor_context, verify_read_scope, AuthorityError, public_authority_message
    if not isinstance(operation,str) or operation not in (READS if read else COMMANDS):
        return {"status":400,"data":{"message":"This quality operation is not supported."}}
    if not isinstance(args,dict):
        return {"status":400,"data":{"message":"Send structured quality arguments."}}
    if not entitled():
        return {"status":402,"data":{"error":"upgrade_required", "feature":"eval_suite"}}
    if not local_store.is_writer_owner() or getattr(store,"_read_only",True):
        return UNAVAILABLE.copy()
    try:
        if read:
            verify_read_scope(scope,store)
        else:
            verify_actor_context(context,store)
    except AuthorityError as exc:
        return {"status":403,"data":{"message":public_authority_message(exc)}}
    result = extensions.call("quality.read" if read else "quality.command", {
        "store":store,"operation":operation,"args":args,"context":context,"scope":scope}, default=None)
    if not _valid_result(result):
        return UNAVAILABLE.copy()
    try:
        if len(json.dumps(result,allow_nan=False).encode()) > MAX_BYTES:
            return {"status":413,"data":{"message":"The quality response exceeds its page limit."}}
    except (ValueError,TypeError,RecursionError):
        return UNAVAILABLE.copy()
    return result


def daemon_request(operation,args=None,context=None, *, read=False,scope=None):
    """No direct-writer fallback, even when the daemon is unavailable."""
    from clawmetry.local_server import discovery_serves_this_db
    from routes.local_query import _DISCOVERY_PATH
    from clawmetry.quality_auth import _read_private,AuthorityError
    try:
        discovery = _read_private(Path(_DISCOVERY_PATH))
    except (AuthorityError,OSError,ValueError,TypeError,RecursionError):
        return UNAVAILABLE.copy()
    if not isinstance(discovery,dict) or not discovery or not discovery_serves_this_db(discovery):
        return UNAVAILABLE.copy()
    port,token=discovery.get("port"),discovery.get("token")
    if (type(port) is not int or not 1<=port<=65535 or not isinstance(token,str)
            or not 1<=len(token)<=256 or any(not 33<=ord(char)<=126 for char in token)):
        return UNAVAILABLE.copy()
    payload = dict(operation=operation,args=args or {},context=context,read=read,scope=scope)
    try:
        raw = json.dumps(payload,allow_nan=False).encode()
    except (ValueError,TypeError,RecursionError):
        return {"status":400,"data":{"message":"Send a valid structured quality request."}}
    if len(raw)>MAX_BYTES:
        return {"status":413,"data":{"message":"The quality request exceeds its size limit."}}
    connection=None
    try:
        # A fixed socket/path ignores environment proxies and never follows a
        # redirect carrying the daemon bearer or the local owner's proof.
        connection=http.client.HTTPConnection("127.0.0.1",port,timeout=15)
        connection.request("POST","/__quality__/command",body=raw,
            headers={"Authorization":"Bearer "+token,"Content-Type":"application/json"})
        response=connection.getresponse()
        if response.status!=200:
            return UNAVAILABLE.copy()
        data=response.read(MAX_BYTES+1)
        result=json.loads(data) if len(data)<=MAX_BYTES else None
        return result if _valid_result(result) else UNAVAILABLE.copy()
    except (OSError,ValueError,TypeError,RecursionError,http.client.HTTPException):
        return UNAVAILABLE.copy()
    finally:
        if connection is not None:
            try:connection.close()
            except (OSError,http.client.HTTPException):pass


def install_daemon_route(app):
    from flask import request, jsonify
    from clawmetry import local_server, local_store
    from clawmetry.quality_auth import exchange_nonce, verify_actor_context, AuthorityError, current_scope, rotate_nonce, LocalReadAuthority, verify_read_scope, public_authority_message
    @app.route("/__quality__/command",methods=["POST"])
    def quality_private_command():
        token=local_server.get_token()
        if (not token or not local_store.is_writer_owner() or request.remote_addr not in ("127.0.0.1","::1")
                or not hmac.compare_digest(request.headers.get("Authorization",""),"Bearer "+token)):
            return jsonify({"message":"Collector authentication is required."}),401
        if not entitled():
            return jsonify({"status":402,"data":{"error":"upgrade_required","feature":"eval_suite"}})
        store=local_store.get_store(read_only=False)
        try:
            # Recheck writer/database/generation authority before reading a body.
            current_scope(store)
        except AuthorityError as exc:
            return jsonify({"status":403,"data":{"message":public_authority_message(exc)}})
        if request.content_length is None or request.content_length>MAX_BYTES:
            return jsonify({"message":"The quality request exceeds its size limit."}),413
        try:
            payload=request_json(request)
        except ValueError as exc:
            return jsonify({"status":400,"data":{"message":request_error_message(exc)}})
        if not isinstance(payload,dict) or set(payload)-{"operation","args","context","read","scope"}:
            return jsonify({"status":400,"data":{"message":"Send a structured quality request."}})
        if (not isinstance(payload.get("args",{}),dict) or
                not isinstance(payload.get("read",False),bool)):
            return jsonify({"status":400,"data":{"message":"Send structured quality arguments."}})
        operation=payload.get("operation")
        if not isinstance(operation,str) or operation not in READS|COMMANDS|{"auth.exchange","auth.scope","auth.rotate"}:
            return jsonify({"status":400,"data":{"message":"This quality operation is not supported."}})
        try:
            if operation=="auth.rotate":
                if not entitled():raise AuthorityError("Local quality authoring is unavailable.")
                rotate_nonce()
                return jsonify({"status":200,"data":{"ready":True}})
            if operation=="auth.exchange":
                args=payload.get("args") or {}
                if set(args)!={"nonce","origin"} or not entitled():
                    raise AuthorityError("Local quality authoring is unavailable.")
                return jsonify({"status":200,"data":exchange_nonce(args["nonce"],args["origin"])})
            if operation=="auth.scope":
                actor=verify_actor_context(payload.get("context"),store)
                return jsonify({"status":200,"data":actor})
            if payload.get("read") is True:
                authority=LocalReadAuthority(payload.get("context"),store)
                expected=verify_read_scope(authority,store)
                requested=payload.get("scope")
                if requested is not None and (not isinstance(requested,dict) or any(requested.get(k)!=v for k,v in expected.items())):
                    raise AuthorityError("This quality request belongs to another ownership generation.")
                payload["scope"]=authority
            return jsonify(dispatch(store,operation,payload.get("args") or {},payload.get("context"),
                read=payload.get("read") is True,scope=payload.get("scope")))
        except AuthorityError as exc:
            return jsonify({"status":403,"data":{"message":public_authority_message(exc)}})
