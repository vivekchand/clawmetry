import json
from pathlib import Path
import re
import subprocess

from flask import Flask
import pytest

from routes import context_economics


def _client(monkeypatch, payload):
    monkeypatch.setattr(context_economics, "_ls_call", lambda *args, **kwargs: payload)
    app = Flask(__name__)
    app.register_blueprint(context_economics.bp_context_economics)
    return app.test_client()


def test_unmeasured_compaction_is_not_reported_as_zero(monkeypatch):
    client = _client(monkeypatch, {
        "utilization": [],
        "compactions": [{
            "session_id": "s1",
            "trigger": "proactive",
            "tokens_before": None,
            "tokens_after": None,
            "reclaimed": None,
            "measurement_status": "unavailable",
        }],
        "overflow_sessions": [],
    })

    response = client.get("/api/context-economics")
    body = response.get_json()

    assert response.status_code == 200
    assert body["compactions"][0]["measurement_status"] == "unavailable"
    assert body["compactions"][0]["reclaimed"] is None
    assert body["summary"]["reclaimed_data_available"] is False
    assert body["summary"]["peak_pct"] is None


def test_reclaimed_summary_uses_only_observed_measurements(monkeypatch):
    client = _client(monkeypatch, {
        "utilization": [],
        "compactions": [
            {"session_id": "s1", "trigger": "proactive", "reclaimed": 120,
             "measurement_status": "observed"},
            {"session_id": "s2", "trigger": "proactive", "reclaimed": None,
             "measurement_status": "unavailable"},
        ],
        "overflow_sessions": [],
    })

    body = client.get("/api/context-economics").get_json()

    assert body["summary"]["total_reclaimed"] == 120
    assert body["summary"]["reclaimed_known_count"] == 1
    assert body["summary"]["reclaimed_data_available"] is True


