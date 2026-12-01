"""Weekly Insights Digest — LLM-over-DuckDB summary of the last 7 days.

First piece of the "AI wiki over your agent data" moat: 10 hand-authored
SELECT templates run on the local DuckDB store, results are fed to Claude
Sonnet for synthesis, output dispatched via channel adapters (Pro) or
rendered at ``/insights`` (OSS).

Safety: SQL templates are STATIC and pass ``dives_sql_safety.validate_sql``
at import. The LLM never generates SQL — only summarises rows. This sidesteps
the AI-SQL prompt-injection class (Vanna.AI CVE-2024-5565 et al).

Hallucination guardrail: every narrative is paired with the raw rows it
summarised — auditable in the UI; rows are source of truth.

Cost: ~$0.05–$0.60/user/week (synthesis only; templates are free).

Gate: ``CLAWMETRY_INSIGHTS=1`` for v1 soak. Per-Pro flip-on follows
``project_alerts_pro_feature.md`` after 1-week soak.

Config: ``~/.openclaw/.clawmetry/insights_config.json``.
"""
from __future__ import annotations

import datetime
import json
import logging
import os
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from clawmetry.endpoints import ingest_url as _resolve_ingest_url
from clawmetry.url_guard import is_http_url

log = logging.getLogger("clawmetry.insights")

# ── Config / paths ─────────────────────────────────────────────────────────

_WORKSPACE = os.environ.get("OPENCLAW_HOME") or os.path.expanduser("~/.openclaw")
CONFIG_PATH = Path(_WORKSPACE) / ".clawmetry" / "insights_config.json"

SYNTHESIS_MODEL = "claude-3-5-sonnet-20241022"
ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"
SYNTHESIS_TIMEOUT_SECS = 30
SQL_TIMEOUT_SECS = 5


# ── Data shapes ────────────────────────────────────────────────────────────


@dataclass
class InsightResult:
    """One canned-prompt's contribution to the digest.

    ``rows`` is the raw DuckDB result — the hallucination guardrail. The UI
    renders ``narrative`` over ``rows`` so the operator can spot-check.
    """
    key: str
    title: str
    narrative: str
    rows: list[dict]
    error: str | None = None


@dataclass
class WeeklyDigest:
    generated_at: str
    week_start: str
    week_end: str
    insights: list[InsightResult] = field(default_factory=list)
    summary: str = ""
    cost_usd: float = 0.0
    tokens_used: int = 0
    #: Whether an LLM was called at all. A digest written without one costs
    #: nothing, and that zero is a fact rather than a missing number.
    synthesized: bool = True

    def to_dict(self) -> dict:
        from clawmetry import provenance
        out = {
            "generated_at": self.generated_at,
            "week_start": self.week_start,
            "week_end": self.week_end,
            "summary": self.summary,
            "cost_usd": round(self.cost_usd, 4),
            "tokens_used": self.tokens_used,
            "insights": [asdict(i) for i in self.insights],
        }
        # What the digest cost to write. A digest nobody paid for really did
        # cost $0.00, and that zero is a measurement; the badge should say so
        # rather than hide a true zero behind "not available". The estimate is
        # the OTHER case, and it names the two assumptions inside it.
        if self.tokens_used > 0:
            entry = provenance.estimated(
                "the tokens the synthesis reported, split evenly between "
                "input and output and priced at Sonnet's published rate. The "
                "split is an assumption and the model may not have been the "
                "one priced",
                "clawmetry.providers_pricing (Sonnet rate card)",
                inputs={"tokens_used": self.tokens_used})
        else:
            entry = provenance.measured(
                ("no model was called to write this digest, so nothing was "
                 "spent on it")
                if not self.synthesized else
                ("no synthesis call reported any token usage, so nothing was "
                 "billed for this digest"),
                "clawmetry.insights.WeeklyDigestGenerator")
        return provenance.stamp(out, {"cost_usd": entry})

    def to_text(self) -> str:
        """Plain-text form for email / Slack / Telegram bodies."""
        lines = [
            f"ClawMetry Weekly Insights — Week of {self.week_start}",
            "",
            self.summary or "(no summary)",
            "",
        ]
        for ins in self.insights:
            lines.append(f"## {ins.title}")
            lines.append(ins.narrative or "(no data)")
            lines.append("")
        lines.append(f"Generated {self.generated_at}.")
        return "\n".join(lines)


