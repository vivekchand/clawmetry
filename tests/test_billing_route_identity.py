"""Configured route identity must not invent plan coverage.

AC-PROM-008.1: preserve unknown or conflicting configured billing evidence.
"""
import importlib

import pytest


def configured(url, **extra):
    return {"security": {"auth": {"selectedType": "openai"}},
            "model": {"name": "owned-model"},
            "modelProviders": {"openai": [{"id": "owned-model", "baseUrl": url}]}, **extra}


def detect(monkeypatch, tmp_path, settings, environment=""):
    sync = importlib.import_module("clawmetry.sync")
    monkeypatch.setattr(sync, "_bm_read_json", lambda path: settings)
    monkeypatch.setattr(sync, "_bm_env", lambda name: environment if name == "OPENAI_BASE_URL" else "")
    monkeypatch.setattr(sync, "_bm_env_has_keyname", lambda *a, **k: False)
    return sync._detect_billing_qwen(tmp_path)


@pytest.mark.parametrize("url", [
    "https://coding.dashscope.aliyuncs.com.evil.invalid/v1",
    "https://evil.invalid/coding.dashscope.aliyuncs.com/v1",
    "https://evil.invalid/?next=coding.dashscope.aliyuncs.com",
    "https://coding.dashscope.aliyuncs.com@evil.invalid/v1",
    "http://coding.dashscope.aliyuncs.com/v1",
    "https://coding.dashscope.aliyuncs.com:444/v1",
    "https://coding.dashscope.aliyuncs.com:bad/v1",
    "https://coding.dashscope.aliyuncs.com\n/v1",
])
def test_lookalike_or_unqualified_urls_do_not_claim_subscription(monkeypatch, tmp_path, url):
    assert detect(monkeypatch, tmp_path, configured(url))["mode"] != "subscription"


@pytest.mark.parametrize("host", ["coding.dashscope.aliyuncs.com", "coding-intl.dashscope.aliyuncs.com"])
@pytest.mark.parametrize("source", ["active-model", "environment"])
def test_exact_official_route_positive(monkeypatch, tmp_path, host, source):
    url = "https://" + host + "/v1"
    result = detect(monkeypatch, tmp_path, configured(url) if source == "active-model" else {},
                    url if source == "environment" else "")
    assert result["mode"] == "subscription"
    assert result["label"] == "Qwen Coding Plan"


@pytest.mark.parametrize("inactive", ["notes", "provider", "model"])
def test_unrelated_or_inactive_coding_urls_do_not_change_active_api_route(monkeypatch, tmp_path, inactive):
    settings = configured("https://api.example.invalid/v1")
    coding = {"id": "unused", "baseUrl": "https://coding.dashscope.aliyuncs.com/v1"}
    if inactive == "notes":
        settings["modelProviders"]["openai"][0]["description"] = coding["baseUrl"]
    elif inactive == "provider":
        settings["modelProviders"]["anthropic"] = [coding]
    else:
        settings["modelProviders"]["openai"].append(coding)
    assert detect(monkeypatch, tmp_path, settings)["mode"] == "metered"


@pytest.mark.parametrize("case", ["conflict", "duplicate", "no-selection", "oversized-list", "oversized-url"])
def test_unresolved_route_is_explicitly_unknown(monkeypatch, tmp_path, case):
    settings = configured("https://coding.dashscope.aliyuncs.com/v1")
    environment = ""
    if case == "conflict":
        environment = "https://api.example.invalid/v1"
    elif case == "duplicate":
        settings["modelProviders"]["openai"].append({"id": "owned-model", "baseUrl": "https://api.example.invalid/v1"})
    elif case == "no-selection":
        settings.pop("model")
    elif case == "oversized-list":
        settings["modelProviders"]["openai"] *= 129
    else:
        settings["modelProviders"]["openai"][0]["baseUrl"] += "x" * 4096
    assert detect(monkeypatch, tmp_path, settings, environment)["mode"] == "unknown"


def test_selected_oauth_is_not_overridden_by_unused_coding_route(monkeypatch, tmp_path):
    settings = configured("https://coding.dashscope.aliyuncs.com/v1")
    settings["security"]["auth"]["selectedType"] = "qwen-oauth"
    result = detect(monkeypatch, tmp_path, settings)
    assert result["label"] == "Qwen OAuth"


def test_absent_route_keeps_metered_auth_and_unknown_without_auth(monkeypatch, tmp_path):
    assert detect(monkeypatch, tmp_path, {"security": {"auth": {"selectedType": "openai"}}})["mode"] == "metered"
    assert detect(monkeypatch, tmp_path, {})["mode"] == "unknown"


@pytest.mark.parametrize("value", [None, False, 0, [], {}, ""])
@pytest.mark.parametrize("field", ["security", "auth", "selectedType"])
def test_declared_auth_shape_preserves_true_headless_absence(monkeypatch, tmp_path, value, field):
    settings = ({"security": value} if field == "security" else
                {"security": {"auth": value}} if field == "auth" else
                {"security": {"auth": {"selectedType": value}}})
    expected = "subscription" if field in ("security", "auth") and type(value) is dict else "unknown"
    assert detect(monkeypatch, tmp_path, settings, "https://coding.dashscope.aliyuncs.com/v1")["mode"] == expected
