"""Trace bundle capture and publication redaction (PRD-pr-trace.md §4b, §4f).

Names the proposed criteria AC-TRACE-001.1/001.2 (attribution tiers),
AC-TRACE-002.1 (nothing secret-shaped is published) and AC-TRACE-004.1 (a
session spanning several PRs reports shared attribution, not a full cost).
Those ids are not yet in ``docs/acceptance_criteria.json``; that manifest is
mirrored from 8090 Software Factory and is refreshed with ``make ac-sync``,
never hand-edited (FLYWHEEL §1g).

The rule under most of these tests: **a bundle must never overstate what it
knows.** An ambiguous attribution that renders as a confident dollar figure is
worse than no bundle at all.
"""

from __future__ import annotations

import re

import pytest

from clawmetry import trace_capture as tc


# ── attribution tiers ──────────────────────────────────────────────────────

def _commit(sha="a1b2c3d", ts=1000, session=None, coauth=False, subject="feat: x"):
    return {"sha": sha, "short_sha": sha[:9], "ts": ts, "author": "A",
            "subject": subject, "session_id": session, "ai_coauthored": coauth}


def _session(sid, start="2026-08-22T00:00:00+00:00", end="2026-08-22T01:00:00+00:00"):
    return {"session_id": sid, "started_at": start, "updated_at": end,
            "cost_usd": 1.0}


def test_all_commits_stamped_is_exact():
    """AC-TRACE-001.1 -- every commit named its session."""
    commits = [_commit(session="claude_code:s1"), _commit(sha="b", session="claude_code:s1")]
    ids, attr = tc.resolve_sessions(commits, [_session("claude_code:s1")])
    assert ids == ["claude_code:s1"]
    assert attr == tc.ATTR_EXACT


def test_partially_stamped_range_is_shared_not_exact():
    """A range we cannot fully account for must not claim exactness."""
    commits = [_commit(session="claude_code:s1"), _commit(sha="b", session=None)]
    ids, attr = tc.resolve_sessions(commits, [_session("claude_code:s1")])
    assert ids == ["claude_code:s1"]
    assert attr == tc.ATTR_SHARED


def test_unstamped_ai_commits_fall_back_to_heuristic():
    """AC-TRACE-001.2 -- inferred, and labelled as inferred."""
    import datetime
    ts = int(datetime.datetime(2026, 8, 22, 0, 30,
                               tzinfo=datetime.timezone.utc).timestamp())
    commits = [_commit(ts=ts, coauth=True)]
    ids, attr = tc.resolve_sessions(commits, [_session("claude_code:s1")])
    assert ids == ["claude_code:s1"]
    assert attr == tc.ATTR_HEURISTIC


def test_human_commits_resolve_to_nothing():
    ids, attr = tc.resolve_sessions([_commit()], [_session("claude_code:s1")])
    assert ids == []


def test_trailer_naming_an_unknown_session_is_not_exact():
    """A trailer we cannot resolve must not be treated as a resolution."""
    commits = [_commit(session="claude_code:gone")]
    ids, attr = tc.resolve_sessions(commits, [_session("claude_code:s1")])
    assert "claude_code:gone" not in ids
    assert attr != tc.ATTR_EXACT


# ── publication redaction ──────────────────────────────────────────────────

@pytest.mark.parametrize("raw,must_not_contain", [
    ("ANTHROPIC_API_KEY=sk-ant-api03-" + "A" * 24, "sk-ant-api03"),
    ("Authorization: Bearer ghp_" + "B" * 36, "ghp_"),
    ("aws AKIA" + "C" * 16, "AKIA"),
    ("/home/vivek/.ssh/id_rsa", "/home/vivek"),
    ("/Users/jane/private", "/Users/jane"),
    ("ping me at someone@example.com", "someone@example.com"),
    ("host 192.168.1.44", "192.168.1.44"),
])
def test_publication_redaction_removes_it(raw, must_not_contain):
    """AC-TRACE-002.1 -- nothing secret- or private-shaped survives."""
    assert must_not_contain not in tc.redact_for_publication(raw)


