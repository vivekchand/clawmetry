"""Verified local OS-owner authority for quality commands.

No loopback fallback. The daemon owns nonce/session verification; callers only
carry opaque proof. Files contain authentication metadata, never quality data.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import logging
import os
from pathlib import Path
import secrets
import stat
import threading
import time
from urllib.parse import urlsplit

COOKIE = "cm_quality_session"
TTL = 1800
_authority = None
_lock = threading.RLock()
log = logging.getLogger(__name__)

_AUTH_PUBLIC_MESSAGES = {
    "unavailable":"Local quality authority could not be verified. Restart the collector.",
    "windows_account":"The Windows account could not be verified.",
    "windows_owner":"The Windows owner could not be verified.",
    "windows_directory":"The private Windows directory could not be protected.",
    "windows_permissions":"The private Windows permissions could not be verified.",
    "windows_apply":"The private Windows permissions could not be applied.",
    "windows_file_permissions":"The Windows file permissions could not be verified.",
    "windows_file_owner":"The Windows file is not restricted to its owner.",
    "windows_inspect":"The Windows permissions could not be inspected.",
    "windows_other_account":"Another Windows account can access this file.",
    "linked_file":"Quality authority cannot use a linked file or directory.",
    "ordinary_file":"Quality authority requires an ordinary private file.",
    "private_owner":"Quality authority files must be accessible only to their OS owner.",
    "file_changed":"Quality authority file changed during verification.",
    "permissions_changed":"Quality authority permissions changed.",
    "start_collector":"Start the collector before opening local quality authoring.",
    "invalid_identity":"The local quality ownership record is invalid.",
    "foreign_installation":"This quality authority belongs to another installation or OS owner.",
    "restart_collector":"Local quality authority is unavailable. Restart the collector.",
    "generation_changed":"The quality ownership generation changed. Open a new local session.",
    "writer_required":"Quality commands require the collector writer.",
    "database_mismatch":"The collector database does not match this quality authority.",
    "ordinary_database":"Quality review requires an ordinary owned database file.",
    "private_database":"Quality review requires a database protected from other OS writers.",
    "setup_expired":"This local setup link expired or was already used. Run clawmetry quality again.",
    "session_capacity":"Too many local review sessions are open. Wait for one to expire.",
    "session_required":"Open a verified local quality session.",
    "session_expired":"Your local quality session expired. Run clawmetry quality again.",
    "dashboard_origin":"Open quality authoring from this dashboard address.",
    "direct_browser":"Quality authoring requires a direct local browser connection.",
    "content_authority":"Verified quality content read authority is required.",
    "foreign_generation":"This quality request belongs to another ownership generation.",
    "localhost_url":"Use a direct localhost dashboard URL.",
    "foreign_database":"The collector serves a different database.",
    "setup_unavailable":"The collector could not create a new local setup link.",
    "setup_restart":"Restart the collector to create a new local setup link.",
    "authoring_unavailable":"Local quality authoring is unavailable.",
    "access_changed":"Quality access changed. Refresh this workspace.",
}
_AUTH_MESSAGE_CODES = {message:code for code,message in _AUTH_PUBLIC_MESSAGES.items()}


class AuthorityError(ValueError):
    """Finite public domain errors, never arbitrary underlying exception text."""
    def __init__(self,message=None):
        code = (_AUTH_MESSAGE_CODES.get(message) or
                (message if message in _AUTH_PUBLIC_MESSAGES else None)) if isinstance(message,str) else None
        self.code = code or "unavailable"
        super().__init__(_AUTH_PUBLIC_MESSAGES[self.code])
        if code is None:
            log.warning("Unrecognized local quality authority failure.")

    @property
    def public_message(self):
        return public_authority_message(self)


def public_authority_message(error):
    code = error.code if type(error) is AuthorityError and isinstance(error.code,str) else "unavailable"
    return _AUTH_PUBLIC_MESSAGES.get(code,_AUTH_PUBLIC_MESSAGES["unavailable"])


def _windows_security(path=None, restrict=False):
    """Use native owner/DACL APIs. Unknown ACE types fail closed."""
    import ctypes as c
    from ctypes import wintypes as w
    adv, kernel = c.WinDLL("advapi32", use_last_error=True), c.WinDLL("kernel32", use_last_error=True)
    ptr = c.c_void_p
    kernel.GetCurrentProcess.restype = w.HANDLE
    kernel.CloseHandle.argtypes = [w.HANDLE]
    kernel.LocalFree.argtypes, kernel.LocalFree.restype = [ptr], ptr
    adv.OpenProcessToken.argtypes = [w.HANDLE, w.DWORD, c.POINTER(w.HANDLE)]
    adv.GetTokenInformation.argtypes = [w.HANDLE, c.c_int, ptr, w.DWORD, c.POINTER(w.DWORD)]
    adv.ConvertSidToStringSidW.argtypes = [ptr, c.POINTER(w.LPWSTR)]
    token, needed = w.HANDLE(), w.DWORD()
    if not adv.OpenProcessToken(kernel.GetCurrentProcess(), 8, c.byref(token)):
        raise AuthorityError("The Windows account could not be verified.")
    def sid_text(sid):
        text = w.LPWSTR()
        if not adv.ConvertSidToStringSidW(sid, c.byref(text)):
            raise AuthorityError("The Windows owner could not be verified.")
        try:
            return text.value
        finally:
            kernel.LocalFree(c.cast(text, ptr))
    try:
        adv.GetTokenInformation(token, 1, None, 0, c.byref(needed))
        buf = c.create_string_buffer(needed.value)
        if not adv.GetTokenInformation(token, 1, buf, needed, c.byref(needed)):
            raise AuthorityError("The Windows account could not be verified.")
        me = sid_text(c.cast(buf, c.POINTER(ptr))[0])
    finally:
        kernel.CloseHandle(token)
    if path is None:
        return me
    adv.GetNamedSecurityInfoW.argtypes = [w.LPWSTR, c.c_int, w.DWORD, c.POINTER(ptr), c.POINTER(ptr), c.POINTER(ptr), c.POINTER(ptr), c.POINTER(ptr)]
    adv.GetNamedSecurityInfoW.restype = w.DWORD
    adv.GetAce.argtypes = [ptr, w.DWORD, c.POINTER(ptr)]
    if restrict:
        descriptor, acl = ptr(), ptr()
        present, defaulted = w.BOOL(), w.BOOL()
        adv.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [w.LPCWSTR, w.DWORD, c.POINTER(ptr), c.POINTER(w.DWORD)]
        adv.GetSecurityDescriptorDacl.argtypes = [ptr, c.POINTER(w.BOOL), c.POINTER(ptr), c.POINTER(w.BOOL)]
        adv.SetNamedSecurityInfoW.argtypes = [w.LPWSTR, c.c_int, w.DWORD, ptr, ptr, ptr, ptr]
        adv.SetNamedSecurityInfoW.restype = w.DWORD
        if not adv.ConvertStringSecurityDescriptorToSecurityDescriptorW("D:P(A;;FA;;;" + me + ")", 1, c.byref(descriptor), None):
            raise AuthorityError("The private Windows directory could not be protected.")
        try:
            if not adv.GetSecurityDescriptorDacl(descriptor, c.byref(present), c.byref(acl), c.byref(defaulted)) or not present:
                raise AuthorityError("The private Windows permissions could not be verified.")
            if adv.SetNamedSecurityInfoW(str(path), 1, 0x80000004, None, None, acl, None):
                raise AuthorityError("The private Windows permissions could not be applied.")
        finally:
            kernel.LocalFree(descriptor)
    owner, acl, descriptor = ptr(), ptr(), ptr()
    if adv.GetNamedSecurityInfoW(str(path), 1, 5, c.byref(owner), None, c.byref(acl), None, c.byref(descriptor)):
        raise AuthorityError("The Windows file permissions could not be verified.")
    try:
        if sid_text(owner) != me or not acl:
            raise AuthorityError("The Windows file is not restricted to its owner.")
        count = c.cast(acl, c.POINTER(c.c_ushort))[2]
        for index in range(count):
            ace = ptr()
            if not adv.GetAce(acl, index, c.byref(ace)):
                raise AuthorityError("The Windows permissions could not be inspected.")
            kind = c.cast(ace, c.POINTER(c.c_ubyte))[0]
            if kind == 1:  # an access-denied ACE cannot expand access
                continue
            if kind != 0 or sid_text(ptr(ace.value + 8)) not in {me, "S-1-5-18", "S-1-5-32-544"}:
                raise AuthorityError("Another Windows account can access this file.")
        return me
    finally:
        kernel.LocalFree(descriptor)


def verify_private(path, *, directory=False):
    path = Path(path)
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise AuthorityError("Quality authority cannot use a linked file or directory.")
    if directory != stat.S_ISDIR(info.st_mode) or not directory and not stat.S_ISREG(info.st_mode):
        raise AuthorityError("Quality authority requires an ordinary private file.")
    if os.name == "nt":
        return "windows:" + _windows_security(path)
    if not hasattr(os, "getuid") or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise AuthorityError("Quality authority files must be accessible only to their OS owner.")
    return "posix:" + str(os.getuid())


def _write_private(path, data):
    # Protect the empty file on Windows before writing any secret bytes.
    temp = path.with_name(path.name + "." + secrets.token_hex(8))
    fd = os.open(str(temp), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        if os.name == "nt":
            _windows_security(temp, restrict=True)
        verify_private(temp)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            fd = None
            json.dump(data, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        if fd is not None:
            os.close(fd)
        if temp.exists():
            temp.unlink()


def _read_private(path):
    verify_private(path)
    fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        info = os.fstat(fd)
        original = path.lstat()
        if (info.st_dev, info.st_ino) != (original.st_dev, original.st_ino) or info.st_size > 8192:
            raise AuthorityError("Quality authority file changed during verification.")
        if os.name != "nt" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
            raise AuthorityError("Quality authority permissions changed.")
        with os.fdopen(fd, "r", encoding="utf-8") as stream:
            fd = None
            return json.load(stream)
    finally:
        if fd is not None:
            os.close(fd)


def db_binding(path):
    return hashlib.sha256(os.path.normcase(os.path.realpath(str(path))).encode()).hexdigest()


def authority_directory(db_path=None):
    if db_path is None:
        from clawmetry.local_server import process_db_path
        db_path = process_db_path()
    return Path(db_path).expanduser().resolve().parent / "quality-authority"


def initialize(db_path, directory=None):
    global _authority
    from clawmetry.local_store import is_writer_owner
    if not is_writer_owner():
        raise AuthorityError("Start the collector before opening local quality authoring.")
    with _lock:
        _authority = None
        directory = Path(directory) if directory is not None else authority_directory(db_path)
        if not directory.exists():
            directory.mkdir(mode=0o700)
            if os.name == "nt":
                _windows_security(directory, restrict=True)
        principal = verify_private(directory, directory=True)
        identity_path = directory / "identity.json"
        binding = db_binding(db_path)
        if identity_path.exists():
            identity = _read_private(identity_path)
            fields={"principal","db_binding","owner_id","node_id","generation"}
            if (not isinstance(identity,dict) or set(identity)!=fields or
                    any(not isinstance(value,str) or not value or len(value)>256 for value in identity.values())):
                raise AuthorityError("The local quality ownership record is invalid.")
            if identity.get("principal") != principal or identity.get("db_binding") != binding:
                raise AuthorityError("This quality authority belongs to another installation or OS owner.")
        else:
            identity = dict(principal=principal, db_binding=binding, owner_id=secrets.token_hex(16),
                            node_id=secrets.token_hex(16), generation=secrets.token_hex(16))
            _write_private(identity_path, identity)
        nonce = secrets.token_urlsafe(32)
        _write_private(directory / "bootstrap.json", dict(nonce=nonce, db_binding=binding, expires_at=time.time()+TTL))
        _authority = dict(identity=identity, directory=directory, nonce_digest=hashlib.sha256(nonce.encode()).hexdigest(),
                          nonce_expires=time.time()+TTL, sessions={})
        return {key: identity[key] for key in ("owner_id", "node_id", "generation")}


def _live(store=None):
    try:
        return _live_checked(store)
    except AuthorityError:
        raise
    except Exception as exc:
        log.warning("Local quality authority verification failed (%s).",type(exc).__name__)
        raise AuthorityError("Local quality authority could not be verified. Restart the collector.") from None


def _live_checked(store=None):
    from clawmetry.local_store import is_writer_owner
    from clawmetry.local_server import process_db_path
    if not is_writer_owner() or _authority is None:
        raise AuthorityError("Local quality authority is unavailable. Restart the collector.")
    state = _authority
    verify_private(state["directory"], directory=True)
    identity = _read_private(state["directory"] / "identity.json")
    if identity != state["identity"] or identity["db_binding"] != db_binding(process_db_path()):
        raise AuthorityError("The quality ownership generation changed. Open a new local session.")
    if store is not None and (getattr(store, "_read_only", True) or store.__class__.__name__ != "LocalStore"):
        raise AuthorityError("Quality commands require the collector writer.")
    if store is not None:
        cursor=store._conn.cursor()
        try:
            rows = cursor.execute("PRAGMA database_list").fetchall()
        finally:
            cursor.close()
        paths = [row[2] for row in rows if row[2]]
        if len(paths) != 1 or db_binding(paths[0]) != identity["db_binding"]:
            raise AuthorityError("The collector database does not match this quality authority.")
        info=Path(paths[0]).lstat()
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            raise AuthorityError("Quality review requires an ordinary owned database file.")
        if os.name=="nt":
            _windows_security(paths[0])
        elif info.st_uid!=os.getuid() or info.st_mode & 0o022:
            raise AuthorityError("Quality review requires a database protected from other OS writers.")
    return state


def exchange_nonce(nonce, origin):
    with _lock:
        state = _live()
        if not isinstance(nonce, str) or len(nonce) > 256 or state["nonce_expires"] <= time.time() or not hmac.compare_digest(hashlib.sha256(nonce.encode()).hexdigest(), state["nonce_digest"]):
            raise AuthorityError("This local setup link expired or was already used. Run clawmetry quality again.")
        state["nonce_digest"] = ""
        token = secrets.token_urlsafe(32)
        expiry = time.time()+TTL
        state["sessions"] = {key:value for key,value in state["sessions"].items() if value["expires_at"] > time.time()}
        if len(state["sessions"]) >= 64:
            raise AuthorityError("Too many local review sessions are open. Wait for one to expire.")
        state["sessions"][hashlib.sha256(token.encode()).hexdigest()] = dict(origin=origin, expires_at=expiry)
        return dict(session=token, expires_at=expiry)


def rotate_nonce():
    """Private collector operation; the owner CLI reads the protected file."""
    with _lock:
        state=_live()
        nonce=secrets.token_urlsafe(32)
        expiry=time.time()+TTL
        _write_private(state["directory"]/"bootstrap.json",dict(nonce=nonce,
            db_binding=state["identity"]["db_binding"],expires_at=expiry))
        state["nonce_digest"]=hashlib.sha256(nonce.encode()).hexdigest()
        state["nonce_expires"]=expiry


def verify_actor_context(context, store=None):
    if not isinstance(context, dict) or set(context) - {"session", "origin", "if_match", "idempotency_key"}:
        raise AuthorityError("Open a verified local quality session.")
    with _lock:
        state = _live(store)
        token = context.get("session")
        if not isinstance(token, str) or len(token) > 256:
            raise AuthorityError("Open a verified local quality session.")
        session = state["sessions"].get(hashlib.sha256(token.encode()).hexdigest())
        if not session or session["expires_at"] <= time.time() or session["origin"] != context.get("origin"):
            raise AuthorityError("Your local quality session expired. Run clawmetry quality again.")
        identity = state["identity"]
        return dict(actor=hashlib.sha256((identity["principal"]+identity["owner_id"]).encode()).hexdigest(),
                    provenance="local OS account", expires_at=session["expires_at"],
                    **{key:identity[key] for key in ("owner_id", "node_id", "generation")})


def browser_context(request):
    try:
        local = ipaddress.ip_address(request.remote_addr or "").is_loopback
    except ValueError:
        local = False
    origin = request.headers.get("Origin", "")
    if not origin and request.method == "GET":
        referer = urlsplit(request.headers.get("Referer", ""))
        origin = referer.scheme+"://"+referer.netloc if referer.netloc else ""
    try:
        parsed = urlsplit(origin)
        hostname = parsed.hostname
    except ValueError:
        raise AuthorityError("Open quality authoring from this dashboard address.") from None
    if not local or any(key.lower() == "forwarded" or key.lower().startswith("x-forwarded-") for key in request.headers.keys()):
        raise AuthorityError("Quality authoring requires a direct local browser connection.")
    if parsed.scheme not in {"http", "https"} or hostname not in {"localhost", "127.0.0.1", "::1"} or origin != request.host_url.rstrip("/"):
        raise AuthorityError("Open quality authoring from this dashboard address.")
    return dict(session=request.cookies.get(COOKIE), origin=origin,
                if_match=request.headers.get("If-Match"), idempotency_key=request.headers.get("Idempotency-Key"))


def current_scope(store=None):
    with _lock:
        identity = _live(store)["identity"]
        return {key: identity[key] for key in ("owner_id", "node_id", "generation")}


class LocalReadAuthority:
    """Process-local proof minted from an independently verified browser session."""
    __slots__=("_context",)

    def __init__(self,context,store):
        verify_actor_context(context,store)
        self._context=dict(context)

    def verify(self,store):
        actor=verify_actor_context(self._context,store)
        return {key:actor[key] for key in ("owner_id","node_id","generation")}


def verify_read_scope(authority, store=None):
    # Scope IDs select data. Only an opaque process-local proof authorizes reads.
    if type(authority) is LocalReadAuthority:
        presented=authority.verify(store)
    else:
        try:
            from clawmetry.quality_protocol import ReadAuthority
        except ImportError:
            raise AuthorityError("Verified quality content read authority is required.") from None
        if type(authority) is not ReadAuthority:
            raise AuthorityError("Verified quality content read authority is required.")
        presented=authority.verify(store)
    expected = current_scope(store)
    if not isinstance(presented, dict) or any(presented.get(key) != value for key, value in expected.items()):
        raise AuthorityError("This quality request belongs to another ownership generation.")
    return expected


def bootstrap_url(base_url="http://127.0.0.1:8900", db_path=None, *, refresh=False):
    parsed = urlsplit(base_url)
    if parsed.scheme not in {"http", "https"} or parsed.hostname not in {"localhost", "127.0.0.1", "::1"} or parsed.query or parsed.fragment or parsed.username:
        raise AuthorityError("Use a direct localhost dashboard URL.")
    directory = authority_directory(db_path)
    verify_private(directory, directory=True)
    if refresh:
        from clawmetry.quality_bridge import daemon_request
        from routes.local_query import _DISCOVERY_PATH
        discovery=_read_private(Path(_DISCOVERY_PATH))
        if discovery.get("db_path") is None or db_binding(discovery["db_path"])!=db_binding(db_path or os.environ.get("CLAWMETRY_LOCAL_STORE_PATH",str(Path.home()/".clawmetry/clawmetry.duckdb"))):
            raise AuthorityError("The collector serves a different database.")
        if daemon_request("auth.rotate").get("status")!=200:
            raise AuthorityError("The collector could not create a new local setup link.")
    body = _read_private(directory / "bootstrap.json")
    if not isinstance(body,dict) or not isinstance(body.get("expires_at"),(int,float)) or body.get("expires_at", 0) <= time.time() or not isinstance(body.get("nonce"), str):
        raise AuthorityError("Restart the collector to create a new local setup link.")
    return base_url.rstrip("/")+"/#quality-bootstrap="+body["nonce"]
