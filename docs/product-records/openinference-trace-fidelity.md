# OpenInference trace fidelity

## Problem

OpenInference applications can send model usage and messages under different keys from OpenTelemetry GenAI applications.
ClawMetry must interpret those keys without changing recorded evidence or privacy settings.
Operation types must also survive the bounded history and encrypted archive paths.

## Public acceptance criteria

- AC-PHX-OI-101.1: Supported model, usage, and cost aliases produce validated values. Invalid candidates permit a valid fallback. Explicit zero remains distinct from missing data.
- AC-PHX-OI-101.2: Legacy chat totals require valid input and output counters. Versioned application accounting retains its existing conflict and reported-cost rules.
- AC-PHX-OI-101.3: Message extraction selects one source per direction. It preserves supplied roles, content blocks, tool names, arguments, and call identifiers.
- AC-PHX-OI-101.4: Extraction bounds sparse indices and message content. Limited content has a visible marker instead of an invented complete result.
- AC-PHX-OI-101.5: The operation type remains separate from the transport kind. Header-only history reads use a bounded scalar without decompressing message content.
- AC-PHX-OI-101.6: Metadata mode withholds message and arbitrary source content. Normal secret filtering also covers source metadata.
- AC-PHX-OI-101.7: Scalar operation types and source metadata persist across restarts. Changed source evidence invalidates deduplication; unchanged legacy rows remain readable.
- AC-PHX-OI-101.8: Selected source detail obeys field limits and application scope. Explicit privacy maintenance also rewrites stored source content.
- AC-PHX-OI-101.9: Encrypted archive capture retains the operation type and bounded source detail within existing trace budgets. Missing source data stays unavailable.
- AC-PHX-OI-101.10: The inspector shows recorded tools, documents, links, and source information through its existing selected-span fetch. Recorded HTML and URLs remain inert.
  Narrow screens retain a usable operation selector and all inspector tabs without page-level horizontal overflow.

## Design and boundaries

Use a dependency-free attribute projection before the existing receiver content policy.
Keep the original attributes for inspection.
Store the operation type as a scalar and source context as optional content.
Apply the existing writer ownership, redaction, retention, and encrypted archive rules.
Load source content only when the user selects an operation.

This change does not add annotations, dataset management, experiments, or model replay.
Trace-wide accounting and independent application accounting keep their existing contracts.

## Risk and rollback

Alias changes can affect older instrumentors. Test mixed and malformed attributes before release.
New source content can contain secrets. Apply privacy rules to every stored copy.
The schema additions are optional. Older records remain valid without a historical rewrite.
Rollback reverts the readers and new writes. It does not delete recorded data.

## Verification

The focused projection, storage, and inspector tests map to each criterion.
Release verification must also inspect actual application requests in the local and hosted products.
A passing unit test does not establish deployed behavior.
