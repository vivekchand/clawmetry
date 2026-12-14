"""Tests for QwenCodeAdapter (clawmetry/adapters/qwen_code.py).

Validates against fixtures in Qwen Code's real on-disk chat-recording shape
(Gemini-CLI lineage), NOT OpenClaw's v3 envelope:

  - detect() reports detected + the right session_count, never raises
  - list_sessions() returns both fixtures, newest first, with the model and
    a title taken from the first user prompt
  - message_count counts user/assistant/tool_result records (not system)
  - real token totals come from usageMetadata; cost_usd is None (tokens-only)
  - list_events() yields the expected ordered event types including a
    tool_call (functionCall) and a tool_result (functionResponse)
  - the adapter never raises on a garbage / unparseable session file

Plus a REAL-capture block (skipped if the capture is absent) that parses the
actual bytes Qwen Code v0.16.1 wrote against a local Ollama qwen3:8b model.
See REAL/PROVENANCE.md.

Qwen Code is a FREE runtime as of 2026-09-20 (entitlements.FREE_RUNTIMES), so
the reader and this test ship in the OSS package: a plain `pip install
clawmetry` must be able to read a Qwen Code install with no licence key and no
wheel download. See docs/ENTITLEMENTS.md and QwenLM/qwen-code#9294.
"""
from __future__ import annotations

import json
import os

import pytest

from clawmetry.adapters.base import Capability
from clawmetry.adapters.qwen_code import QwenCodeAdapter

_FIXTURE_PROJECTS_DIR = os.path.join(
    os.path.dirname(__file__),
    "fixtures",
    "runtimes",
    "qwen_code",
    "projects",
)


@pytest.fixture
def adapter() -> QwenCodeAdapter:
    return QwenCodeAdapter(projects_dir=_FIXTURE_PROJECTS_DIR)


def _transcript(events):
    """Timeline rows only: the single context.compiled event rides in front
    of the transcript and is asserted on by its own test below."""
    return [e for e in events if e.type != "context.compiled"]


# -- detect ------------------------------------------------------------------


def test_detect_detected_and_counts(adapter):
    result = adapter.detect()
    assert result.detected is True
    assert result.running is False
    assert result.name == "qwen_code"
    assert result.display_name == "Qwen Code"
    # Two .jsonl fixtures present under projects/*/chats/.
    assert result.session_count == 2
    assert result.meta["projectsDir"] == _FIXTURE_PROJECTS_DIR


def test_detect_false_when_dir_absent(tmp_path, monkeypatch):
    """detect() must not raise and reports detected=False with no home."""
    monkeypatch.setenv("QWEN_HOME", str(tmp_path / "no-such-qwen"))
    a = QwenCodeAdapter(projects_dir=str(tmp_path / "no-such-projects"))
    result = a.detect()
    assert result.detected is False
    assert result.session_count == 0


# -- list_sessions -----------------------------------------------------------


def test_list_sessions_count_and_order(adapter):
    sessions = adapter.list_sessions()
    assert len(sessions) == 2
    # Newest first: text session (last ts 11:30) precedes tool session (10:01).
    assert sessions[0].id == "sess-text-0002"
    assert sessions[1].id == "sess-tool-0001"


def test_list_sessions_model_and_title(adapter):
    by_id = {s.id: s for s in adapter.list_sessions()}

    tool = by_id["sess-tool-0001"]
    assert tool.model == "qwen3:8b"
    assert tool.source == "qwen_code"
    assert tool.title == "List the files in the current directory, then summarize."
    assert tool.display_name == tool.title

    text = by_id["sess-text-0002"]
    assert text.title == "Write a one-line Python hello world and explain it briefly."


def test_list_sessions_message_count_excludes_system(adapter):
    by_id = {s.id: s for s in adapter.list_sessions()}
    # sess-tool: user + 2 assistant + 1 tool_result = 4 (2 system skipped).
    assert by_id["sess-tool-0001"].message_count == 4
    # sess-text: user + 1 assistant = 2.
    assert by_id["sess-text-0002"].message_count == 2