# ── Canned insight prompts (10) ────────────────────────────────────────────
# Each: (key, title, sql_template, synthesis_hint). Templates use $name
# DuckDB bind params filled in by ``_bind_params``.

_INSIGHT_TEMPLATES: list[tuple[str, str, str, str]] = [
    (
        "top_cost_drivers",
        "Top cost drivers (tool × model)",
        """
        SELECT model,
               COALESCE(json_extract_string(data, '$.tool_name'), 'unknown') AS tool,
               SUM(cost_usd) AS cost,
               COUNT(*) AS calls
        FROM events
        WHERE ts >= $since AND cost_usd > 0
        GROUP BY model, tool
        ORDER BY cost DESC
        LIMIT 3
        """,
        "Name each driver, dollar cost, call count. Flag if any single driver > 40% of total.",
    ),
    (
        "wow_change",
        "Week-over-week change",
        """
        WITH win AS (
          SELECT
            CASE WHEN ts >= $since THEN 'this' ELSE 'prev' END AS bucket,
            cost_usd, token_count, session_id
          FROM events
          WHERE ts >= $prev_since AND ts <= $now_ts
        )
        SELECT bucket,
               COALESCE(SUM(cost_usd), 0) AS cost,
               COALESCE(SUM(token_count), 0) AS tokens,
               COUNT(DISTINCT session_id) AS sessions,
               COUNT(*) AS events
        FROM win
        GROUP BY bucket
        """,
        "Report this-week totals, % change vs previous week, and cost-per-event change.",
    ),
    (
        "anomalous_sessions",
        "Anomalous sessions",
        """
        SELECT session_id,
               COUNT(*) AS events,
               SUM(CASE WHEN event_type LIKE '%error%' THEN 1 ELSE 0 END) AS errors,
               SUM(cost_usd) AS cost
        FROM events
        WHERE ts >= $since AND session_id IS NOT NULL
        GROUP BY session_id
        HAVING errors > 0 OR events > 500
        ORDER BY errors DESC, events DESC
        LIMIT 5
        """,
        "List sessions with > 0 errors or > 500 events. Truncate session_id to first 6 chars.",
    ),
    (
        "new_tools",
        "New tools used this week",
        """
        WITH this_week AS (
          SELECT DISTINCT json_extract_string(data, '$.tool_name') AS tool
          FROM events
          WHERE ts >= $since
            AND json_extract_string(data, '$.tool_name') IS NOT NULL
        ),
        prior AS (
          SELECT DISTINCT json_extract_string(data, '$.tool_name') AS tool
          FROM events
          WHERE ts < $since AND ts >= $prior_window_start
            AND json_extract_string(data, '$.tool_name') IS NOT NULL
        )
        SELECT t.tool FROM this_week t
        LEFT JOIN prior p ON t.tool = p.tool
        WHERE p.tool IS NULL AND t.tool != ''
        LIMIT 10
        """,
        "List any tool names that are new vs the prior 4-week window. Say 'none' if empty.",
    ),
    (
        "subagent_regressions",
        "Subagent performance regressions",
        """
        SELECT task,
               COUNT(*) AS runs,
               AVG(cost_usd) AS avg_cost,
               AVG(token_count) AS avg_tokens
        FROM subagents
        WHERE spawned_at >= $since
        GROUP BY task
        ORDER BY runs DESC
        LIMIT 5
        """,
        "Highlight any subagent task whose avg_cost is > 2x median across the row set.",
    ),
    (
        "approval_health",
        "Approval queue health",
        """
        SELECT
          COUNT(*) AS total,
          SUM(CASE WHEN decision = 'approved' THEN 1 ELSE 0 END) AS approved,
          SUM(CASE WHEN decision = 'denied' THEN 1 ELSE 0 END) AS denied,
          SUM(CASE WHEN status = 'pending' THEN 1 ELSE 0 END) AS pending
        FROM approvals
        WHERE created_at >= $since_str
        """,
        "Report total, approval ratio, deny rate, pending count. Skip if total=0.",
    ),
    (
        "alert_fires",
        "Alert fire history",
        """
        SELECT name,
               fire_count,
               last_fired_at
        FROM alert_rules
        WHERE last_fired_at >= $since_str OR fire_count > 0
        ORDER BY fire_count DESC
        LIMIT 5
        """,
        "List rules that fired and how many times. If empty, say 'no alerts tripped'.",
    ),
    (
        "model_fallbacks",
        "Model fallback frequency",
        """
        SELECT model,
               COUNT(*) AS uses,
               SUM(cost_usd) AS cost
        FROM events
        WHERE ts >= $since AND model IS NOT NULL
        GROUP BY model
        ORDER BY uses DESC
        LIMIT 6
        """,
        "If Haiku/Sonnet appear alongside Opus, estimate $$ saved by the cheaper fallbacks.",
    ),
    (
        "channel_activity",
        "Channel activity",
        """
        SELECT provider,
               COUNT(*) AS msgs,
               SUM(CASE WHEN direction='inbound' THEN 1 ELSE 0 END) AS inbound
        FROM channel_messages
        WHERE ts >= $since
        GROUP BY provider
        ORDER BY msgs DESC
        LIMIT 8
        """,
        "Rank channels by inbound volume; call out any new provider not seen before.",
    ),
    # ── Improve loop: outcome + eval-score aware templates ──────────────────
    # The digest used to read cost and volume only; the outcome classifier
    # and the LLM judge wrote to ``sessions`` and nothing ever read them
    # back. These three close that loop in plain words a newcomer can act on.
    (
        "top_failure_reasons",
        "Why sessions failed this week",
        """
        SELECT CASE WHEN position(':' IN session_id) > 0
                    THEN split_part(session_id, ':', 1)
                    ELSE 'openclaw' END AS runtime,
               outcome,
               COUNT(*) AS sessions,
               ROUND(COALESCE(SUM(cost_usd), 0), 2) AS cost
        FROM sessions
        WHERE last_active_at >= $since
          AND outcome IS NOT NULL
          AND outcome NOT IN ('success', 'ongoing', 'waiting', 'unknown', '')
        GROUP BY runtime, outcome
        ORDER BY sessions DESC, cost DESC
        LIMIT 10
        """,
        "For each runtime, name the failure label and how many sessions it "
        "explains, in plain words (failed = it ended badly, tool_call_stuck = "
        "it got stuck on a step, cognitive_loop = it went in circles, "
        "escalated = it needed a person). Say what to try first.",
    ),
    (
        "intent_unmet",
        "Where the agent missed what you asked",
        """
        SELECT session_id,
               ROUND(eval_score, 1) AS score,
               eval_reason AS why,
               COALESCE(title, '') AS asked
        FROM sessions
        WHERE eval_scored_at >= $since_ms
          AND eval_score IS NOT NULL
          AND eval_score <= 2
          AND eval_reason IS NOT NULL
        ORDER BY eval_score ASC, eval_scored_at DESC
        LIMIT 8
        """,
        "These sessions scored 2 or lower out of 5. Summarise the common "
        "reasons the judge gave, then one concrete fix per reason (a clearer "
        "prompt, a missing tool, a smaller task). Truncate session_id to 8 chars.",
    ),
    (
        "eval_score_trend",
        "Answer quality, week by week",
        """
        SELECT strftime(date_trunc('week', to_timestamp(eval_scored_at / 1000)), '%Y-%m-%d') AS week,
               ROUND(AVG(eval_score), 2) AS mean_score,
               COUNT(*) AS scored_sessions
        FROM sessions
        WHERE eval_scored_at >= $trend_since_ms
          AND eval_score IS NOT NULL
        GROUP BY week
        ORDER BY week ASC
        """,
        "Weekly mean of the 0 to 5 judge score over the last 8 weeks. Say "
        "whether quality is rising, flat, or falling and by how much; note "
        "weeks with very few scored sessions as low-confidence.",
    ),
    (
        "trend_summary",
        "The week in 30 seconds",
        """
        SELECT
          COUNT(*) AS events,
          COUNT(DISTINCT session_id) AS sessions,
          SUM(cost_usd) AS cost,
          SUM(token_count) AS tokens
        FROM events
        WHERE ts >= $since
        """,
        "One short paragraph: total events, sessions, cost, tokens. Punchy.",
    ),
]


