"""Explicit operator-run real-work acceptance; no default machine discovery.

The operator first performs actual model work with the versioned SDK against an
owned receiver and supplies its receipt. CI does not fabricate a provider call.
Published-wheel and encrypted production proof remain additional release gates.
"""
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

import pytest


@pytest.fixture(scope="session", autouse=True)
def server():
    yield None


def test_actual_model_work_is_visible_in_costs_and_its_request():
    """
    AC-APP-COSTS-CORE-003.2: inspect actual exported work in the real local UI and trace.
    """
    base = os.environ.get("CLAWMETRY_COSTS_LIVE_BASE")
    receipt = os.environ.get("CLAWMETRY_COSTS_LIVE_RECEIPT")
    if not base or not receipt:
        pytest.skip("Operator-run proof requires an explicit owned receiver and actual model receipt.")
    assert urlsplit(base).hostname in ("127.0.0.1", "localhost"), "This check only uses the explicitly owned local receiver"
    evidence = json.loads(Path(receipt).read_text())
    from playwright.sync_api import sync_playwright, expect
    from clawmetry.custom_operations import application_key
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page()
        try:
            page.goto(base + "/?runtime=" + application_key(evidence["service"]) + "#usage", wait_until="domcontentloaded")
            expect(page.locator("#app-costs-results")).to_contain_text(evidence["model"], timeout=30000)
            expect(page.locator("#app-costs-status")).to_be_visible()
            expect(page.locator("#app-costs-status")).to_contain_text("Earlier calls in this period may be unavailable")
            page.get_by_role("button", name="Open request", exact=True).first.click()
            expect(page.locator("#trace-treegantt .trace-row")).to_have_count(2, timeout=30000)
            expect(page.locator("#trace-list")).to_be_hidden()
        finally:
            browser.close()
