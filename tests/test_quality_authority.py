"""Verified OS-owner bootstrap, session and non-generic mutation boundaries.

AC-PHX-FD-101.1: OS-owner sessions and entitlement are independent prerequisites.
AC-PHX-FD-101.9: Scope IDs and generic reads cannot become authoring authority.
"""
import json
import http.client
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from flask import Flask

from clawmetry import quality_auth as qa


@pytest.fixture(scope="session",autouse=True)
def server():
    yield None


def _set_disposable_windows_security(path,created_stat,*,owner=None):
    """Test-only ACL setup for a positively identified, newly created fixture.

    Never used by production bootstrap and never enables a privilege. The
    caller must capture created_stat immediately after its own fixture create.
    """
    api=qa._WindowsPrivateFiles();c,w=api.c,api.w
    current=path.lstat()
    assert (current.st_dev,current.st_ino)==(created_stat.st_dev,created_stat.st_ino)
    assert not getattr(current,"st_file_attributes",0)&0x400
    handle=api.kernel.CreateFileW(str(path),0xe0080,3,None,3,0x02200000,None)
    assert handle!=c.c_void_p(-1).value,"Cannot open the disposable fixture's security handle."
    descriptor=c.c_void_p()
    try:
        info=api.information(handle)
        assert (info.index_high<<32)|info.index_low==created_stat.st_ino
        assert (path.lstat().st_dev,path.lstat().st_ino)==(created_stat.st_dev,created_stat.st_ino)
        api.adv.GetSecurityDescriptorOwner.argtypes=[c.c_void_p,c.POINTER(c.c_void_p),c.POINTER(w.BOOL)]
        api.adv.GetSecurityDescriptorOwner.restype=w.BOOL
        api.adv.GetSecurityDescriptorDacl.argtypes=[c.c_void_p,c.POINTER(w.BOOL),c.POINTER(c.c_void_p),c.POINTER(w.BOOL)]
        api.adv.GetSecurityDescriptorDacl.restype=w.BOOL
        api.adv.SetSecurityInfo.argtypes=[w.HANDLE,c.c_int,w.DWORD,c.c_void_p,c.c_void_p,c.c_void_p,c.c_void_p]
        api.adv.SetSecurityInfo.restype=w.DWORD
        sddl="O:"+(owner or api.user)+"D:P(A;;FA;;;"+api.user+")"
        assert api.adv.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl,1,c.byref(descriptor),None)
        sid,acl=c.c_void_p(),c.c_void_p()
        defaulted,present=w.BOOL(),w.BOOL()
        assert api.adv.GetSecurityDescriptorOwner(descriptor,c.byref(sid),c.byref(defaulted))
        assert api.adv.GetSecurityDescriptorDacl(descriptor,c.byref(present),c.byref(acl),c.byref(defaulted)) and present.value
        assert api.adv.SetSecurityInfo(handle,1,0x80000005,sid,None,acl,None)==0
        assert api.identity(handle)[:3]==(info.volume,info.index_high,info.index_low)
    finally:
        if descriptor:api.kernel.LocalFree(descriptor)
        api.close(handle)


@pytest.fixture
def authority(tmp_path,monkeypatch):
    from clawmetry import local_store as ls
    path=tmp_path/"quality.duckdb"
    monkeypatch.setenv("CLAWMETRY_LOCAL_STORE_PATH",str(path))
    monkeypatch.setattr(ls,"DB_PATH",path)
    monkeypatch.setattr(ls,"_writer_owner",True)
    monkeypatch.setattr(ls,"_daemon_registered",lambda:False)
    monkeypatch.setattr(qa,"_authority",None)
    assert not path.exists()
    store=ls.LocalStore()
    if os.name=="nt":
        _set_disposable_windows_security(path,path.lstat())
    scope=qa.initialize(path)
    nonce=json.loads((qa.authority_directory(path)/"bootstrap.json").read_text())["nonce"]
    yield store,scope,nonce
    store.stop(flush=True)


def context(authority):
    token=qa.exchange_nonce(authority[2],"http://127.0.0.1:8900")
    return dict(session=token["session"],origin="http://127.0.0.1:8900")


def test_nonce_is_one_use_and_caller_cannot_author_actor(authority):
    ctx=context(authority)
    actor=qa.verify_actor_context(ctx,authority[0])
    assert actor["provenance"]=="local OS account"
    assert all(actor[key]==value for key,value in authority[1].items())
    with pytest.raises(qa.AuthorityError):
        qa.exchange_nonce(authority[2],ctx["origin"])
    with pytest.raises(qa.AuthorityError):
        qa.verify_actor_context(dict(ctx,actor="administrator"),authority[0])


def test_absolute_expiry_origin_restart_and_generation(authority,monkeypatch):
    ctx=context(authority)
    with pytest.raises(qa.AuthorityError):
        qa.verify_actor_context(dict(ctx,origin="http://localhost:8900"),authority[0])
    current=time.time()
    monkeypatch.setattr(qa.time,"time",lambda:current+1801)
    with pytest.raises(qa.AuthorityError):
        qa.verify_actor_context(ctx,authority[0])


def test_same_loopback_gateway_key_does_not_replace_cookie(authority):
    app=Flask(__name__)
    with app.test_request_context("/api/quality/feedback",method="POST",headers={"Origin":"http://localhost","Authorization":"Bearer gateway"},environ_base={"REMOTE_ADDR":"127.0.0.1"}):
        from flask import request
        ctx=qa.browser_context(request)
        with pytest.raises(qa.AuthorityError):
            qa.verify_actor_context(ctx,authority[0])
    for headers in ({"Origin":"https://evil.invalid"},{"Origin":"http://localhost","X-Forwarded-For":"127.0.0.1"},{}):
        with app.test_request_context("/api/quality/feedback",method="POST",headers=headers,environ_base={"REMOTE_ADDR":"127.0.0.1"}):
            from flask import request
            with pytest.raises(qa.AuthorityError):qa.browser_context(request)


@pytest.mark.skipif(os.name=="nt",reason="POSIX permission cases; Windows uses native ACL verification")
def test_private_permissions_and_symlinks_fail_closed(authority,tmp_path):
    path=qa.authority_directory()/"identity.json"
    path.chmod(0o644)
    with pytest.raises(qa.AuthorityError):qa.current_scope(authority[0])
    path.chmod(0o600)
    link=tmp_path/"linked"
    link.symlink_to(path)
    with pytest.raises(qa.AuthorityError):qa.verify_private(link)


