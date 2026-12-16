"""Streamed and Responses usage through patched httpx clients (P-020).

AC-OBS-SDK-USAGE-001, httpx half. unittest-style on purpose: the only CI job
that installs httpx has no pytest, and a file that cannot run there would be
listed in a workflow and never executed. pytest collects it too.
"""
import asyncio
import gzip
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    import httpx
except ImportError:  # pragma: no cover - the CI step that runs this has it
    httpx = None

from sdk_usage_streams import (  # noqa: E402
    ANTHROPIC, ANTHROPIC_STREAM, CHAT_STREAM, OPENAI, RESPONSES,
    RESPONSES_STREAM, pieces,
)

if httpx is not None:
    class _Sync(httpx.SyncByteStream):
        def __init__(self, chunks, fail=False):
            self.chunks, self.fail, self.closed = chunks, fail, 0

        def __iter__(self):
            for i, chunk in enumerate(self.chunks):
                if self.fail and i == 2:
                    raise httpx.ReadError("reset")
                yield chunk

        def close(self):
            self.closed += 1

    class _Async(httpx.AsyncByteStream):
        def __init__(self, chunks):
            self.chunks, self.closed = chunks, 0

        async def __aiter__(self):
            for chunk in self.chunks:
                yield chunk

        async def aclose(self):
            self.closed += 1


def _client(stream_obj, headers=None):
    return httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, headers=headers or {}, stream=stream_obj)))