def test_redaction_failure_withholds_content(monkeypatch):
    """Publication fails CLOSED: withhold rather than leak.

    The opposite of the ingest path, which fails open to avoid losing data.
    Here the blast radius is the public internet.
    """
    monkeypatch.setattr(tc.redaction, "redact_text",
                        lambda _t: (_ for _ in ()).throw(RuntimeError("boom")))
    out = tc.redact_for_publication("some secret text")
    assert "some secret text" not in out
    assert "WITHHELD" in out


def test_redaction_passes_through_empty_and_non_str():
    assert tc.redact_for_publication("") == ""
    assert tc.redact_for_publication(None) is None


# ── bundle assembly ────────────────────────────────────────────────────────

def _events(session_id, base_ts="2026-08-22T00:0"):
    return [
        {"ts": base_ts + "0:00+00:00", "event_type": "message", "model": "claude-opus-5",
         "token_count": 10, "cost_usd": 0.5,
         "data": {"role": "user", "content": "do the thing"}},
        {"ts": base_ts + "1:00+00:00", "event_type": "tool_call", "model": "claude-opus-5",
         "token_count": 5, "cost_usd": 0.25,
         "data": {"role": "assistant", "content": "running", "tool_name": "Bash"}},
        {"ts": base_ts + "2:00+00:00", "event_type": "message", "model": "claude-opus-5",
         "token_count": 7, "cost_usd": 0.25,
         "data": {"role": "assistant", "content": "done"}},
    ]


def _build(commits, session_ids, attr, events, **kw):
    return tc.build_bundle(
        repo="/tmp/x", commit_range="A..B", commits=commits,
        session_ids=session_ids, attribution=attr,
        events_by_session=events,
        sessions_meta={s: {"cost_usd": 1.0} for s in session_ids},
        project="owner/repo", **kw)


def test_bundle_summarises_prompts_tools_and_cost():
    import datetime
    ts = int(datetime.datetime(2026, 8, 22, 1, 0,
                               tzinfo=datetime.timezone.utc).timestamp())
    b = _build([_commit(ts=ts, session="claude_code:s1")], ["claude_code:s1"],
               tc.ATTR_EXACT, {"claude_code:s1": _events("claude_code:s1")}, pr="42")
    assert b["summary"]["prompts"] == 1
    assert b["summary"]["tools"] == 1
    assert b["summary"]["cost_usd"] == 1.0
    assert b["lenses"]["prompts"][0]["text"] == "do the thing"
    assert b["pr"] == "42"
    assert b["project"] == "owner/repo"


def test_events_after_the_last_commit_are_excluded_and_flip_to_shared():
    """AC-TRACE-004.1 -- a session that kept working past this PR reports an
    upper bound, not a figure."""
    import datetime
    # last commit lands BEFORE the final event
    ts = int(datetime.datetime(2026, 8, 22, 0, 1, 30,
                               tzinfo=datetime.timezone.utc).timestamp())
    b = _build([_commit(ts=ts, session="claude_code:s1")], ["claude_code:s1"],
               tc.ATTR_EXACT, {"claude_code:s1": _events("claude_code:s1")})
    assert b["attribution"] == tc.ATTR_SHARED
    assert b["summary"]["cost_is_upper_bound"] is True
    assert b["summary"]["cost_usd"] < 1.0


def test_exact_bundle_is_not_marked_upper_bound():
    import datetime
    ts = int(datetime.datetime(2026, 8, 22, 9, 0,
                               tzinfo=datetime.timezone.utc).timestamp())
    b = _build([_commit(ts=ts, session="claude_code:s1")], ["claude_code:s1"],
               tc.ATTR_EXACT, {"claude_code:s1": _events("claude_code:s1")})
    assert b["attribution"] == tc.ATTR_EXACT
    assert b["summary"]["cost_is_upper_bound"] is False