def test_list_sessions_timestamps(adapter):
    by_id = {s.id: s for s in adapter.list_sessions()}
    tool = by_id["sess-tool-0001"]
    assert tool.started_at > 0
    assert tool.ended_at is not None
    assert tool.ended_at >= tool.started_at


def test_list_sessions_real_tokens_summed_cost_none(adapter):
    """Tokens ARE on disk (usageMetadata); USD cost is not."""
    by_id = {s.id: s for s in adapter.list_sessions()}
    tool = by_id["sess-tool-0001"]
    # Two assistant records: total 1280 + 1460 == 2740.
    assert tool.total_tokens == 2740
    assert tool.input_tokens == 1200 + 1400
    assert tool.output_tokens == 80 + 60
    assert tool.reasoning_tokens == 40 + 20
    # Free local Ollama -> a real $0.00 cost (you pay for hardware, not per
    # token), derived from the token split + model. Not "unknown".
    assert tool.cost_usd == 0.0
    assert tool.cost_status == "derived"


# -- list_events -------------------------------------------------------------


def test_list_events_ordered_types_with_tool_call(adapter):
    events = _transcript(adapter.list_events("sess-tool-0001"))
    types = [(e.type, e.role) for e in events]

    # Expected chronological order:
    #   user message
    #   assistant thinking (thought part)
    #   assistant tool_call (functionCall)
    #   tool_result (functionResponse)
    #   assistant thinking
    #   assistant message
    assert types == [
        ("message", "user"),
        ("thinking", "assistant"),
        ("tool_call", "assistant"),
        ("tool_result", "tool"),
        ("thinking", "assistant"),
        ("message", "assistant"),
    ]

    tool_call = next(e for e in events if e.type == "tool_call")
    assert tool_call.tool_name == "list_directory"
    assert tool_call.tool_calls[0]["id"] == "call_demo01"
    assert tool_call.tool_calls[0]["name"] == "list_directory"
    assert tool_call.tool_calls[0]["arguments"] == {"path": "/tmp/demo"}

    tool_result = next(e for e in events if e.type == "tool_result")
    assert tool_result.extra["toolCallId"] == "call_demo01"
    assert tool_result.tool_name == "list_directory"
    assert "probe.txt" in tool_result.content

    # Events are chronologically ordered (non-decreasing timestamps).
    ts_list = [e.ts for e in events if e.ts]
    assert ts_list == sorted(ts_list)


def test_list_events_empty_for_unknown_session(adapter):
    assert adapter.list_events("does-not-exist") == []


def test_context_compiled_event_is_partial_and_from_the_records(adapter, tmp_path, monkeypatch):
    """INPUTS pillar: no system prompt is persisted (type=system records are
    telemetry), so the context event carries the record-stamped cwd/version,
    the assistant model, the first prompt, the invoked tool names, the
    tool-call decisions and settings.json's MCP server names."""
    home = tmp_path / "qwen-home"
    home.mkdir()
    (home / "settings.json").write_text(json.dumps({
        "mcpServers": {"filesystem": {"command": "npx"}, "github": {"url": "http://x"}},
        "security": {"auth": {"selectedType": "USE_OPENAI"}},
        "telemetry": {"target": "local"},
    }))
    monkeypatch.setenv("QWEN_HOME", str(home))

    events = adapter.list_events("sess-tool-0001")
    ctx = events[0]
    assert ctx.type == "context.compiled"
    assert ctx.id.startswith("ctx:sess-tool-0001:")
    assert ctx.ts <= min(e.ts for e in events[1:] if e.ts)
    x = ctx.extra
    assert "systemPrompt" not in x
    assert x["prompt"] == "List the files in the current directory, then summarize."
    assert x["tools"] == ["list_directory"]
    meta = x["runtimeMeta"]
    assert meta["cwd"] == "/tmp/demo"
    assert meta["version"] == "0.16.1"
    assert meta["model"]
    assert meta["mcpServers"] == [{"name": "filesystem"}, {"name": "github"}]
    assert meta["activeAuthType"] == "USE_OPENAI"
    assert meta["telemetryTarget"] == "local"
    assert "invoked names only" in x["source"]
    assert sum(1 for e in events if e.type == "context.compiled") == 1

    # No settings file: the settings-derived keys are absent, not blank.
    monkeypatch.setenv("QWEN_HOME", str(tmp_path / "nowhere"))
    bare = adapter.list_events("sess-tool-0001")[0].extra["runtimeMeta"]
    assert "mcpServers" not in bare and "activeAuthType" not in bare
    assert bare["cwd"] == "/tmp/demo"
    assert getattr(Capability, "INPUTS", None) is None or Capability.INPUTS in adapter.capabilities()
    assert adapter.trail_coverage()["inputs"] == "partial"


