# Support bot reference workload

## Problem

A smoke-test span cannot demonstrate support conversations, retrieval, model calls, tools, or policy decisions.
Developers need a real application to compare two observability systems with the same work.

## Requirements

- AC-PHX-BOT-101.1: Answer real documentation questions through a local model and bounded public-document retrieval.
- AC-PHX-BOT-101.2: Preserve bounded conversation history and expose sources and trace identifiers with each reply.
- AC-PHX-BOT-101.3: Export the same nested OpenInference spans to independently configured Phoenix and ClawMetry collectors.
- AC-PHX-BOT-101.4: Isolate browser ownership, reject cross-origin mutations, validate input, and serialize same-conversation work.
- AC-PHX-BOT-101.5: Dispatch only fixed read-only tools with validated arguments. No tool can execute shell commands or arbitrary file or network reads.
- AC-PHX-BOT-101.6: Return useful model errors within a documented bound. Collector failures must not replace a model answer.
- AC-PHX-BOT-101.7: Show a usable chat page that renders model text safely and supports keyboard navigation and narrow screens.
- AC-PHX-BOT-101.8: Extract supported tracing-helper signatures from the fixed public source file without importing or executing it.
- AC-PHX-BOT-101.9: Check generated Python examples against those signatures. Withhold an answer that calls an unsupported helper or keyword.
- AC-PHX-BOT-101.10: Record the quality decision and preserve the original model output in its model span. A failed check must return a useful retry message.

## Design and boundaries

The example uses Flask, waitress, the standard OpenTelemetry SDK, and Python's standard library.
Phoenix dependencies remain outside the core package. Local Ollama is the default model provider.
The service binds only to loopback. A signed HttpOnly SameSite cookie establishes conversation ownership.
The example retains history in bounded process memory for one hour. Restarting clears it.
The source corpus uses an explicit allowlist of public documentation and the runtime catalogue.
No installed user configuration, credentials, agent files, or private repository files enter the corpus.
The fixed public `clawmetry/trace.py` file supplies helper signatures through Python AST parsing.
This source is evidence for public API arguments. It cannot grant file, shell, or process access.
Generated Python examples are parsed as data and are never executed.
The check covers ClawMetry helper symbols and arguments, not general code correctness or all answer claims.
The tool loop, model timeout, request size, history size, retrieval size, and exporter queues are bounded.
Collectors use separate worker queues. This is observation of the example, not authority to control installed agents.

## Alternatives and risks

A deterministic classifier cannot demonstrate real model behavior.
A hosted model would require credentials and send support messages off the machine.
An arbitrary shell tool would expand support privileges without necessity.
Local models can still answer incorrectly. Display source evidence and evaluate answers separately.
Real reference answers invented a helper and an unsupported `resource_attributes` keyword.
Those observed failures justify signature extraction and a bounded quality gate before displaying code.
Retrieved text is untrusted content, and cannot change the permitted tools.

## Review and rollback

The parent requirements and blueprint received independent review before implementation on 2026-12-16.
Candidate review and real execution evidence remain pending.
Rollback stops the isolated example processes and reverts its additive files. It does not change installed agent data.