def test_bundle_redacts_prompt_text():
    """AC-TRACE-002.1 -- the lens content is redacted, not just the raw store."""
    import datetime
    ts = int(datetime.datetime(2026, 8, 22, 9, 0,
                               tzinfo=datetime.timezone.utc).timestamp())
    evs = _events("claude_code:s1")
    evs[0]["data"]["content"] = "use key sk-ant-api03-" + "Z" * 24
    b = _build([_commit(ts=ts, session="claude_code:s1")], ["claude_code:s1"],
               tc.ATTR_EXACT, {"claude_code:s1": evs})
    assert "sk-ant-api03" not in b["lenses"]["prompts"][0]["text"]


def test_unbacked_lenses_are_empty_not_fabricated():
    """PRD §3b -- an honest empty beats a synthesised graph."""
    b = _build([_commit(session="claude_code:s1")], ["claude_code:s1"],
               tc.ATTR_EXACT, {"claude_code:s1": []})
    assert b["lenses"]["agent_graph"] == {"nodes": [], "edges": []}
    assert b["lenses"]["workflows"] == []


def test_data_field_accepts_dict_json_and_repr():
    """The store hands ``data`` back in all three shapes depending on transport."""
    assert tc._as_dict({"a": 1}) == {"a": 1}
    assert tc._as_dict('{"a": 1}') == {"a": 1}
    assert tc._as_dict("{'a': 1}") == {"a": 1}
    assert tc._as_dict("not parseable") == {}
    assert tc._as_dict(None) == {}



# ── self-containment ───────────────────────────────────────────────────────

_RESOURCE_LOAD = re.compile(
    r"""<(?:script|link|img|iframe|source|video|audio|embed|object)\b[^>]*"""
    r"""\b(?:src|href)\s*=\s*["']?(https?://[^"'\s>]+)""",
    re.IGNORECASE,
)


def _external_resource_loads(page: str) -> list:
    """URLs the page would actually FETCH, ignoring URLs that are merely text.

    The earlier version of this guard asserted ``"http://" not in page``, which
    reads like a self-containment check and is not one: it passed only because
    the fixture happened to contain no URLs. A real bundle carries URLs inside
    prompts and tool output all the time (a captured trace of this very repo has
    98 of them), and those are inert escaped text, not network dependencies.
    Asserting on the raw substring would therefore have to be deleted the first
    time someone traced a session that mentioned a link, taking the actual guard
    with it. Match the tag that would do the fetching instead.
    """
    return _RESOURCE_LOAD.findall(page or "")


# ── viewer ─────────────────────────────────────────────────────────────────

def test_viewer_renders_a_self_contained_page():
    from clawmetry import trace_viewer
    import datetime
    ts = int(datetime.datetime(2026, 8, 22, 9, 0,
                               tzinfo=datetime.timezone.utc).timestamp())
    b = _build([_commit(ts=ts, session="claude_code:s1")], ["claude_code:s1"],
               tc.ATTR_EXACT, {"claude_code:s1": _events("claude_code:s1")}, pr="42")
    page = trace_viewer.render_html(b)
    assert page.startswith("<!doctype html>")
    assert "do the thing" in page
    assert "attribution: exact" in page
    assert _external_resource_loads(page) == []


def test_viewer_escapes_prompt_html():
    """Prompt text is untrusted input; it must not become markup."""
    from clawmetry import trace_viewer
    import datetime
    ts = int(datetime.datetime(2026, 8, 22, 9, 0,
                               tzinfo=datetime.timezone.utc).timestamp())
    b = _build([_commit(ts=ts, session="claude_code:s1")], ["claude_code:s1"],
               tc.ATTR_EXACT, {"claude_code:s1": [
                   {"ts": "2026-08-22T00:00:00+00:00", "event_type": "message",
                    "token_count": 0, "cost_usd": 0,
                    "data": {"role": "user", "content": "<img src=x onerror=alert(1)>"}}]})
    assert b["summary"]["prompts"] == 1, "fixture must actually produce a prompt"
    page = trace_viewer.render_html(b)
    assert "<img src=x" not in page
    assert "&lt;img" in page