# -- capabilities ------------------------------------------------------------


def test_capabilities_sessions_events_cost(adapter):
    caps = adapter.capabilities()
    assert Capability.SESSIONS in caps
    assert Capability.EVENTS in caps
    # COST is claimed: Qwen Code records real usageMetadata token counts.
    assert Capability.COST in caps


# -- never raises on bad input -----------------------------------------------


def test_never_raises_on_garbage_file(tmp_path):
    """A garbage / unparseable session file must be skipped, not fatal."""
    chats = tmp_path / "projects" / "-tmp-x" / "chats"
    chats.mkdir(parents=True)

    (chats / "garbage.jsonl").write_text(
        "this is not json\n{not valid either\n\x00\x01\x02\n"
    )
    (chats / "good.jsonl").write_text(
        '{"type":"user","sessionId":"good","timestamp":"2026-05-25T12:00:00.000Z",'
        '"message":{"role":"user","parts":[{"text":"hi"}]}}\n'
    )

    a = QwenCodeAdapter(projects_dir=str(tmp_path / "projects"))

    result = a.detect()
    assert result.detected is True
    assert result.session_count == 2

    sessions = a.list_sessions()
    assert len(sessions) == 2
    by_id = {s.id: s for s in sessions}
    assert by_id["garbage"].message_count == 0
    assert by_id["good"].message_count == 1

    assert a.list_events("garbage") == []
    good_events = _transcript(a.list_events("good"))
    assert len(good_events) == 1
    assert good_events[0].type == "message"
    assert good_events[0].role == "user"
    assert good_events[0].content == "hi"


# -- REAL captured session (ground truth) ------------------------------------
#
# Captured by actually installing Qwen Code (@qwen-code/qwen-code v0.16.1) and
# running real agent turns against a local Ollama qwen3:8b model. These tests
# lock in the real Gemini-lineage shape against actual bytes: the "model" role
# normalises to "assistant", usageMetadata carries real token counts, and the
# native functionCall / functionResponse tool shape parses. See REAL/PROVENANCE.md.

_REAL_PROJECTS = os.path.join(
    os.path.dirname(__file__), "fixtures", "runtimes", "qwen_code", "REAL", "projects"
)


def _real_present() -> bool:
    import glob as _g
    return bool(_g.glob(os.path.join(_REAL_PROJECTS, "*", "chats", "*.jsonl")))


@pytest.mark.skipif(not _real_present(), reason="real Qwen Code capture not present")
def test_real_capture_parses():
    a = QwenCodeAdapter(projects_dir=_REAL_PROJECTS)
    assert a.detect().detected is True
    sessions = a.list_sessions()
    # Two real sessions captured.
    assert len(sessions) == 2
    for s in sessions:
        assert s.model == "qwen3:8b"
        # Real usageMetadata token counts must be surfaced (>0).
        assert s.total_tokens > 0
        # Free local Ollama endpoint -> a real derived $0.00 (not "unknown").
        assert s.cost_usd == 0.0


