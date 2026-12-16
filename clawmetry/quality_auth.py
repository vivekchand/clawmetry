"""Verified local OS-owner authority for quality commands.

No loopback fallback. The daemon owns nonce/session verification; callers only
carry opaque proof. Files contain authentication metadata, never quality data.
"""
from __future__ import annotations

import contextlib
import hashlib
import hmac
import ipaddress
import json
import logging
import os
from pathlib import Path, PureWindowsPath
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


class _WindowsPrivateFiles:
    """Handle-bound Windows metadata. Creation never repairs an existing path."""
    def __init__(self):
        import ctypes as c
        from ctypes import wintypes as w
        self.c,self.w=c,w
        self.adv=c.WinDLL("advapi32",use_last_error=True)
        self.kernel=c.WinDLL("kernel32",use_last_error=True)
        ptr=c.c_void_p
        class Attributes(c.Structure):
            _fields_=[("length",w.DWORD),("descriptor",ptr),("inherit",w.BOOL)]
        class Information(c.Structure):
            _fields_=[("attributes",w.DWORD),("created",w.FILETIME),("accessed",w.FILETIME),
                      ("written",w.FILETIME),("volume",w.DWORD),("size_high",w.DWORD),
                      ("size_low",w.DWORD),("links",w.DWORD),("index_high",w.DWORD),("index_low",w.DWORD)]
        class Rename(c.Structure):
            _fields_=[("replace",w.DWORD),("parent",w.HANDLE),("length",w.DWORD),("name",w.WCHAR*1)]
        self.Attributes,self.Information,self.Rename=Attributes,Information,Rename
        declarations=[
            (self.kernel.GetCurrentProcess,[],w.HANDLE),
            (self.kernel.CloseHandle,[w.HANDLE],w.BOOL),
            (self.kernel.LocalFree,[ptr],ptr),
            (self.kernel.CreateFileW,[w.LPCWSTR,w.DWORD,w.DWORD,ptr,w.DWORD,w.DWORD,w.HANDLE],w.HANDLE),
            (self.kernel.CreateDirectoryW,[w.LPCWSTR,ptr],w.BOOL),
            (self.kernel.GetFileType,[w.HANDLE],w.DWORD),
            (self.kernel.GetFileInformationByHandle,[w.HANDLE,c.POINTER(Information)],w.BOOL),
            (self.kernel.GetFinalPathNameByHandleW,[w.HANDLE,w.LPWSTR,w.DWORD,w.DWORD],w.DWORD),
            (self.kernel.SetFileInformationByHandle,[w.HANDLE,c.c_int,ptr,w.DWORD],w.BOOL),
            (self.adv.OpenProcessToken,[w.HANDLE,w.DWORD,c.POINTER(w.HANDLE)],w.BOOL),
            (self.adv.GetTokenInformation,[w.HANDLE,c.c_int,ptr,w.DWORD,c.POINTER(w.DWORD)],w.BOOL),
            (self.adv.ConvertSidToStringSidW,[ptr,c.POINTER(w.LPWSTR)],w.BOOL),
            (self.adv.ConvertStringSecurityDescriptorToSecurityDescriptorW,[w.LPCWSTR,w.DWORD,c.POINTER(ptr),c.POINTER(w.DWORD)],w.BOOL),
            (self.adv.GetSecurityInfo,[w.HANDLE,c.c_int,w.DWORD,c.POINTER(ptr),c.POINTER(ptr),c.POINTER(ptr),c.POINTER(ptr),c.POINTER(ptr)],w.DWORD),
            (self.adv.GetSecurityDescriptorControl,[ptr,c.POINTER(w.WORD),c.POINTER(w.DWORD)],w.BOOL),
            (self.adv.GetSecurityDescriptorLength,[ptr],w.DWORD),
            (self.adv.GetAce,[ptr,w.DWORD,c.POINTER(ptr)],w.BOOL),
        ]
        for function,arguments,result in declarations:
            function.argtypes,function.restype=arguments,result
        self.user,self.default_owner,self.elevated=self.token_identity()

    def sid_text(self,sid):
        c,w=self.c,self.w
        value=w.LPWSTR()
        if not sid or not self.adv.ConvertSidToStringSidW(sid,c.byref(value)):
            raise AuthorityError("windows_owner")
        try:return value.value
        finally:self.kernel.LocalFree(c.cast(value,c.c_void_p))

    def token_identity(self):
        c,w=self.c,self.w
        token=w.HANDLE()
        if not self.adv.OpenProcessToken(self.kernel.GetCurrentProcess(),8,c.byref(token)):
            raise AuthorityError("windows_account")
        def information(kind):
            needed=w.DWORD()
            self.adv.GetTokenInformation(token,kind,None,0,c.byref(needed))
            if not 0<needed.value<=65536:raise AuthorityError("windows_account")
            buffer=c.create_string_buffer(needed.value)
            if not self.adv.GetTokenInformation(token,kind,buffer,needed,c.byref(needed)):
                raise AuthorityError("windows_account")
            return buffer
        try:
            user=information(1);owner=information(4);elevation=information(20)
            return (self.sid_text(c.cast(user,c.POINTER(c.c_void_p))[0]),
                    self.sid_text(c.cast(owner,c.POINTER(c.c_void_p))[0]),
                    bool(c.cast(elevation,c.POINTER(w.DWORD))[0]))
        finally:self.kernel.CloseHandle(token)

    @contextlib.contextmanager
    def creation_attributes(self):
        c=self.c
        descriptor=c.c_void_p()
        # Explicit owner avoids an elevated token's different default owner.
        sddl="O:"+self.user+"D:P(A;;FA;;;"+self.user+")"
        if not self.adv.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl,1,c.byref(descriptor),None):
            raise AuthorityError("windows_directory")
        try:
            attributes=self.Attributes(c.sizeof(self.Attributes),descriptor,False)
            yield attributes
        finally:self.kernel.LocalFree(descriptor)

    def open(self,path,*,delete=False,share_delete=False,missing=False,write=False,read=False):
        access=0x20000|0x80|(0x10000 if delete else 0)|(0x40000000 if write else 0)|(0x80000000 if read else 0)
        handle=self.kernel.CreateFileW(str(path),access,3|(4 if share_delete else 0),None,3,0x02200000,None)
        if handle==self.c.c_void_p(-1).value:
            if missing and self.c.get_last_error() in (2,3):return None
            raise AuthorityError("windows_file_permissions")
        return handle

    def close(self,handle):
        if handle is not None:self.kernel.CloseHandle(handle)

    def information(self,handle):
        info=self.Information()
        if (self.kernel.GetFileType(handle)!=1 or
                not self.kernel.GetFileInformationByHandle(handle,self.c.byref(info))):
            raise AuthorityError("windows_file_permissions")
        if info.attributes&0x400:raise AuthorityError("linked_file")
        if not info.attributes&0x10 and info.links!=1:raise AuthorityError("ordinary_file")
        return info

    def identity(self,handle):
        info=self.information(handle)
        return (info.volume,info.index_high,info.index_low,bool(info.attributes&0x10))

    def security(self,handle):
        c,w=self.c,self.w
        owner,acl,descriptor=c.c_void_p(),c.c_void_p(),c.c_void_p()
        if self.adv.GetSecurityInfo(handle,1,5,c.byref(owner),None,c.byref(acl),None,c.byref(descriptor)):
            raise AuthorityError("windows_file_permissions")
        try:
            if not acl:raise AuthorityError("windows_permissions")
            control,revision=w.WORD(),w.DWORD()
            if not self.adv.GetSecurityDescriptorControl(descriptor,c.byref(control),c.byref(revision)):
                raise AuthorityError("windows_permissions")
            entries=[]
            for index in range(c.cast(acl,c.POINTER(w.WORD))[2]):
                ace=c.c_void_p()
                if not self.adv.GetAce(acl,index,c.byref(ace)):raise AuthorityError("windows_inspect")
                header=c.cast(ace,c.POINTER(c.c_ubyte))
                kind,flags=header[0],header[1]
                if kind not in (0,1):raise AuthorityError("windows_other_account")
                mask=c.cast(c.c_void_p(ace.value+4),c.POINTER(w.DWORD))[0]
                entries.append((kind,flags,mask,self.sid_text(c.c_void_p(ace.value+8))))
            length=self.adv.GetSecurityDescriptorLength(descriptor)
            if not 0<length<=65536:raise AuthorityError("windows_permissions")
            owner_text=self.sid_text(owner)
            # Compare security semantics, not allocator padding in an SD copy.
            digest=hashlib.sha256(json.dumps([owner_text,control.value,entries],
                separators=(",",":"),ensure_ascii=True).encode()).hexdigest()
            return {"owner":owner_text,"entries":entries,"protected":bool(control.value&0x1000),"digest":digest}
        finally:self.kernel.LocalFree(descriptor)

    def verify(self,handle,*,directory=None,fresh=False):
        info=self.information(handle)
        if directory is not None and bool(info.attributes&0x10)!=directory:
            raise AuthorityError("ordinary_file")
        security=self.security(handle)
        if security["owner"]!=self.user:raise AuthorityError("windows_file_owner")
        allowed={self.user} if fresh else {self.user,"S-1-5-18","S-1-5-32-544"}
        if any(kind==0 and sid not in allowed for kind,_flags,_mask,sid in security["entries"]):
            raise AuthorityError("windows_other_account")
        if fresh and (not security["protected"] or security["entries"]!=[(0,0,0x1f01ff,self.user)]):
            raise AuthorityError("windows_permissions")
        return self.identity(handle),security["digest"]

    def parent(self,path,*,write=False):
        # Reject reparse ancestors before pinning the direct parent against rename.
        for ancestor in Path(path).parents:
            if getattr(ancestor.lstat(),"st_file_attributes",0)&0x400:
                raise AuthorityError("linked_file")
        handle=self.open(Path(path).parent,write=write)
        try:
            identity=self.identity(handle)
            if not identity[3]:raise AuthorityError("ordinary_file")
            self.parent_security(handle)
            return handle,identity
        except BaseException:
            self.close(handle)
            raise

    def parent_security(self,handle):
        # A pinned directory must not let another ordinary account substitute
        # a destination between its check and the pinned-parent rename.
        # This is a namespace-parent check, never the private object's strict
        # TokenUser owner predicate (system/admin-owned parents are common).
        security=self.security(handle)
        trusted={self.user,"S-1-5-18","S-1-5-32-544"}
        if security["owner"] not in trusted:raise AuthorityError("windows_file_owner")
        writes=0x500d0156  # Generic write/all, owner/DACL/delete and directory writes.
        if any(kind==0 and not flags&8 and mask&writes and sid not in trusted
               for kind,flags,mask,sid in security["entries"]):
            raise AuthorityError("windows_other_account")

    def check_path(self,path,identity):
        handle=self.open(path,share_delete=True)
        try:
            if self.identity(handle)!=identity:raise AuthorityError("file_changed")
            if identity[3]:self.parent_security(handle)
        finally:self.close(handle)

    def destination(self,path):
        handle=self.open(path,share_delete=True,missing=True)
        if handle is None:return None
        try:return self.verify(handle,directory=False)
        finally:self.close(handle)

    def create_file(self,path,attributes):
        handle=self.kernel.CreateFileW(str(path),0x40000000|0x20000|0x80|0x10000,7,
            self.c.byref(attributes),1,0x00200080,None)
        if handle==self.c.c_void_p(-1).value:raise AuthorityError("windows_file_permissions")
        return handle

    def discard(self,handle):
        deletion=self.c.c_ubyte(1)  # FILE_DISPOSITION_INFO.DeleteFile is BOOLEAN, not BOOL.
        if not self.kernel.SetFileInformationByHandle(handle,4,self.c.byref(deletion),self.c.sizeof(deletion)):
            log.warning("Private Windows temporary cleanup remains pending.")

    def final_parent_path(self,parent):
        # Keep the no-share-delete parent open throughout resolution and rename.
        # A failed/oversized resolution must never fall back to a caller path.
        c=self.c
        identity=self.identity(parent)
        if not identity[3]:raise AuthorityError("ordinary_file")
        self.parent_security(parent)
        buffer=c.create_unicode_buffer(32768)
        length=self.kernel.GetFinalPathNameByHandleW(parent,buffer,len(buffer),0)
        if not 0<length<len(buffer):raise AuthorityError("windows_apply")
        value=buffer.value
        try:units=len(value.encode("utf-16-le"))//2
        except UnicodeError:raise AuthorityError("windows_apply") from None
        if (units!=length or not value.startswith("\\\\?\\") or
                not PureWindowsPath(value).is_absolute() or
                any(part in (".","..") for part in value.split("\\"))):
            raise AuthorityError("windows_apply")
        self.check_path(value,identity)
        return value

    def replace(self,handle,parent,name,*,exists):
        c=self.c
        if (not isinstance(name,str) or not name or name in (".","..") or
                any(character in name for character in ("/","\\",":","\0"))):
            raise AuthorityError("windows_apply")
        target=self.final_parent_path(parent).rstrip("\\")+"\\"+name
        encoded=target.encode("utf-16-le")
        if len(encoded)//2>=32768:raise AuthorityError("windows_apply")
        buffer=c.create_string_buffer(self.Rename.name.offset+len(encoded)+2)
        rename=c.cast(buffer,c.POINTER(self.Rename)).contents
        rename.replace,rename.parent,rename.length=bool(exists),None,len(encoded)
        c.memmove(c.addressof(buffer)+self.Rename.name.offset,encoded,len(encoded))
        if not self.kernel.SetFileInformationByHandle(handle,3,buffer,len(buffer)):
            error_code=c.get_last_error()
            log.warning("Private Windows rename failed with error code %d.",error_code)
            raise AuthorityError("windows_apply")