def test_urls_inside_prompt_text_are_not_resource_loads():
    """A prompt that mentions a link must not count as a network dependency.

    This is the case that made the old `"http://" not in page` assertion
    untenable: real traces are full of URLs in prompts and tool output. They
    must render as inert escaped text, and the page must still fetch nothing.
    """
    from clawmetry import trace_viewer
    import datetime
    ts = int(datetime.datetime(2026, 8, 22, 9, 0,
                               tzinfo=datetime.timezone.utc).timestamp())
    evs = _events("claude_code:s1")
    evs[0]["data"]["content"] = "read https://github.com/openclaw/openclaw and fix it"
    b = _build([_commit(ts=ts, session="claude_code:s1")], ["claude_code:s1"],
               tc.ATTR_EXACT, {"claude_code:s1": evs})
    page = trace_viewer.render_html(b)
    assert "github.com/openclaw/openclaw" in page, "the URL should still be readable"
    assert _external_resource_loads(page) == [], "but nothing may be fetched"


def test_guard_catches_a_real_external_resource():
    """Revert-proof: the guard must fail on the thing it claims to prevent."""
    injected = '<html><head><script src="https://cdn.example.com/x.js"></script></head></html>'
    assert _external_resource_loads(injected) == ["https://cdn.example.com/x.js"]


# ── publish ────────────────────────────────────────────────────────────────

def test_publish_refuses_without_an_account_key(monkeypatch, tmp_path):
    """AC-TRACE-002.2 -- publication is never anonymous.

    The server rejects keyless publishes because otherwise anyone could put a
    fabricated trace at any pull request's URL. The client refuses first so the
    bundle never leaves the machine on a doomed request.
    """
    monkeypatch.setenv("HOME", str(tmp_path))
    b = _build([_commit(session="claude_code:s1")], ["claude_code:s1"],
               tc.ATTR_EXACT, {"claude_code:s1": []}, pr="42")
    res = tc.publish(b, api_key=None)
    assert res["ok"] is False
    assert "connect" in res["error"]


def test_publish_refuses_a_bundle_with_no_target():
    """A bundle with no project or pr has no URL to live at."""
    assert tc.publish({}, api_key="cm_x")["ok"] is False
    assert tc.publish({"project": "o/r"}, api_key="cm_x")["ok"] is False


def test_publish_posts_to_the_pr_trace_endpoint(monkeypatch):
    """Pins the endpoint and the auth header.

    /api/pr-trace/, NOT /api/trace/ -- the latter is the Tracing tab's
    /api/trace/<session_id> and colliding there would shadow a shipped route.
    """
    seen = {}

    class _Resp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b'{"ok":true,"url":"https://trace.clawmetry.com/x"}'

    def _fake_urlopen(req, timeout=None):
        seen["url"] = req.full_url
        seen["auth"] = req.headers.get("Authorization")
        seen["body"] = req.data
        return _Resp()

    import urllib.request
    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)
    b = _build([_commit(session="claude_code:s1")], ["claude_code:s1"],
               tc.ATTR_EXACT, {"claude_code:s1": []}, pr="42")
    res = tc.publish(b, app_url="https://app.example.com", api_key="cm_test")
    assert res["ok"] is True
    assert seen["url"] == "https://app.example.com/api/pr-trace/publish"
    assert seen["auth"] == "Bearer cm_test"
    assert b"owner/repo" in seen["body"]


def test_publish_surfaces_an_http_error_without_raising(monkeypatch):
    """A failed publish must report and leave the bundle on disk, never crash."""
    import urllib.error, urllib.request, io

    def _boom(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {},
                                     io.BytesIO(b'{"error":"no key"}'))

    monkeypatch.setattr(urllib.request, "urlopen", _boom)
    b = _build([_commit(session="claude_code:s1")], ["claude_code:s1"],
               tc.ATTR_EXACT, {"claude_code:s1": []}, pr="42")
    res = tc.publish(b, app_url="https://app.example.com", api_key="cm_test")
    assert res["ok"] is False and "401" in res["error"]


# ── vendor identifiers ─────────────────────────────────────────────────────

