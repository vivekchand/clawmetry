"""Build a PR trace bundle from local session data (PRD-pr-trace.md §4b).

This module owns the half of PR Trace that must run **on the machine the agent
ran on**, because that is the only place the data exists (§4j): resolve a commit
range to the sessions that produced it, pull those sessions out of the local
store, redact them for publication, and emit a self-contained bundle.

Everything server-side -- the ``trace.clawmetry.com`` resolver, the hosted
viewer, the directory and the GitHub App -- lives in **clawmetry-cloud**. This
module's output is the contract between the two: a JSON bundle the cloud stores
and renders, and which ``render_html`` can also render locally with no server
at all.

Attribution honesty (§2b, §3c) is not optional here. Every bundle carries an
``attribution`` field:

``exact``      every commit in the range named its session via the
               ``Clawmetry-Session`` trailer.
``shared``     resolved exactly, but the session also produced work outside
               this commit range, so the cost is an upper bound.
``heuristic``  no trailer; sessions were guessed from ``Co-Authored-By`` plus
               time overlap. Measured at 5-8 candidate sessions per PR on a
               real repo -- never render this as a headline number.
"""

from __future__ import annotations

import ast
import json
import logging
import math
import os
import re
import subprocess

from clawmetry import redaction, trace_stamp

logger = logging.getLogger("clawmetry.trace_capture")

BUNDLE_VERSION = 1

ATTR_EXACT = "exact"
ATTR_SHARED = "shared"
ATTR_HEURISTIC = "heuristic"

#: Sessions whose activity overlaps a commit by more than this are considered
#: candidates in the heuristic tier. Deliberately generous: the tier is a
#: coverage signal, not an attribution mechanism.
HEURISTIC_WINDOW_S = 7200

_COAUTH = re.compile(r"^Co-Authored-By:\s*Claude", re.MULTILINE | re.IGNORECASE)


# ── git ────────────────────────────────────────────────────────────────────

def _git(repo: str, *args: str) -> str:
    try:
        out = subprocess.run(
            ["git", *args], cwd=repo, capture_output=True, text=True,
            timeout=30, check=False
        )
        return out.stdout or ""
    except Exception as exc:
        logger.warning("git %s failed: %s", " ".join(args), exc)
        return ""


def read_commits(repo: str, commit_range: str) -> list[dict]:
    """Return commits in ``commit_range`` with their session trailers."""
    if not isinstance(commit_range, str):
        return []
    commit_range = commit_range.strip()
    if not commit_range or commit_range.startswith("-"):
        return []
    raw = _git(repo, "log", commit_range, "--pretty=format:%H%x1f%ct%x1f%an%x1f%s%x1f%b%x1e")
    commits = []
    for rec in raw.split("\x1e"):
        rec = rec.strip("\n")
        if not rec:
            continue
        parts = (rec.split("\x1f") + ["", "", "", ""])[:5]
        sha, ct, author, subject, body = parts
        commits.append({
            "sha": sha,
            "short_sha": sha[:9],
            "ts": int(ct) if ct.isdigit() else 0,
            "author": author,
            "subject": subject,
            "session_id": trace_stamp.existing_trailer(body),
            "ai_coauthored": bool(_COAUTH.search(body)),
        })
    return list(reversed(commits))  # oldest first


def project_from_remote(repo: str) -> str | None:
    """``owner/repo`` from the git remote, for the trace URL (§4c)."""
    configured = _git(repo, "config", "--get", "clawmetry.project").strip()
    if configured:
        return configured
    url = _git(repo, "remote", "get-url", "origin").strip()
    m = re.search(r"[:/]([^/:]+)/([^/]+?)(?:\.git)?$", url)
    return f"{m.group(1)}/{m.group(2)}" if m else None


# ── session resolution ─────────────────────────────────────────────────────