@pytest.mark.skipif(not _real_present(), reason="real Qwen Code capture not present")
def test_real_capture_tool_call_and_roles():
    a = QwenCodeAdapter(projects_dir=_REAL_PROJECTS)
    # The tool-using session is the one whose first prompt mentions a tool.
    sessions = a.list_sessions()
    tool_sess = next(
        s for s in sessions if "list the files" in s.title.lower()
    )
    events = a.list_events(tool_sess.id)

    # The real native list_directory functionCall must be extracted.
    tool_calls = [e for e in events if e.type == "tool_call"]
    assert tool_calls, "expected at least one tool_call event"
    names = {e.tool_name for e in tool_calls}
    assert "list_directory" in names
    assert "unknown" not in names

    # Its tool_result functionResponse must be parsed with the matching id.
    tool_results = [e for e in events if e.type == "tool_result"]
    assert tool_results, "expected at least one tool_result event"
    assert any("probe.txt" in e.content for e in tool_results)

    # Gemini "model" role must normalise to "assistant"; no raw "model" leaks.
    roles = {e.role for e in events}
    assert "assistant" in roles
    assert "model" not in roles

    # Every event timestamp must parse (>0).
    assert all(e.ts > 0 for e in events)


# Regression tests for cost_status, numeric/ts guards, limits, subagent reply, and single-glob listing


def _write_chat(projects_dir, project_name, session_id, records):
    chats = projects_dir / project_name / "chats"
    chats.mkdir(parents=True, exist_ok=True)
    path = chats / f"{session_id}.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
    return path


def test_cost_status_is_tokens_only_when_derived_cost_is_none(tmp_path, monkeypatch):
    import clawmetry.adapters.qwen_code as qwen_mod

    projects = tmp_path / "projects"
    _write_chat(projects, "-tmp-p", "unpriced", [
        {
            "type": "user",
            "timestamp": "2026-05-25T10:00:00Z",
            "message": {"role": "user", "parts": [{"text": "hello"}]},
        },
        {
            "type": "assistant",
            "timestamp": "2026-05-25T10:00:05Z",
            "model": "custom/unpriced-model",
            "message": {"role": "model", "parts": [{"text": "hi"}]},
            "usageMetadata": {
                "promptTokenCount": 100,
                "candidatesTokenCount": 20,
                "totalTokenCount": 120,
            },
        },
    ])
    _write_chat(projects, "-tmp-p", "blank-model", [
        {
            "type": "assistant",
            "timestamp": "2026-05-25T10:01:00Z",
            "model": "   ",
            "message": {"role": "model", "parts": [{"text": "ok"}]},
            "usageMetadata": {
                "promptTokenCount": 50,
                "candidatesTokenCount": 10,
                "totalTokenCount": 60,
            },
        },
    ])

    monkeypatch.setattr(qwen_mod, "derive_cost_usd", lambda *a, **kw: None)
    a = QwenCodeAdapter(projects_dir=str(projects))
    by_id = {s.id: s for s in a.list_sessions()}

    assert by_id["unpriced"].cost_usd is None
    assert by_id["unpriced"].cost_status == "tokens_only"
    assert by_id["blank-model"].model == ""
    assert by_id["blank-model"].cost_usd is None
    assert by_id["blank-model"].cost_status == "tokens_only"