@pytest.mark.parametrize("scope,utilization,compactions,peak,reclaimed", [
    (None, [], [], "Not measured", "Not measured"),
    (None, [{"pct": 0}], [{"measurement_status": "observed", "reclaimed": 0}], "0%", "0"),
    (None, [{"pct": 25.5}], [
        {"measurement_status": "observed", "reclaimed": 120},
        {"measurement_status": "unavailable", "reclaimed": 999},
    ], "25.5%", "120"),
    ("s2", [{"session_id": "s1", "pct": 90}], [
        {"session_id": "s1", "measurement_status": "observed", "reclaimed": 120},
        {"session_id": "s2", "measurement_status": "unavailable", "reclaimed": None},
    ], "Not measured", "Not measured"),
])
def test_rendered_context_summary_preserves_measurement_and_session_scope(
    scope, utilization, compactions, peak, reclaimed
):
    app_js = (Path(__file__).resolve().parents[1] / "clawmetry/static/js/app.js").read_text()
    source = re.search(r"^async function loadContextEconomics\b[\s\S]*?^\}", app_js, re.M).group()
    body = """
const vm = require('vm');
const els = {'ce-gauge-panel': {}, 'ce-summary': {}};
const ctx = {
  document: {getElementById: id => els[id] || null},
  fetch: async () => ({json: async () => (__DATA__)}),
  _ceSessionId: __SCOPE__, _ceCompactionsCache: [],
  escHtml: String, _ceFmtTokens: String, _ceShortSid: String,
  t: (key, vars, fallback) => fallback
};
vm.createContext(ctx);
vm.runInContext(__SOURCE__, ctx);
ctx.loadContextEconomics().then(() => console.log(JSON.stringify(els['ce-summary'].innerHTML)));
"""
    values = {"DATA": {"utilization": utilization, "compactions": compactions},
              "SCOPE": scope, "SOURCE": source}
    body = re.sub(r"__(DATA|SCOPE|SOURCE)__", lambda m: json.dumps(values[m[1]]), body)
    result = subprocess.run(["node", "-"], input=body, text=True, capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr
    html = json.loads(result.stdout)
    for label, expected in (("Peak window", peak), ("Tokens reclaimed", reclaimed)):
        value = re.search(re.escape(label) + r"</div><div[^>]*>([^<]+)</div>", html).group(1)
        assert value == expected, (label, value)


def test_session_filter_scopes_overflow_sessions_and_summary(monkeypatch):
    client = _client(monkeypatch, {
        "utilization": [
            {"session_id": "s2", "pct": 42.5, "ts": "2026-08-01T10:00:00Z"},
        ],
        "compactions": [
            {"session_id": "s1", "trigger": "overflow", "reclaimed": 500,
             "measurement_status": "observed"},
            {"session_id": "s2", "trigger": "proactive", "reclaimed": 100,
             "measurement_status": "observed"},
        ],
        "overflow_sessions": [
            {"session_id": "s1", "compaction_count": 3, "overflow_count": 2},
            {"session_id": "s2", "compaction_count": 2, "overflow_count": 1},
        ],
    })

    body = client.get("/api/context-economics?session_id=s2").get_json()

    assert [c["session_id"] for c in body["compactions"]] == ["s2"]
    assert [o["session_id"] for o in body["overflow_sessions"]] == ["s2"]
    assert body["summary"]["overflow_sessions"] == 1

    none_body = client.get("/api/context-economics?session_id=s3").get_json()
    assert none_body["overflow_sessions"] == []
    assert none_body["summary"]["overflow_sessions"] == 0


def test_malformed_and_nonfinite_metrics_never_500_or_fabricate_values(monkeypatch):
    client = _client(monkeypatch, {
        "utilization": [
            "corrupt-row",
            None,
            {"session_id": "s1", "pct": "not-a-number", "ts": "2026-08-01T10:00:00Z"},
            {"session_id": "s1", "pct": float("nan"), "ts": "2026-08-01T10:01:00Z"},
            {"session_id": "s1", "pct": float("inf"), "ts": "2026-08-01T10:02:00Z"},
            {"session_id": "s1", "pct": True, "ts": "2026-08-01T10:03:00Z"},
            {"session_id": "s1", "pct": 33.456, "ts": "2026-08-01T10:04:00Z"},
        ],
        "compactions": [
            "corrupt-compaction",
            {"session_id": "s1", "trigger": "proactive", "reclaimed": "bad",
             "measurement_status": "observed"},
            {"session_id": "s1", "trigger": "proactive", "reclaimed": True,
             "measurement_status": "observed"},
            {"session_id": "s1", "trigger": "proactive", "reclaimed": float("inf"),
             "measurement_status": "observed"},
            {"session_id": "s1", "trigger": "proactive", "reclaimed": 250,
             "measurement_status": "observed"},
        ],
        "overflow_sessions": ["corrupt-overflow", {"session_id": "s1", "overflow_count": 1}],
    })

    response = client.get("/api/context-economics")
    assert response.status_code == 200
    body = response.get_json()

    assert body["summary"]["peak_pct"] == 33.46
    assert body["session_chips"][0]["peak_pct"] == 33.456
    assert body["summary"]["total_reclaimed"] == 250
    assert body["summary"]["reclaimed_known_count"] == 1
    assert body["summary"]["reclaimed_data_available"] is True
    assert body["summary"]["overflow_sessions"] == 1


def test_unmeasured_pct_only_keeps_peak_pct_none(monkeypatch):
    client = _client(monkeypatch, {
        "utilization": [
            {"session_id": "s1", "pct": None, "ts": "2026-08-01T10:00:00Z"},
            {"session_id": "s1", "pct": "bad", "ts": "2026-08-01T10:01:00Z"},
        ],
        "compactions": [],
        "overflow_sessions": [],
    })

    response = client.get("/api/context-economics")
    assert response.status_code == 200
    assert response.get_json()["summary"]["peak_pct"] is None

    zero_client = _client(monkeypatch, {
        "utilization": [{"session_id": "s1", "pct": 0, "ts": "2026-08-01T10:00:00Z"}],
        "compactions": [{"session_id": "s1", "trigger": "proactive", "reclaimed": 0,
                         "measurement_status": "observed"}],
        "overflow_sessions": [],
    })
    zero_summary = zero_client.get("/api/context-economics").get_json()["summary"]
    assert zero_summary["peak_pct"] == 0.0
    assert zero_summary["total_reclaimed"] == 0
    assert zero_summary["reclaimed_known_count"] == 1
    assert zero_summary["reclaimed_data_available"] is True


def test_non_list_store_payloads_never_500(monkeypatch):
    client = _client(monkeypatch, {
        "utilization": "invalid",
        "compactions": 123,
        "overflow_sessions": {"not": "a list"},
    })
    econ_resp = client.get("/api/context-economics")
    assert econ_resp.status_code == 200
    econ = econ_resp.get_json()
    assert econ["utilization"] == []
    assert econ["compactions"] == []
    assert econ["overflow_sessions"] == []
    assert econ["summary"]["peak_pct"] is None

    cov_client = _client(monkeypatch, {"runtimes": "invalid", "summary": "bad"})
    cov_resp = cov_client.get("/api/context-coverage")
    assert cov_resp.status_code == 200
    cov = cov_resp.get_json()
    assert cov["runtimes"] == []
    assert cov["summary"]["runtimes"] == 0
