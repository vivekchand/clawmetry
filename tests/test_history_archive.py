"""Local preservation, independent of transcript parsing."""
import hashlib
import json
import os
from pathlib import Path

import pytest

from clawmetry import history_archive as archive
from clawmetry.cli_cmds import dispatch


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    for key in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "CLAWMETRY_OPENCLAW_DIR"):
        monkeypatch.delenv(key, raising=False)
    return tmp_path


def write(path, data=b"session\xff\n"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def test_copy_repeat_update_and_cleanup(home):
    sources = {
        "claude_code/proj/a.jsonl": write(home / ".claude/projects/proj/a.jsonl"),
        "claude_code/proj/sub/b.jsonl": write(home / ".claude/projects/proj/sub/b.jsonl", b""),
        "codex/2026/01/a.jsonl": write(home / ".codex/sessions/2026/01/a.jsonl", b"abc"),
        "openclaw/agents/main/sessions/a.jsonl": write(home / ".openclaw/agents/main/sessions/a.jsonl"),
    }
    write(home / ".openclaw/agents/main/agent/private.jsonl")
    write(home / ".codex/sessions/index.json")
    for i, path in enumerate(sources.values()):
        os.utime(path, (100 + i, 100 + i))
    data = home / "data"
    root = data / "history-archive"
    first = archive.archive_history(data)
    assert first == dict(discovered=4, copied=4, updated=0, already_current=0, skipped=0, skip_reasons={})
    manifest = json.loads((root / "manifest.json").read_text())
    for key, path in sources.items():
        entry = manifest[str(Path(key))]
        assert Path(entry["source_path"]) == path
        assert Path(entry["archive_path"]) == root / key
        assert entry["size"] == path.stat().st_size
        assert (root / key).read_bytes() == path.read_bytes()
        assert entry["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
        assert entry["first_archived_at"] == entry["last_seen_at"]
        os.utime(root / key, (42, 42))

    assert archive.archive_history(data) == dict(first, copied=0, already_current=4)
    assert set(root.rglob("*.jsonl")) == {root / key for key in sources}
    assert all((root / key).stat().st_mtime == 42 for key in sources)
    key = "codex/2026/01/a.jsonl"
    with sources[key].open("ab") as stream:
        stream.write(b"d")
    assert archive.archive_history(data) == dict(first, copied=0, updated=1, already_current=3)
    assert (root / key).read_bytes() == b"abcd"
    write(sources[key], b"same")
    assert archive.archive_history(data)["updated"] == 1
    assert (root / key).read_bytes() == b"same"
    new = json.loads((root / "manifest.json").read_text())[str(Path(key))]
    assert new["first_archived_at"] == manifest[str(Path(key))]["first_archived_at"]
    assert new["last_seen_at"] >= new["first_archived_at"]
    sources[key].unlink()
    assert archive.archive_history(data)["discovered"] == 3
    status = archive.archive_status(data)
    assert status["codex"]["bytes"] == 4
    assert status["claude_code"] == dict(files=2, bytes=9, oldest_mtime=100, newest_mtime=101)


def test_missing_directories(home):
    assert archive.archive_history(home) == dict(discovered=0, copied=0, updated=0,
                                                already_current=0, skipped=0, skip_reasons={})


def test_escaping_link(home):
    path = write(home / ".codex/sessions/ok.jsonl")
    path.with_name("escape.jsonl").symlink_to(write(home / "outside"))
    summary = archive.archive_history(home)
    assert summary["copied"] == summary["skipped"] == 1
    assert summary["skip_reasons"] == {"outside_root": 1}


def test_vanished_and_unreadable(home, monkeypatch):
    source = write(home / ".codex/sessions/a.jsonl", b"old")
    archive.archive_history(home)
    write(source, b"new data")
    blocked = write(source.with_name("blocked.jsonl"))
    original = archive._digest

    def failing(stream, output=None):
        if Path(stream.name) == blocked:
            raise PermissionError
        result = original(stream, output)
        source.unlink()
        return result

    monkeypatch.setattr(archive, "_digest", failing)
    summary = archive.archive_history(home)
    assert summary["skip_reasons"] == {"FileNotFoundError": 1, "PermissionError": 1}
    assert (home / "history-archive/codex/a.jsonl").read_bytes() == b"old"


def test_cli(home, monkeypatch, capsys):
    from clawmetry import local_store

    monkeypatch.setattr(local_store, "DB_PATH", home / "custom/store.duckdb")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / "other"))
    source = write(home / "other/projects/test.jsonl", b"abc")
    assert dispatch(["archive-history", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["copied"] == 1
    assert (home / "custom/history-archive/claude_code/test.jsonl").read_bytes() == b"abc"
    write(source, b"longer")
    assert dispatch(["archive-history", "--status", "--json"]) == 0
    status = json.loads(capsys.readouterr().out)
    assert set(status) == {"claude_code", "codex", "openclaw"}
    assert status["claude_code"]["files"] == 1
    assert status["claude_code"]["bytes"] == 3
    assert dispatch(["archive-history", "--status"]) == 0
    assert "3 bytes" in capsys.readouterr().out
    assert dispatch(["archive-history"]) == 0
    assert "Updated  1" in capsys.readouterr().out


def test_hourly_check_survives_failure(monkeypatch):
    calls = []

    def fail():
        calls.append(now)
        raise OSError("full")

    monkeypatch.setattr(archive, "_next_check", 0)
    monkeypatch.setattr(archive, "archive_history", fail)
    monkeypatch.setattr(archive.time, "monotonic", lambda: now)
    for now in (10, 11, 3609, 3610):
        archive.archive_if_due()
    assert calls == [10, 3610]


def test_concurrent_writer_cannot_replace_manifest(home, monkeypatch):
    original = archive._archive

    def overlapping(root):
        monkeypatch.setattr(archive, "_archive", original)
        with pytest.raises(OSError):
            archive.archive_history(home)
        return original(root)

    monkeypatch.setattr(archive, "_archive", overlapping)
    assert archive.archive_history(home)["copied"] == 0
    assert archive.archive_history(home)["copied"] == 0