def test_parse_ts_int_and_out_of_order_timestamps(tmp_path):
    from clawmetry.adapters.qwen_code import _int, _parse_ts

    assert _parse_ts(True) == 0.0
    assert _parse_ts(False) == 0.0
    assert _parse_ts(float("nan")) == 0.0
    assert _parse_ts(float("inf")) == 0.0
    assert _parse_ts(float("-inf")) == 0.0
    assert _parse_ts("2026-05-25T10:00:00.5z") > 0.0

    assert _int(float("nan")) == 0
    assert _int(float("inf")) == 0
    assert _int(float("-inf")) == 0
    assert _int(-50) == 0
    assert _int(True) == 0
    assert _int(42) == 42

    projects = tmp_path / "projects"
    chats = projects / "-tmp-p" / "chats"
    chats.mkdir(parents=True)
    # Write raw JSON lines including out-of-order timestamps, negative tokens,
    # and a non-finite token value that Python json.loads accepts.
    (chats / "unordered.jsonl").write_text(
        "\n".join([
            '{"type":"user","timestamp":"2026-05-25T10:05:00.000Z","message":{"role":"user","parts":[{"text":"later"}]}}',
            '{"type":"assistant","timestamp":"2026-05-25T10:01:00.000Z","model":"qwen3:8b",'
            '"message":{"role":"model","parts":[{"text":"earlier"}]},'
            '"usageMetadata":{"promptTokenCount":100,"candidatesTokenCount":Infinity,"totalTokenCount":-50}}',
            '{"type":"assistant","timestamp":NaN,"model":"qwen3:8b",'
            '"message":{"role":"model","parts":[{"text":"bad ts"}]},'
            '"usageMetadata":{"promptTokenCount":-20,"candidatesTokenCount":15,"totalTokenCount":115}}',
        ]) + "\n",
        encoding="utf-8",
    )

    a = QwenCodeAdapter(projects_dir=str(projects))
    (sess,) = a.list_sessions()
    assert sess.started_at == _parse_ts("2026-05-25T10:01:00.000Z")
    assert sess.ended_at == _parse_ts("2026-05-25T10:05:00.000Z")
    assert sess.started_at <= sess.ended_at
    assert sess.input_tokens == 100
    assert sess.output_tokens == 15
    assert sess.total_tokens == 115

    events = a.list_events("unordered")
    ctx = events[0]
    assert ctx.type == "context.compiled"
    assert ctx.ts == _parse_ts("2026-05-25T10:01:00.000Z")


def test_list_sessions_single_glob_and_limit_guards(tmp_path, monkeypatch):
    projects = tmp_path / "projects"
    for i in range(3):
        _write_chat(projects, "-tmp-p", f"sess-{i}", [
            {
                "type": "user",
                "timestamp": f"2026-05-25T10:0{i}:00Z",
                "message": {"role": "user", "parts": [{"text": f"prompt {i}"}]},
            },
        ])

    a = QwenCodeAdapter(projects_dir=str(projects))
    calls = []
    orig = a._session_files

    def spy_session_files():
        calls.append(1)
        return orig()

    monkeypatch.setattr(a, "_session_files", spy_session_files)

    # Zero and negative limits must short-circuit without globbing.
    assert a.list_sessions(limit=0) == []
    assert a.list_sessions(limit=-2) == []
    assert calls == []

    # Normal listing must glob exactly once, not once per parent session.
    sessions = a.list_sessions(limit=3)
    assert [s.id for s in sessions] == ["sess-2", "sess-1", "sess-0"]
    assert len(calls) == 1

    # Bool, non-numeric, and non-finite limits fall back to the default cap.
    assert len(a.list_sessions(limit=True)) == 3
    assert len(a.list_sessions(limit="bad")) == 3
    assert len(a.list_sessions(limit=float("inf"))) == 3


def test_list_events_respects_limit_on_multipart_records_and_sanitizes_tool_name(tmp_path):
    projects = tmp_path / "projects"
    _write_chat(projects, "-tmp-p", "multi", [
        {
            "type": "assistant",
            "timestamp": "2026-05-25T10:00:00Z",
            "model": "qwen3:8b",
            "message": {
                "role": "model",
                "parts": [
                    {"text": "hidden chain of thought", "thought": True},
                    {"text": "visible answer"},
                    {"functionCall": {"id": "c1", "name": "   ", "args": {"a": 1}}},
                ],
            },
        },
    ])

    a = QwenCodeAdapter(projects_dir=str(projects))
    assert a.list_events("multi", limit=0) == []
    assert a.list_events("multi", limit=-3) == []

    one = _transcript(a.list_events("multi", limit=1))
    assert len(one) == 1
    assert one[0].type == "thinking"

    two = _transcript(a.list_events("multi", limit=2))
    assert [e.type for e in two] == ["thinking", "message"]

    all_events = _transcript(a.list_events("multi", limit=True))
    assert [e.type for e in all_events] == ["thinking", "message", "tool_call"]
    assert all_events[2].tool_name == "unknown"
    assert all_events[2].tool_calls[0]["name"] == "unknown"
    assert len(_transcript(a.list_events("multi", limit=float("inf")))) == 3
    assert len(_transcript(a.list_events("multi", limit="bad"))) == 3


