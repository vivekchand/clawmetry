"""Local, store-free command contract in docs/product-records/instant-report.md."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from clawmetry import instant_report as ir
from clawmetry.cli_cmds import _common, dispatch
from clawmetry.providers_pricing import estimate_event_cost_usd


@pytest.fixture
def homes(tmp_path, monkeypatch):
    claude, codex = tmp_path / "claude", tmp_path / "codex"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude))
    monkeypatch.setenv("CODEX_HOME", str(codex))
    monkeypatch.setattr(_common, "get_read_store", lambda: pytest.fail("unexpected store read"))
    return claude, codex


def write(path, *rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


def message(ts, count, model="claude-sonnet-4"):
    return {"timestamp": ts, "cwd": "/project", "message": {
        "model": model, "usage": {"input_tokens": count, "outputTokens": 2,
                                  "cacheReadInputTokens": 3, "cache_creation_input_tokens": 4}}}


def event(ts, key, count):
    usage = {"input_tokens": count, "cached_input_tokens": count // 2,
             "output_tokens": count // 10, "reasoning_output_tokens": count // 20}
    return {"timestamp": ts, "type": "event_msg",
            "payload": {"type": "token_count", "info": {key: usage}}}


def report(capsys, *args):
    assert dispatch(["report", *args, "--json"]) == 0
    return json.loads(capsys.readouterr().out)


def test_report_json(homes, capsys):
    claude, codex = homes
    ts = "2026-01-01T00:30:00+01:00"
    copied = message(ts, 10)
    copied["requestId"] = "r"
    copied["message"]["id"] = "m"
    write(claude / "projects/a/main.jsonl", copied, {"message": {}})
    write(claude / "projects/b/subagents/child.jsonl", copied, message(None, 20))
    write(codex / "sessions/2026/rollout-a.jsonl",
          {"type": "session_meta", "payload": {"model_id": "gpt-6-astra"}},
          event(ts, "last_token_usage", 150000), event(ts, "last_token_usage", 150000))
    write(codex / "archived_sessions/rollout-b.jsonl",
          {"type": "turn_context", "payload": {"model": "gpt-4o"}},
          event(ts, "total_token_usage", 20), event(ts, "total_token_usage", 60))
    data = report(capsys, "--all")
    assert set(data) == {"totals", "by_runtime", "by_model", "by_day", "provenance"}
    assert data["provenance"] == "estimated-from-local-logs"
    cost = sum(estimate_event_cost_usd("claude-sonnet-4", n, 2, 3, 4) for n in (10, 20))
    cost += 2 * estimate_event_cost_usd("gpt-6-astra", 150000, 15000, 75000)
    cost += sum(estimate_event_cost_usd("gpt-4o", n, n // 10, n // 2) for n in (20, 40))
    assert data["totals"] == dict(sessions=4, turns=6, input_tokens=300090,
                                  output_tokens=30010, cache_read_tokens=150036,
                                  cache_write_tokens=8, total_tokens=330114,
                                  estimated_cost_usd=pytest.approx(cost))
    assert data["by_runtime"]["claude_code"]["turns"] == 2
    assert data["by_runtime"]["codex"]["total_tokens"] == 330066
    assert data["by_model"]["gpt-4o"]["total_tokens"] == 66
    assert list(data["by_day"]) == ["2025-12-31"]
    assert data["by_day"]["2025-12-31"]["total_tokens"] == 330085


def test_scanner(homes, monkeypatch):
    claude, _ = homes
    path = claude / "projects/nested/subagents/child.jsonl"
    write(path, None, {"message": []}, {"message": {"usage": []}})
    monkeypatch.setattr(ir, "MAX_LINE_BYTES", 512)
    with path.open("ab") as stream:
        stream.write(b"\xff\n{bad\n" + b" " * 513 + json.dumps(message(None, 1)).encode() + b"\n")
        stream.write(json.dumps(message("invalid", {})).encode())
    item, = ir.scan_claude(claude)
    assert item.project == "/project"
    assert item.timestamp is None
    assert item.usage == (0, 2, 3, 4)


def test_window(homes, capsys):
    claude, codex = homes
    now = datetime.now(timezone.utc).replace(hour=12)
    old = (now - timedelta(days=40)).isoformat()
    recent = (now - timedelta(days=10)).isoformat()
    write(claude / "projects/a.jsonl", message("bad", 1), message(old, 5))
    write(codex / "sessions/rollout-a.jsonl", event(old, "total_token_usage", 100),
          event(recent, "total_token_usage", 140))
    assert report(capsys)["totals"]["input_tokens"] == 41
    assert report(capsys, "--since", "7d")["totals"]["input_tokens"] == 1
    assert report(capsys, "--since", old[:10], "--until", recent[:10])["totals"]["input_tokens"] == 106
    assert report(capsys, "--all")["totals"]["input_tokens"] == 146
    assert dispatch(["report", "--since", "2026-02-31"]) == 2


def test_codex_missing_usage(homes, capsys):
    _, codex = homes
    write(codex / "sessions/rollout-a.jsonl",
          {"type": "event_msg", "payload": {"type": "token_count", "info": None}})
    totals = report(capsys)["totals"]
    assert totals["sessions"] == 1
    assert totals["turns"] == 0


CLOSING = "This is one machine. ClawMetry keeps the whole history, every machine, every runtime."


def test_text(homes, capsys):
    claude, _ = homes
    write(claude / "projects/a.jsonl", *[message(f"2026-01-{i:02}", i, f"model-{i:02}")
                                        for i in range(1, 12)])
    assert dispatch(["report", "--since", "2026-01-01", "--until", "2026-01-12"]) == 0
    text = capsys.readouterr().out
    assert "ClawMetry instant report — this machine" in text
    assert "Costs are estimated from local logs" in text
    assert "Claude Code" in text and "\x1b" not in text
    assert "model-01" not in text and text.count("model-") == 10
    assert "2026-01-05" not in text and "2026-01-06" in text
    assert text.splitlines()[-1] == CLOSING


def test_empty(homes, capsys):
    assert dispatch(["report"]) == 0
    text = capsys.readouterr().out
    assert "No local usage logs found" in text
    assert text.splitlines()[-1] == CLOSING
    assert report(capsys)["totals"]["sessions"] == 0
    assert not any(path.exists() for path in homes)