@pytest.mark.skipif(os.name!="nt",reason="Requires native Windows owner/DACL APIs")
def test_native_windows_acl_rejects_another_reader(tmp_path):
    import subprocess
    path=tmp_path/"private-auth.json"
    qa._write_private(path,{"test":"not a secret"})
    assert qa.verify_private(path).startswith("windows:")
    subprocess.run(["icacls",str(path),"/grant","*S-1-1-0:(R)"],check=True,capture_output=True)
    with pytest.raises(qa.AuthorityError):
        qa.verify_private(path)


@pytest.mark.skipif(os.name!="nt",reason="Requires native Windows creation and token APIs")
def test_native_windows_owner_creation_diagnostic(tmp_path,record_property,monkeypatch):
    import msvcrt
    api=qa._WindowsPrivateFiles()
    directory=tmp_path/"owned-directory"
    qa._windows_create_directory(directory)
    original=qa._WindowsPrivateFiles.create_file
    observed=[]
    original_convert=msvcrt.open_osfhandle
    descriptors=[]
    def convert(handle,flags):
        assert flags&os.O_NOINHERIT
        fd=original_convert(handle,flags)
        try:
            assert not os.get_inheritable(fd) and not os.get_handle_inheritable(handle)
            descriptors.append(True)
            return fd
        except BaseException:
            os.close(fd)
            raise
    monkeypatch.setattr(msvcrt,"open_osfhandle",convert)
    def create(self,path,attributes):
        handle=original(self,path,attributes)
        try:
            self.kernel.GetHandleInformation.argtypes=[self.w.HANDLE,self.c.POINTER(self.w.DWORD)]
            self.kernel.GetHandleInformation.restype=self.w.BOOL
            flags=self.w.DWORD()
            assert self.kernel.GetHandleInformation(handle,self.c.byref(flags)) and not flags.value&1
            assert not attributes.inherit
            info=self.information(handle)
            assert info.size_high==0 and info.size_low==0
            self.verify(handle,directory=False,fresh=True)
            observed.append(True)
            return handle
        except BaseException:
            self.discard(handle);self.close(handle)
            raise
    monkeypatch.setattr(qa._WindowsPrivateFiles,"create_file",create)
    path=directory/"metadata.json"
    qa._write_private(path,{"fixture":"private from creation"})
    directory_handle=api.open(directory)
    file_handle=api.open(path)
    ordinary=tmp_path/"ordinary-default-owner.txt"
    ordinary.write_text("disposable diagnostic")
    ordinary_handle=api.open(ordinary)
    try:
        diagnostic={"token_owner_matches_user":api.default_owner==api.user,
            "elevated":api.elevated,
            "ordinary_owner_matches_token_owner":api.security(ordinary_handle)["owner"]==api.default_owner,
            "private_directory_owner_matches_user":api.security(directory_handle)["owner"]==api.user,
            "private_file_owner_matches_user":api.security(file_handle)["owner"]==api.user}
        api.verify(directory_handle,directory=True,fresh=True)
        api.verify(file_handle,directory=False,fresh=True)
        record_property("quality_windows_owner_diagnostic",json.dumps(diagnostic,sort_keys=True))
        print("quality_windows_owner_diagnostic="+json.dumps(diagnostic,sort_keys=True))
        assert diagnostic["private_directory_owner_matches_user"] and diagnostic["private_file_owner_matches_user"]
    finally:
        for handle in (ordinary_handle,file_handle,directory_handle):api.close(handle)
    assert qa._read_private(path)=={"fixture":"private from creation"}
    qa._write_private(path,{"fixture":"replaced through retained handle"})
    assert qa._read_private(path)=={"fixture":"replaced through retained handle"}
    assert len(observed)==2 and len(descriptors)==4


@pytest.mark.skipif(os.name!="nt",reason="Requires native Windows security descriptors")
@pytest.mark.parametrize("directory",[False,True])
@pytest.mark.parametrize("unsafe",["other_reader","admin_owner"])
def test_native_windows_unsafe_existing_paths_are_not_repaired(tmp_path,monkeypatch,directory,unsafe):
    import subprocess
    from clawmetry import local_store
    api=qa._WindowsPrivateFiles()
    if unsafe=="admin_owner" and not api.elevated:
        pytest.skip("Requires an elevated native runner for an Administrators-owned negative fixture.")
    path=tmp_path/"unsafe-existing"
    if directory:qa._windows_create_directory(path)
    else:qa._write_private(path,{"unchanged":"fixture"})
    if unsafe=="admin_owner":_set_disposable_windows_security(path,path.lstat(),owner="S-1-5-32-544")
    else:subprocess.run(["icacls",str(path),"/grant","*S-1-1-0:(R)"],check=True,capture_output=True)
    handle=api.open(path)
    try:before=(api.identity(handle),api.security(handle))
    finally:api.close(handle)
    monkeypatch.setattr(local_store,"_writer_owner",True)
    with pytest.raises(qa.AuthorityError):
        if directory:qa.initialize(tmp_path/"not-opened.duckdb",directory=path)
        else:qa._write_private(path,{"must_not_replace":"fixture"})
    with pytest.raises(qa.AuthorityError):qa._windows_security(path,restrict=True)
    handle=api.open(path)
    try:assert (api.identity(handle),api.security(handle))==before
    finally:api.close(handle)
    if directory:assert list(path.iterdir())==[]
    else:assert json.loads(path.read_text())=={"unchanged":"fixture"}


@pytest.mark.skipif(os.name!="nt",reason="Requires native Windows owner assignment on disposable fixtures")
def test_native_windows_admin_owned_database_remains_refused(authority):
    api=qa._WindowsPrivateFiles()
    if not api.elevated:pytest.skip("Requires an elevated native runner for an Administrators-owned negative fixture.")
    ctx=context(authority)
    path=qa.Path(os.environ["CLAWMETRY_LOCAL_STORE_PATH"])
    _set_disposable_windows_security(path,path.lstat(),owner="S-1-5-32-544")
    handle=api.open(path)
    try:before=(api.identity(handle),api.security(handle))
    finally:api.close(handle)
    assert before[1]["owner"]!=api.user
    with pytest.raises(qa.AuthorityError):qa.verify_actor_context(ctx,authority[0])
    handle=api.open(path)
    try:assert (api.identity(handle),api.security(handle))==before
    finally:api.close(handle)


@pytest.mark.skipif(os.name!="nt",reason="Requires native Windows junction/reparse behavior")
def test_native_windows_reparse_paths_never_receive_private_data(tmp_path,monkeypatch):
    import subprocess
    from clawmetry import local_store
    target=tmp_path/"real-directory"
    qa._windows_create_directory(target)
    link=tmp_path/"redirect-directory"
    subprocess.run(["cmd","/c","mklink","/J",str(link),str(target)],check=True,capture_output=True)
    assert link.lstat().st_file_attributes&0x400
    monkeypatch.setattr(local_store,"_writer_owner",True)
    with pytest.raises(qa.AuthorityError):qa.initialize(tmp_path/"not-opened.duckdb",directory=link)
    with pytest.raises(qa.AuthorityError):qa._write_private(link/"must-not-exist.json",{"fixture":"secret"})
    assert list(target.iterdir())==[]