def _windows_security(path=None,restrict=False):
    api=_WindowsPrivateFiles()
    if path is None:return api.user
    if restrict:raise AuthorityError("windows_permissions")  # Existing paths are never repaired.
    handle=api.open(path)
    try:
        api.verify(handle)
        return api.user
    finally:api.close(handle)


def _windows_create_directory(path):
    api=_WindowsPrivateFiles()
    parent,parent_id=api.parent(path,write=True)
    handle=None
    try:
        with api.creation_attributes() as attributes:
            if not api.kernel.CreateDirectoryW(str(path),api.c.byref(attributes)):
                raise AuthorityError("windows_directory")
        handle=api.open(path,delete=True)
        identity,_=api.verify(handle,directory=True,fresh=True)
        api.check_path(Path(path).parent,parent_id)
        api.check_path(path,identity)
    finally:
        api.close(handle)
        api.close(parent)


def _windows_write_private(path,data):
    import msvcrt
    api=_WindowsPrivateFiles()
    parent,parent_id=api.parent(path,write=True)
    handle,fd=None,None
    committed=False
    temp=path.with_name(path.name+"."+secrets.token_hex(8))
    try:
        destination=api.destination(path)  # Refuse unsafe existing objects before writing.
        with api.creation_attributes() as attributes:
            handle=api.create_file(temp,attributes)
        identity,_=api.verify(handle,directory=False,fresh=True)
        api.check_path(temp,identity)
        api.check_path(path.parent,parent_id)
        fd=msvcrt.open_osfhandle(handle,os.O_WRONLY|os.O_BINARY|os.O_NOINHERIT)
        if os.get_inheritable(fd) or os.get_handle_inheritable(handle):
            raise AuthorityError("windows_permissions")
        raw=json.dumps(data,allow_nan=False).encode("utf-8")
        offset=0
        while offset<len(raw):
            written=os.write(fd,raw[offset:])
            if not written:raise AuthorityError("windows_apply")
            offset+=written
        os.fsync(fd)
        api.verify(handle,directory=False,fresh=True)
        api.check_path(temp,identity)
        api.check_path(path.parent,parent_id)
        if api.destination(path)!=destination:raise AuthorityError("file_changed")
        api.replace(handle,parent,path.name,exists=destination is not None)
        api.check_path(path,identity)
        api.verify(handle,directory=False,fresh=True)
        committed=True
    finally:
        if handle is not None and not committed:api.discard(handle)
        if fd is not None:os.close(fd)  # The CRT owns the retained native handle now.
        else:api.close(handle)
        api.close(parent)


