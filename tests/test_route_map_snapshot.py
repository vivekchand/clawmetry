"""Route-map golden snapshot test (Refactor Phase 0 guardrail).

The full URL map of the dashboard app is a contract: a refactor PR that
moves code must not change it, and a PR that does change it must say so.
This test builds the app in default config (``detect_config`` with empty
args, the same construction the security audit used) and diffs
``app.url_map`` against the committed golden file
``tests/route_map_golden.txt``.

Regenerate the golden file after an intentional route change:

    python tests/gen_route_map.py

Golden format, one rule per line, sorted:

    METHODS RULE ENDPOINT

METHODS excludes HEAD and OPTIONS (Flask adds both automatically).
"""
import difflib
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

GOLDEN = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                      "route_map_golden.txt")


def build_app():
    import dashboard

    dashboard.detect_config(SimpleNamespace())
    return dashboard.app


def render_route_map(app):
    lines = []
    for rule in app.url_map.iter_rules():
        methods = "|".join(sorted(m for m in rule.methods
                                  if m not in ("HEAD", "OPTIONS")))
        lines.append(f"{methods} {rule.rule} {rule.endpoint}")
    lines.sort()
    return lines


def golden_lines():
    with open(GOLDEN, encoding="utf-8") as f:
        return [ln.rstrip("\n") for ln in f
                if ln.strip() and not ln.startswith("#")]


def test_route_map_matches_golden():
    actual = render_route_map(build_app())
    expected = golden_lines()
    if actual != expected:
        diff = "\n".join(list(difflib.unified_diff(
            expected, actual, fromfile="route_map_golden.txt",
            tofile="actual url_map", lineterm=""))[:80])
        raise AssertionError(
            "Route map changed. If this change is intentional, regenerate "
            "the golden file with `python tests/gen_route_map.py` and say "
            "so in the PR description.\n" + diff)
