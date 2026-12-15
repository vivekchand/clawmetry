<!--lint disable no-undefined-references strong-marker-->

# Implementation Plan: WO-PHX-002

**Work Order:** WO-PHX-002 — OpenInference trace fidelity
**Created At (UTC):** 2026-12-15T23:11:36Z

## Summary

Interpret OpenInference through the existing receiver and preserve semantic kind through bounded history and encrypted archive headers. Extend selected-span inspection without another fetch or poller. Requirement review approved SHA-256 d5179409e7482b5de9e21e35f76287a6a82edced8af3e9394c1a45d7a34f53f5.

## Code Reuse And Package Structure

Reuse dashboard.py OTLP decoding, otlp_content.py content policy, local_store.py daemon-owned writer, application_history.py bounded header/detail split, and existing archive encryption. Create clawmetry/openinference.py for dependency-free normalization. Extend routes/tracing.py, static/js/app.js and existing history/archive scalar field lists. Add focused tests/test_openinference_fidelity.py and storage/inspector regressions. The parent owns support-bot example files and reference workflow.

## Components And Flow

OpenInferenceProjection selects valid first aliases and one complete message source per direction, preserving unknown values and raw attributes. The receiver calls it before content minimization. ApplicationSpanProjection persists semantic_kind separately from transport kind and propagates it through content hashes, header reads, revisions and archive fields. Source metadata uses existing custom-operation evidence under current content limits. ApplicationSpanInspector reuses current cache and fetch for structured messages, retrievals, links and source metadata.

## Steps

1. Add failing regressions for aliases, malformed values, kind, message extraction and metadata policy; capture baseline failures.
2. Implement normalization and receiver/content-policy wiring.
3. Persist semantic_kind and propagate direct/history/archive readers with old-row compatibility. This storage work can proceed independently from the normalization module.
4. Add safe source metadata and structured content rendering to existing inspector.
5. Run receiver, privacy, history, archive and UI regression suites.
6. Request independent candidate review and provide exact diff plus test evidence to parent.

## Testing

Use /private/tmp/clawmetry-phoenix-lab-venv/bin/python -m pytest for focused suites. Cover OpenInference-only, GenAI-only and conflicting aliases; zeros and missing totals; invalid/fraction/bool/overflow/nonfinite values; indexed tools/messages/content and sparse indices; all content modes. Store/archive tests prove blob-free headers, retry/restart stability, old archive compatibility and bounds. Check JavaScript syntax and safe inspector behavior. Parent supplies real bot to dual collectors, browser evidence and final release chain.
