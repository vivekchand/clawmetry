"""Tests for clawmetry.interceptor — zero-config HTTP interceptor."""
import json
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def temp_openclaw_dir(tmp_path, monkeypatch):
    """Send every event these tests write to a temp directory.

    The interceptor writes under ``CLAWMETRY_HOME``. This fixture used to set
    only ``CLAWMETRY_OPENCLAW_DIR``, which the writer stopped reading when the
    output moved, so each run appended fake calls to the developer's real
    ``~/.clawmetry/intercepted.jsonl`` and the daemon ingested them.
    """
    monkeypatch.setenv("CLAWMETRY_OPENCLAW_DIR", str(tmp_path))
    monkeypatch.setenv("CLAWMETRY_HOME", str(tmp_path))
    monkeypatch.delenv("CLAWMETRY_INTERCEPT_LLM_HOSTS", raising=False)
    return tmp_path


def test_events_never_reach_the_real_data_directory(tmp_path):
    from clawmetry import interceptor as ci
    assert ci._get_output_file() == Path(tmp_path) / "intercepted.jsonl"
    assert Path.home() not in ci._get_output_file().parents


def _fresh_interceptor(tmp_path):
    """Import interceptor in a fresh state by re-importing with patching reset."""
    import importlib
    import clawmetry.interceptor as ci
    # Reset patch state so tests are independent
    ci._patched_httpx = False
    ci._patched_requests = False
    importlib.reload(ci)
    return ci


class TestUrlDetection:
    def test_anthropic(self):
        from clawmetry import interceptor as ci
        assert ci._is_llm_url("https://api.anthropic.com/v1/messages") is True

    def test_openai(self):
        from clawmetry import interceptor as ci
        assert ci._is_llm_url("https://api.openai.com/v1/chat/completions") is True

    def test_google(self):
        from clawmetry import interceptor as ci
        assert ci._is_llm_url("https://generativelanguage.googleapis.com/v1beta/models/gemini-1.5-pro:generateContent") is True

    def test_openrouter(self):
        from clawmetry import interceptor as ci
        assert ci._is_llm_url("https://openrouter.ai/api/v1/chat/completions") is True

    def test_non_llm(self):
        from clawmetry import interceptor as ci
        assert ci._is_llm_url("https://example.com/api") is False
        assert ci._is_llm_url("https://github.com") is False
        assert ci._is_llm_url("") is False


class TestProviderDetection:
    def test_providers(self):
        from clawmetry import interceptor as ci
        assert ci._detect_provider("https://api.anthropic.com/v1/messages") == "anthropic"
        assert ci._detect_provider("https://api.openai.com/v1/chat") == "openai"
        assert ci._detect_provider("https://generativelanguage.googleapis.com") == "google"
        assert ci._detect_provider("https://openrouter.ai/api/v1") == "openrouter"


class TestModelExtraction:
    def test_from_body(self):
        from clawmetry import interceptor as ci
        body = json.dumps({"model": "claude-3-5-sonnet-20241022"}).encode()
        assert ci._extract_model_from_body(body, "") == "claude-3-5-sonnet-20241022"

    def test_google_url_fallback(self):
        from clawmetry import interceptor as ci
        url = "https://generativelanguage.googleapis.com/v1beta/models/gemini-1.5-pro:generateContent"
        assert ci._extract_model_from_body(b"{}", url) == "gemini-1.5-pro"

    def test_missing_body(self):
        from clawmetry import interceptor as ci
        assert ci._extract_model_from_body(b"", "") is None

    def test_invalid_json(self):
        from clawmetry import interceptor as ci
        assert ci._extract_model_from_body(b"not-json", "") is None