def resolve_sessions(commits: list[dict], all_sessions: list[dict]) -> tuple[list[str], str]:
    """Resolve commits to session ids. Returns ``(session_ids, attribution)``."""
    valid_commits = [c for c in (commits or []) if isinstance(c, dict)]
    valid_sessions = [s for s in (all_sessions or []) if isinstance(s, dict)]
    known = {s.get("session_id") for s in valid_sessions if s.get("session_id")}

    stamped = [c["session_id"] for c in valid_commits if c.get("session_id")]
    resolved = [sid for sid in dict.fromkeys(stamped) if sid in known]
    all_resolved = (
        bool(valid_commits)
        and len(stamped) == len(valid_commits)
        and all(sid in known for sid in stamped)
    )
    if resolved and all_resolved:
        return resolved, ATTR_EXACT
    if resolved:
        # Some commits stamped or resolved, others not; still exact for
        # what we have, but the range is not fully accounted for.
        return resolved, ATTR_SHARED

    # Heuristic tier: AI-coauthored commits + session activity overlap.
    if not any(c.get("ai_coauthored") for c in valid_commits):
        return [], ATTR_HEURISTIC
    commit_ts = [t for t in (_epoch(c.get("ts")) for c in valid_commits) if t is not None]
    lo = min(commit_ts, default=0)
    hi = max(commit_ts, default=0)
    cands: list[str] = []
    seen: set[str] = set()
    for s in valid_sessions:
        sid = s.get("session_id")
        if not sid or sid in seen:
            continue
        start, end = _epoch(s.get("started_at")), _epoch(s.get("updated_at"))
        if start is None and end is None:
            continue
        if start is None:
            start = end
        if end is None or end < start:
            end = start
        if start - HEURISTIC_WINDOW_S <= hi and end + HEURISTIC_WINDOW_S >= lo:
            seen.add(sid)
            cands.append(sid)
    return cands, ATTR_HEURISTIC


def _epoch(value) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    from datetime import datetime, timezone
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        ts = dt.timestamp()
        return ts if math.isfinite(ts) else None
    if isinstance(value, (int, float)):
        num = float(value)
        if not math.isfinite(num) or num <= 0:
            return None
        return num / 1000.0 if num >= 1e12 else num
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    try:
        iso = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        ts = dt.timestamp()
        return ts if math.isfinite(ts) else None
    except Exception:
        pass
    try:
        num = float(raw)
        if not math.isfinite(num) or num <= 0:
            return None
        return num / 1000.0 if num >= 1e12 else num
    except Exception:
        return None


def _nonneg_float(value) -> float:
    if value is None or isinstance(value, bool):
        return 0.0
    try:
        num = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(num) or num < 0:
        return 0.0
    return num


def _sanitize_json(value):
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {k: _sanitize_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize_json(v) for v in value]
    return value


def _content_text(value, _depth: int = 0) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if _depth > 8:
        return str(value)
    if isinstance(value, list):
        parts: list[str] = []
        for item in value:
            part = _content_text(item, _depth + 1)
            if part:
                parts.append(part)
        return "\n".join(parts)
    if isinstance(value, dict):
        for key in ("text", "content"):
            inner = value.get(key)
            if isinstance(inner, (str, list, dict)):
                text = _content_text(inner, _depth + 1)
                if text:
                    return text
        try:
            return json.dumps(_sanitize_json(value), default=str, allow_nan=False)
        except Exception:
            return str(value)
    return str(value)


def _as_dict(value) -> dict:
    """Event ``data`` arrives as a dict, a JSON string, or a repr string."""
    if isinstance(value, dict):
        return value
    if not isinstance(value, str):
        return {}
    for parse in (json.loads, ast.literal_eval):
        try:
            out = parse(value)
            if isinstance(out, dict):
                return out
        except Exception:
            continue
    return {}


# ── publish-time redaction (§4f) ───────────────────────────────────────────

#: Publication is a wider exposure than local storage, so this pass is stricter
#: than ``redaction.redact_event``: it also removes things that are merely
#: private rather than secret. Ingest redaction still runs first.
_HOME = re.compile(r"/(?:home|Users)/[^/\s\"']+")
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]{2,}\b")
_IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")

