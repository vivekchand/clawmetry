# Core producer-label implementation

## Summary

Extend the existing local quality form and history display with declared producer labels, using the existing feedback-list response metadata. Do not modify authority, writer storage, routes, read shape or hosted authoring.

## Code Reuse And Package Structure

Reuse quality-workspace.js form/api/reset/context/bounded and inert DOM helpers. Change that file, its served Playwright tests, the localized public contract and AC mapping. Existing routes and plugin forwarding stay unchanged.

## Components And Flow

Validate one bounded feedback_producer descriptor from the existing list response under the current epoch. Reset it on scope changes. Require selection for creates; revision selector defaults Keep recorded producer and omits the field unless the owner explicitly chooses. Render labels/basis separately from actual recorded actor. With no recognized descriptor, only Human legacy creation is offered and no new field is sent; non-Human edits are blocked because older writers reset them. Hosted forms remain absent.

## Steps

1. Add red browser contract cases for all choices, create omission, revision preservation/reaffirmation, legacy fallback/unsafe edits, scope cancellation and inert history.
2. Implement the small form/descriptor state changes with no extra fetch or timer.
3. Run existing/new browser suites and actual installed combinations with the independently implemented optional writer. Update localized AC mapping and CI lists without dropping assertions or ratchet baselines.
4. Freeze code/evidence for independent review; root owns later PR/release/promotion and real human/producer proof. No source-profile or frozen artifact edits.

## Testing

Use existing tests/test_quality_workspace_browser.py served full CSS/template/JS fixture at390/768/1280. Count unchanged three-list requests and no polling; assert required select, body omission, retry keys, stale-context abort, unknown labels and hosted no-write behavior. Run installed Core971/new plugin, new Core/new plugin and new Core/verified108 contracts in owned environments without fake compatibility. Existing auth/privacy/retention tests remain mandatory.
