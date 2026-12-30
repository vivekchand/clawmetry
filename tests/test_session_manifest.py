"""Digital profile interoperability and CLI acceptance tests for SM-1."""
import hashlib
import json
import os
import stat

import pytest

from clawmetry import session_manifest as sm
from clawmetry.cli_cmds import dispatch

WHEN = "2026-12-30T15:00:00Z"
RECEIPT = "78638ac2c70c2e1b0edf19456b4f2375214bb7f2d7fd4d40d65bf5d2b804dd2f"
GOLDEN = (
    b'{"bundle_manifest_sha256":null,"bundle_signature_sha256":null,"chain_head":null,'
    b'"checks":{"chain":"na","files":"pass","signature":"na"},"files":[{"declared_sha256":null,'
    b'"declared_size_bytes":null,"path":"events.jsonl","role":"session_file",'
    b'"sha256":"e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",'
    b'"size_bytes":0,"state":"verified"}],"format":"clawmetry-session-manifest/v1",'
    b'"journal_sha256":null,"pinned_at":"2026-12-30T15:00:00Z","records":[],'
    b'"session":{"kind":"digital","metadata":{"task_id":"t1"},"robot_ids":[],'
    b'"session_id":"s42","site_ids":[]},"source":"directory"}\n'
)


def digest(data):
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "session"
    (root / "nested").mkdir(parents=True)
    (root / "nested/é").write_bytes(b"\xff\x00")
    (root / "nested.log").write_bytes(b"old")
    return root


def cli(capsys, root, action, status, *args):
    code = dispatch(["session-manifest", action, "--dir", str(root), "--json", *map(str, args)])
    output = capsys.readouterr()
    assert code == status, output
    result = json.loads(output.out)
    assert result["exit_code"] == code
    assert result["format"] == "clawmetry-verification/v1"
    return result


def test_golden(tmp_path):
    root = tmp_path / "session"
    root.mkdir()
    (root / "events.jsonl").touch()
    pin = sm.build_pin(root, "s42", {"task_id": "t1"}, WHEN)
    path = tmp_path / "incident.pin"
    assert sm.write_pin(pin, path) == RECEIPT
    assert path.read_bytes() == GOLDEN
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert sm.load_pin(path, RECEIPT) == pin
    with pytest.raises(FileExistsError):
        sm.write_pin(sm.build_pin(root, "another"), path)
    assert path.read_bytes() == GOLDEN


def test_directory_changes(tree, tmp_path, capsys):
    path = tmp_path / "incident.pin"
    result = cli(capsys, tree, "pin", 0, "--session-id", "s42", "--out", path)
    assert result["verdict"] == "pinned"
    base = ["--pin", path, "--pin-sha256", result["pin_sha256"]]
    assert cli(capsys, tree, "verify", 0, *base)["verdict"] == "intact"
    target = tree / "nested.log"
    target.write_bytes(b"edit")
    result = cli(capsys, tree, "diff", 1, *base)
    pair, = result["files"]["changed"]
    assert pair["path"] == "nested.log"
    for side, data in (("before", b"old"), ("after", b"edit")):
        assert pair[side]["sha256"] == digest(data)
        assert pair[side]["size_bytes"] == len(data)
    assert dispatch(["session-manifest", "diff", "--dir", str(tree), *map(str, base)]) == 1
    output = capsys.readouterr().out
    assert output.startswith("Changed since the incident.")
    assert all(s in output for s in ("nested.log", digest(b"old"), digest(b"edit")))
    target.rename(tree / "new")
    files = cli(capsys, tree, "diff", 1, *base)["files"]
    assert [p["path"] for p in files["added"]] == ["new"]
    assert [p["path"] for p in files["removed"]] == ["nested.log"]
    assert not files["changed"]
    (tree / "new").unlink()
    result = cli(capsys, tree, "verify", 1, *base)
    assert result["verdict"] == "changed"
    assert result["files"]["removed"][0]["after"] is None
    target.write_bytes(b"old")
    (tree / "extra").touch()
    files = cli(capsys, tree, "diff", 1, *base)["files"]
    assert files["added"][0]["path"] == "extra"
    assert not files["removed"] and not files["changed"]