@pytest.mark.skipif(os.name!="nt",reason="Requires native Windows CREATE_NEW collision semantics")
def test_native_windows_creation_collision_leaves_existing_objects_unchanged(tmp_path,monkeypatch):
    directory=tmp_path/"created"
    qa._windows_create_directory(directory)
    with pytest.raises(qa.AuthorityError):qa._windows_create_directory(directory)
    path=directory/"metadata.json"
    collision=directory/"metadata.json.collision"
    qa._write_private(collision,{"fixture":"do not replace"})
    before=collision.read_bytes()
    monkeypatch.setattr(qa.secrets,"token_hex",lambda _size:"collision")
    with pytest.raises(qa.AuthorityError):qa._write_private(path,{"fixture":"new data"})
    assert collision.read_bytes()==before and not path.exists()


@pytest.mark.skipif(os.name!="nt",reason="Requires native Windows retained-handle cleanup")
@pytest.mark.parametrize("stage",["verify","post_write","replace"])
def test_native_windows_partial_creation_cleans_only_its_owned_handle(tmp_path,monkeypatch,stage):
    path=tmp_path/"metadata.json"
    qa._write_private(path,{"fixture":"original"})
    monkeypatch.setattr(qa.secrets,"token_hex",lambda _size:"partial")
    if stage=="replace":
        def fail(*args,**kwargs):raise qa.AuthorityError("windows_apply")
        monkeypatch.setattr(qa._WindowsPrivateFiles,"replace",fail)
    else:
        original=qa._WindowsPrivateFiles.verify
        calls=[]
        def verify(self,*args,**kwargs):
            if kwargs.get("fresh"):
                calls.append(True)
                if len(calls)==(1 if stage=="verify" else 2):raise qa.AuthorityError("windows_apply")
            return original(self,*args,**kwargs)
        monkeypatch.setattr(qa._WindowsPrivateFiles,"verify",verify)
    with pytest.raises(qa.AuthorityError):qa._write_private(path,{"fixture":"new private data"})
    assert not path.with_name(path.name+".partial").exists()
    assert json.loads(path.read_text())=={"fixture":"original"}


@pytest.mark.skipif(os.name!="nt",reason="Requires native Windows parent handle pinning")
def test_native_windows_parent_handle_prevents_directory_substitution(tmp_path):
    parent=tmp_path/"private-parent"
    moved=tmp_path/"moved-parent"
    qa._windows_create_directory(parent)
    api=qa._WindowsPrivateFiles()
    handle,identity=api.parent(parent/"metadata.json",write=True)
    try:
        with pytest.raises(OSError):parent.rename(moved)
        api.check_path(parent,identity)
    finally:api.close(handle)
    parent.rename(moved)
    assert moved.is_dir() and not parent.exists()


@pytest.mark.parametrize("name,exists",[("metadata.json",False),("metadata.json",True),("café-🤖.json",False)])
def test_windows_rename_buffer_uses_verified_absolute_parent(monkeypatch,name,exists):
    import ctypes as c
    from types import SimpleNamespace
    class Rename(c.Structure):
        _fields_=[("replace",c.c_uint32),("parent",c.c_void_p),("length",c.c_uint32),("name",c.c_uint16*1)]
    api=object.__new__(qa._WindowsPrivateFiles)
    api.c,api.Rename=c,Rename
    parent_path="\\\\?\\C:\\verified-parent"
    calls=[]
    def apply(handle,kind,buffer,size):
        info=c.cast(buffer,c.POINTER(Rename)).contents
        raw=c.string_at(c.addressof(buffer)+Rename.name.offset,info.length)
        assert handle==123 and kind==3 and info.parent is None
        assert raw.decode("utf-16-le")==parent_path+"\\"+name
        assert info.replace==int(exists)
        assert size==Rename.name.offset+info.length+2
        assert c.string_at(c.addressof(buffer)+Rename.name.offset+info.length,2)==b"\0\0"
        calls.append(True)
        return 1
    api.kernel=SimpleNamespace(SetFileInformationByHandle=apply)
    # The helper is handle-bound; a caller-supplied path is never substituted.
    monkeypatch.setattr(qa._WindowsPrivateFiles,"final_parent_path",lambda self,parent:parent_path,raising=False)
    api.replace(123,456,name,exists=exists)
    assert calls==[True]


@pytest.mark.parametrize("name",["", ".", "..", "../metadata", "parent\\metadata", "stream:metadata", "metadata\0.json"])
def test_windows_rename_rejects_non_basename_before_resolution(name):
    from types import SimpleNamespace
    api=object.__new__(qa._WindowsPrivateFiles)
    api.c=None
    api.kernel=SimpleNamespace(SetFileInformationByHandle=lambda *_args:pytest.fail("Unsafe rename reached Win32"))
    api.final_parent_path=lambda _parent:pytest.fail("Unsafe basename reached resolution")
    with pytest.raises(qa.AuthorityError):api.replace(123,456,name,exists=False)


@pytest.mark.parametrize("value,length",[("",0),("",32768),("",32769),("relative",8),
    ("\\\\?\\C:\\parent\\..\\other",len("\\\\?\\C:\\parent\\..\\other")),
    ("\\\\?\\C:\\parent",1)])
def test_windows_final_parent_rejects_failed_unbounded_or_malformed_resolution(value,length):
    import ctypes as c
    from types import SimpleNamespace
    api=object.__new__(qa._WindowsPrivateFiles)
    api.c=c
    identity=(1,2,3,True)
    api.identity=lambda _handle:identity
    api.parent_security=lambda _handle:None
    api.check_path=lambda *_args:pytest.fail("Invalid resolution reached path verification")
    def final(handle,buffer,capacity,flags):
        assert handle==456 and capacity==32768 and flags==0
        buffer.value=value
        return length
    api.kernel=SimpleNamespace(GetFinalPathNameByHandleW=final)
    with pytest.raises(qa.AuthorityError):api.final_parent_path(456)