@pytest.mark.parametrize("raw,gone", [
    ("STRIPE_PRICE_MONTHLY=price_1TcBFeEj3JIGZB1MtqWYDF59", "price_1TcBFe"),
    ("sk_live_" + "A" * 24, "sk_live_"),
    ("pk_test_" + "B" * 24, "pk_test_"),
    ("cus_" + "C" * 16, "cus_"),
    ("sub_" + "D" * 16, "sub_"),
    ("acct_" + "E" * 20, "acct_"),
    ("prod_" + "F" * 16, "prod_"),
])
def test_provider_identifiers_are_removed_before_publication(raw, gone):
    """Found on the first real publish attempt.

    A trace of a session that had merely READ deploy.yml carried eight live
    Stripe price ids. Secret redaction had nothing to say about them because
    they are not credentials, and an agent session sees everything the
    developer's terminal saw.
    """
    assert gone not in tc.redact_for_publication(raw)


def test_redaction_does_not_guess_at_commercial_sensitivity():
    """Deliberate boundary.

    Prices, roadmaps and strategy are not pattern-matchable, and a regex that
    tried would create false confidence in exactly the place a human must
    look. That judgement belongs to the review gate, which is why capture
    prints what redaction does and does not cover.
    """
    text = "we should charge $19 per seat and give it free to OSS maintainers"
    assert tc.redact_for_publication(text) == text


# ── inference: no revision ranges in the interface ─────────────────────────

def _repo_with_commits(tmp_path):
    import subprocess
    r = str(tmp_path)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=r, check=True)
    subprocess.run(["git", "config", "user.email", "a@b.c"], cwd=r, check=True)
    subprocess.run(["git", "config", "user.name", "T"], cwd=r, check=True)
    (tmp_path / "a.txt").write_text("1")
    subprocess.run(["git", "add", "-A"], cwd=r, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "base"], cwd=r, check=True)
    subprocess.run(["git", "checkout", "-q", "-b", "feature"], cwd=r, check=True)
    (tmp_path / "a.txt").write_text("2")
    subprocess.run(["git", "commit", "-q", "-am", "work"], cwd=r, check=True)
    return r


def test_range_is_inferred_from_the_merge_base(tmp_path):
    """CLAUDE.md: users should never need to configure anything manually.

    A revision range is the most manual thing an interface can ask for, and
    the first person to run this hit exactly that: they were on a branch where
    `origin/main..HEAD` meant something they did not intend.
    """
    repo = _repo_with_commits(tmp_path)
    rng = tc.infer_range(repo)
    assert rng and rng.endswith("..HEAD")
    commits = tc.read_commits(repo, rng)
    assert [c["subject"] for c in commits] == ["work"], "only this branch's work"


def test_inferred_range_uses_merge_base_not_branch_tip(tmp_path):
    """A branch behind the default must not sweep in what landed meanwhile."""
    import subprocess
    repo = _repo_with_commits(tmp_path)
    subprocess.run(["git", "checkout", "-q", "main"], cwd=repo, check=True)
    (tmp_path / "b.txt").write_text("x")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "landed on main"], cwd=repo, check=True)
    subprocess.run(["git", "checkout", "-q", "feature"], cwd=repo, check=True)
    commits = tc.read_commits(repo, tc.infer_range(repo))
    assert [c["subject"] for c in commits] == ["work"]


def test_no_range_when_the_branch_adds_nothing(tmp_path):
    import subprocess
    repo = _repo_with_commits(tmp_path)
    subprocess.run(["git", "checkout", "-q", "main"], cwd=repo, check=True)
    assert tc.infer_range(repo) is None


def test_default_branch_falls_back_without_a_remote(tmp_path):
    assert tc.default_branch(_repo_with_commits(tmp_path)) in ("main", "master")


def test_pr_inference_never_raises_without_a_remote(tmp_path):
    assert tc.infer_pr(_repo_with_commits(tmp_path)) is None


