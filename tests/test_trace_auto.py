"""Automatic tracing: capture on push, publish where declared, comment once.

The rule under all of it: this runs from a `pre-push` hook, so nothing here
may ever prevent somebody pushing code. An observability tool that can block a
push is worse than no observability tool.
"""

from __future__ import annotations

import json
import subprocess
import sys
import types

import pytest

from clawmetry import trace_auto


def _repo(tmp_path):
    r = str(tmp_path)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=r, check=True)
    subprocess.run(["git", "config", "user.email", "a@b.c"], cwd=r, check=True)
    subprocess.run(["git", "config", "user.name", "T"], cwd=r, check=True)
    (tmp_path / "a.txt").write_text("1")
    subprocess.run(["git", "add", "-A"], cwd=r, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "base"], cwd=r, check=True)
    return r


# ── policy ─────────────────────────────────────────────────────────────────

def test_publishing_is_off_until_the_repo_opts_in(tmp_path):
    """CLAUDE.md control plane: a write is fine when it is user-initiated or
    declared in a policy the user wrote. Nobody has written one yet."""
    assert trace_auto._flag(_repo(tmp_path), trace_auto.CFG_AUTO) is False


def test_opting_in_is_recorded_per_repository(tmp_path):
    repo = _repo(tmp_path)
    trace_auto.set_policy(repo, publish=True)
    assert trace_auto._flag(repo, trace_auto.CFG_AUTO) is True
    # per clone, not global: a second repo is unaffected
    other = _repo(tmp_path / "other") if (tmp_path / "other").mkdir() or True else None
    assert trace_auto._flag(other, trace_auto.CFG_AUTO) is False


def test_commenting_defaults_on_once_publishing_is_on(tmp_path):
    repo = _repo(tmp_path)
    assert trace_auto._flag(repo, trace_auto.CFG_COMMENT, default=True) is True


# ── the run never blocks a push ────────────────────────────────────────────

def test_run_never_raises_on_a_broken_repo():
    res = trace_auto.run("/nonexistent/repo/path")
    assert isinstance(res, dict)


def test_run_skips_silently_when_no_commits_are_agent_authored(tmp_path, monkeypatch):
    """A human's branch must not grow a bot comment announcing that no AI was
    involved. Silence is the correct output."""
    repo = _repo(tmp_path)
    monkeypatch.setattr(trace_auto.trace_capture, "infer_range", lambda r: "a..b")
    monkeypatch.setattr(trace_auto.trace_capture, "read_commits",
                        lambda r, rng: [{"sha": "x", "session_id": None,
                                         "ai_coauthored": False, "ts": 1,
                                         "subject": "s", "short_sha": "x"}])
    res = trace_auto.run(repo)
    assert res["ok"] is True and res["skipped"] == "no agent commits"