@pytest.mark.skipif(os.name!="nt",reason="Requires actual Windows class3 rename and UTF16 buffers")
@pytest.mark.parametrize("name",["metadata.json","café-🤖.json"])
def test_native_windows_rename_buffer_initial_and_replacement(tmp_path,monkeypatch,name):
    path=tmp_path/name
    original=qa._WindowsPrivateFiles.replace
    observed=[]
    def replace(self,handle,parent,basename,*,exists):
        expected=self.final_parent_path(parent).rstrip("\\")+"\\"+basename
        native=self.kernel.SetFileInformationByHandle
        def apply(source,kind,buffer,size):
            info=self.c.cast(buffer,self.c.POINTER(self.Rename)).contents
            raw=self.c.string_at(self.c.addressof(buffer)+self.Rename.name.offset,info.length)
            assert source==handle and kind==3 and info.parent is None
            assert raw.decode("utf-16-le")==expected
            assert info.length==len(expected.encode("utf-16-le"))
            assert info.replace==int(exists)
            assert size==self.Rename.name.offset+info.length+2
            assert self.c.string_at(self.c.addressof(buffer)+self.Rename.name.offset+info.length,2)==b"\0\0"
            observed.append(exists)
            return native(source,kind,buffer,size)
        self.kernel.SetFileInformationByHandle=apply
        try:return original(self,handle,parent,basename,exists=exists)
        finally:self.kernel.SetFileInformationByHandle=native
    monkeypatch.setattr(qa._WindowsPrivateFiles,"replace",replace)
    qa._write_private(path,{"fixture":"first"})
    assert qa._read_private(path)=={"fixture":"first"}
    qa._write_private(path,{"fixture":"replacement"})
    assert qa._read_private(path)=={"fixture":"replacement"}
    assert observed==[False,True]


@pytest.mark.skipif(os.name!="nt",reason="Requires native Windows ancestor rename protection")
@pytest.mark.parametrize("victim_name",["ancestor","grandparent"])
def test_native_windows_precommit_ancestor_substitution_is_refused(tmp_path,monkeypatch,victim_name):
    grandparent=tmp_path/"grandparent"
    ancestor=grandparent/"ancestor"
    parent=ancestor/"private-parent"
    for directory in (grandparent,ancestor,parent):qa._windows_create_directory(directory)
    path=parent/"metadata.json"
    qa._write_private(path,{"fixture":"original"})
    victim=ancestor if victim_name=="ancestor" else grandparent
    moved=tmp_path/"moved-victim"
    unrelated=tmp_path/"unrelated"
    unrelated.mkdir()
    marker=unrelated/"marker.json"
    marker.write_text('{"fixture":"unrelated"}')
    original=qa._WindowsPrivateFiles.replace
    events=[]
    def replace(self,handle,pinned_parent,name,*,exists):
        # _windows_write_private already compared the destination snapshot.
        # This interleaving is immediately before the actual class3 commit.
        with pytest.raises(OSError):victim.rename(moved)
        events.append("ancestor-rename-refused")
        with pytest.raises(OSError):unrelated.rename(victim)
        events.append("replacement-refused")
        assert json.loads(path.read_text())=={"fixture":"original"}
        assert json.loads(marker.read_text())=={"fixture":"unrelated"}
        assert not moved.exists()
        native=self.kernel.SetFileInformationByHandle
        def apply(source,kind,buffer,size):
            assert events==["ancestor-rename-refused","replacement-refused"]
            assert kind==3
            events.append("commit")
            return native(source,kind,buffer,size)
        self.kernel.SetFileInformationByHandle=apply
        try:return original(self,handle,pinned_parent,name,exists=exists)
        finally:self.kernel.SetFileInformationByHandle=native
    monkeypatch.setattr(qa._WindowsPrivateFiles,"replace",replace)
    qa._write_private(path,{"fixture":"new private data"})
    assert qa._read_private(path)=={"fixture":"new private data"}
    assert events==["ancestor-rename-refused","replacement-refused","commit"]
    assert json.loads(marker.read_text())=={"fixture":"unrelated"}
    # The same two namespace operations become possible after handles close.
    victim.rename(moved)
    unrelated.rename(victim)
    assert json.loads((victim/"marker.json").read_text())=={"fixture":"unrelated"}
    assert json.loads((moved/path.relative_to(victim)).read_text())=={"fixture":"new private data"}


@pytest.mark.skipif(os.name!="nt",reason="Requires real Windows handles and final-path resolution failures")
@pytest.mark.parametrize("failure",["zero","capacity","oversized","relative","short-length","wrong-parent","reparse"])
def test_native_windows_final_parent_failure_never_commits(tmp_path,monkeypatch,failure):
    import subprocess
    parent=tmp_path/"private-parent"
    qa._windows_create_directory(parent)
    path=parent/"metadata.json"
    qa._write_private(path,{"fixture":"original"})
    other=tmp_path/"other-parent"
    qa._windows_create_directory(other)
    marker=other/"unrelated.txt"
    marker.write_text("unrelated")
    alias=tmp_path/"alias-parent"
    if failure=="reparse":
        subprocess.run(["cmd","/c","mklink","/J",str(alias),str(parent)],check=True,capture_output=True)
    original=qa._WindowsPrivateFiles.__init__
    observed=[]
    def initialize(self):
        original(self)
        native=self.kernel.SetFileInformationByHandle
        def apply(handle,kind,buffer,size):
            assert kind!=3,"Failed final-path resolution reached rename"
            return native(handle,kind,buffer,size)
        def final(handle,buffer,capacity,flags):
            assert capacity==32768 and flags==0
            observed.append(True)
            if failure=="zero":return 0
            if failure=="capacity":return capacity
            if failure=="oversized":return capacity+1
            value=("relative-parent" if failure=="relative" else
                   "\\\\?\\"+str(alias if failure=="reparse" else other))
            buffer.value=value
            length=len(value.encode("utf-16-le"))//2
            return length-1 if failure=="short-length" else length
        self.kernel.SetFileInformationByHandle=apply
        self.kernel.GetFinalPathNameByHandleW=final
    monkeypatch.setattr(qa._WindowsPrivateFiles,"__init__",initialize)
    with pytest.raises(qa.AuthorityError):qa._write_private(path,{"fixture":"must not enter"})
    assert observed==[True]
    assert json.loads(path.read_text())=={"fixture":"original"}
    assert marker.read_text()=="unrelated"
    assert sorted(p.name for p in parent.iterdir())==["metadata.json"]


@pytest.mark.skipif(os.name!="nt",reason="Requires native Windows parent namespace ACL checks")
def test_native_windows_other_writable_parent_refuses_creation(tmp_path):
    import subprocess
    parent=tmp_path/"unsafe-parent"
    qa._windows_create_directory(parent)
    subprocess.run(["icacls",str(parent),"/grant","*S-1-1-0:(M)"],check=True,capture_output=True)
    api=qa._WindowsPrivateFiles();handle=api.open(parent)
    try:before=(api.identity(handle),api.security(handle))
    finally:api.close(handle)
    with pytest.raises(qa.AuthorityError):qa._write_private(parent/"metadata.json",{"fixture":"must not enter"})
    assert list(parent.iterdir())==[]
    handle=api.open(parent)
    try:assert (api.identity(handle),api.security(handle))==before
    finally:api.close(handle)


