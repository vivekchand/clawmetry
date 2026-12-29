"""Guard the measured Harness panels and navigation."""
import json
import os
import re

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TAB = os.path.join(REPO, "clawmetry", "templates", "tabs", "harness.html")
APP_JS = os.path.join(REPO, "clawmetry", "static", "js", "app.js")
DASHBOARD = os.path.join(REPO, "dashboard.py")
EN_JSON = os.path.join(REPO, "clawmetry", "static", "locales", "en.json")


def _read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def test_harness_keeps_measured_panels():
    html = _read(TAB)
    for panel in ("repo-readiness", "claude-coverage", "harness-extras-label", "harness-container"):
        assert f'id="{panel}"' in html


def test_harness_nav_visible_except_for_otlp():
    js = _read(APP_JS)
    m = re.search(r"function _cmRefreshHarnessNav\(\)\s*\{(.*?)\n\}", js, re.S)
    assert m, "app.js lost _cmRefreshHarnessNav"
    body = m.group(1)
    assert "nav.style.display = _cmIsOtlpRuntime(_cmRuntimeFilter()) ? 'none' : '';" in body
    # the nav element itself must not ship pre-hidden either
    dash = _read(DASHBOARD)
    el = re.search(r'<div[^>]*id="left-nav-harness"[^>]*>', dash)
    assert el, "dashboard.py lost the left-nav-harness entry"
    assert "display:none" not in el.group(0), "left-nav-harness must render visible by default"


def test_nav_label_and_i18n_key():
    dash = _read(DASHBOARD)
    assert 'data-i18n="nav.harness"' in dash
    with open(EN_JSON, encoding="utf-8") as fh:
        en = json.load(fh)
    assert en.get("nav.harness") == "Harness"


def test_no_em_dashes_in_harness_copy():
    html = _read(TAB)
    assert "—" not in html, "em-dash found in user-facing Harness copy (banned)"