# ── SQL safety: validate templates at import time ──────────────────────────


def _validate_templates_once() -> None:
    """Crash-on-import if a template fails ``dives_sql_safety.validate_sql``."""
    try:
        from clawmetry.dives_sql_safety import validate_sql
    except Exception:
        return  # validator unavailable; safety relies on hand-authoring
    for key, _title, sql, _hint in _INSIGHT_TEMPLATES:
        # Strip the $param tokens — sqlglot doesn't recognise our $since/$prev_since
        # placeholder; replace with a literal so the SELECT-only check still runs.
        sanitized = (
            sql.replace("$since", "'2026-01-01T00:00:00Z'")
               .replace("$prev_since", "'2025-12-25T00:00:00Z'")
               .replace("$prior_window_start", "'2025-12-01T00:00:00Z'")
               .replace("$now_ts", "'2026-01-08T00:00:00Z'")
               .replace("$since_str", "'2026-01-01T00:00:00Z'")
               .replace("$trend_since_ms", "1700000000000")
               .replace("$since_ms", "1700000000000")
        )
        ok, reason = validate_sql(sanitized)
        if not ok:
            raise RuntimeError(f"insights template {key!r} failed safety: {reason}")


_validate_templates_once()


# ── Config helpers ─────────────────────────────────────────────────────────


