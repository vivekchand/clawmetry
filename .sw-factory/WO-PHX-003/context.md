<!--lint disable strong-marker-->

# Work Order Entity Index: WO-PHX-003

**Initialized At (UTC):** 2026-12-15T23:38:21Z
**Current Status:** code components independently reviewed; integrated CI and delivery in progress

## Work Order

- WO-PHX-003: Trace feedback and versioned datasets (`phoenix-feedback-datasets-20261216`)

## Requirements

- Reviewed feedback/datasets requirement, approval digest `04800c9c41c97881e61399f084496b1d8c24064a2689146ec992609faa8d1ece`.
- Public consumer contracts: `docs/quality-review-contract.md`, AC-PHX-FD-101.1 through AC-PHX-FD-101.10.

## Blueprints

- The approved requirement includes the actor/store/reader blueprint. Public routes stay thin; advanced revision/capture/lifecycle code lives in the optional private plugin.

## Referenced Blueprints

- Existing local DuckDB writer and extension seams.
- Existing encrypted read transport, with separate read-authority work tracked as WO-PHX-004.
- Existing content-profile, redaction and retention contracts.

## Delivery

- Branch: `feat/phoenix-feedback-datasets-20261216` in separate OSS and Pro worktrees.
- OSS pull request: https://github.com/vivekchand/clawmetry/pull/7083
- Pro draft pull request: https://github.com/vivekchand/clawmetry-pro/pull/475
- Parent owns hosted encrypted reads, release verification and operator evidence; UI work is separately reviewed.
