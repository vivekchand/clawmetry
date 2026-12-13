"""New CLI key imports must not derive encryption from a weak passphrase.

AC-PROM-017.1: invalid new key input never reaches config or diagnostics.
Existing ciphertext and historical fingerprint forms remain compatible.
"""
import base64
import importlib
import io
from types import SimpleNamespace

import pytest


def owned_key(size=32, padded=False):
    value = base64.urlsafe_b64encode(bytes(range(size))).decode("ascii")
    return value if padded else value.rstrip("=")


@pytest.fixture
def command(monkeypatch):
    cli = importlib.import_module("clawmetry.cli")
    sync = importlib.import_module("clawmetry.sync")
    config = {"node_id": "owned-node", "api_key": "owned-inert-value"}
    writes = []
    monkeypatch.delenv("CLAWMETRY_ORG_KEY", raising=False)
    monkeypatch.setattr(sync, "load_config", lambda: dict(config))
    monkeypatch.setattr(sync, "save_config", lambda value: writes.append(dict(value)))
    return cli, config, writes


@pytest.mark.parametrize("value", ["owned weak phrase", "ghp_" + "A" * 40, "x" * 1000,
                                    "\x00" + owned_key(), owned_key() + "==", "é" * 50,
                                    owned_key() + " " * 150 + "owned-tail",
                                    owned_key() + " " * 150])
@pytest.mark.parametrize("source", ["prompt", "stdin", "file"])
def test_actual_cli_rejects_invalid_import_before_save_or_fingerprint(command, monkeypatch, tmp_path, capsys, value, source):
    import getpass
    import sys
    cli, config, writes = command
    args = SimpleNamespace(team_action="set", as_json=True, force=True, file=None)
    if source == "prompt":
        monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
        monkeypatch.setattr(getpass, "getpass", lambda prompt: value)
    elif source == "stdin":
        monkeypatch.setattr(sys, "stdin", io.StringIO(value))
    else:
        path = tmp_path / "owned-key.txt"
        path.write_text(value)
        args.file = str(path)
    org_key = importlib.import_module("clawmetry.org_key")
    normalized = []
    original = org_key.normalize
    monkeypatch.setattr(org_key, "normalize", lambda key: normalized.append(True) or original(key))
    with pytest.raises(SystemExit) as result:
        cli._cmd_team(args)
    assert result.value.code == 1
    assert writes == [] and normalized == []
    assert "org_encryption_key" not in config
    captured = capsys.readouterr()
    assert value not in captured.out + captured.err
    import json
    assert json.loads(captured.out)["ok"] is False


@pytest.mark.parametrize("size", [16, 24, 32])
@pytest.mark.parametrize("padded", [False, True])
def test_import_validator_preserves_accepted_legacy_encoding_and_fingerprint(size, padded):
    org_key = importlib.import_module("clawmetry.org_key")
    key = owned_key(size, padded)
    assert org_key.accept_imported_key(key) == key
    assert org_key.accept_imported_key("\n" + key + "\n") == key
    assert org_key.fingerprint(org_key.accept_imported_key(key)) == org_key.fingerprint(key)


@pytest.mark.parametrize("value", [None, False, 32, {}, [], b"encoded", "", "A" * 44,
                                    owned_key()[:-1] + "9", "=" + owned_key(), owned_key() + "\tA"])
def test_invalid_noncanonical_or_untyped_key_is_refused(value):
    org_key = importlib.import_module("clawmetry.org_key")
    with pytest.raises(ValueError, match="^Use an encoded organisation key created by ClawMetry\\.$"):
        org_key.accept_imported_key(value)


def test_actual_set_preserves_existing_padded_key_without_force(command, monkeypatch, capsys):
    import sys
    cli, config, writes = command
    key = owned_key(padded=True)
    config["org_encryption_key"] = key
    monkeypatch.setattr(sys, "stdin", io.StringIO(key))
    cli._cmd_team(SimpleNamespace(team_action="set", as_json=True, force=False, file=None))
    assert writes == [config]
    assert key not in capsys.readouterr().out


def test_secret_reader_is_bounded_for_noninteractive_stream(command, monkeypatch):
    import sys
    cli, _, writes = command
    requested = []

    class Input(io.StringIO):
        def read(self, size=-1):
            requested.append(size)
            return super().read(size)

    monkeypatch.setattr(sys, "stdin", Input(owned_key()))
    cli._cmd_team(SimpleNamespace(team_action="set", as_json=True, force=False, file=None))
    assert requested == [129] and len(writes) == 1


def test_legacy_passphrase_fingerprint_and_ciphertext_are_still_readable():
    import hashlib
    org_key = importlib.import_module("clawmetry.org_key")
    sync = importlib.import_module("clawmetry.sync")
    phrase = "correct horse battery staple"
    old_key = base64.urlsafe_b64encode(hashlib.sha256(phrase.encode()).digest()).decode().rstrip("=")
    assert org_key.normalize(phrase) == old_key
    assert org_key.fingerprint(phrase) == org_key.fingerprint(old_key)
    nonce, clear = bytes(range(12)), b"owned historical encrypted fixture"
    sealed = sync._get_aesgcm(old_key).encrypt(nonce, clear, None)
    assert sync._get_aesgcm(phrase).decrypt(nonce, sealed, None) == clear


@pytest.mark.parametrize("size", [16, 24, 32])
@pytest.mark.parametrize("padded", [False, True])
def test_imported_fingerprint_has_no_legacy_normalizer_dependency(monkeypatch, size, padded):
    import hashlib
    org_key = importlib.import_module("clawmetry.org_key")
    key = owned_key(size, padded)
    expected = org_key.fingerprint(key)
    assert expected == hashlib.sha256(key.encode()).hexdigest()[:org_key.FINGERPRINT_CHARS]

    def forbidden(*args):
        raise AssertionError("validated imported keys must not enter legacy derivation")

    monkeypatch.setattr(org_key, "normalize", forbidden)
    assert org_key.fingerprint_imported_key("\n" + key + "\n") == expected


def test_actual_new_prompt_never_calls_legacy_fingerprint_or_normalizer(command, monkeypatch, capsys):
    import getpass
    import json
    import sys
    cli, _, writes = command
    org_key = importlib.import_module("clawmetry.org_key")
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(getpass, "getpass", lambda prompt: owned_key())

    def forbidden(*args):
        raise AssertionError("new imports must not enter a historical key reader")

    monkeypatch.setattr(org_key, "fingerprint", forbidden)
    monkeypatch.setattr(org_key, "normalize", forbidden)
    cli._cmd_team(SimpleNamespace(team_action="set", as_json=True, force=False, file=None))
    assert len(writes) == 1
    assert json.loads(capsys.readouterr().out)["ok"] is True


def test_old_config_keeps_historical_fingerprint_but_new_prompt_does_not_derive(command, monkeypatch, capsys):
    import sys
    cli, config, writes = command
    org_key = importlib.import_module("clawmetry.org_key")
    config["org_encryption_key"] = "correct horse battery staple"
    monkeypatch.setattr(sys, "stdin", io.StringIO(owned_key()))
    seen = []
    original = org_key.normalize

    def observe(value):
        seen.append(value == config["org_encryption_key"])
        return original(value)

    monkeypatch.setattr(org_key, "normalize", observe)
    cli._cmd_team(SimpleNamespace(team_action="set", as_json=True, force=True, file=None))
    assert seen == [True]
    assert len(writes) == 1 and writes[0]["org_encryption_key"] == owned_key()
    assert "correct horse battery staple" not in capsys.readouterr().out
