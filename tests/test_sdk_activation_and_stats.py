"""The documented SDK activation path and statistics call work.

AC-OBS-SDK-ACTIVATION-001: ``CLAWMETRY_TRACK=1`` plus ``import clawmetry``
captures a model call. AC-OBS-SDK-STATS-001: ``clawmetry.track.get_stats()``
reports the calls, tokens and cost this process captured.

Each case runs in a fresh interpreter: activation is an import-time effect,
and the patch must not leak into the test process. The model call goes
through a real patched ``requests.Session`` with an inert adapter, so no
network is touched.
"""

import json
import os
import subprocess
import sys
import textwrap

import pytest

pytest.importorskip("requests")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

PRELUDE = textwrap.dedent(
    """
    import json, sys
    import requests
    from requests.adapters import BaseAdapter

    class Inert(BaseAdapter):
        def __init__(self, payloads):
            super().__init__()
            self.payloads = list(payloads)
        def send(self, request, **kwargs):
            response = requests.Response()
            response.status_code = 200
            response._content = json.dumps(self.payloads.pop(0)).encode()
            response.url = request.url
            response.request = request
            return response
        def close(self):
            pass

    def call(payloads, url="https://api.openai.com/v1/chat/completions"):
        session = requests.Session()
        session.mount("https://", Inert(payloads))
        for _ in range(len(payloads)):
            session.post(url, json={"model": "gpt-4o-mini", "messages": []})

    def chat(model, inp, out):
        return {"model": model, "usage": {"prompt_tokens": inp, "completion_tokens": out}}
    """
)