def test_resolve_sessions_partial_known_trailers_are_shared_and_numeric_epochs_overlap():
    import datetime

    commits = [
        _commit(sha="a1", session="claude_code:s1"),
        _commit(sha="b2", session="claude_code:gone"),
    ]
    ids, attr = tc.resolve_sessions(commits, [_session("claude_code:s1")])
    assert ids == ["claude_code:s1"]
    assert attr == tc.ATTR_SHARED

    commit_ts = int(datetime.datetime(
        2026, 8, 22, 23, 0, tzinfo=datetime.timezone.utc
    ).timestamp())
    updated_ms = int(datetime.datetime(
        2026, 8, 23, 0, 0, tzinfo=datetime.timezone.utc
    ).timestamp() * 1000)
    sessions = [
        "not-a-dict",
        {"started_at": "2026-08-22T00:00:00z", "updated_at": updated_ms},
        {"session_id": "claude_code:s2", "started_at": "2026-08-22T00:00:00z",
         "updated_at": updated_ms},
        {"session_id": "claude_code:s2", "started_at": "2026-08-22T00:00:00z",
         "updated_at": updated_ms},
    ]
    ids2, attr2 = tc.resolve_sessions([_commit(ts=commit_ts, coauth=True)], sessions)
    assert ids2 == ["claude_code:s2"]
    assert attr2 == tc.ATTR_HEURISTIC


def test_build_bundle_guards_nonfinite_bool_metrics_and_numeric_event_cutoff():
    import datetime

    commit_ts = int(datetime.datetime(
        2026, 8, 22, 1, 0, tzinfo=datetime.timezone.utc
    ).timestamp())
    after_ms = (commit_ts + 300) * 1000
    evs = [
        {"ts": commit_ts - 120, "event_type": "message", "model": "claude-opus-5",
         "token_count": 10, "cost_usd": 0.5,
         "data": {"role": "user", "content": "first"}},
        {"ts": commit_ts - 60, "event_type": "message", "model": "claude-opus-5",
         "token_count": float("nan"), "cost_usd": float("inf"),
         "data": {"role": "assistant", "content": "nan row"}},
        {"ts": commit_ts - 30, "event_type": "message", "model": "claude-opus-5",
         "token_count": True, "cost_usd": True,
         "data": {"role": "assistant", "content": "bool row"}},
        {"ts": commit_ts - 10, "event_type": "message", "model": "claude-opus-5",
         "token_count": "not-a-number", "cost_usd": 0.25,
         "data": {"role": "assistant", "content": "bad token good cost"}},
        {"ts": after_ms, "event_type": "message", "model": "claude-opus-5",
         "token_count": 99, "cost_usd": 9.9,
         "data": {"role": "assistant", "content": "after commit"}},
    ]
    b = _build([_commit(ts=commit_ts, session="claude_code:s1")], ["claude_code:s1"],
               tc.ATTR_EXACT, {"claude_code:s1": evs})
    assert b["attribution"] == tc.ATTR_SHARED
    assert b["summary"]["cost_is_upper_bound"] is True
    assert b["summary"]["tokens"] == 10
    assert b["summary"]["cost_usd"] == 0.75
    assert b["summary"]["turns"] == 4


def test_build_bundle_redacts_structured_content_blocks():
    import datetime
    from clawmetry import trace_viewer

    ts = int(datetime.datetime(2026, 8, 22, 9, 0,
                               tzinfo=datetime.timezone.utc).timestamp())
    secret = "sk-ant-api03-" + "Q" * 24
    price_id = "price_1TcBFeEj3JIGZB1MtqWYDF59"
    evs = [
        {"ts": "2026-08-22T00:00:00+00:00", "event_type": "message",
         "token_count": 5, "cost_usd": 0.1,
         "data": {"role": "user", "content": [
             {"type": "text", "text": f"use {secret} ping dev@example.com {price_id}"},
         ]}},
        {"ts": "2026-08-22T00:01:00+00:00", "event_type": "message",
         "token_count": 5, "cost_usd": 0.1,
         "data": {"role": "assistant", "content": {"text": "read /Users/alice/secret.txt"}}},
    ]
    b = _build([_commit(ts=ts, session="claude_code:s1")], ["claude_code:s1"],
               tc.ATTR_EXACT, {"claude_code:s1": evs})
    prompt_text = b["lenses"]["prompts"][0]["text"]
    turn_text = b["lenses"]["trace"][1]["text"]
    assert isinstance(prompt_text, str)
    assert isinstance(turn_text, str)
    assert secret not in prompt_text
    assert "dev@example.com" not in prompt_text
    assert price_id not in prompt_text
    assert "/Users/alice" not in turn_text
    page = trace_viewer.render_html(b)
    assert secret not in page
    assert "/Users/alice" not in page