def test_no_baseline_and_usage(tree, capsys):
    result = cli(capsys, tree, "verify", 0)
    assert "No incident copy was compared" in result["message"]
    assert result["files"] is result["metadata"] is None
    assert dispatch(["session-manifest", "verify", "--dir", str(tree), "--pin", "a"]) == 2
    assert "receipt" in capsys.readouterr().err
    cli(capsys, tree, "pin", 2, "--session-id", "s42", "--out", tree / "pin")
    assert not (tree / "pin").exists()


def test_receipt_before_decode(tree, tmp_path, capsys, monkeypatch):
    path = tmp_path / "pin"
    path.write_bytes(GOLDEN)
    with pytest.raises(sm.ReceiptError):
        sm.load_pin(path, "0" * 64)
    path.write_bytes(b"not json")
    with monkeypatch.context() as patch:
        patch.setattr(json, "loads", lambda *a, **kw: pytest.fail("parsed untrusted pin"))
        with pytest.raises(sm.ReceiptError):
            sm.load_pin(path, RECEIPT)
    result = cli(capsys, tree, "verify", 2, "--pin", path, "--pin-sha256", RECEIPT)
    assert result["checks"]["receipt"] == "fail"
    assert result["files"] is None


@pytest.mark.parametrize("data", [
    GOLDEN.replace(b"/v1", b"/v2"), GOLDEN.rstrip(),
    GOLDEN.replace(b'"records":[]', b'"records":[],"records":[]'),
    GOLDEN.replace(b'"records":[]', b'"records":[{}]'),
    GOLDEN.replace(b'"records":[]', b'"file_count":2,"records":[]'),
    GOLDEN.replace(b'"size_bytes":0', b'"size_bytes":false'),
    GOLDEN.replace(b'events.jsonl', b'../x'),
])
def test_invalid_baseline(tmp_path, data):
    path = tmp_path / "pin"
    path.write_bytes(data)
    with pytest.raises(ValueError):
        sm.load_pin(path, digest(data))


@pytest.mark.parametrize("name", ["a\\b", "a\nb", "a\x7fb", "C:drive"])
def test_bad_names(tree, name):
    (tree / name).touch()
    with pytest.raises(sm.UnsafeEvidence, match="Unsafe session path"):
        sm.build_pin(tree, "s42")


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "fifo"])
def test_links_and_special_files(tree, tmp_path, kind, capsys):
    bad = tree / "nested/bad"
    if kind == "symlink":
        bad.symlink_to(tree)
    elif kind == "hardlink":
        os.link(tree / "nested.log", bad)
    else:
        os.mkfifo(bad)
    result = cli(capsys, tree, "pin", 1, "--session-id", "s42", "--out", tmp_path / "pin")
    assert "bad" in result["errors"][0]["message"]
    assert not (tmp_path / "pin").exists()


def test_metadata_and_identity(tree):
    pin = sm.build_pin(tree, "s42", {"agent_id": "a"})
    current = sm.build_pin(tree, "s42")
    result = sm.diff_pins(pin, current)
    assert result["verdict"] == "changed"
    assert result["metadata"] == [dict(field="session.metadata.agent_id", before="a", after=None)]
    assert sm.diff_pins(pin, sm.inspect_directory(tree))["verdict"] == "intact"
    with pytest.raises(ValueError):
        sm.diff_pins(pin, sm.build_pin(tree, "other"))
    for metadata in ({"unknown": "a"}, {"started_at": "yesterday"}, {"task_id": 1}):
        with pytest.raises(ValueError):
            sm.build_pin(tree, "s42", metadata)


def test_incomplete(tree, tmp_path, capsys, monkeypatch):
    path = tmp_path / "pin"
    receipt = sm.write_pin(sm.build_pin(tree, "s42"), path)
    base = ["--pin", path, "--pin-sha256", receipt]
    read = sm._read

    def inaccessible(parent, name, *args, **kwargs):
        if str(name).endswith("nested.log"):
            raise PermissionError
        return read(parent, name, *args, **kwargs)

    monkeypatch.setattr(sm, "_read", inaccessible)
    with pytest.raises(OSError):
        sm.build_pin(tree, "s42")
    result = cli(capsys, tree, "verify", 2, *base)
    assert result["verdict"] == "incomplete"
    assert result["files"]["unchecked"][0]["path"] == "nested.log"
    (tree / "extra").touch()
    result = cli(capsys, tree, "diff", 1, *base)
    assert result["verdict"] == "changed" and result["warnings"]