def run(body, tmp_path, **env):
    script = tmp_path / "program.py"
    script.write_text(PRELUDE + textwrap.dedent(body))
    environ = {
        key: value for key, value in os.environ.items()
        if not key.startswith("CLAWMETRY_")
    }
    # HOME stays as it is: moving it would hide a user-site ``requests``.
    # CLAWMETRY_HOME alone decides where the interceptor writes.
    environ.update(CLAWMETRY_HOME=str(tmp_path / "home"), PYTHONPATH=ROOT)
    environ.update(env)
    done = subprocess.run(
        [sys.executable, str(script)], env=environ, cwd=str(tmp_path),
        capture_output=True, text=True, timeout=120,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    out_file = os.path.join(environ["CLAWMETRY_HOME"], "intercepted.jsonl")
    out_file = tmp_path.__class__(out_file)
    events = []
    if out_file.is_file():
        events = [json.loads(line) for line in out_file.read_text().splitlines() if line]
    return json.loads(done.stdout.strip().splitlines()[-1]), events


def test_env_var_and_package_import_capture_a_call(tmp_path):
    result, events = run(
        """
        import clawmetry
        call([chat("gpt-4o-mini", 100, 20)])
        print(json.dumps({"loaded": "clawmetry.interceptor" in sys.modules}))
        """,
        tmp_path, CLAWMETRY_TRACK="1", CLAWMETRY_SOURCE="billing-agent",
    )
    assert result == {"loaded": True}
    assert len(events) == 1
    event = events[0]
    assert event["type"] == "llm_call" and event["library"] == "requests"
    assert (event["input_tokens"], event["output_tokens"]) == (100, 20)
    assert event["source"] == "billing-agent"


@pytest.mark.parametrize("value", ["true", "YES", " 1 "])
def test_truthy_spellings_activate(tmp_path, value):
    result, events = run(
        """
        import clawmetry
        call([chat("gpt-4o-mini", 1, 1)])
        print(json.dumps({"loaded": "clawmetry.interceptor" in sys.modules}))
        """,
        tmp_path, CLAWMETRY_TRACK=value,
    )
    assert result == {"loaded": True} and len(events) == 1


@pytest.mark.parametrize(
    "env",
    [{}, {"CLAWMETRY_TRACK": "0"}, {"CLAWMETRY_TRACK": ""},
     {"CLAWMETRY_TRACK": "1", "CLAWMETRY_NO_INTERCEPT": "1"}],
)
def test_no_activation_without_the_request_or_when_opted_out(tmp_path, env):
    result, events = run(
        """
        import clawmetry
        call([chat("gpt-4o-mini", 100, 20)])
        print(json.dumps({"loaded": "clawmetry.interceptor" in sys.modules}))
        """,
        tmp_path, **env,
    )
    assert result == {"loaded": False}
    assert events == []


def test_stats_reconcile_with_the_written_calls(tmp_path):
    result, events = run(
        """
        import clawmetry.track
        import clawmetry.track  # idempotent
        before = clawmetry.track.get_stats()
        call([chat("gpt-4o-mini", 100, 20), chat("gpt-4o-mini", 300, 50),
              chat("gpt-4o-mini", 0, 0)])
        print(json.dumps({"before": before, "after": clawmetry.track.get_stats()}))
        """,
        tmp_path,
    )
    before, after = result["before"], result["after"]
    assert before["calls"] == 0 and before["cost_usd"] == 0.0
    calls = [event for event in events if event["type"] == "llm_call"]
    assert len(calls) == 3 == after["calls"]
    assert after["input_tokens"] == 400 == sum(e["input_tokens"] for e in calls)
    assert after["output_tokens"] == 70 == sum(e["output_tokens"] for e in calls)
    assert after["total_tokens"] == 470
    # The call that reported no usage has no price: it is counted apart, not
    # added in as a zero.
    priced = [e["cost_usd"] for e in calls if "cost_usd" in e]
    assert len(priced) == 2 == after["priced_calls"]
    assert after["unpriced_calls"] == 1
    assert after["cost_usd"] == pytest.approx(sum(priced), abs=1e-9)
    assert after["cost_usd"] > 0
    assert after["dropped"] == 0 and after["since"]


def test_reset_starts_again_from_zero(tmp_path):
    result, _ = run(
        """
        import clawmetry.track
        call([chat("gpt-4o-mini", 100, 20)])
        clawmetry.track.reset_stats()
        zero = clawmetry.track.get_stats()
        call([chat("gpt-4o-mini", 5, 5)])
        print(json.dumps({"zero": zero, "after": clawmetry.track.get_stats()}))
        """,
        tmp_path,
    )
    assert result["zero"]["calls"] == 0 and result["zero"]["cost_usd"] == 0.0
    assert result["after"]["calls"] == 1 and result["after"]["total_tokens"] == 10


def test_an_unwritable_output_is_counted_as_dropped_and_never_raises(tmp_path):
    (tmp_path / "blocked").write_text("a file where the data directory should be")
    result, events = run(
        """
        import clawmetry.track
        call([chat("gpt-4o-mini", 100, 20)])
        print(json.dumps(clawmetry.track.get_stats()))
        """,
        tmp_path, CLAWMETRY_HOME=str(tmp_path / "blocked"),
    )
    assert events == []
    assert result["calls"] == 0 and result["dropped"] == 1


def test_counters_ignore_malformed_events_and_keep_unknown_cost_apart():
    from clawmetry import interceptor_stats as stats

    stats.reset()
    try:
        for event in (None, "x", {}, {"type": "other"}, {"type": "external_api_call"},
                      {"type": "tts_call", "cost_usd": 0.5},
                      {"type": "llm_call", "input_tokens": "9", "output_tokens": -4,
                       "cost_usd": float("nan")},
                      {"type": "llm_call", "input_tokens": 2, "output_tokens": 3,
                       "cost_usd": 0.0, "reasoning_tokens": True}):
            stats.record(event)
        got = stats.snapshot()
    finally:
        stats.reset()
    assert (got["calls"], got["tts_calls"], got["external_calls"]) == (2, 1, 1)
    assert (got["input_tokens"], got["output_tokens"], got["total_tokens"]) == (2, 3, 5)
    assert (got["priced_calls"], got["unpriced_calls"]) == (1, 1)
    assert got["reasoning_tokens"] == 0 and got["cost_usd"] == 0.5


@pytest.mark.parametrize("value", ["1", "TRUE"])
def test_reading_stats_never_activates_when_opted_out(tmp_path, value):
    result, events = run(
        """
        import clawmetry.track
        first = clawmetry.track.get_stats()
        clawmetry.track.reset_stats()
        call([chat("gpt-4o-mini", 100, 20)])
        print(json.dumps({"loaded": "clawmetry.interceptor" in sys.modules,
                          "calls": clawmetry.track.get_stats()["calls"],
                          "first": first["calls"]}))
        """,
        tmp_path, CLAWMETRY_NO_INTERCEPT=value,
    )
    assert result == {"loaded": False, "calls": 0, "first": 0}
    assert events == []