class TestTokenExtraction:
    def test_anthropic(self):
        from clawmetry import interceptor as ci
        body = json.dumps({"usage": {"input_tokens": 1500, "output_tokens": 250}}).encode()
        usage = ci._extract_tokens_from_response(body, "anthropic")
        assert (usage["input_tokens"], usage["output_tokens"]) == (1500, 250)

    def test_openai(self):
        from clawmetry import interceptor as ci
        body = json.dumps({"usage": {"prompt_tokens": 200, "completion_tokens": 50}}).encode()
        usage = ci._extract_tokens_from_response(body, "openai")
        assert (usage["input_tokens"], usage["output_tokens"]) == (200, 50)

    def test_openrouter(self):
        from clawmetry import interceptor as ci
        body = json.dumps({"usage": {"prompt_tokens": 100, "completion_tokens": 30}}).encode()
        usage = ci._extract_tokens_from_response(body, "openrouter")
        assert (usage["input_tokens"], usage["output_tokens"]) == (100, 30)

    def test_google(self):
        from clawmetry import interceptor as ci
        body = json.dumps({"usageMetadata": {"promptTokenCount": 300, "candidatesTokenCount": 80}}).encode()
        usage = ci._extract_tokens_from_response(body, "google")
        assert (usage["input_tokens"], usage["output_tokens"]) == (300, 80)

    def test_empty_body(self):
        from clawmetry import interceptor as ci
        usage = ci._extract_tokens_from_response(b"", "anthropic")
        assert (usage["input_tokens"], usage["output_tokens"]) == (0, 0)
        assert usage["reported"] is False, "an empty reply reported no usage"


class TestCostEstimation:
    def test_claude_sonnet(self):
        from clawmetry import interceptor as ci
        cost = ci._estimate_cost("claude-3-5-sonnet-20241022", 1_000_000, 0)
        assert cost == pytest.approx(3.0)

    def test_gpt4o(self):
        from clawmetry import interceptor as ci
        cost = ci._estimate_cost("gpt-4o", 1_000_000, 0)
        assert cost == pytest.approx(2.5)

    def test_unknown_model(self):
        from clawmetry import interceptor as ci
        assert ci._estimate_cost("unknown-model-xyz", 1000, 500) is None

    def test_unknown_model_with_cache_counters(self):
        from clawmetry import interceptor as ci
        assert ci._estimate_cost_with_cache("unknown-model-xyz", "", 1000, 500, 200, 0) is None
        assert ci._estimate_cost_with_cache("unknown-model-xyz", "groq", 1000, 500, 200, 0) is None

    @pytest.mark.parametrize("provider", ["openai", "anthropic", "azure-openai", "openrouter", ""])
    @pytest.mark.parametrize("model", ["acme-private-7", "text-embedding-3-small", "gpt-4o-mini", "claude-next"])
    def test_cache_counters_do_not_decide_whether_a_call_has_a_price(self, provider, model):
        """One model at one endpoint: priced on every call or on none."""
        from clawmetry import interceptor as ci
        url = "https://api.openai.com/v1/chat/completions"
        plain = ci._build_event(provider, url, model, 1000, 500, 1.0, 200, "requests")
        cached = ci._build_event(provider, url, model, 1000, 500, 1.0, 200, "requests",
                                 cache_read_tokens=200)
        assert ("cost_usd" in plain) is ("cost_usd" in cached)
        assert ("cost_usd" in plain) is (model in ("gpt-4o-mini", "claude-next"))

    def test_when_the_basis_cannot_be_read_no_price_is_given(self, monkeypatch):
        from clawmetry import interceptor as ci, providers_pricing

        def boom(*a, **k):
            raise RuntimeError("table unavailable")
        monkeypatch.setattr(providers_pricing, "rate_basis", boom)
        assert ci._is_generic_rate("o3") is True
        assert ci._estimate_cost("o3", 1000, 500) is None
        assert ci._estimate_cost("gpt-4o", 1_000_000, 0) == pytest.approx(2.5), "own table unaffected"

    @pytest.mark.parametrize("odd", [None, "", 7, b"x", [], "x" * 100000])
    def test_the_basis_check_never_raises(self, odd):
        from clawmetry import interceptor as ci
        assert ci._is_generic_rate(odd) in (True, False)

    @pytest.mark.parametrize("model", ["o3", "grok-2", "gemini-2.5-pro", "gpt-5", "gpt-9-not-listed",
                                       "claude-next", "mistral-large-latest"])
    def test_a_recognised_model_is_priced_as_before(self, model):
        from clawmetry import interceptor as ci
        from clawmetry.providers_pricing import estimate_event_cost_usd, provider_for_model, rate_basis
        assert rate_basis(provider_for_model(model), model)[2] in ("model", "provider_baseline")
        got = ci._estimate_cost(model, 1000, 500)
        assert got and got > 0
        if not any(k in model.lower() for k in ci._PRICING):
            assert got == pytest.approx(estimate_event_cost_usd(model, 1000, 500))

    def test_a_recognised_provider_keeps_its_cache_price(self):
        from clawmetry import interceptor as ci
        assert ci._estimate_cost_with_cache("claude-next", "anthropic", 1000, 500, 200, 0) > 0
        assert ci._estimate_cost_with_cache("gpt-9-not-listed", "openai", 1000, 500, 200, 0) > 0

    def test_a_local_model_carries_no_cost(self):
        from clawmetry import interceptor as ci
        assert ci._estimate_cost("llama3:8b", 1000, 500) is None

    def test_an_unidentified_model_is_an_unpriced_call(self):
        from clawmetry import interceptor as ci
        event = ci._build_event("openai", "https://api.openai.com/v1/chat/completions",
                                "unknown-model-xyz", 1000, 500, 10.0, 200, "requests")
        assert "cost_usd" not in event
        assert event["input_tokens"] == 1000 and event["model"] == "unknown-model-xyz"
        cached = ci._build_event("groq", "https://api.groq.com/openai/v1/chat/completions",
                                 "unknown-model-xyz", 1000, 500, 10.0, 200, "requests",
                                 cache_read_tokens=200)
        assert "cost_usd" not in cached

    def test_zero_tokens(self):
        from clawmetry import interceptor as ci
        assert ci._estimate_cost("gpt-4o", 0, 0) is None