def test_edge_compatibility(tree):
    edge = pytest.importorskip("clawmetry_edge.manifest")
    compare = pytest.importorskip("clawmetry_edge.comparison")
    pin = sm.build_pin(tree, "s42", pinned_at=WHEN)
    reference = edge.digital_manifest(tree, "s42", pinned_at=WHEN)
    assert pin == reference
    assert sm._pin_bytes(pin) == edge.pin_bytes(reference)
    (tree / "nested/é").rename(tree / "new")
    (tree / "nested.log").write_bytes(b"edited")
    current = edge.digital_manifest(tree, "s42")
    changes, _, _ = compare.compare_manifests(reference, current)
    assert sm.diff_pins(pin, sm.inspect_directory(tree))["files"] == changes["files"]


def test_unsafe_baseline_is_setup_error(tree, tmp_path, capsys):
    path = tmp_path / "pin"
    path.write_bytes(GOLDEN)
    alias = tmp_path / "alias"
    alias.symlink_to(path)
    result = cli(capsys, tree, "diff", 2, "--pin", alias, "--pin-sha256", RECEIPT)
    assert result["checks"]["receipt"] == "unchecked"
    data = GOLDEN.replace(b"events.jsonl", b"/absolute")
    path.write_bytes(data)
    result = cli(capsys, tree, "diff", 2, "--pin", path, "--pin-sha256", digest(data))
    assert result["checks"]["receipt"] == "pass"
    assert result["checks"]["manifest"] == "fail"


def test_reject_unsorted_or_duplicate_entries(tree, tmp_path):
    pin = sm.build_pin(tree, "s42")
    path = tmp_path / "pin"
    first, second = pin["files"]
    for entries in ([second, first], [first, first]):
        data = json.dumps(dict(pin, files=entries), sort_keys=True, separators=(",", ":")).encode() + b"\n"
        path.write_bytes(data)
        with pytest.raises(sm.InvalidPin):
            sm.load_pin(path, digest(data))


def make_symlink(source, target, *, directory=False):
    try:
        os.symlink(source, target, target_is_directory=directory)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"Symlink creation unavailable: {exc}")


def test_symlinked_output_directory(tree, tmp_path, capsys):
    alias = tmp_path / "alias"
    make_symlink(tmp_path, alias, directory=True)
    result = cli(capsys, tree, "pin", 0, "--session-id", "s42", "--out", alias / "pin")
    assert result["checks"]["files"] == "pass"
    pin = sm.load_pin(alias / "pin", result["pin_sha256"])
    assert sm.diff_pins(pin, sm.inspect_directory(tree))["verdict"] == "intact"
    assert cli(capsys, tree, "verify", 0, "--pin", alias / "pin",
               "--pin-sha256", result["pin_sha256"])["verdict"] == "intact"


def test_inspect_directory_through_symlinked_prefix(tree, tmp_path):
    alias = tmp_path / "alias"
    make_symlink(tmp_path, alias, directory=True)
    assert sm.inspect_directory(alias / "session") == sm.inspect_directory(tree)


def test_inspect_directory_rejects_in_tree_symlink(tree, tmp_path):
    target = tmp_path / "outside"
    target.write_bytes(b"outside")
    make_symlink(target, tree / "link")
    with pytest.raises(sm.UnsafeEvidence, match="Symbolic link"):
        sm.inspect_directory(tree)


def test_interrupted_verification(tree, capsys, monkeypatch):
    def interrupt(root):
        raise KeyboardInterrupt

    monkeypatch.setattr(sm, "inspect_directory", interrupt)
    result = cli(capsys, tree, "verify", 2)
    assert result["first_failure"]["code"] == "cancelled"