def _default_config() -> dict:
    return {
        "enabled": False,
        "channel": "dashboard_only",
        "anthropic_api_key": "",
        "opt_out": False,
        "last_sent_ts": 0,
        "weekday": 0,   # Monday
        "hour": 9,
    }


def load_config() -> dict:
    """Return the persisted config dict, falling back to defaults."""
    try:
        if CONFIG_PATH.exists():
            cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            out = _default_config()
            out.update({k: v for k, v in cfg.items() if k in out})
            return out
    except Exception as exc:  # noqa: BLE001
        log.warning("insights: failed to load config: %s", exc)
    return _default_config()


def save_config(updates: dict) -> dict:
    """Merge ``updates`` into the persisted config and return the result.

    Unknown keys are dropped silently — same shape contract as the budget /
    alerts config endpoints. Atomic write via temp-rename.
    """
    cfg = load_config()
    allowed = set(_default_config().keys())
    for k, v in (updates or {}).items():
        if k in allowed:
            cfg[k] = v
    try:
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        tmp.replace(CONFIG_PATH)
    except Exception as exc:  # noqa: BLE001
        log.warning("insights: failed to save config: %s", exc)
    return cfg


# ── SQL execution via daemon proxy ─────────────────────────────────────────


def _filter_params_for_sql(sql: str, params: dict) -> dict:
    """DuckDB rejects bind dicts with extra (unused) keys. Pre-filter to
    only the ``$name`` placeholders that actually appear in the SQL.

    Uses a word-boundary regex (not substring) so ``$since_str`` doesn't
    falsely match ``since`` (and pull both binds in when only one belongs).
    """
    import re
    out: dict = {}
    for k, v in params.items():
        if re.search(rf"\${re.escape(k)}\b", sql):
            out[k] = v
    return out


def _run_sql_via_daemon(sql: str, params: dict) -> list[dict]:
    """Dispatch a canned query via daemon ``raw_select_safe``. Returns ``[]``
    on any failure (caller renders an empty result)."""
    bind = _filter_params_for_sql(sql, params)
    try:
        from routes.local_query import local_store_via_daemon
        rows = local_store_via_daemon(
            "raw_select_safe", sql=sql, params=bind,
            timeout_secs=SQL_TIMEOUT_SECS,
        )
        if rows is None:
            # Daemon down / not allowlisted — fall back to direct open.
            from clawmetry import local_store
            store = local_store.get_store(read_only=True)
            rows = store.raw_select_safe(
                sql=sql, params=bind, timeout_secs=SQL_TIMEOUT_SECS
            )
        return rows or []
    except Exception as exc:  # noqa: BLE001
        log.warning("insights: SQL run failed: %s", exc)
        return []


