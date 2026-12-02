"""Regression tests for channel log-grep regex alternation and helpers/logs._grep_log_file."""

from __future__ import annotations

import ast
import json
import sys
import types
from pathlib import Path

import pytest
from flask import Flask

from helpers.logs import _grep_log_file


def _make_channel_app(monkeypatch, log_dir: Path) -> Flask:
    stub = types.ModuleType("dashboard")
    stub._get_log_dirs = lambda: [str(log_dir)]
    stub._grep_log_file = _grep_log_file
    monkeypatch.setitem(sys.modules, "dashboard", stub)

    from routes import channels

    monkeypatch.setattr(channels, "_local_store_read_enabled", lambda: False)
    monkeypatch.setattr(channels, "_ls_call", lambda *_a, **_kw: None)

    app = Flask(__name__)
    app.register_blueprint(channels.bp_channels)
    return app


def test_grep_log_file_matches_python_alternation_and_handles_invalid_regex(tmp_path):
    log_file = tmp_path / "openclaw-2026-12-02.log"
    log_file.write_text(
        '{"1": "telegram sendMessage ok chat=42 message=7"}\n'
        '{"1": "messageChannel=signal run start sessionId=abc"}\n'
        '{"1": "unrelated line"}\n',
        encoding="utf-8",
    )

    matches = _grep_log_file(str(log_file), r"sendMessage|messageChannel|deliver")
    assert len(matches) == 2
    assert _grep_log_file(str(log_file), r"[invalid-regex") == []


def test_channel_delivery_health_scans_logs_with_python_alternation(monkeypatch, tmp_path):
    log_file = tmp_path / "openclaw-2026-12-02.log"
    log_file.write_text(
        "\n".join(
            [
                json.dumps({"1": "telegram sendMessage ok chat=123 message=1"}),
                json.dumps({"1": "telegram sendMessage failed chat=123"}),
                json.dumps({"1": "messageChannel=whatsapp run start sessionId=abc-1"}),
                json.dumps({"1": "messageChannel=whatsapp deliver ok"}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    app = _make_channel_app(monkeypatch, tmp_path)
    resp = app.test_client().get("/api/channel-delivery-health")
    assert resp.status_code == 200
    by_channel = {row["channel"]: row for row in resp.get_json()["channels"]}
    assert by_channel["telegram"]["ok"] == 1
    assert by_channel["telegram"]["failed"] == 1
    assert by_channel["whatsapp"]["intents"] == 1
    assert by_channel["whatsapp"]["ok"] == 1


@pytest.mark.parametrize(
    ("endpoint", "log_line"),
    [
        (
            "/api/channel/telegram",
            {"time": "2026-12-02T10:00:00Z", "1": "telegram sendMessage ok chat=100 message=5"},
        ),
        (
            "/api/channel/whatsapp",
            {"time": "2026-12-02T10:00:00Z", "0": "whatsapp deliver ok", "1": "whatsapp deliver ok"},
        ),
        (
            "/api/channel/signal",
            {"time": "2026-12-02T10:00:00Z", "0": "signal deliver ok", "1": "signal deliver ok"},
        ),
    ],
)
def test_provider_log_fallbacks_match_without_literal_pipe(monkeypatch, tmp_path, endpoint, log_line):
    log_file = tmp_path / "openclaw-2026-12-02.log"
    log_file.write_text(json.dumps(log_line) + "\n", encoding="utf-8")

    app = _make_channel_app(monkeypatch, tmp_path)
    resp = app.test_client().get(endpoint)
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["total"] >= 1, f"{endpoint} returned no messages for matching log line"


def test_imessage_log_grep_pattern_uses_python_alternation(tmp_path):
    """The iMessage endpoint returns early on non-macOS; test the grep pattern directly."""
    log_file = tmp_path / "openclaw-2026-12-02.log"
    log_file.write_text(
        json.dumps({"time": "2026-12-02T10:00:00Z", "1": "messageChannel=imessage deliver ok"}) + "\n",
        encoding="utf-8",
    )
    matches = _grep_log_file(str(log_file), "imessage|iMessage|messageChannel=imessage")
    assert len(matches) == 1


def test_routes_grep_patterns_do_not_use_bre_escaped_pipes():
    routes_dir = Path(__file__).resolve().parents[1] / "routes"
    offenders: list[tuple[str, int, str]] = []
    for py_file in sorted(routes_dir.glob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "_grep_log_file"
                and len(node.args) >= 2
                and isinstance(node.args[1], ast.Constant)
                and isinstance(node.args[1].value, str)
                and r"\|" in node.args[1].value
            ):
                offenders.append((py_file.name, node.lineno, node.args[1].value))
    assert offenders == [], f"Found BRE-escaped pipe in _grep_log_file call(s): {offenders}"
