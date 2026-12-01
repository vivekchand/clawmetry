<!--lint disable strong-marker-->

# Work Order Entity Index: WO-APP-HISTORY-001

**Initialized At (UTC):** 2026-12-01T10:10:18Z
**Current Status:** in_progress

## Work Order

- WO-APP-HISTORY-001: Application sessions and historical tracing (`391bff5e-2bc0-45b7-9316-d4a68ded7e01`)

## Requirements

- Application history (`docs/product-records/application-history.md`)

## Blueprints

- Application history blueprint (`docs/product-records/application-history-blueprint.md`)

## Referenced Blueprints

Blueprints reached through `@…` mentions and links while reading linked blueprints.

- OTel SDK and ingest (`docs/blueprints/otel-sdk-and-ingest.md`)

## Delivery

- Connected branch: feat/application-history
- Archive branch: feat/application-history-archive
- Archive implementation: https://github.com/vivekchand/clawmetry/pull/6795 (merged bf791ec159 on2026-12-01T15:59:41Z)
- Archive cloud companion: https://github.com/vivekchand/clawmetry-cloud/pull/2833 (draft, inspected-wheel pin and candidate acceptance pending)
- Archive release branch: release/application-history-archive
- Connected PR: https://github.com/vivekchand/clawmetry/pull/6788
- Release PR: https://github.com/vivekchand/clawmetry/pull/6789
- Cloud promotion: https://github.com/vivekchand/clawmetry-cloud/pull/2826

## Related requested work

The broader costs/evaluations/alerts acceptance criteria are recorded in
`docs/product-records/application-observability.md`. They are subsequent work
orders, not silent scope additions to this history execution. Independent review
confirmed the dependency order and evidence requirements.

## Component evidence so far

Installed0.12.952native-browser walk at port8900and local preview at port8974 uses unchanged copies of our two real
chatbot requests in an isolated local store. Sessions shows one explicit
conversation and two requests; opening the newer request shows its two-operation
trace and recorded model usage. This is development evidence, not deployed
history proof. The actual installed 0.12.951 daemon separately persisted and
synced both requests through the encrypted production snapshot.

Performance fixtures and profiles: `/private/tmp/clawmetry-app-history-bench/`.
Synthetic only. Raw-span grouping peaked at 609 MB on the million-trace fixture;
prepared index reads measured 35–62 ms. Writer point refresh requires a scalar
trace-ID ART index and an OFFSET optimization barrier; 64-trace chunks measured
12–14 ms for 640 affected spans.


Archive public worktree: `.claude/worktrees/application-history-archive`. Private
archive companion is based on merged cloud aa1811f1ad; old carried companion
commits were dropped after an exact stash/reapply (backup ce7ba8c245 retained).
A dedicated private regional archive bucket now exists; actual encrypted finite/unlimited provider roundtrips and conditional deletion fencing passed, and owned probe objects were removed. Source upload activation, scheduled cleanup and deployed offline acceptance have not run yet.


Archive implementation now includes explicit CLI setup/pause/status, writer-owned
intent CAS and exact outbox publication; bounded renewal, Unicode/time/cursor/lease
reader contracts; a private retained-scope workspace independent of live-node TTL;
local-only key unlock; and a deliberate fleet entry with credential-safe POST.
Root source-index/crypto/activation reviews are approved for their components.
The private delivery companion adds a real SDK/OTLP classifier source that exits
before candidate browser verification, using only a fresh owned account/key.
Required release remains public CI/merge, separate release, inspected wheel,
private exact pin/candidate gates, promotion and real installed/deployed proof.
Keep the rest of the observability/cost/eval/alert/pricing queue separate.


Writer-startup follow-up branch:fix/application-history-writer-startup in the
isolated application-history-writer-startup worktree. Production953 archive is
verified on04172-juq (deploy46706928340); original connected952 remains valid.
Actual Scheduler/provider removal is verified. Full acceptance is waiting for
the narrow stale-discovery daemon startup fix to publish and roll forward.
