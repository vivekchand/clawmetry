# Work Order Entity Index: WO-APP-HISTORY-001

**Initialized At (UTC):** 2026-12-01T21:11:13Z
**Current Status:** in_review

## Work Order

- WO-APP-HISTORY-001: Application sessions and historical tracing (`391bff5e-2bc0-45b7-9316-d4a68ded7e01`)

## Requirements

- Application history (`docs/product-records/application-history.md`)

## Blueprints

- Application history (`docs/product-records/application-history-blueprint.md`)

## Referenced Blueprints

Blueprints reached through `@…` mentions and links while reading linked blueprints.

- OTel SDK and ingest (`docs/blueprints/otel-sdk-and-ingest.md`)
- Local Agent Observability (`Hosted MCP unavailable; local architecture mirror reviewed, checklist records the explicit skip`)

## Delivery

- Branch: docs/application-history-closeout
- Pull Request URL: https://github.com/vivekchand/clawmetry/pull/6806


## Verified delivery

- Connected query and session UI: feature [6788](https://github.com/vivekchand/clawmetry/pull/6788), release [6789](https://github.com/vivekchand/clawmetry/pull/6789), published 952, cloud 2826.
- Durable encrypted archive: feature [6795](https://github.com/vivekchand/clawmetry/pull/6795), release [6797](https://github.com/vivekchand/clawmetry/pull/6797), published 953, cloud 2833 and 2837.
- Writer startup: feature [6801](https://github.com/vivekchand/clawmetry/pull/6801), release [6802](https://github.com/vivekchand/clawmetry/pull/6802), published 954, cloud 2838.
- Final selective and high-fanout refresh correction: feature [6806](https://github.com/vivekchand/clawmetry/pull/6806), separate release [6807](https://github.com/vivekchand/clawmetry/pull/6807), publish run 46737378472 succeeded.
- Actual 0.12.955 wheel SHA256: `382e790eb506056d53bbf753754b747b2a23d73501d1dac968fc4e72007d0447`. All 23 reviewed source/assets match; GitHub attestation verification succeeded.
- Cloud [2842](https://github.com/vivekchand/clawmetry-cloud/pull/2842) merged after all 16 checks passed. Deploy 46744456630 succeeded. Production traffic verified at 100% on revision `clawmetry-cloud-04180-zik` on 2026-12-01 at 21:10 UTC.
- The immutable candidate image gate verified the pinned release. Four served history JavaScript assets match the inspected wheel.

## Acceptance evidence

Evidence directory: `/Users/vivek/projects/clawmetry/output/custom-ai-apps-2026-12-01/`.
The README is chronological; later checkpoints supersede earlier pending states.

- `installed-refresh-write-proof-955.json`: actual installed SDK exported two new classifier requests through the HTTP receiver and daemon-owned writer; one explicit conversation, four operations, unknown usage preserved.
- `installed-fresh-archive-proof-955.json`: those new requests retrieved from acknowledged encrypted pages, eight authenticated GETs and 6203 ciphertext bytes, no source query, caught up as of the manifest. Published writer and sync source equality verified.
- `installed-application-archive-proof-955.json` and `installed-older-native-archive-proof-955.json`: retained real model requests and recorded November 24 native work remain readable. No backdated fixtures represented as older work.
- `candidate-46744456630/`: all three candidate browser screenshots inspected.
- `production-application-archive-browser-proof-955.json` and three `production-application-archive-*-955.png` images: actual classifier export, source exited before saved reads, two requests in one session, four operations, output inspection, mobile layout and safe fleet POST handoff. Zero browser errors. Fresh owned unbilled account removed afterward. All three images inspected.
- `production-served-archive-assets-955.json`: actual traffic and served asset receipt.
- `history-scheduled-cleanup-proof.json`: real scheduled worker completed HTTP 200 and removed an expired owned provider object. Cleanup job re-inspected as enabled every five minutes after the final promotion; policy unchanged.
- `history-refresh-grouped-2x/` and `history-refresh-1x/`: executing writer profiles and selective/high-fanout regression evidence. Affected volume and skew remain material; no universal ART or constant-cost claim.

## Scope and limitations

The published source and cloud delivery are complete. Final independent Work
Order review is APPROVED across acceptance, blueprint alignment, security,
performance and delivery. Hosted Factory MCP is unavailable; the checklist
records the explicit skip and local in_review status.

The native desktop browser attachment remains unavailable. Production verification
uses the repository's normal Playwright acceptance with a fresh owned unbilled
account, not a customer's browser profile or encryption credentials.

The inherited trace Gantt tick density and rounding below one millisecond are
presentation advisories for the next shared trace renderer change. No timings
were invented. Archive coverage is bounded by the acknowledged manifest and
retention; it does not promise uncaptured activity or recovery of deleted keys.

## Subsequent requested work

[Application observability](../../docs/product-records/application-observability.md)
retains canonical model accounting, connected Costs, evaluations, measured model
comparisons and scoped alerts. These require separate planned Work Orders.
No billing activation or subscription changes are part of this history delivery.