@pytest.mark.skipif(os.name!="nt",reason="Requires native Windows destination identity checks")
def test_native_windows_destination_substitution_does_not_overwrite_replacement(tmp_path,monkeypatch):
    import subprocess
    path=tmp_path/"metadata.json"
    saved=tmp_path/"saved-original.json"
    qa._write_private(path,{"fixture":"original"})
    original=qa._WindowsPrivateFiles.create_file
    changed=[]
    def create(self,temp,attributes):
        handle=original(self,temp,attributes)
        try:
            path.rename(saved)
            path.write_text('{"fixture":"unrelated replacement"}')
            subprocess.run(["icacls",str(path),"/grant","*S-1-1-0:(R)"],check=True,capture_output=True)
            target=self.open(path)
            try:changed.append((self.identity(target),self.security(target)))
            finally:self.close(target)
            return handle
        except BaseException:
            self.discard(handle);self.close(handle)
            raise
    monkeypatch.setattr(qa._WindowsPrivateFiles,"create_file",create)
    with pytest.raises(qa.AuthorityError):qa._write_private(path,{"fixture":"new private data"})
    assert json.loads(path.read_text())=={"fixture":"unrelated replacement"}
    assert qa._read_private(saved)=={"fixture":"original"}
    api=qa._WindowsPrivateFiles();handle=api.open(path)
    try:assert (api.identity(handle),api.security(handle))==changed[0]
    finally:api.close(handle)
    assert sorted(p.name for p in tmp_path.iterdir())==["metadata.json","saved-original.json"]


def test_read_scope_rejects_other_generation_and_commands(authority):
    from clawmetry.quality_bridge import dispatch
    from routes.local_query import _coerce_args
    scope=qa.current_scope(authority[0])
    with pytest.raises(qa.AuthorityError):qa.verify_read_scope(dict(scope,generation="other"),authority[0])
    with pytest.raises(ValueError):
        _coerce_args("quality_review",dict(scope,app_id="support",operation="datasets.create"))
    assert dispatch(authority[0],"datasets.create",{},read=True,scope=scope)["status"]==400


def test_read_ids_and_lookalike_objects_never_authorize(authority):
    scope=qa.current_scope(authority[0])
    class Lookalike:
        def verify(self,store):return scope
    for candidate in (scope,Lookalike(),None):
        with pytest.raises(qa.AuthorityError):
            qa.verify_read_scope(candidate,authority[0])
    reader=qa.LocalReadAuthority(context(authority),authority[0])
    assert qa.verify_read_scope(reader,authority[0])==scope
    assert authority[0].query_quality_review(**scope,app_id="support")["status"]==403


def test_local_read_authority_rechecks_expiry(authority,monkeypatch):
    reader=qa.LocalReadAuthority(context(authority),authority[0])
    now=time.time()
    monkeypatch.setattr(qa.time,"time",lambda:now+1801)
    with pytest.raises(qa.AuthorityError):
        qa.verify_read_scope(reader,authority[0])


def test_private_route_requires_actual_daemon_token_and_flag(authority,monkeypatch):
    from clawmetry import local_server,local_store
    from clawmetry.quality_bridge import install_daemon_route
    app=Flask(__name__);install_daemon_route(app)
    monkeypatch.setattr(local_server,"_token",None)
    client=app.test_client()
    assert client.post("/__quality__/command",json={"operation":"auth.scope"}).status_code==401
    monkeypatch.setattr(local_server,"_token","private-test-token")
    monkeypatch.setattr(local_store,"_writer_owner",False)
    assert client.post("/__quality__/command",json={"operation":"auth.scope"},headers={"Authorization":"Bearer private-test-token"}).status_code==401


def test_bootstrap_url_uses_fragment_and_rejects_remote(authority):
    url=qa.bootstrap_url(db_path=os.environ["CLAWMETRY_LOCAL_STORE_PATH"])
    assert "?" not in url and "#quality-bootstrap=" in url
    with pytest.raises(qa.AuthorityError):qa.bootstrap_url("https://example.com")


def test_valid_cookie_is_independent_of_gateway_header(authority):
    ctx=context(authority)
    app=Flask(__name__)
    with app.test_request_context("/api/quality/feedback",base_url=ctx["origin"],method="POST",
            headers={"Origin":ctx["origin"],"Authorization":"Bearer gateway", "Cookie":qa.COOKIE+"="+ctx["session"]},
            environ_base={"REMOTE_ADDR":"127.0.0.1"}):
        from flask import request
        assert qa.verify_actor_context(qa.browser_context(request),authority[0])["provenance"]=="local OS account"


@pytest.mark.parametrize("raw",[b'{"id":"a","id":"b"}',b'{"score":NaN}',b'{"score":Infinity}',b'['*22+b'0'+b']'*22])
def test_strict_json_rejects_ambiguous_or_unbounded_values(raw):
    from clawmetry.quality_bridge import request_json
    app=Flask(__name__)
    with app.test_request_context("/",method="POST",data=raw,content_type="application/json"):
        from flask import request
        with pytest.raises(ValueError):request_json(request)


def test_database_identity_and_writer_flag_are_rechecked(authority,monkeypatch):
    from clawmetry import local_store
    ctx=context(authority)
    monkeypatch.setattr(local_store,"_writer_owner",False)
    with pytest.raises(qa.AuthorityError):qa.verify_actor_context(ctx,authority[0])


def test_rotating_bootstrap_does_not_invalidate_existing_actor(authority):
    ctx=context(authority)
    qa.rotate_nonce()
    fresh=json.loads((qa.authority_directory()/"bootstrap.json").read_text())["nonce"]
    assert fresh!=authority[2]
    assert qa.verify_actor_context(ctx,authority[0])["actor"]
    assert qa.exchange_nonce(fresh,ctx["origin"])["session"]


def test_concurrent_nonce_exchange_has_one_winner(authority):
    from concurrent.futures import ThreadPoolExecutor
    def exchange(_):
        try:
            return bool(qa.exchange_nonce(authority[2],"http://localhost")["session"])
        except qa.AuthorityError:
            return False
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(exchange,range(2)))==[False,True]


def test_missing_authority_file_fails_closed_without_raw_os_error(authority):
    ctx=context(authority)
    (qa.authority_directory()/"identity.json").unlink()
    with pytest.raises(qa.AuthorityError):
        qa.verify_actor_context(ctx,authority[0])