#: Identifiers that are not secrets but should not be handed out. Found on the
#: first real publish attempt: a trace of a session that had merely READ
#: deploy.yml carried eight live Stripe price ids, because an agent session
#: sees everything the developer's terminal saw. Secret redaction had nothing
#: to say about them -- they are not credentials -- and that is the gap this
#: closes. The rule is narrow on purpose: provider-issued identifiers with a
#: recognisable shape, not an attempt to guess at commercial sensitivity,
#: which is what the human review gate is for.
_VENDOR_IDS = (
    re.compile(r"\bprice_1[A-Za-z0-9]{16,}"),          # Stripe price
    re.compile(r"\b(?:sk|pk|rk)_(?:live|test)_[A-Za-z0-9]{16,}"),  # Stripe key
    re.compile(r"\bcus_[A-Za-z0-9]{14,}"),             # Stripe customer
    re.compile(r"\bsub_[A-Za-z0-9]{14,}"),             # Stripe subscription
    re.compile(r"\bacct_[A-Za-z0-9]{16,}"),            # Stripe account
    re.compile(r"\bprod_[A-Za-z0-9]{14,}"),            # Stripe product
)


def redact_for_publication(text: str) -> str:
    """Scrub secrets (via :mod:`clawmetry.redaction`) then private detail."""
    if not isinstance(text, str) or not text:
        return text
    try:
        out = redaction.redact_text(text)
        for pat in _VENDOR_IDS:
            out = pat.sub("[vendor-id]", out)
        out = _HOME.sub("~", out)
        out = _EMAIL.sub("[email]", out)
        out = _IPV4.sub("[ip]", out)
        return out
    except Exception as exc:
        logger.warning("publication redaction failed: %s", exc)
        # Fail CLOSED: publication is the one path where dropping the content
        # is safer than shipping it unredacted.
        return "[REDACTION FAILED - CONTENT WITHHELD]"


# ── bundle ─────────────────────────────────────────────────────────────────

def build_bundle(
    *,
    repo: str,
    commit_range: str,
    commits: list[dict],
    session_ids: list[str],
    attribution: str,
    events_by_session: dict[str, list[dict]],
    sessions_meta: dict[str, dict],
    pr: str | None = None,
    project: str | None = None,
) -> dict:
    """Assemble the publishable bundle. Pure -- no I/O, so it is easy to test."""
    valid_commits = [c for c in (commits or []) if isinstance(c, dict)]
    last_commit_ts = max(
        (t for t in (_epoch(c.get("ts")) for c in valid_commits) if t is not None),
        default=0,
    )

    prompts: list[dict] = []
    turns: list[dict] = []
    tokens = cost = 0.0
    tools = 0
    models: dict[str, int] = {}
    spans_outside = False
    events_map = events_by_session if isinstance(events_by_session, dict) else {}
    meta_map = sessions_meta if isinstance(sessions_meta, dict) else {}

    for sid in session_ids:
        for ev in events_map.get(sid) or []:
            if not isinstance(ev, dict):
                continue
            ts = _epoch(ev.get("ts")) or 0
            if last_commit_ts and ts > last_commit_ts:
                spans_outside = True
                continue  # work that happened after this PR's last commit
            data = _as_dict(ev.get("data"))
            etype = ev.get("event_type") or ""
            ev_tokens = _nonneg_float(ev.get("token_count"))
            ev_cost = _nonneg_float(ev.get("cost_usd"))
            tokens += ev_tokens
            cost += ev_cost
            model = ev.get("model")
            if isinstance(model, str) and model:
                models[model] = models.get(model, 0) + 1
            if etype == "tool_call":
                tools += 1
            clean_text = redact_for_publication(_content_text(data.get("content")))
            if etype == "message" and data.get("role") == "user":
                prompts.append({
                    "ts": ev.get("ts"),
                    "session_id": sid,
                    "text": clean_text,
                })
            turns.append({
                "ts": ev.get("ts"),
                "type": etype,
                "role": data.get("role"),
                "tool": data.get("tool_name"),
                "model": model if isinstance(model, str) else None,
                "tokens": int(ev_tokens) if ev_tokens.is_integer() else ev_tokens,
                "cost_usd": ev_cost,
                "text": clean_text,
            })

    # §3c: a session that also produced work outside this range makes the cost
    # an upper bound, not a figure. Say so rather than quietly summing.
    if attribution == ATTR_EXACT and spans_outside:
        attribution = ATTR_SHARED

    return {
        "bundle_version": BUNDLE_VERSION,
        "project": project or project_from_remote(repo),
        "pr": pr,
        "commit_range": commit_range,
        "commits": [
            {k: c.get(k) for k in ("short_sha", "subject", "author", "ts", "session_id")}
            for c in valid_commits
        ],
        "sessions": [
            {
                "session_id": sid,
                "cost_usd": (meta_map.get(sid) if isinstance(meta_map.get(sid), dict) else {}).get("cost_usd"),
                "started_at": (meta_map.get(sid) if isinstance(meta_map.get(sid), dict) else {}).get("started_at"),
            }
            for sid in session_ids
        ],
        "attribution": attribution,
        "summary": {
            "prompts": len(prompts),
            "turns": len(turns),
            "tools": tools,
            "tokens": int(tokens),
            "cost_usd": round(cost, 4),
            "models": models,
            "cost_is_upper_bound": attribution != ATTR_EXACT,
        },
        # Lenses. `trace`/`agent_graph`/`workflows` stay empty until
        # iter_replay_events lands in the adapters (PRD §3b) -- an honest
        # empty beats a fabricated one.
        "lenses": {
            "prompts": prompts,
            "trace": turns,
            "agent_graph": {"nodes": [], "edges": []},
            "workflows": [],
        },
    }