def test_read_commits_rejects_flag_range_and_infer_pr_quotes_special_branch(tmp_path, monkeypatch):
    import subprocess
    import urllib.request

    repo = _repo_with_commits(tmp_path)
    assert tc.read_commits(repo, "-n1") == []
    assert tc.read_commits(repo, chr(45) * 2 + "all") == []

    subprocess.run(["git", "remote", "add", "origin", "https://github.com/octo/demo.git"],
                   cwd=repo, check=True)
    subprocess.run(["git", "checkout", "-q", "-b", "fix/a#1+b"], cwd=repo, check=True)

    seen_urls = []

    class _Resp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b'[{"number": 77}]'

    def _fake_urlopen(req, timeout=None):
        seen_urls.append(req.full_url)
        return _Resp()

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)
    assert tc.infer_pr(repo) == "77"
    assert len(seen_urls) == 1
    assert "head=octo%3Afix%2Fa%231%2Bb&state=open&per_page=1" in seen_urls[0]


def test_publish_strips_app_url_sanitizes_nonfinite_json_and_guards_non_dict_reply(monkeypatch):
    import json
    import urllib.request

    seen = {}

    class _Resp:
        def __init__(self, payload):
            self._payload = payload
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return self._payload

    def _fake_urlopen_ok(req, timeout=None):
        seen["url"] = req.full_url
        seen["body"] = req.data
        return _Resp(b'{"ok": true, "url": "https://trace.clawmetry.com/ok"}')

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen_ok)
    bundle = {
        "project": "owner/repo",
        "pr": "42",
        "summary": {"cost_usd": float("nan"), "tokens": float("inf")},
    }
    res = tc.publish(bundle, app_url="  https://app.example.com/  ", api_key="cm_test")
    assert res["ok"] is True
    assert seen["url"] == "https://app.example.com/api/pr-trace/publish"
    parsed_body = json.loads(
        seen["body"].decode("utf-8"),
        parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)),
    )
    assert parsed_body["summary"]["cost_usd"] is None
    assert parsed_body["summary"]["tokens"] is None

    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _Resp(b"[]"))
    res2 = tc.publish(bundle, app_url="https://app.example.com", api_key="cm_test")
    assert isinstance(res2, dict) and res2["ok"] is False


def test_trace_viewer_guards_nonfinite_bool_stats_non_string_text_and_strict_json():
    import json
    from clawmetry import trace_viewer

    assert trace_viewer._fmt_money(True) == "$0.00"
    assert trace_viewer._fmt_money(float("nan")) == "$0.00"
    assert trace_viewer._fmt_money(float("inf")) == "$0.00"
    assert trace_viewer._fmt_int(True) == "0"
    assert trace_viewer._fmt_int(float("inf")) == "0"
    assert trace_viewer._models_line({
        "z-model": 2, "a-model": 2, "bad-bool": True, "bad-nan": float("nan"),
    }) == "a-model (50%) · z-model (50%)"

    bundle = {
        "project": "owner/repo",
        "pr": "42",
        "attribution": "exact",
        "commits": [{}],
        "summary": {
            "cost_usd": float("nan"),
            "tokens": float("inf"),
            "prompts": True,
            "turns": 1,
            "tools": 0,
            "models": {"z-model": 1, "a-model": 1},
        },
        "lenses": {
            "prompts": ["bad-prompt", {"ts": "t0", "text": "hello"}],
            "trace": ["bad-turn", {"ts": "t0", "type": "message", "text": {"k": "v"}}],
        },
    }
    page = trace_viewer.render_html(bundle)
    assert "$nan" not in page.lower()
    assert "$inf" not in page.lower()
    assert "a-model (50%) · z-model (50%)" in page
    assert "hello" in page

    raw_json = trace_viewer.render_json(bundle)
    decoded = json.loads(
        raw_json,
        parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)),
    )
    assert decoded["summary"]["cost_usd"] is None
    assert decoded["summary"]["tokens"] is None