def test_subagent_reply_excludes_thought_parts_and_joins_visible_parts(tmp_path):
    projects = tmp_path / "projects"
    proj = projects / "-tmp-p"
    _write_chat(projects, "-tmp-p", "parent-1", [
        {
            "type": "user",
            "timestamp": "2026-05-25T10:00:00Z",
            "message": {"role": "user", "parts": [{"text": "Start"}]},
        },
    ])
    sub = proj / "subagents" / "parent-1"
    sub.mkdir(parents=True)
    (sub / "agent-xyz.jsonl").write_text(
        "\n".join([
            json.dumps({
                "type": "user",
                "timestamp": "2026-05-25T10:00:05Z",
                "message": {"role": "user", "parts": [{"text": "Audit files"}]},
            }),
            json.dumps({
                "type": "assistant",
                "timestamp": "2026-05-25T10:00:10Z",
                "model": "qwen3:8b",
                "message": {
                    "role": "model",
                    "parts": [
                        {"text": "First visible line."},
                        {"text": "Second visible line."},
                        {"text": "Private thinking should not leak", "thought": True},
                    ],
                },
            }),
            json.dumps({
                "type": "assistant",
                "timestamp": "2026-05-25T10:00:15Z",
                "model": "qwen3:8b",
                "message": {
                    "role": "model",
                    "parts": [
                        {"text": "Thought-only follow-up", "thought": True},
                    ],
                },
            }),
        ]) + "\n",
        encoding="utf-8",
    )
    (sub / "agent-xyz.meta.json").write_text(json.dumps({
        "agentId": "xyz",
        "agentType": "explore",
        "description": "Audit files",
        "status": "completed",
    }), encoding="utf-8")

    a = QwenCodeAdapter(projects_dir=str(projects))
    sessions = {s.id: s for s in a.list_sessions()}
    child = sessions["parent-1::agent-xyz"]
    assert child.extra["prompt"] == "Audit files"
    assert child.extra["reply"] == "First visible line.\nSecond visible line."
    assert "Private thinking" not in child.extra["reply"]
    assert "Thought-only" not in child.extra["reply"]


def test_settings_extra_ignores_whitespace_only_values(tmp_path, monkeypatch):
    from clawmetry.adapters.qwen_code import _settings_extra, _settings_mcp_servers

    home = tmp_path / "qwen-home"
    home.mkdir()
    (home / "settings.json").write_text(json.dumps({
        "telemetry": {"target": "   ", "otlpEndpoint": "\t ", "enabled": True},
        "security": {"auth": {"selectedType": "  "}},
        "modelProviders": {"openai": [{"id": "  "}, {"id": " qwen3:8b "}]},
        "mcpServers": {"  ": {}, " github ": {}},
    }), encoding="utf-8")
    monkeypatch.setenv("QWEN_HOME", str(home))

    extra = _settings_extra()
    assert "telemetryTarget" not in extra
    assert "telemetryOtlpEndpoint" not in extra
    assert "activeAuthType" not in extra
    assert extra["telemetryEnabled"] is True
    assert extra["enabledModels"] == ["qwen3:8b"]
    assert _settings_mcp_servers() == [{"name": "github"}]


# ── a session that changes model is priced per call (P-037 / CAT-02) ─────────


def _assistant(ts, model, prompt, candidates, cached=0):
    rec = {
        "type": "assistant",
        "timestamp": ts,
        "message": {"role": "model", "parts": [{"text": "ok"}]},
        "usageMetadata": {
            "promptTokenCount": prompt,
            "candidatesTokenCount": candidates,
            "cachedContentTokenCount": cached,
            "totalTokenCount": prompt + candidates,
        },
    }
    if model is not None:
        rec["model"] = model
    return rec


def _one_session(tmp_path, records):
    projects = tmp_path / "projects"
    _write_chat(projects, "-tmp-p", "s", records)
    sessions = QwenCodeAdapter(projects_dir=str(projects)).list_sessions()
    assert len(sessions) == 1
    return sessions[0]