def _bind_params(now: datetime.datetime) -> dict:
    """Return the parameter dict that ALL canned templates share."""
    week_ago = now - datetime.timedelta(days=7)
    two_weeks = now - datetime.timedelta(days=14)
    five_weeks = now - datetime.timedelta(days=35)
    return {
        "since": week_ago.isoformat(),
        "prev_since": two_weeks.isoformat(),
        "prior_window_start": five_weeks.isoformat(),
        "now_ts": now.isoformat(),
        # ``approvals`` and ``alert_rules`` store created_at as a string
        # (varchar), no Z suffix — keep an alt-format binding for them.
        "since_str": week_ago.strftime("%Y-%m-%d %H:%M:%S"),
        # ``sessions.eval_scored_at`` is BIGINT epoch milliseconds.
        "since_ms": int(week_ago.replace(tzinfo=datetime.timezone.utc).timestamp() * 1000),
        "trend_since_ms": int((now - datetime.timedelta(weeks=8)).replace(
            tzinfo=datetime.timezone.utc).timestamp() * 1000),
    }


# ── Anthropic synthesis ────────────────────────────────────────────────────
#
# Two synthesis paths so the first-touch experience needs ZERO setup
# (#1420 P0b — Anthropic-key friction wall):
#
#   1. DIRECT — caller has a local Anthropic key in config / env. Used by
#      OSS-only nodes and any paired user who prefers their own key (Pro
#      dispatch fan-out runs against the user's key so cost shows up on
#      their Anthropic invoice, not ClawMetry's).
#
#   2. RELAY — caller is cloud-paired (``cm_`` bearer on disk) but has no
#      local key. The dashboard POSTs the canned synthesis body to
#      ``{INGEST_URL}/api/insights/synthesize`` with the user's ``cm_``
#      bearer; the cloud service runs the LLM call against its pooled
#      Anthropic key and bills against the user's plan (~$0.05/wk for
#      Free, included for Pro per ``project_alerts_pro_feature.md``). This
#      collapses ``pip install clawmetry`` → first weekly digest with full
#      narratives, no key-setup detour.
#
# Forward-compat: if the cloud endpoint isn't deployed yet (404 / network
# error) we fall back to the same "<n> rows" stub that the no-key path
# already produces. No new failure modes introduced.

# Cloud-relay endpoint. Resolved via clawmetry.endpoints (CLAWMETRY_ENDPOINT >
# CLAWMETRY_INGEST_URL > config "endpoint" > managed cloud), snapshotted at
# import time like clawmetry/sync.py.
INGEST_URL = _resolve_ingest_url()
RELAY_SYNTHESIZE_URL = INGEST_URL.rstrip("/") + "/api/insights/synthesize"


def _resolve_synthesis_credential(cfg: dict) -> tuple[str, str | None]:
    """Pick the synthesis path. Returns ``(mode, secret)`` where mode is one
    of ``"direct"`` (local Anthropic key), ``"relay"`` (cloud-paired user
    with no local key, secret = ``cm_`` bearer), or ``"none"`` (OSS-only,
    no key set — emit the stub fallback).

    Direct beats relay so a Pro user who explicitly configured their own
    Anthropic key keeps full cost attribution on their invoice.
    """
    k = (cfg.get("anthropic_api_key") or "").strip()
    if k:
        return "direct", k
    env = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if env:
        return "direct", env
    # Fall through to relay only when the node is cloud-paired. Read the
    # bearer via the same helper dashboard.py uses (``_read_cloud_token``);
    # any failure (no token, OSS-only) returns ``("none", None)`` so the
    # user-facing fallback stays the existing "no key" stub.
    try:
        import dashboard as _d
        tok = (_d._read_cloud_token() or "").strip()
    except Exception:
        tok = ""
    if tok.startswith("cm_"):
        return "relay", tok
    return "none", None


# Back-compat shim: existing callers / tests import ``_load_anthropic_key``.
# Keep returning the direct key (or None) so the old code-path is unchanged
# for OSS-only nodes; the new relay branch is opt-in via
# ``_resolve_synthesis_credential``.
def _load_anthropic_key(cfg: dict) -> str | None:
    mode, secret = _resolve_synthesis_credential(cfg)
    if mode == "direct":
        return secret
    return None


def _build_synthesis_prompt(title: str, hint: str, rows: list[dict]) -> str:
    """Single source of truth for the synthesis prompt — used by both the
    direct and relay paths so cloud-side output matches local-key output."""
    from clawmetry.english import GENERATION_INSTRUCTIONS
    return (
        f"Summarize one insight for a person who manages AI agents.\n"
        f"{GENERATION_INSTRUCTIONS}\n\n"
        f"Insight title: {title}\n"
        f"Hint: {hint}\n\n"
        f"Raw rows (DuckDB result):\n{json.dumps(rows[:20], default=str)}\n\n"
        f"Write 1-3 sentences. No preamble. No '\"Sure, here is\"'. "
        f"Use concrete numbers from the rows. If the rows are empty or "
        f"all zero, say so plainly."
    )