def _windows_read_private(path):
    import msvcrt
    api=_WindowsPrivateFiles()
    parent,parent_id=api.parent(path)
    handle,fd=None,None
    try:
        handle=api.open(path,read=True)
        snapshot=api.verify(handle,directory=False)
        api.check_path(path,snapshot[0])
        fd=msvcrt.open_osfhandle(handle,os.O_RDONLY|os.O_BINARY|os.O_NOINHERIT)
        if os.get_inheritable(fd) or os.get_handle_inheritable(handle):
            raise AuthorityError("windows_permissions")
        raw=os.read(fd,8193)
        if len(raw)>8192 or api.verify(handle,directory=False)!=snapshot:
            raise AuthorityError("file_changed")
        api.check_path(path,snapshot[0])
        api.check_path(path.parent,parent_id)
        return json.loads(raw)
    finally:
        if fd is not None:os.close(fd)
        else:api.close(handle)
        api.close(parent)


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
    path=Path(path)
    if os.name=="nt":
        return _windows_write_private(path,data)
    temp = path.with_name(path.name + "." + secrets.token_hex(8))
    fd = os.open(str(temp), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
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
    path=Path(path)
    if os.name=="nt":
        return _windows_read_private(path)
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
            if os.name == "nt":
                _windows_create_directory(directory)
            else:
                directory.mkdir(mode=0o700)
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
