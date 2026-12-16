<!--lint disable no-undefined-references strong-marker-->

# Implementation Plan: WO-PHX-001

**Work Order:** WO-PHX-001 — Working support bot and dual-collector reference
**Created At (UTC):** 2026-12-15T23:00:07Z

## Summary

Build a real ClawMetry documentation support bot with local inference and identical OTLP exports to Phoenix and ClawMetry.
This increment supplies the reference workload. It does not complete the parent parity goal.
Independent review approved the parent requirements and blueprint before implementation on 2026-12-16.

## Code Reuse And Package Structure

Reuse the standard OpenTelemetry SDK and its HTTP protobuf exporter, Flask, waitress, and Python's standard library.
Use the public repository documentation and generated SUPPORTED_RUNTIMES.txt catalogue.
Create examples/otel/support-bot/ and tests/test_support_bot.py. No core dependencies change.
Keep Phoenix and its database in the isolated lab environment.

## Components And Flow

SupportBot owns a bounded conversation store keyed by a signed browser identity and conversation ID.
POST /api/chat validates origin, input, and ownership, then takes a per-conversation nonblocking lock.
It applies input policy, retrieves documentation, calls local Ollama, dispatches validated read-only tools, and returns an answer.
Two independent BatchSpanProcessor instances export identical OpenInference spans to the collectors.
GET /api/conversations/<id> returns only owned history. History expires and resets with the process.
Model failure returns a bounded useful error and leaves prior history intact.

## Steps

1. Implement bounded public-document retrieval, permitted tools, model loop, and telemetry setup.
2. Implement HTTP validation, origin checks, signed ownership, conversation limits, and isolated locks.
3. Implement a vanilla chat UI with safe text rendering and per-answer evidence disclosure.
4. Add isolated unit tests for boundary and failure behavior.
5. Send actual support messages through Ollama and both collectors, then compare persisted identifiers.
6. Exercise browser chat, policy denial, cross-session isolation, model failure, collector failure, and export shutdown.
7. Record exact versions, commands, replies, spans, gaps, and screenshots. Request independent candidate review.

## Testing

Run python -m pytest tests/test_support_bot.py for ownership, concurrency, malformed input, tool validation, timeout, and bounded export behavior.
Run actual HTTP chat requests against Ollama and both collectors. Query both APIs for matching trace and span identifiers.
Inspect browser chat and record screenshots. Run compile checks and the repository English checker.

## UI design plan and review

Palette: paper #f6f8fc, ink #17233c, navigation blue #254b91, quiet blue #e8eef8, coral #c93c47, success #17684d.
Type: local system sans for navigation and reading, Georgia for the opening support question.
Layout: left-aligned conversation with an evidence rail on wide screens, stacked on mobile.
Review: a generic dashboard-card layout would distract from support. Put real questions first and evidence behind each answer.