def _synthesize_via_anthropic(
    api_key: str, title: str, hint: str, rows: list[dict]
) -> tuple[str, int]:
    """Direct-mode call to ``api.anthropic.com``."""
    body = {
        "model": SYNTHESIS_MODEL,
        "max_tokens": 220,
        "messages": [
            {"role": "user", "content": _build_synthesis_prompt(title, hint, rows)}
        ],
    }
    headers = {
        "Content-Type": "application/json",
        "anthropic-version": ANTHROPIC_VERSION,
        "x-api-key": api_key,
    }
    req = urllib.request.Request(
        ANTHROPIC_URL,
        data=json.dumps(body).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=SYNTHESIS_TIMEOUT_SECS) as resp:  # nosec B310 - https literal
        data = json.loads(resp.read().decode("utf-8"))
    blocks = data.get("content") or []
    parts = [b.get("text", "") for b in blocks if isinstance(b, dict)] if isinstance(blocks, list) else []
    text = "".join(parts).strip() if all(isinstance(p, str) for p in parts) else ""
    usage = data.get("usage") or {}
    tokens = int(usage.get("input_tokens", 0)) + int(usage.get("output_tokens", 0))
    return text, tokens


def _synthesize_via_relay(
    cm_token: str, title: str, hint: str, rows: list[dict]
) -> tuple[str, int]:
    """Relay-mode call to ``ingest.clawmetry.com/api/insights/synthesize``.

    The cloud service runs the LLM call on the user's behalf using its
    pooled Anthropic key and bills against the paired plan. Expected
    response shape: ``{"text": "...", "tokens": <int>}``. Any non-2xx or
    network error raises and the caller falls back to the stub narrative.
    """
    body = {
        "model": SYNTHESIS_MODEL,
        "max_tokens": 220,
        "title": title,
        "hint": hint,
        "rows": rows[:20],  # cap mirrors direct path
        "prompt": _build_synthesis_prompt(title, hint, rows),
    }
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {cm_token}",
    }
    # RELAY_SYNTHESIZE_URL is built from INGEST_URL, which clawmetry.endpoints
    # resolves from CLAWMETRY_ENDPOINT > CLAWMETRY_INGEST_URL > config
    # "endpoint" -- so the scheme is configuration, not a literal. `urlopen`
    # serves a `file://` URL even when the Request carries a `data=` body, so
    # a mistyped or hostile endpoint would read a local file while this
    # function's Authorization header carried the user's `cm_` bearer, and the
    # file would then be parsed as the synthesis response. ValueError is in
    # the caller's caught set, so a refusal takes the documented fallback
    # path: the "<n> rows" stub narrative, exactly as a 404 or network error
    # already does.
    if not is_http_url(RELAY_SYNTHESIZE_URL):
        raise ValueError("insights relay endpoint is not an http(s) URL")
    req = urllib.request.Request(
        RELAY_SYNTHESIZE_URL,
        data=json.dumps(body).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(  # nosec B310 - is_http_url
        req, timeout=SYNTHESIS_TIMEOUT_SECS
    ) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    raw_text = data.get("text")
    text = raw_text.strip() if isinstance(raw_text, str) else ""
    tokens = int(data.get("tokens") or 0)
    return text, tokens


def _synthesize_narrative(
    secret: str,
    title: str,
    hint: str,
    rows: list[dict],
    mode: str = "direct",
    fallback: Optional[Callable[[int], str]] = None,
) -> tuple[str, int]:
    """Generate and check prose on both paths, retaining known token usage.

    The offline check covers mechanical language rules, not full STE
    compliance or factual correctness. Result rows are never rewritten.
    """
    from clawmetry.english import check_generated_text, insight_fallback
    fallback = fallback or insight_fallback
    if not rows:
        return fallback(0), 0
    tokens = 0
    try:
        if mode == "relay":
            text, tokens = _synthesize_via_relay(secret, title, hint, rows)
        else:
            text, tokens = _synthesize_via_anthropic(secret, title, hint, rows)
        findings = check_generated_text(text)
        if findings:
            log.warning("insights: summary language check failed (mode=%s, rules=%s)",
                        mode, ",".join(sorted({f.rule for f in findings})))
            return fallback(len(rows)), tokens
        return text, tokens
    except (urllib.error.HTTPError, urllib.error.URLError, OSError, ValueError, TypeError, AttributeError) as exc:
        # Never log rejected prose, result rows, credentials, or upstream
        # response bodies. Keep the failure class for diagnosis.
        log.warning("insights: synthesis unavailable (mode=%s, error=%s)", mode, type(exc).__name__)
        return fallback(len(rows)), tokens


def _estimate_cost(tokens_used: int) -> float:
    """Sonnet $3/$15 per 1M (providers_pricing.py); split 50/50 in/out.

    An estimate, and ``WeeklyDigest.to_dict`` labels it as one. The 50/50
    split is a guess (a synthesis call is input-heavy in practice) and the
    relay path may not run Sonnet at all, so this is the right order of
    magnitude and not a bill.
    """
    half = tokens_used / 2
    return round((half / 1_000_000) * 3.0 + (half / 1_000_000) * 15.0, 4)


# ── Generator ──────────────────────────────────────────────────────────────


class WeeklyDigestGenerator:
    """Run the 10 canned templates and synthesise a digest. Cron + ``preview``
    button entry-point. Same week passed twice → same rows, drifty narrative."""

    def __init__(self, cfg: dict | None = None) -> None:
        self.cfg = cfg or load_config()

    def generate(self, now: datetime.datetime | None = None) -> WeeklyDigest:
        now = now or datetime.datetime.utcnow()
        week_ago = now - datetime.timedelta(days=7)
        digest = WeeklyDigest(
            generated_at=now.isoformat() + "Z",
            week_start=week_ago.strftime("%Y-%m-%d"),
            week_end=now.strftime("%Y-%m-%d"),
        )
        params = _bind_params(now)
        # #1420 P0b: pick the synthesis path. Paired users get cloud-relayed
        # synthesis for free; OSS-only users without a local key still see
        # the stub-narrative fallback (no crash, no friction wall).
        mode, secret = _resolve_synthesis_credential(self.cfg)

        for key, title, sql, hint in _INSIGHT_TEMPLATES:
            t0 = time.monotonic()
            rows = _run_sql_via_daemon(sql, params)
            log.debug(
                "insights: %s ran in %.0fms, %d rows",
                key, (time.monotonic() - t0) * 1000, len(rows),
            )
            if mode != "none" and secret:
                narrative, tokens = _synthesize_narrative(
                    secret, title, hint, rows, mode=mode,
                )
                digest.tokens_used += tokens
            else:
                # OSS-only with no key — short stub. The CTA points at the
                # zero-friction option (pair the node) instead of the old
                # "Set ANTHROPIC_API_KEY" copy that turned ~95% of first-touch
                # users away per #1420 P0b.
                from clawmetry.english import insight_fallback
                narrative = insight_fallback(len(rows), connect=True)
            digest.insights.append(InsightResult(
                key=key, title=title, narrative=narrative, rows=rows,
            ))

        # 30-second summary is composed locally from the per-insight pulls
        # so we don't pay a second-order LLM call.
        trend = next((i for i in digest.insights if i.key == "trend_summary"), None)
        if trend and trend.rows:
            r = trend.rows[0]
            # ``or 0`` on the cost would turn a row that carries no cost at
            # all into "$0.00 spent", which reads as a week that cost
            # nothing. A missing cost says it is missing.
            raw_cost = r.get("cost")
            cost_text = (f"${float(raw_cost):.2f} spent"
                         if isinstance(raw_cost, (int, float))
                         else "cost not recorded")
            digest.summary = (
                f"{r.get('events') or 0:,} events across "
                f"{r.get('sessions') or 0} sessions. "
                f"{cost_text.capitalize()}. "
                f"{r.get('tokens') or 0:,} tokens."
            )
        else:
            digest.summary = "The local data store has no recorded events for this week."

        digest.synthesized = bool(mode != "none" and secret)
        digest.cost_usd = _estimate_cost(digest.tokens_used)
        return digest


# ── Delivery ───────────────────────────────────────────────────────────────


def deliver(digest: WeeklyDigest, cfg: dict | None = None) -> dict:
    """Route digest body to the configured channel via dashboard.py's existing
    Telegram/Slack helpers. Returns ``{"sent": [..], "errors": [..]}``."""
    cfg = cfg or load_config()
    channel = (cfg.get("channel") or "dashboard_only").lower()
    body = digest.to_text()
    sent: list[str] = []
    errors: list[str] = []
    try:
        import dashboard as _d  # late import — only when delivering
    except Exception:
        _d = None  # type: ignore[assignment]

    if channel == "telegram" and _d is not None:
        try:
            _d._send_telegram_alert(body[:3500])
            sent.append("telegram")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"telegram: {exc}")
    elif channel == "slack" and _d is not None:
        try:
            cfg2 = _d._load_alerts_webhook_config()
            url = (cfg2.get("slack_webhook_url") or "").strip()
            if url:
                _d._send_webhook_alert(url, {"message": body[:3500]},
                                       payload_type="slack")
                sent.append("slack")
            else:
                errors.append("slack: no webhook configured")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"slack: {exc}")
    elif channel == "email":
        # Email dispatch is cloud-relayed for Pro; OSS prints a one-line
        # hint instead of opening an SMTP connection (no creds in OSS).
        errors.append("email: Cloud-Pro only (configure via cloud relay)")
    # dashboard_only — no-op; the user reads it on /insights.
    return {"sent": sent, "errors": errors}


