"""The local owner link stays reachable without starting the dashboard.

Use descriptor capture so the real Windows console guard sees an open fileno.
An in-memory capture stream deliberately lacks one and is treated as detached.
"""
import builtins
import sys

import pytest

from clawmetry import cli, quality_auth


@pytest.fixture
def no_dashboard(monkeypatch):
    actual = builtins.__import__

    def checked(name, *args, **kwargs):
        assert name != "dashboard" and not name.startswith("dashboard.")
        return actual(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", checked)


def test_quality_command_uses_the_verified_link(monkeypatch, capfd, no_dashboard):
    seen = []

    def link(url, **kwargs):
        seen.append((url, kwargs))
        return "http://127.0.0.1:8910/#quality-setup=unit-fixture"

    monkeypatch.setattr(quality_auth, "bootstrap_url", link)
    monkeypatch.setattr(sys, "argv", ["clawmetry", "quality", "--url", "http://127.0.0.1:8910"])
    cli.main()
    assert seen == [("http://127.0.0.1:8910", {"refresh": True})]
    assert capfd.readouterr().out.strip() == "http://127.0.0.1:8910/#quality-setup=unit-fixture"


@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_quality_help_needs_no_authority(monkeypatch, capfd, no_dashboard, flag):
    def forbidden(*args, **kwargs):
        raise AssertionError("Help must not create an owner setup link.")

    monkeypatch.setattr(quality_auth, "bootstrap_url", forbidden)
    monkeypatch.setattr(sys, "argv", ["clawmetry", "quality", flag])
    with pytest.raises(SystemExit) as result:
        cli.main()
    assert result.value.code == 0
    assert "usage: clawmetry quality" in capfd.readouterr().out


class SpoofAuthorityError(quality_auth.AuthorityError):
    def __str__(self):
        return "private-fixture-token /private/fixture/owner.json traceback"


@pytest.mark.parametrize("error", [
    OSError("private-fixture-token /private/fixture/owner.json traceback"),
    ValueError("private-fixture-token /private/fixture/owner.json traceback"),
    SpoofAuthorityError("start_collector"),
])
def test_quality_failure_does_not_print_underlying_details(monkeypatch, capfd, no_dashboard, error):
    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(quality_auth, "bootstrap_url", fail)
    monkeypatch.setattr(sys, "argv", ["clawmetry", "quality"])
    with pytest.raises(SystemExit) as result:
        cli.main()
    assert result.value.code == 1
    output = capfd.readouterr().out
    assert "Local quality authoring is unavailable." in output
    assert "private-fixture-token" not in output
    assert "/private/fixture" not in output
    assert "traceback" not in output


def test_quality_failure_preserves_canonical_collector_action(monkeypatch, capfd, no_dashboard):
    def fail(*args, **kwargs):
        raise quality_auth.AuthorityError("start_collector")

    monkeypatch.setattr(quality_auth, "bootstrap_url", fail)
    monkeypatch.setattr(sys, "argv", ["clawmetry", "quality"])
    with pytest.raises(SystemExit) as result:
        cli.main()
    assert result.value.code == 1
    assert "Start the collector before opening local quality authoring." in capfd.readouterr().out
