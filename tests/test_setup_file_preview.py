"""Regression coverage for file bytes, preview limits and root boundaries."""
import base64
import importlib.util
from pathlib import Path
import sys

import pytest


MODULE = Path(__file__).resolve().parents[1] / "clawmetry/runtime_memory.py"
spec = importlib.util.spec_from_file_location("setup_preview_memory", MODULE)
memory = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = memory
spec.loader.exec_module(memory)


@pytest.fixture
def root(tmp_path, monkeypatch):
    skill_root = tmp_path / "skills"
    skill_root.mkdir()
    entry = memory.RuntimeCatalogEntry("test", "Test", (
        memory.RootSpec("skills", str(skill_root)),
    ))
    monkeypatch.setattr(memory, "_entry_by_id", lambda runtime: entry)
    return skill_root


@pytest.mark.parametrize("name,raw,mime", [
    ("icon.png", b"\x89PNG\r\n\x1a\n\x00\xff", "image/png"),
    ("photo.JPG", b"\xff\xd8\xff\xe0", "image/jpeg"),
    ("animation.gif", b"GIF89a\x00", "image/gif"),
    ("icon.svg", b'<svg xmlns="http://www.w3.org/2000/svg"/>', "image/svg+xml"),
    ("icon.webp", b"RIFF\x00\x00\x00\x00WEBP", "image/webp"),
])
def test_images_preserve_original_bytes(root, name, raw, mime):
    (root / name).write_bytes(raw)
    data = memory.read_runtime_file("test", str(root), name)
    assert data["preview_type"] == "image"
    assert data["content"] == ""
    header, encoded = data["data_url"].split(",", 1)
    assert header == "data:" + mime + ";base64"
    assert base64.b64decode(encoded) == raw


@pytest.mark.parametrize("raw", [b"\x00\x01\x02", b"SQLite format 3\x00", b"\xff\xfe\xfd"])
def test_binary_never_becomes_garbled_text(root, raw):
    (root / "asset.bin").write_bytes(raw)
    data = memory.read_runtime_file("test", str(root), "asset.bin")
    assert data["binary"] is True
    assert data["preview_type"] == "binary"
    assert data["content"] == ""
    assert data["data_url"] is None


def test_markdown_is_readable_and_html_stays_text(root):
    for name in ("SKILL.md", "page.html"):
        (root / name).write_text("Hello, café <script>alert(1)</script>", encoding="utf-8")
        data = memory.read_runtime_file("test", str(root), name)
        assert data["preview_type"] == "text"
        assert data["content"] == "Hello, café <script>alert(1)</script>"
        assert data["data_url"] is None


def test_large_image_does_not_offer_a_partial_original(root):
    (root / "large.png").write_bytes(b"\x89PNG" + b"x" * 100)
    data = memory.read_runtime_file("test", str(root), "large.png", max_bytes=20)
    assert data["truncated"] is True
    assert data["preview_type"] == "image"
    assert data["data_url"] is None
    assert data["content"] == ""


def test_text_truncated_mid_codepoint_stays_text(root):
    (root / "unicode.md").write_bytes("ab€tail".encode())
    data = memory.read_runtime_file("test", str(root), "unicode.md", max_bytes=4)
    assert data["content"] == "ab"
    assert data["preview_type"] == "text"
    assert data["truncated"] is True


def test_incomplete_utf8_at_end_of_file_is_binary(root):
    (root / "broken.bin").write_bytes(b"ab\xc3")
    data = memory.read_runtime_file("test", str(root), "broken.bin", max_bytes=3)
    assert data["binary"] is True
    assert data["content"] == ""


def test_file_endpoint_returns_original_image_and_preserves_root_checks(root, monkeypatch):
    from flask import Flask
    monkeypatch.setitem(sys.modules, "clawmetry.runtime_memory", memory)
    route_spec = importlib.util.spec_from_file_location(
        "setup_preview_routes", MODULE.parents[1] / "routes/runtime_memory.py")
    routes = importlib.util.module_from_spec(route_spec)
    route_spec.loader.exec_module(routes)
    monkeypatch.setattr(routes, "_runtime_is_locked", lambda runtime: False)
    app = Flask(__name__)
    app.register_blueprint(routes.bp_runtime_memory)
    raw = b"\x89PNG\r\n\x1a\n\xff"
    (root / "icon.png").write_bytes(raw)
    client = app.test_client()
    response = client.get("/api/runtimes/test/file", query_string={"root":str(root), "path":"icon.png"})
    assert response.status_code == 200
    assert base64.b64decode(response.json["data_url"].split(",", 1)[1]) == raw
    assert response.json["content"] == ""
    assert client.get("/api/runtimes/test/file", query_string={"root":str(root), "path":"../private.png"}).status_code == 403


def test_image_cannot_escape_registered_root(root, tmp_path):
    outside = root.parent / (root.name + "-outside.png")
    outside.write_bytes(b"\x89PNG")
    try:
        assert memory.read_runtime_file("test", str(root), "../" + outside.name)["status"] == 403
    finally:
        outside.unlink()