# ── publish (PRD §4b step 4) ───────────────────────────────────────────────

def publish(bundle: dict, *, app_url: str | None = None,
            api_key: str | None = None, timeout: int = 60) -> dict:
    """Upload a bundle and return ``{"ok", "url"}`` or ``{"ok": False, "error"}``.

    Publishing is deliberately a SEPARATE step from capture. Capture writes to
    disk and stops; a human looks at the review page and decides. Publication
    is a write in the CLAUDE.md sense (user-initiated, scoped, reversible,
    attributed), and the thing being written is a public web page containing
    the contents of somebody's terminal.

    Requires an account key: the server rejects anonymous publishes because
    otherwise anyone could put a fabricated trace at any pull request's URL.
    """
    import json as _json
    import urllib.error
    import urllib.request

    if not isinstance(bundle, dict) or not bundle.get("project") or not bundle.get("pr"):
        return {"ok": False, "error": "bundle needs a project and a pr to publish"}

    if api_key is None:
        try:
            with open(os.path.expanduser("~/.clawmetry/config.json")) as fh:
                cfg = _json.load(fh)
                api_key = cfg.get("api_key") if isinstance(cfg, dict) else None
        except Exception:
            api_key = None
    if not isinstance(api_key, str) or not api_key.strip():
        return {"ok": False,
                "error": "no account key found; run `clawmetry connect` first"}
    api_key = api_key.strip()

    if app_url is None:
        try:
            from clawmetry.endpoints import app_url as _au
            app_url = _au()
        except Exception:
            app_url = "https://app.clawmetry.com"

    body = _json.dumps(_sanitize_json(bundle), default=str, allow_nan=False).encode("utf-8")
    base_url = app_url.strip() if isinstance(app_url, str) else ""
    url = (base_url.rstrip("/") + "/api/pr-trace/publish") if base_url else ""
    # `app_url` is operator configuration: the caller may pass one, and
    # otherwise it is endpoints.app_url() (CLAWMETRY_APP_BASE >
    # CLAWMETRY_ENDPOINT > CLAWMETRY_INGEST_URL > the "endpoint" key in
    # ~/.clawmetry/config.json > the managed-cloud literal). So the SCHEME is
    # configuration, and urlopen speaks more than HTTP.
    #
    # This is the strongest of the three sites in this pass, because nothing
    # below checks a status before trusting the reply. urlopen serves a
    # file:// URL even when the Request carries a data= body -- the body is
    # discarded and the named path is read instead -- and the next line hands
    # `json.loads` of those bytes straight back to the caller as the publish
    # RESULT. So a configured file:// base does not fail the publish, it
    # answers it: a local file decides whether the trace was published and
    # what URL to show for it. (The body is not uploaded anywhere by either
    # non-HTTP scheme; urllib's FTP handler ignores data= too and always
    # RETRs. The ftp:// cost is the outbound connection, not an exfiltration
    # of the bundle.) Screened before the request is built. See
    # clawmetry/url_guard.py.
    from clawmetry import url_guard as _url_guard
    if not _url_guard.is_http_url(url):
        return {"ok": False,
                "error": "configured app url scheme must be http/https"}
    req = urllib.request.Request(
        url,
        data=body, method="POST",
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + api_key},
    )
    try:
        with urllib.request.urlopen(  # nosec B310 - url_guard.is_http_url
            req, timeout=timeout
        ) as resp:
            parsed = _json.loads(resp.read().decode("utf-8", "replace"))
            if not isinstance(parsed, dict):
                return {"ok": False, "error": "publish endpoint returned non-object JSON"}
            return parsed
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")[:300]
        except Exception:
            pass
        return {"ok": False, "error": f"HTTP {exc.code}", "detail": detail}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:200]}