@unittest.skipIf(httpx is None, "httpx is not installed")
class HttpxUsage(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="cm-usage-")
        self._env = {k: os.environ.get(k) for k in ("CLAWMETRY_HOME", "CLAWMETRY_NO_INTERCEPT")}
        os.environ["CLAWMETRY_HOME"] = self.home
        os.environ.pop("CLAWMETRY_NO_INTERCEPT", None)
        loaded = sys.modules.get("clawmetry.interceptor")
        self.ours = loaded is None or not (loaded._patched_requests or loaded._patched_httpx)
        # Unpatched at this point, so these are httpx's own methods; tearDown
        # puts them back so nothing else in the process runs through the patch.
        self._sends = (httpx.Client.send, httpx.AsyncClient.send)
        try:
            import requests
            self._requests_send = requests.Session.send
        except ImportError:
            self._requests_send = None
        from clawmetry import interceptor
        self.interceptor = interceptor
        self.assertTrue(interceptor.activate()["httpx"])

    def tearDown(self):
        if self.ours:
            httpx.Client.send, httpx.AsyncClient.send = self._sends
            if self._requests_send is not None:
                import requests
                requests.Session.send = self._requests_send
            self.interceptor._patched_httpx = False
            self.interceptor._patched_requests = False
        for key, value in self._env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(self.home, ignore_errors=True)

    def events(self):
        path = os.path.join(self.home, "intercepted.jsonl")
        if not os.path.isfile(path):
            return []
        with open(path) as handle:
            rows = [json.loads(line) for line in handle if line.strip()]
        return [row for row in rows if row.get("type") == "llm_call"]

    def test_a_body_read_by_a_hook_is_recorded_at_once_and_complete(self):
        """A response hook that reads the body leaves no stream to watch. The
        call used to appear only after a collector pass, or never."""
        client = httpx.Client(
            transport=httpx.MockTransport(lambda request: httpx.Response(
                200, stream=_Sync(pieces(CHAT_STREAM, 17)))),
            event_hooks={"response": [lambda response: response.read()]})
        with client.stream("POST", OPENAI, json={"model": "gpt-4o-mini", "stream": True}) as response:
            self.assertEqual(response.read(), CHAT_STREAM)
        (event,) = self.events()
        self.assertEqual((event["input_tokens"], event["output_tokens"]), (120, 30))
        self.assertTrue(event["streamed"])
        self.assertNotIn("stream_complete", event)

    def test_tap_classes_are_built_once(self):
        from clawmetry import interceptor_stream as taps
        self.assertIs(taps._httpx_taps()["sync"], taps._httpx_taps()["sync"])

    def test_stream_is_untouched_and_accounted(self):
        for url, stream, expect in (
            (OPENAI, CHAT_STREAM, (120, 30)),
            (RESPONSES, RESPONSES_STREAM, (200, 40)),
            (ANTHROPIC, ANTHROPIC_STREAM, (50, 77)),
        ):
            with self.subTest(url=url):
                before = len(self.events())
                chunks = pieces(stream, 9)
                inner = _Sync(chunks)
                with _client(inner) as client:
                    with client.stream("POST", url, json={"model": "gpt-4o-mini"}) as response:
                        self.assertEqual(len(self.events()), before)  # not read ahead
                        self.assertEqual(list(response.iter_raw()), chunks)
                event = self.events()[-1]
                self.assertEqual(len(self.events()), before + 1)
                self.assertEqual((event["input_tokens"], event["output_tokens"]), expect)
                self.assertIs(event["streamed"], True)
                self.assertNotIn("stream_complete", event)
                self.assertEqual(event["library"], "httpx")
                self.assertGreater(event["cost_usd"], 0)
                self.assertEqual(inner.closed, 1)

    def test_iter_lines_delivers_the_same_text(self):
        with _client(_Sync(pieces(CHAT_STREAM, 5))) as client:
            with client.stream("POST", OPENAI, json={"model": "gpt-4o-mini"}) as response:
                lines = list(response.iter_lines())
        self.assertEqual(lines, CHAT_STREAM.decode().splitlines())
        self.assertEqual(self.events()[0]["cache_read_tokens"], 100)

    def test_non_streaming_responses_reply_is_counted(self):
        transport = httpx.MockTransport(lambda request: httpx.Response(200, json={
            "model": "gpt-4o-mini", "usage": {"input_tokens": 9, "output_tokens": 4}}))
        with httpx.Client(transport=transport) as client:
            client.post(RESPONSES, json={"model": "gpt-4o-mini"})
        (event,) = self.events()
        self.assertEqual((event["input_tokens"], event["output_tokens"]), (9, 4))
        self.assertNotIn("streamed", event)

    def test_early_exit_and_error_each_write_one_incomplete_event(self):
        with _client(_Sync(pieces(ANTHROPIC_STREAM, 9))) as client:
            with client.stream("POST", ANTHROPIC, json={"model": "m"}) as response:
                next(response.iter_raw())
        with _client(_Sync(pieces(ANTHROPIC_STREAM, 9), fail=True)) as client:
            with self.assertRaises(httpx.ReadError):
                with client.stream("POST", ANTHROPIC, json={"model": "m"}) as response:
                    list(response.iter_raw())
        first, second = self.events()
        self.assertIs(first["stream_complete"], False)
        self.assertIs(second["stream_complete"], False)

    def test_compressed_stream_is_passed_through_and_unreported(self):
        packed = pieces(gzip.compress(CHAT_STREAM), 16)
        with _client(_Sync(packed), {"content-encoding": "gzip"}) as client:
            with client.stream("POST", OPENAI, json={"model": "gpt-4o-mini"}) as response:
                self.assertEqual(list(response.iter_raw()), packed)
        (event,) = self.events()
        self.assertIs(event["usage_reported"], False)
        self.assertNotIn("cost_usd", event)

    def test_compatible_endpoint_is_a_model_call_sync_and_async(self):
        """P-048: an OpenAI-compatible host from the compatibility contract."""
        url = "https://platform.openinfer.io/v1/chat/completions"
        body = json.dumps({"model": "llama-3.3-70b", "usage": {
            "prompt_tokens": 310, "completion_tokens": 42}}).encode()
        reply = _client(_Sync([body])).post(url, json={"model": "llama-3.3-70b"})
        self.assertEqual(reply.content, body)

        async def go():
            transport = httpx.MockTransport(
                lambda request: httpx.Response(200, stream=_Async(pieces(CHAT_STREAM, 9))))
            async with httpx.AsyncClient(transport=transport) as client:
                async with client.stream("POST", url, json={"model": "m", "stream": True}) as r:
                    return b"".join([chunk async for chunk in r.aiter_raw()])

        self.assertEqual(asyncio.run(go()), CHAT_STREAM)
        with _client(_Sync(pieces(CHAT_STREAM, 9))).stream(
                "POST", url, json={"model": "m", "stream": True}) as r:
            self.assertEqual(b"".join(r.iter_raw()), CHAT_STREAM)

        async def whole_async():
            transport = httpx.MockTransport(lambda request: httpx.Response(200, content=body))
            async with httpx.AsyncClient(transport=transport) as client:
                return (await client.post(url, json={"model": "llama-3.3-70b"})).content

        self.assertEqual(asyncio.run(whole_async()), body)
        whole, streamed, streamed_sync, whole_async_event = self.events()
        self.assertEqual((streamed_sync["input_tokens"], whole_async_event["input_tokens"]), (120, 310))
        for event in (whole, streamed, streamed_sync, whole_async_event):
            self.assertEqual(event["provider"], "openinfer")
            self.assertEqual(event["endpoint_host"], "platform.openinfer.io")
            self.assertNotIn("cost_usd", event)
        self.assertEqual((whole["input_tokens"], whole["output_tokens"]), (310, 42))
        self.assertEqual((streamed["input_tokens"], streamed["output_tokens"]), (120, 30))

    def test_async_stream_is_untouched_and_accounted(self):
        chunks = pieces(ANTHROPIC_STREAM, 9)
        inner = _Async(chunks)

        async def go():
            transport = httpx.MockTransport(lambda request: httpx.Response(200, stream=inner))
            async with httpx.AsyncClient(transport=transport) as client:
                async with client.stream("POST", ANTHROPIC, json={"model": "m"}) as response:
                    return [chunk async for chunk in response.aiter_raw()]

        self.assertEqual(asyncio.run(go()), chunks)
        (event,) = self.events()
        self.assertEqual(
            (event["input_tokens"], event["output_tokens"], event["cache_read_tokens"]),
            (50, 77, 4000))
        self.assertEqual(event["library"], "httpx.async")
        self.assertEqual(inner.closed, 1)

    def test_httpx_sync_and_async_double_tap_on_redirect_records_once(self):
        from clawmetry import interceptor_stream as taps
        dup_sync = []
        with _client(_Sync(pieces(CHAT_STREAM, 11))).stream(
                "POST", OPENAI, json={"model": "gpt-4o-mini"}) as response:
            taps.tap_httpx(
                response,
                taps.Recorder("openai", lambda *a: dup_sync.append(a)),
            )
            self.assertEqual(b"".join(response.iter_raw()), CHAT_STREAM)
        self.assertEqual(dup_sync, [])
        self.assertEqual(len(self.events()), 1)
        self.assertEqual(self.events()[0]["input_tokens"], 120)

        dup_async = []

        async def go():
            transport = httpx.MockTransport(
                lambda request: httpx.Response(200, stream=_Async(pieces(ANTHROPIC_STREAM, 11)))
            )
            async with httpx.AsyncClient(transport=transport) as client:
                async with client.stream("POST", ANTHROPIC, json={"model": "m"}) as response:
                    taps.tap_httpx_async(
                        response,
                        taps.Recorder("anthropic", lambda *a: dup_async.append(a)),
                    )
                    return b"".join([chunk async for chunk in response.aiter_raw()])

        self.assertEqual(asyncio.run(go()), ANTHROPIC_STREAM)
        self.assertEqual(dup_async, [])
        self.assertEqual(len(self.events()), 2)
        self.assertEqual(
            (self.events()[1]["input_tokens"], self.events()[1]["output_tokens"]),
            (50, 77),
        )


if __name__ == "__main__":
    unittest.main()
