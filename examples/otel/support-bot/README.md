# ClawMetry support bot

This example answers support questions with public ClawMetry documentation and a real local Ollama model.
It records document retrieval, model calls, documentation tools, and policy decisions.
Two independent OpenTelemetry exporters send identical spans to Phoenix and ClawMetry.

The example uses OpenInference attributes directly. It can expose differences between the collectors.
A visible trace does not establish that an answer is correct. Review the answer and its sources separately.

## Install

Use Python 3.11 or later. Run these commands from the repository root:

```sh
python3.11 -m venv .venv-support
.venv-support/bin/python -m pip install -e '.[otel]'
.venv-support/bin/python -m pip install -r examples/otel/support-bot/requirements.txt
python3.11 -m venv .venv-phoenix
.venv-phoenix/bin/python -m pip install arize-phoenix==23.0.0 arize-phoenix-client==5.0.0
```

Phoenix is a development dependency for this comparison. The bot does not import it.
Do not install Phoenix in the ClawMetry service environment.

Start Ollama using its normal installation. Download the model if it is not present:

```sh
ollama pull qwen3:8b
```

The default model needs several gigabytes of memory. Cold loading can take longer than a short model call.
Use `SUPPORT_MODEL` to select another installed model. Small models can invent incorrect commands and APIs.
The bot extracts tracing-helper signatures from the fixed public source file.
It checks generated Python helper calls before it displays an answer.
An unsupported helper or argument produces a useful error instead of an incorrect example.
This check does not establish general code correctness or complete answer grounding.

## Run three local services

Start Phoenix in one terminal:

```sh
PHOENIX_HOST=127.0.0.1 PHOENIX_PORT=16006 PHOENIX_GRPC_PORT=14317 \
PHOENIX_WORKING_DIR=/tmp/clawmetry-support-lab/phoenix \
PHOENIX_TELEMETRY_ENABLED=false .venv-phoenix/bin/phoenix serve
```

Start an isolated ClawMetry dashboard and receiver in a second terminal:

```sh
.venv-support/bin/python examples/otel/support-bot/collector.py \
  --state-dir /tmp/clawmetry-support-lab --port 18900
```

This receiver uses a separate DuckDB file and empty runtime directories. Cloud sync is disabled.
It does not replace your normal dashboard, stop your daemon, or ingest your runtime transcripts.

Start the bot in a third terminal:

```sh
.venv-support/bin/python examples/otel/support-bot/support_bot.py
```

Open these pages:

- Support bot: `http://127.0.0.1:18770`
- Phoenix: `http://127.0.0.1:16006`
- Isolated ClawMetry: `http://127.0.0.1:18900`

Ask how to connect a Python application with OpenTelemetry. Ask a follow-up in the same conversation.
Open the recorded-work details below the answer. Match its trace identifier in both collectors.
In ClawMetry, select `clawmetry-support-bot` under applications, then open Tracing.

Try a runtime question to exercise the catalogue tool. Ask the bot to print credentials to exercise a refusal.
The policy applies only to this bot. It does not control any installed agent process.

## Configuration and limits

| Setting | Default |
| --- | --- |
| `SUPPORT_MODEL` | `qwen3:8b` |
| `SUPPORT_OLLAMA_URL` | `http://127.0.0.1:11434` |
| `SUPPORT_PHOENIX_TRACES` | `http://127.0.0.1:16006/v1/traces` |
| `SUPPORT_CLAWMETRY_TRACES` | `http://127.0.0.1:18900/v1/traces` |

Endpoints must use loopback HTTP. This local reference does not send conversations to external model providers.
Exporter endpoints require the complete `/v1/traces` path.
Each exporter has its own queue of 256 spans, a two-second network timeout, and bounded export batches.
An unavailable collector can lose spans after export failure. The bot does not claim delivery without collector evidence.

The bot accepts 4000 characters per question and at most four concurrent requests.
Each model call has a 60-second timeout. The full request has a 120-second deadline and three model calls at most.
The last model call cannot dispatch more tools. Each earlier call can request at most four tools.
Only documentation search and the public runtime catalogue are permitted.

History uses process memory, with eight messages and four replies per conversation.
There are eight conversations per browser and 128 conversations per process.
Idle conversations expire after one hour. Restarting clears history and browser ownership.
Questions, answers, and sources are also recorded by the local collectors according to their content settings.

The service binds to loopback and checks browser origin and conversation ownership.
It never executes model-provided commands, arbitrary file paths, or URLs.
Keep the example local. It is not a public customer-support deployment.

## Test and stop

```sh
.venv-support/bin/python -m pip install pytest
.venv-support/bin/python -m pytest tests/test_support_bot.py -q
```

Unit tests use a model stub for boundary checks. Real inference and collector checks are separate.
Stop each foreground service with Ctrl+C. The two collector databases remain in the state directory.
No real credentials or private documents are needed for the comparison.
