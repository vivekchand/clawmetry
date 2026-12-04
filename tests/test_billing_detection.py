"""Regression tests for billing-mode detection helpers in clawmetry/sync.py.

Covers two bugs in the billing-mode probes:
1. ``_detect_billing_claude_code`` appended ``.claude/`` onto
   ``CLAUDE_CONFIG_DIR`` when reading ``settings.json``,
   ``settings.local.json``, and ``.credentials.json``, whereas
   ``CLAUDE_CONFIG_DIR`` already replaces ``~/.claude`` itself.
2. ``_bm_env_has_keyname`` used ``str.lstrip("export")``, which strips any
   leading character in ``{'e','x','p','o','r','t'}`` instead of only the
   ``export `` shell prefix.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from clawmetry import sync


def _clear_claude_env(monkeypatch) -> None:
    for var in (
        "CLAUDE_CONFIG_DIR",
        "CLAUDE_CODE_USE_BEDROCK",
        "CLAUDE_CODE_USE_VERTEX",
        "CLAUDE_CODE_USE_FOUNDRY",
        "ANTHROPIC_AUTH_TOKEN",
        "ANTHROPIC_API_KEY",
    ):
        monkeypatch.delenv(var, raising=False)


def test_claude_billing_reads_settings_directly_under_claude_config_dir(
    tmp_path: Path, monkeypatch
) -> None:
    _clear_claude_env(monkeypatch)
    monkeypatch.setattr(sync, "_bm_keychain_item_exists", lambda *a, **k: False)
    home = tmp_path / "home"
    home.mkdir()
    custom = tmp_path / "claude-work"
    custom.mkdir()
    (custom / "settings.json").write_text(
        json.dumps({"apiKeyHelper": "/usr/local/bin/get-key"}),
        encoding="utf-8",
    )
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(custom))

    res = sync._detect_billing_claude_code(home)
    assert res["mode"] == "metered"
    assert res["label"] == "apiKeyHelper"


def test_claude_billing_reads_local_settings_and_credentials_under_claude_config_dir(
    tmp_path: Path, monkeypatch
) -> None:
    _clear_claude_env(monkeypatch)
    monkeypatch.setattr(sync, "_bm_keychain_item_exists", lambda *a, **k: False)
    home = tmp_path / "home"
    home.mkdir()
    custom = tmp_path / "claude-alt"
    custom.mkdir()
    (custom / ".credentials.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(custom))

    res = sync._detect_billing_claude_code(home)
    assert res["mode"] == "subscription"

    (custom / "settings.local.json").write_text(
        json.dumps({"env": {"ANTHROPIC_API_KEY": "present"}}),
        encoding="utf-8",
    )
    res_local = sync._detect_billing_claude_code(home)
    assert res_local["mode"] == "metered"
    assert res_local["label"] == "API key (settings)"


def test_claude_billing_default_home_layout_unchanged(
    tmp_path: Path, monkeypatch
) -> None:
    _clear_claude_env(monkeypatch)
    monkeypatch.setattr(sync, "_bm_keychain_item_exists", lambda *a, **k: False)
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / "settings.json").write_text(
        json.dumps({"apiKeyHelper": "/bin/key"}),
        encoding="utf-8",
    )

    res = sync._detect_billing_claude_code(home)
    assert res["mode"] == "metered"
    assert res["label"] == "apiKeyHelper"


def test_claude_billing_expands_tilde_in_claude_config_dir(
    tmp_path: Path, monkeypatch
) -> None:
    _clear_claude_env(monkeypatch)
    monkeypatch.setattr(sync, "_bm_keychain_item_exists", lambda *a, **k: False)
    home = tmp_path / "home"
    custom = home / ".claude-tilde"
    custom.mkdir(parents=True)
    (custom / ".credentials.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "~/.claude-tilde")

    res = sync._detect_billing_claude_code(home)
    assert res["mode"] == "subscription"


def test_env_has_keyname_strips_only_export_keyword_with_whitespace(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    env_false_positives = tmp_path / "false_positives.env"
    env_false_positives.write_text(
        "# OPENAI_API_KEY=commented\n"
        "exportOPENAI_API_KEY=1\n"
        "topOPENAI_API_KEY=1\n"
        "roGEMINI_API_KEY=1\n"
        "export=1\n",
        encoding="utf-8",
    )
    assert not sync._bm_env_has_keyname(
        ("OPENAI_API_KEY", "GEMINI_API_KEY"), env_false_positives
    )

    env_valid = tmp_path / "valid.env"
    env_valid.write_text(
        "export   OPENAI_API_KEY=present\n",
        encoding="utf-8",
    )
    assert sync._bm_env_has_keyname(("OPENAI_API_KEY",), env_valid)

    env_tab = tmp_path / "tab.env"
    env_tab.write_text(
        "export\tGEMINI_API_KEY=present\n",
        encoding="utf-8",
    )
    assert sync._bm_env_has_keyname(("GEMINI_API_KEY",), env_tab)

    env_lower = tmp_path / "lower.env"
    env_lower.write_text(
        "openai_api_key=present\n",
        encoding="utf-8",
    )
    assert sync._bm_env_has_keyname(("openai_api_key",), env_lower)
    assert not os.environ.get("OPENAI_API_KEY")
