"""The Cost Optimizer opens quickly, labels every figure and advises only on
what was recorded (REQ-OBS-CEA-023, vivekchand/clawmetry#5934).

Measured on 0.12.876: a cold dashboard showed "Analyzing costs..." for ~33s
(the endpoint answers in ~1s; the wait was the browser's startup pile-up),
then a leftover ``[prod]`` label, unlabelled Today/Month figures, rows reading
"unknown tokens", a fixed "60-80%" savings claim, hardcoded recommendations
(one naming a personal agent), Ollama/llmfit advice to a team on a cloud
provider, "Historical cost analysis coming soon" in time travel, and a 402
parsed as data ("not available" instead of an upgrade prompt).

Acceptance criteria and the tests that hold them:

  AC-OBS-CEA-023.1  bounded wait, readable failure, retry
                    -> test_modal_timeout_is_a_sentence_with_retry,
                       test_modal_server_failure_is_a_sentence_not_a_code
  AC-OBS-CEA-023.2  402 renders the upgrade prompt
                    -> test_modal_402_renders_upgrade_prompt
  AC-OBS-CEA-023.3  every figure carries its basis; unknown is not zero
                    -> test_modal_renders_basis_and_no_debug_label
                       (route side: tests/test_cost_optimizer_route_honesty.py)
  AC-OBS-CEA-023.4  no unmeasured savings; recommendations are experiments
                    citing recorded usage
                    -> test_experiments_cite_usage_and_carry_no_savings,
                       test_modal_skips_recommendations_without_evidence
  AC-OBS-CEA-023.5  no local-model advice for managed-provider traffic
                    -> test_provider_routes, test_local_advice_follows_traffic,
                       test_modal_renders_basis_and_no_debug_label
  AC-OBS-CEA-023.6  reachable from the Usage tab above the fold
                    -> test_usage_tab_opens_the_optimizer_above_the_cards
  AC-OBS-CEA-023.7  time travel states what the optimizer covers
                    -> test_modal_time_travel_is_not_a_placeholder
  AC-OBS-CEA-023.8  unrecorded tokens are "not recorded", not "unknown tokens"
                    -> test_modal_renders_basis_and_no_debug_label
  AC-OBS-CEA-023.11 a snapshot-sourced panel gives no instruction to install
                    software on a computer the reader is not sitting at
                    -> test_hosted_optimizer_offers_no_local_only_install_instruction,
                       test_local_optimizer_still_offers_the_install_instruction

The route-over-a-store tests need duckdb and live in
tests/test_cost_optimizer_route_honesty.py (MOAT Verifier job); this file
needs only flask and node, so it runs in the lint job.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from clawmetry import cost_optimizer_advice as adv

REPO = Path(__file__).resolve().parents[1]
APP_JS = (REPO / "clawmetry" / "static" / "js" / "app.js").read_text(encoding="utf-8")
PROV_JS = (REPO / "clawmetry" / "static" / "js" / "provenance.js").read_text(encoding="utf-8")
USAGE_HTML = (REPO / "clawmetry" / "templates" / "tabs" / "usage.html").read_text(encoding="utf-8")
EN_JSON = json.loads((REPO / "clawmetry" / "static" / "locales" / "en.json").read_text(encoding="utf-8"))

BEDROCK = "us.anthropic.claude-sonnet-4-5-20250929-v1:0"


# ── pure rules ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("model,route", [
    (BEDROCK, "bedrock"),
    ("anthropic.claude-3-haiku-20240307-v1:0", "bedrock"),
    ("azure/gpt-4o", "azure"),
    ("vertex_ai/claude-3-5-sonnet@20240620", "vertex"),
    ("claude-opus-4-7", "anthropic"),
    ("gpt-5", "openai"),
    ("qwen3:4b", "local"),
    ("ollama/llama3", "local"),
    # A hosted open-weights deployment must not be guessed local.
    ("meta-llama/Llama-3.3-70B-Instruct", "unrecognised"),
    ("my-prod-deployment", "unrecognised"),
    ("", "unrecognised"),
    (None, "unrecognised"),
])
def test_provider_routes(model, route):
    assert adv.provider_route(model) == route


def _rows(model, n, cost=0.2, tokens=100):
    return [{"model": model, "cost_usd": cost, "token_count": tokens,
             "session_id": "s", "ts": "2026-09-14T10:00:%02d" % i} for i in range(n)]


def test_local_advice_follows_traffic():
    managed = adv.local_advice(adv.observed_usage(_rows(BEDROCK, 4)))
    assert managed["show"] is False
    assert "AWS Bedrock" in managed["reason"]

    unrec = adv.local_advice(adv.observed_usage(_rows("my-prod-deployment", 4)))
    assert unrec["show"] is False and "could not be recognised" in unrec["reason"]

    nothing = adv.local_advice(adv.observed_usage([]))
    assert nothing["show"] is False and nothing["reason"]

    local = adv.local_advice(adv.observed_usage(_rows("qwen3:4b", 2, cost=0) + _rows(BEDROCK, 4)))
    assert local["show"] is True


def test_observed_usage_dedupes_sibling_rows_and_keeps_unknown_cost_unknown():
    rows = _rows(BEDROCK, 3)
    rows += [dict(r) for r in rows]  # assistant + model.completed siblings
    rows += _rows("claude-opus-4-7", 2, cost=None, tokens=50)
    usage = {u["model"]: u for u in adv.observed_usage(rows)}
    assert usage[BEDROCK]["events"] == 3
    assert abs(usage[BEDROCK]["costUsd"] - 0.6) < 1e-9
    assert usage["claude-opus-4-7"]["costUsd"] is None  # no cost recorded != $0


def test_experiments_cite_usage_and_carry_no_savings():
    usage = adv.observed_usage(_rows(BEDROCK, 5) + _rows("claude-opus-4-7", 1))
    recs = adv.experiments(usage, "the most recent 200 events in the local store")
    assert len(recs) == 1, "a model with fewer than 3 recorded events is not evidence"
    rec = recs[0]
    assert rec["evidence"]["events"] == 5
    assert rec["evidence"]["window"]
    assert "acceptance checks" in rec["experiment"]
    blob = json.dumps(recs).lower()
    for banned in ("savings", "~$", "%", "/month", "/day"):
        assert banned not in blob, banned
    assert adv.recommendations_note(usage, recs) is None
    assert adv.recommendations_note(adv.observed_usage(_rows(BEDROCK, 1)), [])


# ── the Usage tab entry point ───────────────────────────────────────────────

def test_usage_tab_opens_the_optimizer_above_the_cards():
    m = re.search(r'<button[^>]*id="usage-open-cost-optimizer"[^>]*>', USAGE_HTML)
    assert m, "no Cost Optimizer button on the Usage tab"
    assert "openCompModal('node-cost-optimizer')" in m.group(0)
    bar = USAGE_HTML.index('class="refresh-bar"')
    first_card = USAGE_HTML.index('class="card"')
    assert bar < m.start() < first_card, "the button must sit in the refresh bar, above the first card"
    assert EN_JSON.get("usage.open_cost_optimizer") == "Cost Optimizer"


# ── the shipped renderer, executed ──────────────────────────────────────────

def _js_function(name):
    i = APP_JS.index("function %s(" % name)
    j = APP_JS.index("{", i)
    depth, k = 0, j
    while True:
        ch = APP_JS[k]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return APP_JS[i:k + 1]
        k += 1


_HARNESS = r"""
const vm = require('vm');
const fs = require('fs');
const input = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const els = {};
function el(id) { return els[id] || (els[id] = {innerHTML: '', textContent: ''}); }
const ctx = {
  console, setTimeout, clearTimeout, AbortController, JSON, Number, String, Math, Date,
  document: {
    getElementById: el,
    createElement: function(tag) {
      var _t = '';
      return {
        get textContent() { return _t; },
        set textContent(v) { _t = String(v == null ? '' : v); },
        get innerHTML() { return _t.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;'); }
      };
    }
  },
  t: function(k, n, f) { return f; },
  escapeHtml: function(s) { return String(s == null ? '' : s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;'); },
  isCompModalActive: function() { return true; },
  visibilitySetInterval: function() { return 1; },
  clearInterval: function() {},
  _costOptimizerRefreshTimer: 1,
  _currentTimeContext: input.timeContext || null,
};
ctx.window = ctx;
ctx.fetch = function(url, opts) {
  const sc = input.scenario;
  if (sc === 'hang') {
    return new Promise(function(_res, rej) {
      opts.signal.addEventListener('abort', function() { rej(new Error('AbortError')); });
    });
  }
  if (sc === '402') return Promise.resolve({status: 402, ok: false, json: () => Promise.resolve({error: 'upgrade_required'})});
  if (sc === '500') return Promise.resolve({status: 500, ok: false, json: () => Promise.resolve({})});
  return Promise.resolve({status: 200, ok: true, json: () => Promise.resolve(input.payload)});
};
vm.createContext(ctx);
vm.runInContext(input.provenance, ctx);
vm.runInContext(input.source + '\n_COST_OPT_TIMEOUT_MS = 60;', ctx);
if (input.scenario === 'time') vm.runInContext('loadCostOptimizerDataWithTime()', ctx);
else vm.runInContext('loadCostOptimizerData(false)', ctx);
setTimeout(function() {
  process.stdout.write(JSON.stringify({body: el('comp-modal-body').innerHTML, footer: el('comp-modal-footer').textContent}));
}, 250);
"""


def _render(tmp_path, scenario, payload=None, time_context=None):
    if shutil.which("node") is None:
        pytest.skip("node not on PATH")
    src = "\n".join([
        "var _COST_OPT_TIMEOUT_MS = 12000;",
        _js_function("_costOptFailureHtml"),
        _js_function("_costOptLockedHtml"),
        _js_function("loadCostOptimizerData"),
        _js_function("loadCostOptimizerDataWithTime"),
    ])
    inp = tmp_path / ("in-%s.json" % scenario)
    inp.write_text(json.dumps({
        "scenario": scenario, "payload": payload, "timeContext": time_context,
        "source": src, "provenance": PROV_JS,
    }), encoding="utf-8")
    harness = tmp_path / "harness.js"
    harness.write_text(_HARNESS, encoding="utf-8")
    proc = subprocess.run(["node", str(harness), str(inp)], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_modal_402_renders_upgrade_prompt(tmp_path):
    out = _render(tmp_path, "402")
    assert "paid feature" in out["body"] and "See pricing" in out["body"]
    assert "not available" not in out["body"]


def test_modal_timeout_is_a_sentence_with_retry(tmp_path):
    out = _render(tmp_path, "hang")
    assert "did not answer within 12 seconds" in out["body"]
    assert "loadCostOptimizerData(false)" in out["body"]
    assert "Analyzing" not in out["body"]


def test_modal_server_failure_is_a_sentence_not_a_code(tmp_path):
    out = _render(tmp_path, "500")
    assert "could not be loaded right now" in out["body"]
    assert "500" not in out["body"] and "HTTP" not in out["body"]


def _bedrock_payload():
    prov = adv.cost_provenance("local_store")
    usage = adv.observed_usage(_rows(BEDROCK, 4))
    recs = adv.experiments(usage, adv.LOCAL_STORE_WINDOW)
    return {
        "scope": "all runtimes on this computer",
        "todayCost": 1.25,
        "projectedMonthlyCost": None,
        "expensiveOps": [{"model": BEDROCK, "cost": 0.5, "tokens": None, "timeAgo": "10:00"}],
        "modelUsage": usage,
        "taskRecommendations": recs + [{
            "task": "Heartbeat / periodic checks", "currentModel": "claude-sonnet-4-6",
            "suggestedLocal": "qwen3:4b", "estimatedSavings": "~$2-5/month",
        }],
        "localAdvice": adv.local_advice(usage),
        "localModels": [{"name": "should-not-render"}],
        "potentialSavings": "60-80% with local models for crons/heartbeats",
        "provenance": dict(prov, projectedMonthlyCost={"basis": "unknown", "reason": "test"}),
    }


def test_no_debug_label_text_in_app_js():
    # Guard against bracket-style debug labels slipping in (e.g. [dev], [prod]).
    # APP_JS is read at module load, so this catches every function, not just the
    # rendered cost-optimizer body.
    import re
    matches = re.findall(r'\[(?:dev|prod|debug|test)\]', APP_JS)
    assert not matches, "Found debug label(s) in app.js: %s" % matches


def test_modal_renders_basis_and_no_debug_label(tmp_path):
    body = _render(tmp_path, "ok", payload=_bedrock_payload())["body"]
    assert "[prod]" not in body
    assert "60-80%" not in body
    assert 'data-basis="derived"' in body, "Today renders without its basis"
    assert "not available" in body, "an unknown projection must not render as a figure"
    assert "unlabelled" not in body
    assert "tokens not recorded" in body and "unknown tokens" not in body
    assert "AWS Bedrock" in body
    lowered = body.lower()
    assert "ollama" not in lowered and "llmfit" not in lowered and "should-not-render" not in body


def test_modal_skips_recommendations_without_evidence(tmp_path):
    body = _render(tmp_path, "ok", payload=_bedrock_payload())["body"]
    assert "Experiments worth trying" in body
    assert "4 recorded model events" in body
    assert "Heartbeat / periodic checks" not in body
    assert "~$2-5/month" not in body


def test_modal_time_travel_is_not_a_placeholder(tmp_path):
    out = _render(tmp_path, "time", time_context={"date": "2026-09-01", "hour": None})
    assert "coming soon" not in out["body"].lower()
    assert "Back to live" in out["body"] and "switchTab('usage')" in out["body"]
    assert "analyses current spend" in out["body"]


# ── hosted: no install instruction for a machine the reader is not at ───────
#
# AC-OBS-CEA-023.9. The daemon's snapshot slice
# (clawmetry/cost_optimizer_snapshot.py) deliberately ships no host state:
# llmfit model fit and whether Ollama is installed exist only on the computer.
# The renderer read that absence as "llmfit is missing" and told a reader on
# app.clawmetry.com to `pip install llmfit` on a machine they are not sitting
# at (vivekchand/clawmetry#5934, re-audit 2026-09-15).

def _local_traffic_payload(source):
    """What the optimizer returns when local traffic WAS recorded, with no
    model fit attached — the hosted snapshot's shape exactly."""
    usage = adv.observed_usage(_rows("qwen3:4b", 4, cost=0.0) + _rows("claude-opus-4-7", 3))
    return {
        "_source": source,
        "scope": "all runtimes on the connected computer",
        "todayCost": 1.25,
        "projectedMonthlyCost": None,
        "expensiveOps": [],
        "modelUsage": usage,
        "taskRecommendations": adv.experiments(usage, adv.LOCAL_STORE_WINDOW),
        "localAdvice": adv.local_advice(usage),
        # No localModels, no ollamaInstalled, no llmfitAvailable: the snapshot
        # does not carry them, and the hosted interceptor adds only hardware.
        "system": {"cpu": "Apple M3 Pro", "ram_gb": 36, "cores": 12, "backend": "metal"},
        "provenance": adv.cost_provenance("local_store"),
    }


def test_local_advice_is_shown_for_this_payload():
    """Guard the fixture itself: if local traffic stopped opening the section,
    the two tests below would pass for the wrong reason."""
    assert _local_traffic_payload("snapshot")["localAdvice"]["show"] is True


@pytest.mark.parametrize("source", ["snapshot", "snapshot.costOptimizer"])
def test_hosted_optimizer_offers_no_local_only_install_instruction(tmp_path, source):
    out = _render(tmp_path, "ok", payload=_local_traffic_payload(source))
    body, footer = out["body"], out["footer"]
    lowered = body.lower()
    assert "pip install llmfit" not in lowered, "hosted panel tells the reader to install llmfit"
    assert "brew install" not in lowered and "ollama.com/install" not in lowered, (
        "hosted panel prints a local install command"
    )
    assert "ollama is not installed on this machine" not in lowered, (
        "hosted panel reports on a machine the reader is not at"
    )
    assert "no llmfit" not in footer.lower(), "hosted footer reports llmfit as missing"
    # It says where that advice lives, in one sentence, instead.
    assert "on the computer itself" in lowered
    assert lowered.count("on the computer itself") == 1


def test_local_optimizer_still_offers_the_install_instruction(tmp_path):
    """The local dashboard runs ON the computer, so there the instruction is
    actionable and must stay."""
    body = _render(tmp_path, "ok", payload=_local_traffic_payload("local_store"))["body"]
    assert "pip install llmfit" in body.lower()


def test_observed_usage_rejects_bool_non_finite_and_negative_values():
    rows = [
        {"model": BEDROCK, "cost_usd": True, "token_count": True, "session_id": "s1", "ts": "2026-09-14T10:00:00"},
        {"model": BEDROCK, "cost_usd": float("inf"), "token_count": float("inf"), "session_id": "s2", "ts": "2026-09-14T10:00:01"},
        {"model": BEDROCK, "cost_usd": float("-inf"), "token_count": float("nan"), "session_id": "s3", "ts": "2026-09-14T10:00:02"},
        {"model": "claude-opus-4-7", "cost_usd": 0.25, "token_count": -500, "session_id": "s4", "ts": "2026-09-14T10:00:03"},
        {"model": "gpt-5", "cost_usd": 0.1, "token_count": 50, "session_id": {"id": "s5"}, "ts": "2026-09-14T10:00:04"},
    ]
    usage = {u["model"]: u for u in adv.observed_usage(rows)}
    assert BEDROCK not in usage
    assert usage["claude-opus-4-7"]["costUsd"] == 0.25
    assert usage["claude-opus-4-7"]["tokens"] == 0
    assert usage["gpt-5"]["events"] == 1 and usage["gpt-5"]["tokens"] == 50
    assert adv.observed_usage("not-a-list") == []
    assert adv.observed_usage({"model": "gpt-5", "cost_usd": 1.0}) == []


def test_observed_usage_merges_sibling_fields_and_falls_back_from_none():
    rows = [
        # Explicit None on canonical keys must fall back to cost / tokens.
        {"model": BEDROCK, "cost_usd": None, "cost": 0.45, "token_count": None, "tokens": 1200,
         "session_id": "s1", "ts": "2026-09-14T10:00:00Z"},
        # Assistant + model.completed siblings split tokens and cost across rows.
        {"model": "claude-opus-4-7", "cost_usd": None, "token_count": 2500,
         "session_id": "s2", "ts": " 2026-09-14T10:00:01Z "},
        {"model": "claude-opus-4-7", "cost_usd": 0.03, "token_count": None,
         "session_id": "s2", "ts": "2026-09-14T10:00:01Z"},
        # Costless siblings keep the larger observed token count.
        {"model": "gpt-5", "cost_usd": None, "token_count": 100,
         "session_id": "s3", "ts": "2026-09-14T10:00:02Z"},
        {"model": "gpt-5", "cost_usd": None, "token_count": 2500,
         "session_id": "s3", "ts": "2026-09-14T10:00:02Z"},
    ]
    usage = {u["model"]: u for u in adv.observed_usage(rows)}
    assert usage[BEDROCK]["costUsd"] == 0.45 and usage[BEDROCK]["tokens"] == 1200
    assert usage["claude-opus-4-7"]["events"] == 1
    assert usage["claude-opus-4-7"]["costUsd"] == 0.03
    assert usage["claude-opus-4-7"]["tokens"] == 2500
    assert usage["gpt-5"]["events"] == 1
    assert usage["gpt-5"]["costUsd"] is None
    assert usage["gpt-5"]["tokens"] == 2500


def test_local_advice_experiments_scope_and_tokens_guard_malformed_inputs():
    zero_only = adv.local_advice([
        {"route": "anthropic", "events": 0},
        {"route": "local", "events": False},
        {"route": "openai", "events": -3},
        {"route": "bedrock", "events": "bad"},
        {"route": "vertex", "events": float("inf")},
        {"route": "local", "events": True},
        "not-a-mapping",
    ])
    assert zero_only["show"] is False
    assert zero_only["routes"] == []
    assert "No model traffic" in zero_only["reason"]

    recs = adv.experiments([
        {"model": "   ", "route": "anthropic", "events": 5},
        {"model": "gpt-5", "route": "openai", "events": "bad"},
        {"model": "gpt-5", "route": "openai", "events": True},
        "not-a-mapping",
        {"model": "gpt-5", "route": "openai", "events": 4, "costUsd": float("inf")},
    ], "window")
    assert len(recs) == 1
    assert recs[0]["model"] == "gpt-5"
    assert recs[0]["evidence"]["costUsd"] is None

    assert adv.scope_label(True, "  ") == "all runtimes on this computer"
    assert adv.scope_label(123, "this computer") == "all runtimes on this computer"

    ops = adv.tokens_recorded_or_none([
        {"tokens": 0},
        {"tokens": 0.0},
        {"tokens": -5},
        {"tokens": "   "},
        {"tokens": "UNKNOWN"},
        {"tokens": " 0 "},
        {"tokens": "0.0"},
        {"tokens": True},
        {"tokens": float("nan")},
        {"tokens": float("inf")},
        {"tokens": "1,200"},
        {"tokens": 450},
    ])
    assert [op["tokens"] for op in ops[:10]] == [None] * 10
    assert ops[10]["tokens"] == "1,200"
    assert ops[11]["tokens"] == 450
    assert adv.tokens_recorded_or_none({"tokens": 5}) == []