def test_run_waits_for_the_pull_request_to_exist(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    monkeypatch.setattr(trace_auto.trace_capture, "infer_range", lambda r: "a..b")
    monkeypatch.setattr(trace_auto.trace_capture, "read_commits",
                        lambda r, rng: [{"sha": "x", "session_id": "claude_code:s1",
                                         "ai_coauthored": True, "ts": 1,
                                         "subject": "s", "short_sha": "x"}])
    monkeypatch.setattr(trace_auto.trace_capture, "infer_pr", lambda r: None)
    res = trace_auto.run(repo)
    assert res["ok"] is True and "no open pull request" in res["skipped"]


# ── the comment ────────────────────────────────────────────────────────────

def _bundle(attr="exact", upper=False):
    return {"project": "o/r", "pr": "42", "attribution": attr,
            "summary": {"prompts": 4, "turns": 40, "tools": 12,
                        "cost_usd": 1.5, "tokens": 100,
                        "models": {"claude-opus-5": 40},
                        "cost_is_upper_bound": upper}}


def test_comment_carries_the_link_and_the_marker():
    body = trace_auto.render_comment(_bundle(), "https://trace.example/x")
    assert "https://trace.example/x" in body
    assert trace_auto.COMMENT_MARKER in body, "no marker means a new comment per push"


def test_comment_flags_an_upper_bound_rather_than_stating_a_figure():
    body = trace_auto.render_comment(_bundle("shared", upper=True), "u")
    assert "upper bound" in body


def test_comment_labels_a_guess_as_a_guess():
    body = trace_auto.render_comment(_bundle("heuristic"), "u")
    assert "`heuristic`" in body
    assert "hint, not a measurement" in body


def test_comment_is_updated_not_appended(tmp_path, monkeypatch):
    """Drift Bot's convention. A bot that comments on every push is muted."""
    calls = []
    monkeypatch.setattr(trace_auto, "_gh_available", lambda: True)

    def _fake(cmd, **kw):
        calls.append(cmd)
        if "view" in cmd:
            return types.SimpleNamespace(returncode=0, stdout=json.dumps(
                {"comments": [{"body": "old " + trace_auto.COMMENT_MARKER,
                               "url": "u"}]}), stderr="")
        return types.SimpleNamespace(returncode=0, stdout="posted", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake)
    res = trace_auto.post_comment(str(tmp_path), "42", "body")
    assert res["ok"] and res["updated"] is True
    assert any("--edit-last" in c for c in calls), "must edit, not append"


def test_comment_posts_fresh_when_none_exists(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(trace_auto, "_gh_available", lambda: True)

    def _fake(cmd, **kw):
        calls.append(cmd)
        if "view" in cmd:
            return types.SimpleNamespace(returncode=0,
                                         stdout=json.dumps({"comments": []}), stderr="")
        return types.SimpleNamespace(returncode=0, stdout="posted", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake)
    res = trace_auto.post_comment(str(tmp_path), "42", "body")
    assert res["ok"] and res["updated"] is False
    assert not any("--edit-last" in c for c in calls)


def test_comment_degrades_when_gh_is_absent(tmp_path, monkeypatch):
    monkeypatch.setattr(trace_auto, "_gh_available", lambda: False)
    res = trace_auto.post_comment(str(tmp_path), "42", "body")
    assert res["ok"] is False and "gh" in res["error"]


# ── the default is automatic ───────────────────────────────────────────────

def test_plain_init_turns_everything_on(tmp_path, monkeypatch):
    """`trace init` and nothing else. Requiring a second flag on top of an
    already-explicit command was the same mistake as asking for a revision
    range: a manual step the project's conventions say should not exist."""
    from clawmetry import cli, trace_stamp
    monkeypatch.setattr(trace_stamp, "hook_command_works", lambda cmd="clawmetry": True)
    repo = _repo(tmp_path)
    assert cli.trace_main(["init", "--repo", repo]) == 0
    assert trace_auto._flag(repo, trace_auto.CFG_AUTO) is True
    assert trace_auto._flag(repo, trace_auto.CFG_COMMENT) is True
    import os
    assert os.path.exists(os.path.join(repo, ".git", "hooks", "pre-push"))
    assert os.path.exists(os.path.join(repo, ".git", "hooks", "prepare-commit-msg"))


def test_no_publish_opts_out_but_still_stamps(tmp_path, monkeypatch):
    from clawmetry import cli, trace_stamp
    monkeypatch.setattr(trace_stamp, "hook_command_works", lambda cmd="clawmetry": True)
    repo = _repo(tmp_path)
    assert cli.trace_main(["init", "--no-publish", "--repo", repo]) == 0
    assert trace_auto._flag(repo, trace_auto.CFG_AUTO) is False
    import os
    assert os.path.exists(os.path.join(repo, ".git", "hooks", "prepare-commit-msg"))


def test_a_foreign_prepush_hook_is_never_clobbered(tmp_path, monkeypatch):
    """Stamping should still work even if we cannot own the push hook."""
    from clawmetry import cli, trace_stamp
    import os
    monkeypatch.setattr(trace_stamp, "hook_command_works", lambda cmd="clawmetry": True)
    repo = _repo(tmp_path)
    hooks = os.path.join(repo, ".git", "hooks")
    os.makedirs(hooks, exist_ok=True)
    with open(os.path.join(hooks, "pre-push"), "w") as fh:
        fh.write("#!/bin/sh\necho someone elses hook\n")
    assert cli.trace_main(["init", "--repo", repo]) == 0
    with open(os.path.join(hooks, "pre-push")) as fh:
        assert "someone elses hook" in fh.read()
    assert trace_auto._flag(repo, trace_auto.CFG_AUTO) is False


def test_render_comment_guards_nonfinite_bool_string_costs_and_malformed_models():
    bad_bundle = {
        "attribution": "exact",
        "summary": {
            "prompts": True,
            "turns": float("inf"),
            "tools": "bad",
            "cost_usd": float("nan"),
            "models": {
                "z-model": 2,
                "a-model": 2,
                "bad-bool": True,
                "bad-nan": float("nan"),
            },
        },
    }
    body = trace_auto.render_comment(bad_bundle, "  https://trace.example/ok  ")
    assert "[View the trace](https://trace.example/ok)" in body
    assert "| 0 | 0 | 0 | $0.00 | `exact` |" in body
    assert "a-model (50%) · z-model (50%)" in body
    assert "$nan" not in body.lower() and "$inf" not in body.lower()

    str_cost = trace_auto.render_comment(
        {"attribution": "exact", "summary": {"cost_usd": "1.5"}},
        "https://trace.example/ok",
    )
    assert "$1.50" in str_cost

    bool_cost = trace_auto.render_comment(
        {"attribution": "exact", "summary": {"cost_usd": True}},
        "https://trace.example/ok",
    )
    assert "$0.00" in bool_cost

    empty_body = trace_auto.render_comment(None, None)
    assert "[View the trace](None)" not in empty_body
    assert trace_auto.COMMENT_MARKER in empty_body


def test_post_comment_rejects_invalid_pr_and_empty_body_before_invoking_gh(tmp_path, monkeypatch):
    monkeypatch.setattr(trace_auto, "_gh_available", lambda: True)
    calls = []

    def _record(cmd, **kw):
        calls.append(cmd)
        return types.SimpleNamespace(returncode=0, stdout="{}", stderr="")

    monkeypatch.setattr(subprocess, "run", _record)
    for bad_pr in ("", "   ", "-R", chr(45) * 2 + "repo", None, True):
        res = trace_auto.post_comment(str(tmp_path), bad_pr, "body")
        assert res["ok"] is False, bad_pr
    assert trace_auto.post_comment(str(tmp_path), "42", "   ")["ok"] is False
    assert calls == [], f"gh was invoked with invalid args: {calls}"


def test_post_comment_updates_when_marker_has_missing_url_and_handles_corrupt_listing(tmp_path, monkeypatch):
    monkeypatch.setattr(trace_auto, "_gh_available", lambda: True)
    edit_flag = chr(45) * 2 + "edit-last"

    calls = []

    def _fake_no_url(cmd, **kw):
        calls.append(cmd)
        if "view" in cmd:
            return types.SimpleNamespace(
                returncode=0,
                stdout=json.dumps({"comments": [{"body": "old " + trace_auto.COMMENT_MARKER, "url": None}]}),
                stderr="",
            )
        return types.SimpleNamespace(returncode=0, stdout="ok", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_no_url)
    res = trace_auto.post_comment(str(tmp_path), "42", "updated body")
    assert res["ok"] is True and res["updated"] is True
    assert any(edit_flag in c for c in calls)

    for bad_stdout in ("not-json", "null", json.dumps({"comments": ["bad-item"]})):
        calls2 = []

        def _fake_corrupt(cmd, **kw):
            calls2.append(cmd)
            if "view" in cmd:
                return types.SimpleNamespace(returncode=0, stdout=bad_stdout, stderr="")
            return types.SimpleNamespace(returncode=0, stdout="posted", stderr="")

        monkeypatch.setattr(subprocess, "run", _fake_corrupt)
        res2 = trace_auto.post_comment(str(tmp_path), "42", "fresh body")
        assert res2["ok"] is True and res2["updated"] is False
        assert not any(edit_flag in c for c in calls2)


def test_run_skips_comment_when_publish_omits_url_and_tolerates_non_mapping_rows(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    monkeypatch.setattr(trace_auto.trace_capture, "infer_range", lambda r: "a..b")
    monkeypatch.setattr(
        trace_auto.trace_capture,
        "read_commits",
        lambda r, rng: ["bad-commit", {"sha": "x", "session_id": "s1", "ts": 100, "short_sha": "x", "subject": "s", "author": "A"}],
    )
    monkeypatch.setattr(trace_auto.trace_capture, "infer_pr", lambda r: "42")
    monkeypatch.setattr(trace_auto.trace_capture, "resolve_sessions", lambda c, s: (["s1"], "exact"))
    monkeypatch.setattr(trace_auto.trace_capture, "publish", lambda b: {"ok": True, "url": None})

    posted = []
    monkeypatch.setattr(trace_auto, "post_comment", lambda *a, **kw: posted.append((a, kw)) or {"ok": True})

    class _FakeStore:
        def query_sessions(self, limit=1000):
            return [None, "bad", {"session_id": "s1", "cost_usd": 0.5}]

        def query_events(self, session_id=None, limit=5000):
            return [None, {"ts": 90, "event_type": "message", "token_count": 5, "cost_usd": 0.5,
                           "data": {"role": "user", "content": "hi"}}]

    res = trace_auto.run(repo, force_publish=True, store=_FakeStore())
    assert res["ok"] is True
    assert res["published"] is True
    assert posted == []
    assert res["comment"]["ok"] is False


def test_flag_rejects_flag_like_key_and_set_policy_tolerates_missing_repo(tmp_path, monkeypatch):
    repo = _repo(tmp_path)

    def _boom(*a, **kw):
        raise AssertionError("git should not be called for flag-like config key")

    with monkeypatch.context() as mp:
        mp.setattr(trace_auto, "_git", _boom)
        assert trace_auto._flag(repo, "-l", default=True) is True
        assert trace_auto._flag(repo, "", default=True) is True

    trace_auto.set_policy(str(tmp_path / "does-not-exist"), publish=True)