# ── Cron scheduler (Monday 9am local) ──────────────────────────────────────
# Single daemon thread; recomputes next-fire on each cycle so DST / long
# suspend can't pile up missed runs.

import threading as _threading


def _seconds_until_next_run(now: datetime.datetime, weekday: int, hour: int) -> float:
    """Seconds until next ``weekday`` (0=Mon) at ``hour:00:00`` local time."""
    days_ahead = (weekday - now.weekday()) % 7
    target = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    if days_ahead == 0 and now >= target:
        days_ahead = 7
    target = target + datetime.timedelta(days=days_ahead)
    return max(60.0, (target - now).total_seconds())


_scheduler_started = False
_scheduler_lock = _threading.Lock()


def start_weekly_scheduler() -> bool:
    """Idempotent. True if a new thread started; False if running or gated off.

    Tier split (#1420 P0a): the cron is Cloud-Pro only. Free / OSS users
    still get the weekly digest on demand via ``/api/insights/preview``
    (cached 6h) but never pay the cost of unattended dispatch. The
    ``CLAWMETRY_INSIGHTS=1`` env-var remains as an explicit-on override
    so CI and emergency kill-switch behaviour is preserved.
    """
    global _scheduler_started
    env_override = os.environ.get("CLAWMETRY_INSIGHTS", "").strip() == "1"
    if not env_override:
        # Pro check — fail-closed if the dashboard import fails (OSS,
        # standalone insights process, etc.). TODO #1420 P0b: when the
        # cloud-relayed Anthropic key lands, the scheduler should also
        # tick for Free users if they explicitly opt in (subsidised
        # dashboard refresh only, no dispatch). Today: Free = on-demand
        # only, Pro = cron + dispatch.
        try:
            import dashboard as _d
            if not _d._is_pro_user():
                return False
        except Exception:
            return False
    with _scheduler_lock:
        if _scheduler_started:
            return False
        _scheduler_started = True

    def _loop() -> None:
        while True:
            try:
                cfg = load_config()
                if cfg.get("opt_out"):
                    time.sleep(3600)
                    continue
                wkday = int(cfg.get("weekday", 0))
                hour = int(cfg.get("hour", 9))
                wait = _seconds_until_next_run(
                    datetime.datetime.now(), wkday, hour,
                )
                log.info("insights: next digest in %.1f hours", wait / 3600)
                time.sleep(wait)
                cfg = load_config()
                if cfg.get("opt_out"):
                    continue
                digest = WeeklyDigestGenerator(cfg).generate()
                cfg["last_sent_ts"] = int(time.time())
                save_config({"last_sent_ts": cfg["last_sent_ts"]})
                deliver(digest, cfg)
                log.info("insights: weekly digest delivered")
            except Exception as exc:  # noqa: BLE001
                log.warning("insights: scheduler tick failed: %s", exc)
                time.sleep(3600)

    t = _threading.Thread(
        target=_loop, name="clawmetry-insights-cron", daemon=True,
    )
    t.start()
    return True