class TestEventWriting:
    def test_write_and_read(self, tmp_path):
        from clawmetry import interceptor as ci
        event = ci._build_event("anthropic", "https://api.anthropic.com/v1/messages", "claude-3-5-sonnet-20241022", 1500, 250, 523.4, 200, "httpx")
        ci._write_event(event)

        out = Path(tmp_path) / "intercepted.jsonl"
        assert out.exists()
        data = json.loads(out.read_text().strip())
        assert data["type"] == "llm_call"
        assert data["provider"] == "anthropic"
        assert data["model"] == "claude-3-5-sonnet-20241022"
        assert data["input_tokens"] == 1500
        assert data["output_tokens"] == 250
        assert data["total_tokens"] == 1750
        assert "cost_usd" in data
        assert data["library"] == "httpx"
        assert data["status_code"] == 200

    def test_write_without_model(self, tmp_path):
        from clawmetry import interceptor as ci
        event = ci._build_event("openai", "https://api.openai.com/v1/chat", None, 100, 50, 200.0, 200, "requests")
        ci._write_event(event)
        out = Path(tmp_path) / "intercepted.jsonl"
        data = json.loads(out.read_text().strip())
        assert "model" not in data
        assert "cost_usd" not in data


class TestActivate:
    def test_activate_returns_dict(self):
        from clawmetry import interceptor as ci
        result = ci.activate()
        assert isinstance(result, dict)
        assert "httpx" in result
        assert "requests" in result
        # Each is patched exactly when that library is installed here.
        import importlib.util
        for lib in ("httpx", "requests"):
            assert result[lib] is (importlib.util.find_spec(lib) is not None), lib

    def test_idempotent(self):
        from clawmetry import interceptor as ci
        r1 = ci.activate()
        r2 = ci.activate()
        assert r1 == r2