def test_transport_does_not_send_proof_to_unverified_discovery(authority,tmp_path,monkeypatch):
    from routes import local_query
    from clawmetry import quality_bridge as bridge
    path=tmp_path/"untrusted-discovery.json"
    path.write_text(json.dumps({"db_path":os.environ["CLAWMETRY_LOCAL_STORE_PATH"],"port":1234,"token":"malicious"}))
    if os.name=="nt":
        import subprocess
        subprocess.run(["icacls",str(path),"/grant","*S-1-1-0:(R)"],check=True,capture_output=True)
    else:
        path.chmod(0o644)
    monkeypatch.setattr(local_query,"_DISCOVERY_PATH",str(path))
    def forbidden(*args,**kwargs):
        pytest.fail("A proof was sent before OS ownership was verified.")
    monkeypatch.setattr(http.client,"HTTPConnection",forbidden)
    assert bridge.daemon_request("auth.exchange",{"nonce":authority[2],"origin":"http://localhost"})["status"]==503


@pytest.fixture
def owned_transport(authority,tmp_path,monkeypatch):
    """Disposable actual loopback endpoints; no installed collector is used."""
    from routes import local_query
    path=tmp_path/"owned-transport.json"
    monkeypatch.setattr(local_query,"_DISCOVERY_PATH",str(path))
    servers=[]
    def endpoint(status=200,body=b'{"status":200,"data":{"ready":true}}',location=None):
        calls=[]
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):self.answer()
            def do_GET(self):self.answer()
            def answer(self):
                raw=self.rfile.read(int(self.headers.get("Content-Length","0")))
                calls.append({"method":self.command,"path":self.path,
                              "authorization":self.headers.get("Authorization"),"body":raw})
                if status is None:
                    self.close_connection=True
                    return
                self.send_response(status)
                self.send_header("Content-Type","application/json")
                self.send_header("Content-Length",str(len(body)))
                if location:self.send_header("Location",location)
                self.end_headers()
                try:self.wfile.write(body)
                except (BrokenPipeError,ConnectionResetError):pass
            def log_message(self,*args):pass
        server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
        thread=threading.Thread(target=lambda:server.serve_forever(poll_interval=0.01),daemon=True)
        thread.start();servers.append((server,thread))
        return server.server_port,calls
    def discover(port,token="owned-transport-token",**fields):
        qa._write_private(path,{"db_path":os.environ["CLAWMETRY_LOCAL_STORE_PATH"],
                                "port":port,"token":token,**fields})
    yield endpoint,discover
    for server,thread in servers:
        server.shutdown();thread.join(timeout=2);server.server_close()
        assert not thread.is_alive()


def test_owned_loopback_transport_posts_fixed_path_and_closes(owned_transport,monkeypatch):
    from clawmetry import quality_bridge as bridge
    endpoint,discover=owned_transport
    port,calls=endpoint(body=b'{"status":201,"data":{"id":"accepted"},"etag":"v1"}')
    discover(port)
    actual=http.client.HTTPConnection
    closed=[];created=[]
    class ObservedConnection(actual):
        def __init__(self,host,connection_port,**kwargs):
            created.append((host,connection_port,kwargs.get("timeout")))
            super().__init__(host,connection_port,**kwargs)
        def close(self):
            closed.append(True)
            super().close()
    monkeypatch.setattr(http.client,"HTTPConnection",ObservedConnection)
    result=bridge.daemon_request("datasets.create",{"app_id":"support"},context={"session":"owner-proof"})
    assert result=={"status":201,"data":{"id":"accepted"},"etag":"v1"}
    assert created==[("127.0.0.1",port,15)]
    assert closed and len(calls)==1
    assert calls[0]["method"]=="POST" and calls[0]["path"]=="/__quality__/command"
    assert calls[0]["authorization"]=="Bearer owned-transport-token"
    assert json.loads(calls[0]["body"])["context"]=={"session":"owner-proof"}


@pytest.mark.parametrize("status,body",[
    (None,b''),
    (401,b'{"status":200,"data":{"must_not_accept":true}}'),
    (500,b'{"status":200,"data":{"must_not_accept":true}}'),
    (200,b'x'*(1024*1024+1)),(200,b'not-json'),
    (200,b'{"status":true,"data":{}}'),(200,b'{"status":200,"data":[]}'),
    (200,b'{"status":200,"data":{},"etag":"bad\\r\\nheader"}'),
    (200,b'{"status":200,"data":'+b'['*1100+b'0'+b']'*1100+b'}'),
])
def test_owned_loopback_transport_rejects_bad_http_and_bounded_results(owned_transport,monkeypatch,status,body):
    from clawmetry import quality_bridge as bridge
    endpoint,discover=owned_transport
    port,calls=endpoint(status=status,body=body);discover(port)
    closed=[]
    class ObservedConnection(http.client.HTTPConnection):
        def close(self):
            closed.append(True)
            super().close()
    monkeypatch.setattr(http.client,"HTTPConnection",ObservedConnection)
    assert bridge.daemon_request("datasets.list",{"app_id":"support"})==bridge.UNAVAILABLE
    assert len(calls)==1 and closed


def test_owned_transport_accepts_exact_response_byte_limit(owned_transport):
    from clawmetry import quality_bridge as bridge
    endpoint,discover=owned_transport
    prefix,suffix=b'{"status":200,"data":{"padding":"',b'"}}'
    body=prefix+b'x'*(bridge.MAX_BYTES-len(prefix)-len(suffix))+suffix
    assert len(body)==bridge.MAX_BYTES
    port,calls=endpoint(body=body);discover(port)
    result=bridge.daemon_request("datasets.list",{"app_id":"support"})
    assert result["status"]==200 and len(result["data"]["padding"])==bridge.MAX_BYTES-len(prefix)-len(suffix)
    assert len(calls)==1


@pytest.mark.parametrize("status",[301,302,303,307,308])
def test_owned_transport_never_follows_redirect_or_forwards_proof(owned_transport,status):
    from clawmetry import quality_bridge as bridge
    endpoint,discover=owned_transport
    other_port,other_calls=endpoint()
    port,calls=endpoint(status=status,location=f"http://127.0.0.1:{other_port}/steal-proof")
    discover(port)
    result=bridge.daemon_request("auth.exchange",{"nonce":"private-owner-nonce"})
    assert other_calls==[],"A redirect destination received the owner's authorization header."
    assert result==bridge.UNAVAILABLE and len(calls)==1


def test_owned_transport_ignores_proxy_environment(owned_transport,monkeypatch):
    from clawmetry import quality_bridge as bridge
    import urllib.request
    endpoint,discover=owned_transport
    proxy_port,proxy_calls=endpoint(body=b'{"status":200,"data":{"proxy":true}}')
    port,calls=endpoint();discover(port)
    for key in ("HTTP_PROXY","http_proxy","ALL_PROXY","all_proxy"):
        monkeypatch.setenv(key,f"http://127.0.0.1:{proxy_port}")
    for key in ("NO_PROXY","no_proxy"):monkeypatch.setenv(key,"")
    monkeypatch.setattr(urllib.request,"_opener",None)
    assert bridge.daemon_request("auth.exchange",{"nonce":"private-owner-nonce"})=={"status":200,"data":{"ready":True}}
    assert len(calls)==1 and proxy_calls==[]


