# Track any SDK agent — out-loop cost attribution

The runtimes above all write sessions to disk. Your own **production agent** — the one you built on the OpenAI Agents SDK, LangChain, the Vercel AI SDK, LlamaIndex, E2B, or a plain `httpx` loop — doesn't. ClawMetry's zero-config interceptor still captures its LLM calls (cost, tokens, latency, errors) by monkey-patching `httpx`/`requests`:

```python
import clawmetry.track            # activate the interceptor
clawmetry.track.set_source("support-agent")   # name this product

# ...your agent runs as normal; every LLM call is now tracked + attributed.
```

`set_source()` (or the `CLAWMETRY_SOURCE=support-agent` env var) tags each call with a **named source**, so every product you run shows up as its own first-class, cost-attributable line in the dashboard's **🔌 Out-loop sources** card on Overview — calls, providers, latency, error rate per agent. No source set? The calls are still tracked; the card just stays hidden.

```bash
CLAWMETRY_SOURCE=billing-agent python my_agent.py
```

This is the same data layer the runtime adapters feed (DuckDB → cloud snapshot), so out-loop sources sync to the cloud dashboard the same as everything else, E2E-encrypted.


## Which endpoints count as model calls

Calls to Anthropic, OpenAI, Azure OpenAI, Google and OpenRouter are recognised by host. So is `platform.openinfer.io`. Anything else is recorded as a plain external call, with no model or tokens, unless you name it:

```bash
# host[:port][=name], comma separated
CLAWMETRY_INTERCEPT_LLM_HOSTS="llm.internal:8000=vllm,gateway.corp" python my_agent.py
```

A named host must speak the OpenAI API. Only its model calls are read (`/chat/completions`, `/responses`, `/completions`, `/embeddings`); other paths on the same host stay external calls. The name is what the calls are recorded under; without one they are recorded as `openai-compatible`. The names of the built-in providers cannot be reused.

A call whose model name matches no known model and no known provider (a private or fine-tuned name, for example) is also recorded **without a cost** and counts as unpriced. It used to carry a generic per-token rate.

Calls to a named host, and to `platform.openinfer.io`, are recorded with their model and token counts and **without a cost**: a model served by your own or a third-party endpoint does not cost what the vendor that named the model charges. They count as unpriced in `clawmetry.track.get_stats()`.