def test_catalogued_shared_skill_symlink_stays_readable(root):
    shared = root.parent / "shared"
    shared.mkdir()
    (shared / "SKILL.md").write_text("Shared skill", encoding="utf-8")
    try:
        (root / "demo").symlink_to(shared, target_is_directory=True)
    except OSError:
        pytest.skip("This OS requires additional privileges for directory symlinks")
    listed = memory.list_files("test", "skills")
    assert any(f["path"] == "demo/SKILL.md" for g in listed["groups"] for f in g["files"])
    data = memory.read_runtime_file("test", str(root), "demo/SKILL.md")
    assert data["ok"] is True
    assert data["content"] == "Shared skill"


def test_nul_bytes_and_absolute_paths_return_403_instead_of_500(root, monkeypatch):
    from flask import Flask
    (root / "icon.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    assert memory.read_runtime_file("test", str(root), "icon.png\x00")["status"] == 403
    assert memory.read_runtime_file("test", str(root) + "\x00", "icon.png")["status"] == 403
    assert memory.read_runtime_file("test", None, "icon.png")["status"] == 403
    assert memory.read_runtime_file("test", str(root), str((root / "icon.png").resolve()))["status"] == 403

    monkeypatch.setitem(sys.modules, "clawmetry.runtime_memory", memory)
    route_spec = importlib.util.spec_from_file_location(
        "setup_preview_routes_nul", MODULE.parents[1] / "routes/runtime_memory.py")
    routes = importlib.util.module_from_spec(route_spec)
    route_spec.loader.exec_module(routes)
    monkeypatch.setattr(routes, "_runtime_is_locked", lambda runtime: False)
    app = Flask(__name__)
    app.register_blueprint(routes.bp_runtime_memory)
    resp = app.test_client().get(
        "/api/runtimes/test/file",
        query_string={"root": str(root), "path": "icon.png\x00"},
    )
    assert resp.status_code == 403


def test_negative_max_bytes_does_not_read_unbounded_file(root, monkeypatch):
    target = root / "big.png"
    target.write_bytes(b"\x89PNG" + b"x" * 200)
    read_sizes = []
    real_open = open

    def tracking_open(file, mode="r", *args, **kwargs):
        fh = real_open(file, mode, *args, **kwargs)
        if str(file) == str(target) and "b" in mode:
            orig_read = fh.read

            class _Reader:
                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    return fh.__exit__(*exc)

                def fileno(self):
                    return fh.fileno()

                def read(self, n=-1):
                    read_sizes.append(n)
                    return orig_read(n)

            return _Reader()
        return fh

    monkeypatch.setattr("builtins.open", tracking_open)
    data = memory.read_runtime_file("test", str(root), "big.png", max_bytes=-2)
    assert read_sizes and all(n >= 0 for n in read_sizes)
    assert data["ok"] is True
    assert data["truncated"] is True
    assert data["data_url"] is None
    assert data["content"] == ""


def test_truncated_image_stays_truncated_when_stat_fails(root, monkeypatch):
    target = root / "large.png"
    target.write_bytes(b"\x89PNG" + b"x" * 100)
    target_ino = target.stat().st_ino
    real_stat = memory.os.stat
    real_fstat = memory.os.fstat
    stat_calls = {"count": 0}

    def fail_post_open_stat(path, *args, **kwargs):
        st = real_stat(path, *args, **kwargs)
        if st.st_ino == target_ino:
            stat_calls["count"] += 1
            if stat_calls["count"] > 1:
                raise OSError("stat failed after read")
        return st

    def fail_target_fstat(fd):
        st = real_fstat(fd)
        if st.st_ino == target_ino:
            raise OSError("fstat failed")
        return st

    monkeypatch.setattr(memory.os, "stat", fail_post_open_stat)
    monkeypatch.setattr(memory.os, "fstat", fail_target_fstat)
    data = memory.read_runtime_file("test", str(root), "large.png", max_bytes=20)
    assert data["ok"] is True
    assert data["truncated"] is True
    assert data["data_url"] is None


def test_project_relative_roots_keeps_in_repo_double_dot_prefix(tmp_path, monkeypatch):
    ws = tmp_path / "repo"
    ws.mkdir()
    entry = memory.RuntimeCatalogEntry("test", "Test", (
        memory.RootSpec("memory", str(ws / "..rules" / "AGENTS.md"), scope="project"),
        memory.RootSpec("memory", str(tmp_path / "outside" / "AGENTS.md"), scope="project"),
    ))
    monkeypatch.setattr(memory, "_workspace_root", lambda: str(ws))
    monkeypatch.setattr(memory, "_catalog", lambda: [entry])
    rels = [r["rel"] for r in memory.project_relative_roots(["memory"])]
    assert rels == ["..rules/AGENTS.md"]