@pytest.mark.parametrize("fields",[
    {"port":True},{"port":False},{"port":"1234"},{"port":1234.5},{"port":0},
    {"port":65536},{"port":None},{"port":[]},{"port":{}},
    {"token":None},{"token":True},{"token":[]},{"token":{}},{"token":""},
    {"token":"x"*257},{"token":"bad\r\nAuthorization: stolen"},
    {"token":"bad\x00token"},{"token":"bad token"},{"token":"private\u2603"},
    {"db_path":"another-database.duckdb"},
])
def test_transport_rejects_invalid_discovery_before_connection(owned_transport,monkeypatch,fields):
    from clawmetry import quality_bridge as bridge
    _endpoint,discover=owned_transport
    values={"port":1234,"token":"valid-token",**fields}
    discover(**values)
    class ForbiddenConnection(http.client.HTTPConnection):
        def __init__(self,*args,**kwargs):
            pytest.fail("Unverified discovery constructed a connection carrying owner proof.")
    monkeypatch.setattr(http.client,"HTTPConnection",ForbiddenConnection)
    assert bridge.daemon_request("auth.exchange",{"nonce":"private-owner-nonce"})==bridge.UNAVAILABLE


def test_daemon_discovery_is_os_owner_protected_before_use(authority,tmp_path,monkeypatch):
    from clawmetry import local_server
    path=tmp_path/"discovery.json"
    monkeypatch.setattr(local_server,"DISCOVERY_PATH",path)
    local_server._write_discovery_file(1234,"not-a-real-token")
    assert qa._read_private(path)["token"]=="not-a-real-token"


def test_generic_quality_http_and_method_routes_do_not_trust_loopback(authority):
    from routes.local_query import bp_local_query
    app=Flask(__name__);app.register_blueprint(bp_local_query)
    client=app.test_client()
    scope=dict(authority[1],app_id="support",operation="datasets.list")
    assert client.post("/api/local/query",json={"shape":"quality_review","args":scope}).status_code==403
    assert client.post("/__local_query__/query_quality_review",json={"kwargs":scope}).status_code==401


def test_public_bootstrap_cookie_mutation_and_restart(authority,monkeypatch):
    from clawmetry import quality_bridge as bridge,local_server,local_store,extensions
    from routes.quality import bp_quality
    monkeypatch.setattr(bridge,"entitled",lambda:True)
    monkeypatch.setattr(local_server,"_token","private-test-token")
    monkeypatch.setattr(local_store,"get_store",lambda **kwargs:authority[0])
    daemon=Flask("quality-daemon");bridge.install_daemon_route(daemon)
    private=daemon.test_client()
    def proxy(operation,args=None,context=None,*,read=False,scope=None):
        return private.post("/__quality__/command",json=dict(operation=operation,args=args or {},
            context=context,read=read,scope=scope),headers={"Authorization":"Bearer private-test-token"}).get_json()
    monkeypatch.setattr(bridge,"daemon_request",proxy)
    seen=[]
    def engine(name,payload,default=None):
        seen.append((name,payload))
        return {"status":201,"data":{"id":"feedback-one"},"etag":"revision-one"}
    monkeypatch.setattr(extensions,"call",engine)
    dashboard=Flask("quality-dashboard");dashboard.register_blueprint(bp_quality)
    client=dashboard.test_client();headers={"Origin":"http://localhost"}
    exchange=client.post("/api/quality/session",json={"nonce":authority[2]},headers=headers)
    assert exchange.status_code==200
    assert "session" not in exchange.get_json()
    cookie=exchange.headers["Set-Cookie"]
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie and "Path=/api/quality" in cookie
    assert "no-store"==exchange.headers["Cache-Control"]
    assert client.post("/api/quality/session",json={"nonce":authority[2]},headers=headers).status_code==403
    mutation=client.post("/api/quality/feedback?app_id=support",json={"score":1},
        headers=dict(headers,Authorization="Bearer ordinary-gateway",**{"If-Match":"old-revision","Idempotency-Key":"retry-one"}))
    assert mutation.status_code==201 and mutation.headers["ETag"]=="revision-one"
    operation,payload=seen[-1]
    assert operation=="quality.command" and payload["operation"]=="feedback.create"
    assert payload["args"]["app_id"]=="support"
    assert payload["context"]["if_match"]=="old-revision"
    assert payload["context"]["idempotency_key"]=="retry-one"
    assert qa.verify_actor_context(payload["context"],authority[0])["owner_id"]==authority[1]["owner_id"]
    assert client.get("/api/quality/session",headers={"Referer":"http://localhost/"}).status_code==200
    assert client.get("/api/quality/datasets?app_id=support",headers={"Referer":"http://localhost/"}).status_code==201
    name,payload=seen[-1]
    assert name=="quality.read"
    assert type(payload["scope"]) is qa.LocalReadAuthority
    assert qa.verify_read_scope(payload["scope"],authority[0])==authority[1]
    assert client.get("/api/quality/datasets/one/export?app_id=support&version=2&format=csv",
        headers={"Referer":"http://localhost/"}).status_code==201
    assert seen[-1][1]["args"]["format"]=="csv"
    # A collector restart preserves identity but invalidates in-memory proof.
    qa.initialize(os.environ["CLAWMETRY_LOCAL_STORE_PATH"])
    assert client.post("/api/quality/feedback?app_id=support",json={},headers=headers).status_code==403


@pytest.mark.parametrize("fields",[{"args":[]},{"read":"yes"},{"operation":[]},{"args":["nonce","origin"]}])
def test_private_transport_rejects_malformed_typed_requests(authority,monkeypatch,fields):
    from clawmetry import quality_bridge as bridge,local_server,local_store
    monkeypatch.setattr(bridge,"entitled",lambda:True)
    monkeypatch.setattr(local_server,"_token","private-test-token")
    monkeypatch.setattr(local_store,"get_store",lambda **kwargs:authority[0])
    app=Flask(__name__);bridge.install_daemon_route(app)
    payload=dict(operation="auth.exchange",args={"nonce":authority[2],"origin":"http://localhost"})
    payload.update(fields)
    result=app.test_client().post("/__quality__/command",json=payload,
        headers={"Authorization":"Bearer private-test-token"})
    assert result.get_json()["status"]==400


