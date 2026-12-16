# WO-PHX-003 implementation plan

## Summary

Deliver reviewed trace feedback and immutable datasets through a verified local OS-owner actor, the daemon writer, and Pro-only engines. The full Phoenix goal remains active. Requirement approval SHA-256: 04800c9c41c97881e61399f084496b1d8c24064a2689146ec992609faa8d1ece.

## Code reuse and package structure

Reuse OSS extension calls, eval_suite, daemon-owned DuckDB connection/lock, local_server private rotating token, query_contract read schemas, content profiles/redaction, and application-history retained source projection. Inspect Pro robotics plugin/store/control-plane session patterns for transaction, hook, request and security reuse; do not copy its generic robotics RPC mutation exposure.

Pro advanced code lives in clawmetry_pro/quality/store.py, feedback.py, datasets.py and plugin.py, registered idempotently from clawmetry_pro/__init__.py. OSS provides quality_auth.py for verified local authority, quality_bridge.py for explicit typed commands/reads, narrow local_store/local_server seams, routes/quality.py thin gated API and CLI bootstrap. No UI assets are owned by this work partition. The UI agent owns rendering after API handoff. Root owns encrypted cloud read integration and shipping.

## Components and flow

QualityActorAdapter creates an owner-only one-use nonce, exchanges it through a same-origin POST for a 30-minute server session, and derives actor/install/node/generation. It verifies POSIX owner/mode and Windows owner-restricted ACLs and fails closed on unknown ownership.

QualityStore receives only allowlisted commands over the private daemon mutation route, checks entitlement and actor again, validates retained source ownership and exact digest, and writes heads/revisions/audit/idempotency/managed-copy state in one writer transaction. The dashboard cannot invoke the mutation seam locally or through generic RPC.

QualityReader exposes quality_review/1 bounded projections with read:content and E2E trust. No write operation enters read shapes. Local authoring is required until reviewed remote authority exists.

## Steps

1. Read the approved requirement and both repo flywheels, inspect analogous code, then define explicit API operation/context contracts.
2. Implement the OS-owner auth/private transport partition with dedicated negative security tests; establish no-loopback-fallback prerequisite.
3. Implement Pro schema/configuration/feedback/dataset revisions, source binding and capture/import/erasure previews, concurrent If-Match, durable idempotency, privacy and expiry using the same writer.
4. Provide a stable typed HTTP/API contract to the UI agent. Wire public methods through thin gated seams only.
5. Add bounds/security/restart/concurrency/failure tests, prove regressions red before green, and wire explicit CI file lists.
6. Request independent candidate review and fix blockers before real operator/browser/persistence checks and root-owned release integration.

## Testing

Use isolated worktrees, a dedicated local DuckDB, and installed OSS+Pro paths. No installed daemon or real user data is modified by tests. Verify nonce file/ACL boundaries, replay/expiry/origin/forwarded/shared-key attacks, wrong process/database/owner generation, and generic read-RPC rejection.

Exercise exact trace/span/conversation/document targets; configuration and feedback history; source changes; preview mutation races; atomic import and hostile CSV; immutable versions and splits; ETag conflicts; idempotency replay/body conflict/restart; source-linked expiry and all-copy erasure; capacity and nesting limits; plugin absent/unsupported states. Root performs actual support-failure feedback/capture/browser and encrypted hosted read evidence. Public acceptance records and test declarations must not copy private strategy.

## Frontend partition

Use the existing Quality/Evals page with a review workspace above its report card. Keep the report card and its fetch unchanged. A new small `quality-workspace.js` module is loaded by the Evals template, with scoped CSS. It adds no timer or background poller. Load data only on explicit workspace entry, application selection, refresh, or successful commands.

Palette: inherit dashboard canvas/background/text tokens; use indigo #6366f1 for selected records, blue #2563eb for actions, red #b91c1c only for permanent erasure, slate #64748b for provenance. Use installed dashboard Manrope for controls and its inherited readable body font. Left-aligned dataset index and a wider version/detail ledger share a border, then stack at 760px. Review previews are full-width, bounded data panels rather than a new modal or a wall of status tiles. This deliberately reuses the product language and lets immutable version identity carry hierarchy.

Consume the one-use URL fragment immediately with replaceState before async work; exchange via the existing same-origin cookie route. Show verified actor/generation and expiry, never infer authority from a gateway header. Hosted views explain local authoring and use the declared encrypted read adapter when available. Scope every request to the selected application, cancel stale reads on scope changes, disable duplicate submissions, preserve failed drafts and idempotency keys, and require a refreshed preview after conflicts. Render every source and stored field through textContent. Trace inspector actions hand off exact current trace/span/session/document identity; binding and erasure always have a separate reviewed confirmation step.

Browser guards use the shipped templates, module and CSS with explicitly labeled isolated API unit fixtures. They click forms at 390px and desktop, verify bootstrap removal, exact preview/commit, draft/conflict recovery, inert content, scoped requests, stale-response rejection, and no new periodic requests. Real operator/Pro daemon evidence is separate and coordinated with the root before launch. Public technical records map the UI acceptance IDs without copying private strategy. Independent implementation review remains required.