# ── inference: nobody should type a revision range ─────────────────────────

def default_branch(repo: str) -> str:
    """The branch a pull request would target. Asks the remote, not a guess."""
    head = _git(repo, "symbolic-ref", "refs/remotes/origin/HEAD").strip()
    if head:
        return head.rsplit("/", 1)[-1]
    for cand in ("main", "master"):
        if _git(repo, "rev-parse", "--verify", f"origin/{cand}").strip():
            return cand
    return "main"


def infer_range(repo: str) -> str | None:
    """The commits this branch adds, as a pull request would see them.

    Uses the merge base rather than ``origin/main..HEAD`` so a branch that has
    not been rebased does not sweep in everything that landed on the default
    branch meanwhile.
    """
    base = default_branch(repo)
    ref = f"origin/{base}"
    if not _git(repo, "rev-parse", "--verify", ref).strip():
        ref = base
    mb = _git(repo, "merge-base", ref, "HEAD").strip()
    if not mb:
        return None
    if _git(repo, "rev-parse", "HEAD").strip() == mb:
        return None  # nothing on this branch yet
    return f"{mb}..HEAD"


def infer_pr(repo: str, timeout: int = 15) -> str | None:
    """The open pull request for this branch, if there is one.

    Asks the forge's public API for the branch's PR. Unauthenticated, because
    this must work before anyone has connected anything; a private repo simply
    returns nothing and the caller falls back to asking.
    """
    import json as _json
    import urllib.parse
    import urllib.request

    branch = _git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip()
    project = project_from_remote(repo)
    if not branch or branch == "HEAD" or not project or "/" not in project:
        return None
    owner, repo_name = project.split("/", 1)
    if not owner or not repo_name:
        return None
    repo_path = (
        f"{urllib.parse.quote(owner, safe='')}/"
        f"{urllib.parse.quote(repo_name, safe='')}"
    )
    head_q = urllib.parse.quote(f"{owner}:{branch}", safe="")
    url = (f"https://api.github.com/repos/{repo_path}/pulls"
           f"?head={head_q}&state=open&per_page=1")
    try:
        req = urllib.request.Request(url, headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "clawmetry-trace",
        })
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # nosec B310 - https literal
            rows = _json.loads(resp.read().decode("utf-8", "replace"))
        if isinstance(rows, list) and rows and isinstance(rows[0], dict):
            return str(rows[0].get("number") or "") or None
    except Exception as exc:
        logger.debug("PR lookup failed: %s", exc)
    return None