def test_a_session_that_switches_model_is_priced_per_call(tmp_path):
    from clawmetry.adapters.cost import derive_cost_usd

    big = derive_cost_usd("gpt-5", 100000, 100000, 0, 0)
    small = derive_cost_usd("gpt-5-mini", 100000, 100000, 0, 0)
    assert big and small and big != small, "the two models must price differently"

    s = _one_session(tmp_path, [
        _assistant("2026-05-25T10:00:00Z", "gpt-5", 100000, 100000),
        _assistant("2026-05-25T10:01:00Z", "gpt-5-mini", 100000, 100000),
    ])
    assert s.cost_usd == pytest.approx(big + small)
    # The old rule priced both calls at the last model.
    assert s.cost_usd != pytest.approx(derive_cost_usd("gpt-5-mini", 200000, 200000, 0, 0))
    assert s.model == "gpt-5-mini"
    assert (s.input_tokens, s.output_tokens) == (200000, 200000)
    assert s.cost_status == "derived"
    assert s.extra["costUsdUnavailable"] is False


def test_the_order_of_the_models_does_not_change_the_cost(tmp_path):
    a = _one_session(tmp_path / "a", [
        _assistant("2026-05-25T10:00:00Z", "gpt-5", 100000, 5000),
        _assistant("2026-05-25T10:01:00Z", "gpt-5-mini", 3000, 100000),
    ])
    b = _one_session(tmp_path / "b", [
        _assistant("2026-05-25T10:00:00Z", "gpt-5-mini", 3000, 100000),
        _assistant("2026-05-25T10:01:00Z", "gpt-5", 100000, 5000),
    ])
    assert a.cost_usd == pytest.approx(b.cost_usd)
    assert a.model != b.model


def test_a_single_model_session_costs_what_it_did_before(tmp_path):
    from clawmetry.adapters.cost import derive_cost_usd

    s = _one_session(tmp_path, [
        _assistant("2026-05-25T10:00:00Z", "gpt-5", 1200, 300, cached=400),
        _assistant("2026-05-25T10:01:00Z", "gpt-5", 2500, 800, cached=100),
    ])
    assert s.cost_usd == pytest.approx(derive_cost_usd("gpt-5", 3700, 1100, 500, 0))
    assert s.cache_read_tokens == 500


def test_a_call_without_a_model_uses_the_one_in_use_at_the_time(tmp_path):
    from clawmetry.adapters.cost import derive_cost_usd

    s = _one_session(tmp_path, [
        _assistant("2026-05-25T10:00:00Z", None, 100000, 0),          # before any name
        _assistant("2026-05-25T10:01:00Z", "gpt-5", 100000, 0),
        _assistant("2026-05-25T10:02:00Z", "  ", 100000, 0),          # blank: still gpt-5
        _assistant("2026-05-25T10:03:00Z", "gpt-5-mini", 100000, 0),
        _assistant("2026-05-25T10:04:00Z", None, 100000, 0),          # still gpt-5-mini
    ])
    want = (3 * derive_cost_usd("gpt-5", 100000, 0, 0, 0)
            + 2 * derive_cost_usd("gpt-5-mini", 100000, 0, 0, 0))
    assert s.cost_usd == pytest.approx(want)


def test_one_call_that_cannot_be_priced_leaves_the_session_cost_unknown(tmp_path, monkeypatch):
    import clawmetry.adapters.qwen_code as qwen_mod

    real = qwen_mod.derive_cost_usd
    monkeypatch.setattr(
        qwen_mod, "derive_cost_usd",
        lambda model, *a, **kw: None if model == "house-model" else real(model, *a, **kw))
    s = _one_session(tmp_path, [
        _assistant("2026-05-25T10:00:00Z", "gpt-5", 100000, 100000),
        _assistant("2026-05-25T10:01:00Z", "house-model", 100000, 100000),
    ])
    assert s.cost_usd is None, "a partial sum must not be shown as the total"
    assert s.cost_status == "tokens_only"
    assert s.extra["costUsdUnavailable"] is True
    assert s.input_tokens == 200000


