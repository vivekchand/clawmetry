"""
Tests for clawmetry.track (GH #374 — zero-config HTTP interceptor).

Validates:
- Provider detection from URL
- Token / cost parsing from mock responses
- Accumulator totals after multiple calls
- Graceful handling of unknown models / missing usage fields
- Import is idempotent (safe to import multiple times)
"""
from __future__ import annotations

import json
import os
import sys
import unittest
from unittest.mock import patch

# Disable auto-patching during test collection so we control activation
os.environ["CLAWMETRY_NO_INTERCEPT"] = "1"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_anthropic_response(model: str, inp: int, out: int) -> bytes:
    return json.dumps({
        "model": model,
        "usage": {"input_tokens": inp, "output_tokens": out},
    }).encode()


def _make_openai_response(model: str, inp: int, out: int) -> bytes:
    return json.dumps({
        "model": model,
        "usage": {"prompt_tokens": inp, "completion_tokens": out},
    }).encode()


def _make_gemini_response(inp: int, out: int) -> bytes:
    return json.dumps({
        "model": "gemini-1.5-flash",
        "usageMetadata": {"promptTokenCount": inp, "candidatesTokenCount": out},
    }).encode()


# ---------------------------------------------------------------------------
# Provider detection
# ---------------------------------------------------------------------------

class TestProviderDetection(unittest.TestCase):
    def _detect(self, url: str):
        from clawmetry.providers_pricing import PROVIDER_MAP
        for hostname, info in PROVIDER_MAP.items():
            if hostname in url:
                return info["name"]
        return None

    def test_anthropic_detected(self):
        self.assertEqual(self._detect("https://api.anthropic.com/v1/messages"), "anthropic")

    def test_openai_detected(self):
        self.assertEqual(self._detect("https://api.openai.com/v1/chat/completions"), "openai")

    def test_gemini_detected(self):
        self.assertIsNotNone(self._detect("https://generativelanguage.googleapis.com/v1beta/models"))

    def test_groq_detected(self):
        self.assertEqual(self._detect("https://api.groq.com/openai/v1/chat/completions"), "groq")

    def test_mistral_detected(self):
        self.assertEqual(self._detect("https://api.mistral.ai/v1/chat/completions"), "mistral")

    def test_together_detected(self):
        self.assertIsNotNone(self._detect("https://api.together.xyz/v1/chat/completions"))

    def test_cohere_detected(self):
        self.assertIsNotNone(self._detect("https://api.cohere.com/v2/chat"))

    def test_unknown_returns_none(self):
        self.assertIsNone(self._detect("https://example.com/api"))

    def test_non_llm_api_returns_none(self):
        self.assertIsNone(self._detect("https://maps.googleapis.com/maps/api"))


# ---------------------------------------------------------------------------
# Token / cost parsing
# ---------------------------------------------------------------------------

class TestCostParsing(unittest.TestCase):
    def setUp(self):
        from clawmetry.providers_pricing import estimate_cost_usd
        self.estimate = estimate_cost_usd

    def test_anthropic_cost_positive(self):
        cost = self.estimate("anthropic", 1000, 500)
        self.assertGreater(cost, 0)

    def test_openai_cost_positive(self):
        cost = self.estimate("openai", 1000, 500)
        self.assertGreater(cost, 0)

    def test_zero_tokens_zero_cost(self):
        cost = self.estimate("anthropic", 0, 0)
        self.assertEqual(cost, 0.0)

    def test_gpt4o_mini_cheaper_than_gpt4o(self):
        mini = self.estimate("openai", 10000, 1000, model="gpt-4o-mini")
        full = self.estimate("openai", 10000, 1000, model="gpt-4o")
        self.assertLess(mini, full)

    def test_claude_haiku_cheaper_than_opus(self):
        haiku = self.estimate("anthropic", 10000, 1000, model="claude-3-5-haiku")
        opus = self.estimate("anthropic", 10000, 1000, model="claude-3-opus")
        self.assertLess(haiku, opus)

    def test_unknown_model_does_not_raise(self):
        # Should return a value >= 0 without raising
        try:
            cost = self.estimate("anthropic", 1000, 500, model="some-future-model-xyz")
            self.assertGreaterEqual(cost, 0.0)
        except Exception as e:
            self.fail(f"estimate_cost_usd raised unexpectedly: {e}")

    def test_unknown_provider_does_not_raise(self):
        try:
            cost = self.estimate("totally-unknown-provider", 1000, 500)
            self.assertGreaterEqual(cost, 0.0)
        except Exception as e:
            self.fail(f"estimate_cost_usd raised unexpectedly for unknown provider: {e}")

    def test_sanity_1k_tokens_under_10_cents(self):
        # Even the most expensive model (claude-3-opus, $75/1M out) should be < $0.10 for 1K tokens
        cost = self.estimate("anthropic", 1000, 1000, model="claude-3-opus")
        self.assertLess(cost, 0.10)


# ---------------------------------------------------------------------------
# From a provider reply to the counters
# ---------------------------------------------------------------------------

_URLS = {
    "anthropic": "https://api.anthropic.com/v1/messages",
    "openai": "https://api.openai.com/v1/chat/completions",
    "google": "https://generativelanguage.googleapis.com/v1beta/models/gemini-1.5-flash:generateContent",
}