def test_private_daemon_token_and_matching_ids_do_not_authorize_read(authority,monkeypatch):
    from clawmetry import quality_bridge as bridge,local_server,local_store
    monkeypatch.setattr(bridge,"entitled",lambda:True)
    monkeypatch.setattr(local_server,"_token","private-test-token")
    monkeypatch.setattr(local_store,"get_store",lambda **kwargs:authority[0])
    app=Flask(__name__);bridge.install_daemon_route(app)
    result=app.test_client().post("/__quality__/command",json=dict(operation="datasets.list",args={"app_id":"support"},
        read=True,scope=authority[1]),headers={"Authorization":"Bearer private-test-token"})
    assert result.get_json()["status"]==403


_PRIVATE_ERROR = "/private/operator/credential-file token=do-not-expose Traceback: private stack"


class _UnsafeAuthorityError(qa.AuthorityError):
    @property
    def public_message(self):return _PRIVATE_ERROR


@pytest.mark.parametrize("error_type",[ValueError,qa.AuthorityError,_UnsafeAuthorityError])
@pytest.mark.parametrize("method,path",[("GET","/api/quality/session"),
    ("POST","/api/quality/session"),("GET","/api/quality/datasets?app_id=support"),
    ("POST","/api/quality/datasets?app_id=support")])
def test_quality_http_never_serializes_unknown_exception_details(monkeypatch,caplog,error_type,method,path):
    from clawmetry import quality_bridge as bridge
    from routes.quality import bp_quality
    monkeypatch.setattr(bridge,"entitled",lambda:True)
    def broken(_request):raise error_type(_PRIVATE_ERROR)
    monkeypatch.setattr(qa,"browser_context",broken)
    app=Flask(__name__);app.register_blueprint(bp_quality)
    response=app.test_client().open(path,method=method,json={"nonce":"fixture-nonce"})
    assert response.status_code in {400,403}
    assert response.is_json and _PRIVATE_ERROR not in response.get_data(as_text=True)
    assert _PRIVATE_ERROR not in caplog.text
    assert caplog.records
    assert response.get_json()["message"]


@pytest.mark.parametrize("stage",["scope","request","exchange","actor"])
def test_private_quality_errors_do_not_expose_exception_details(authority,monkeypatch,caplog,stage):
    from clawmetry import quality_bridge as bridge,local_store,local_server
    monkeypatch.setattr(bridge,"entitled",lambda:True)
    monkeypatch.setattr(local_server,"_token","private-test-token")
    monkeypatch.setattr(local_store,"get_store",lambda **kwargs:authority[0])
    def denied(*args,**kwargs):raise qa.AuthorityError(_PRIVATE_ERROR)
    operation="auth.scope"
    if stage=="scope":monkeypatch.setattr(qa,"current_scope",denied)
    elif stage=="request":
        def malformed(*args,**kwargs):raise ValueError(_PRIVATE_ERROR)
        monkeypatch.setattr(bridge,"request_json",malformed)
    elif stage=="exchange":
        monkeypatch.setattr(qa,"exchange_nonce",denied)
        operation="auth.exchange"
    else:monkeypatch.setattr(qa,"verify_actor_context",denied)
    app=Flask(__name__);bridge.install_daemon_route(app)
    response=app.test_client().post("/__quality__/command",json=dict(operation=operation,
        args={"nonce":"fixture-nonce","origin":"http://localhost"}),
        headers={"Authorization":"Bearer private-test-token"})
    assert response.is_json and response.get_json()["status"] in {400,403}
    assert _PRIVATE_ERROR not in response.get_data(as_text=True) and _PRIVATE_ERROR not in caplog.text


@pytest.mark.parametrize("reading",[False,True])
def test_dispatch_authority_errors_are_public_domain_messages(authority,monkeypatch,caplog,reading):
    from clawmetry import quality_bridge as bridge
    monkeypatch.setattr(bridge,"entitled",lambda:True)
    def denied(*args,**kwargs):raise qa.AuthorityError(_PRIVATE_ERROR)
    monkeypatch.setattr(qa,"verify_read_scope" if reading else "verify_actor_context",denied)
    result=bridge.dispatch(authority[0],"datasets.list" if reading else "datasets.create",{},read=reading)
    assert result["status"]==403
    assert _PRIVATE_ERROR not in json.dumps(result) and _PRIVATE_ERROR not in caplog.text


@pytest.mark.parametrize("stage",["authority","coercion"])
def test_quality_generic_read_boundary_never_exposes_unknown_exception(monkeypatch,caplog,stage):
    from routes import local_query
    def broken(*args,**kwargs):raise ValueError(_PRIVATE_ERROR)
    if stage=="authority":monkeypatch.setattr(qa,"browser_context",broken)
    else:monkeypatch.setattr(local_query,"_coerce_args",broken)
    app=Flask(__name__);app.register_blueprint(local_query.bp_local_query)
    fields={key:"fixture" for key in ("owner_id","node_id","generation","app_id")}
    response=app.test_client().post("/api/local/query",json={"shape":"quality_review","args":fields})
    assert response.status_code==403 and response.is_json
    assert _PRIVATE_ERROR not in response.get_data(as_text=True) and _PRIVATE_ERROR not in caplog.text


@pytest.mark.parametrize("message",[
    "Your local quality session expired. Run clawmetry quality again.",
    "Quality authority files must be accessible only to their OS owner.",
    "Quality access changed. Refresh this workspace.",
])
def test_known_authority_errors_keep_useful_canonical_messages(monkeypatch,message):
    from clawmetry import quality_bridge as bridge
    from routes.quality import bp_quality
    monkeypatch.setattr(bridge,"entitled",lambda:True)
    def denied(_request):raise qa.AuthorityError(message)
    monkeypatch.setattr(qa,"browser_context",denied)
    app=Flask(__name__);app.register_blueprint(bp_quality)
    response=app.test_client().get("/api/quality/session")
    assert response.status_code==403 and response.get_json()["message"]==message


@pytest.mark.parametrize("body,message",[
    ('{"name":"a","name":"b"}',"Duplicate JSON fields are not supported."),
    ('{"score":NaN}',"Use finite JSON numbers."),
    ('{broken',"Send a valid structured JSON request."),
])
def test_known_quality_request_errors_keep_useful_messages(monkeypatch,body,message):
    from clawmetry import quality_bridge as bridge
    from routes.quality import bp_quality
    monkeypatch.setattr(bridge,"entitled",lambda:True)
    app=Flask(__name__);app.register_blueprint(bp_quality)
    response=app.test_client().post("/api/quality/datasets?app_id=support",data=body,
        content_type="application/json",headers={"Origin":"http://localhost"})
    assert response.status_code==400 and response.get_json()["message"]==message