def test_no_usage_and_no_model_stay_unknown(tmp_path):
    no_usage = _one_session(tmp_path / "a", [
        {"type": "assistant", "timestamp": "2026-05-25T10:00:00Z", "model": "gpt-5",
         "message": {"role": "model", "parts": [{"text": "ok"}]}},
    ])
    assert no_usage.cost_usd is None and no_usage.extra["costUsdUnavailable"] is True
    no_model = _one_session(tmp_path / "b", [_assistant("2026-05-25T10:00:00Z", None, 500, 100)])
    assert no_model.cost_usd is None and no_model.cost_status == "tokens_only"
    zero = _one_session(tmp_path / "c", [_assistant("2026-05-25T10:00:00Z", "gpt-5", 0, 0)])
    assert zero.cost_usd is None


def test_a_local_model_is_a_real_zero_and_not_unavailable(tmp_path):
    from clawmetry.adapters.cost import derive_cost_usd

    if derive_cost_usd("ollama/qwen3", 1000, 1000, 0, 0) != 0.0:
        pytest.skip("this pricing table does not treat the model as local")
    s = _one_session(tmp_path, [_assistant("2026-05-25T10:00:00Z", "ollama/qwen3", 1000, 1000)])
    assert s.cost_usd == 0.0
    assert s.cost_status == "derived"
    assert s.extra["costUsdUnavailable"] is False


def test_the_cost_sum_never_raises_on_bad_rows():
    import clawmetry.adapters.qwen_code as qwen_mod

    assert qwen_mod._sum_call_costs([]) is None
    assert qwen_mod._sum_call_costs([["gpt-5", "x", None, 0]]) is None
    assert qwen_mod._sum_call_costs([["gpt-5"]]) is None


def test_a_cache_only_call_is_billable(tmp_path):
    """A call that reports only cached input is still a priced call (the
    table values it at zero for this vendor), not a missing cost."""
    s = _one_session(tmp_path, [_assistant("2026-05-25T10:00:00Z", "gpt-5", 0, 0, cached=500000)])
    assert s.cost_usd is not None
    assert s.cost_status == "derived"
    assert s.cache_read_tokens == 500000


def test_the_sum_is_rounded_like_each_call(tmp_path):
    s = _one_session(tmp_path, [
        _assistant(f"2026-05-25T10:{i:02d}:00Z", "gpt-5", 1237 + i, 311 + i) for i in range(40)
    ])
    assert s.cost_usd == round(s.cost_usd, 8)


def test_a_generic_rate_estimate_is_not_offered_as_known_spend(tmp_path):
    """A model with no known rate is valued at the table's generic default.
    The figure is still shown as before, but the session stays flagged so a
    reader that sums spend does not count it."""
    import clawmetry.adapters.qwen_code as qwen_mod

    assert qwen_mod._is_generic_rate("acme-private-7") is True
    assert qwen_mod._is_generic_rate("gpt-5") is False
    unknown = _one_session(tmp_path / "a", [_assistant("2026-05-25T10:00:00Z", "acme-private-7", 100000, 100000)])
    assert unknown.cost_usd and unknown.cost_status == "derived"
    assert unknown.extra["costUsdUnavailable"] is True
    mixed = _one_session(tmp_path / "b", [
        _assistant("2026-05-25T10:00:00Z", "gpt-5", 100000, 100000),
        _assistant("2026-05-25T10:01:00Z", "acme-private-7", 100000, 100000),
    ])
    assert mixed.extra["costUsdUnavailable"] is True
    known = _one_session(tmp_path / "c", [_assistant("2026-05-25T10:00:00Z", "gpt-5", 100000, 100000)])
    assert known.extra["costUsdUnavailable"] is False


def test_an_unreadable_rate_basis_counts_as_generic(monkeypatch):
    import clawmetry.adapters.qwen_code as qwen_mod
    import clawmetry.providers_pricing as pricing

    def boom(*a, **kw):
        raise RuntimeError("no basis")

    assert qwen_mod._is_generic_rate("gpt-5") is False
    monkeypatch.setattr(pricing, "rate_basis", boom)
    assert qwen_mod._is_generic_rate("gpt-5") is True