class _Captured(unittest.TestCase):
    """Runs the capture path the patched clients run after a reply: read the
    usage, record the call. Events go to a temp directory, never to the
    developer's ``~/.clawmetry``."""

    def setUp(self):
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        self._env = patch.dict(os.environ, {"CLAWMETRY_HOME": self._tmp.name})
        self._env.start()
        from clawmetry import track
        track.reset_stats()

    def tearDown(self):
        from clawmetry import track
        track.reset_stats()
        self._env.stop()
        self._tmp.cleanup()

    def _record(self, provider: str, body: bytes, model=None):
        from clawmetry import interceptor
        self.assertEqual(interceptor._detect_provider(_URLS[provider]), provider)
        usage = interceptor._extract_tokens_from_response(body, provider)
        interceptor._record_llm_call(provider, _URLS[provider], model, 5.0, 200, "requests", usage)

    def _stats(self):
        from clawmetry.track import get_stats
        return get_stats()

    def _events(self):
        path = os.path.join(self._tmp.name, "intercepted.jsonl")
        if not os.path.isfile(path):
            return []
        with open(path, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh]


class TestResponseParsing(_Captured):
    def test_anthropic_tokens_recorded(self):
        self._record("anthropic", _make_anthropic_response("claude-3-5-sonnet-20241022", 1234, 456),
                     model="claude-3-5-sonnet-20241022")
        stats = self._stats()
        self.assertEqual((stats["calls"], stats["input_tokens"], stats["output_tokens"]), (1, 1234, 456))
        self.assertGreater(stats["cost_usd"], 0)
        self.assertEqual(stats["priced_calls"], 1)

    def test_openai_tokens_recorded(self):
        self._record("openai", _make_openai_response("gpt-4o", 500, 200), model="gpt-4o")
        stats = self._stats()
        self.assertEqual((stats["calls"], stats["input_tokens"], stats["output_tokens"]), (1, 500, 200))

    def test_gemini_tokens_recorded(self):
        self._record("google", _make_gemini_response(800, 300), model="gemini-1.5-flash")
        stats = self._stats()
        self.assertEqual((stats["calls"], stats["input_tokens"], stats["output_tokens"]), (1, 800, 300))

    def test_a_reply_with_no_usage_is_a_call_with_unknown_usage_not_zero_cost(self):
        for body in (b"{}", b"not-json"):
            self._record("anthropic", body, model="claude-3-5-sonnet-20241022")
        stats = self._stats()
        self.assertEqual(stats["calls"], 2)
        self.assertEqual(stats["usage_unreported_calls"], 2)
        self.assertEqual((stats["priced_calls"], stats["unpriced_calls"]), (0, 2))
        self.assertEqual(stats["cost_usd"], 0)
        self.assertTrue(all("cost_usd" not in e and e["usage_reported"] is False
                            for e in self._events()))

    def test_non_llm_url_is_not_a_model_call(self):
        from clawmetry import interceptor
        self.assertFalse(interceptor._is_llm_url("https://example.com/api"))
        self.assertEqual(self._stats()["calls"], 0)


class TestAccumulatorTotals(_Captured):
    def test_multiple_calls_accumulate(self):
        for _ in range(3):
            self._record("anthropic", _make_anthropic_response("claude-3-5-sonnet-20241022", 100, 50),
                         model="claude-3-5-sonnet-20241022")
        stats = self._stats()
        self.assertEqual((stats["calls"], stats["input_tokens"], stats["output_tokens"]), (3, 300, 150))
        self.assertGreater(stats["cost_usd"], 0)

    def test_multi_provider_accumulate(self):
        self._record("anthropic", _make_anthropic_response("claude-3-5-sonnet-20241022", 100, 50),
                     model="claude-3-5-sonnet-20241022")
        self._record("openai", _make_openai_response("gpt-4o", 200, 80), model="gpt-4o")
        self.assertEqual(self._stats()["calls"], 2)
        self.assertEqual(sorted(e["provider"] for e in self._events()), ["anthropic", "openai"])

    def test_reset_starts_again_from_zero(self):
        self._record("openai", _make_openai_response("gpt-4o", 200, 80), model="gpt-4o")
        from clawmetry import track
        track.reset_stats()
        self.assertEqual(self._stats()["calls"], 0)


# ---------------------------------------------------------------------------
# clawmetry.track module
# ---------------------------------------------------------------------------

class TestTrackModule(unittest.TestCase):
    def test_import_does_not_raise(self):
        """track.py must be importable without error (even with CLAWMETRY_NO_INTERCEPT=1)."""
        try:
            import importlib
            import clawmetry.track
            importlib.reload(clawmetry.track)
        except Exception as e:
            self.fail(f"import clawmetry.track raised: {e}")

    def test_get_stats_returns_dict(self):
        from clawmetry.track import get_stats
        stats = get_stats()
        # When NO_INTERCEPT=1 the interceptor is not patched but get_stats still returns a dict
        self.assertIsInstance(stats, dict)

    def test_import_idempotent(self):
        """Importing track.py multiple times must not raise."""
        try:
            import clawmetry.track  # noqa: F401
            import clawmetry.track  # noqa: F401
        except Exception as e:
            self.fail(f"double import raised: {e}")


# ---------------------------------------------------------------------------
# Graceful degradation (missing httpx / requests)
# ---------------------------------------------------------------------------

class TestGracefulDegradation(unittest.TestCase):
    """A missing HTTP library is reported as not patched and never raises."""

    def _without(self, library, patcher_name, flag):
        from clawmetry import interceptor
        was = getattr(interceptor, flag)
        setattr(interceptor, flag, False)
        try:
            with patch.dict(sys.modules, {library: None}):
                self.assertIs(getattr(interceptor, patcher_name)(), False)
            self.assertIs(getattr(interceptor, flag), False)
        finally:
            setattr(interceptor, flag, was)

    def test_patch_all_without_httpx_does_not_raise(self):
        self._without("httpx", "_patch_httpx", "_patched_httpx")

    def test_patch_all_without_requests_does_not_raise(self):
        self._without("requests", "_patch_requests", "_patched_requests")


if __name__ == "__main__":
    unittest.main()
