<!--lint disable no-undefined-references strong-marker-->

# Work Order Execution Checklist: WO-PHX-001

**Work Order Number:** WO-PHX-001
**Work Order Title:** Working support bot and dual-collector reference
**Initialized At (UTC):** 2026-12-15T23:00:07Z

## Phase 1: Start / Context Gathering

### Required Steps

- [x] Review work order description from the user goal and local records (no Factory service is used).
- [x] Identify linked requirements and blueprints
- [x] Review every connected requirements document
- [x] Review every connected blueprint document
- [x] Follow `@…` mentions **and links** to other blueprints in linked documents and read each referenced blueprint via MCP
- [x] Review every referenced blueprint discovered that way; add them to **Referenced Blueprints** in `context.md`
- [x] Extract acceptance criteria from requirements
- [x] Identify architecture path from blueprints (components, contracts, composition)
- [x] `context.md` is filled or updated with `execution/scripts/update-context-index.sh` for Work Order, connected requirements, connected blueprints, referenced blueprints, and known delivery links

- [x] **Certification: Phase 1 complete. Proceeding to Phase 2.**

## Phase 2: Planning And Implementation

### Implementation Plan

(see `execution/writing-implementation-plans.md`)

- [x] Implementation plan documented in `implementation-plan.md`
- [x] Testing section documented in `implementation-plan.md`

### Implementation

- [x] Implemented changes are scoped to the Work Order
- [x] Tests added or updated for changed behavior
- [x] Documentation, generated files, fixtures, migrations, or config updated where relevant

- [x] **Certification: Phase 2 complete. Proceeding to Phase 3.**

## Phase 3: Review And Verification

### Review

- [x] Review subagent spawned per `execution/review-phase.md` and returned a verdict
- [x] All acceptance criteria from the Work Order and linked requirements are satisfied
- [x] Architecture is aligned with linked blueprints, or documented drift is accepted
- [x] Exploratory pass on user-visible or external behavior — not only automated tests; for browser apps, use browser-based testing if available. Brief notes in `review-log.md` or evidence.
- [x] Latest `review-log.md` verdict is `APPROVED`

- [x] **Certification: Phase 3 complete. Proceeding to Final Completion.**

## Final Completion Check

- [x] All phase certifications above are complete
- [x] Checklist is fully filled out with evidence
- [x] Review log is complete (`review-log.md`)
- [x] Implementation plan was followed (`implementation-plan.md`)
- [x] All intended files are present in the working tree
- [x] Work order status updated to `in_review`

## Evidence notes

Requirements and blueprint read from private local records. The parent blueprint has no additional linked blueprints.
Independent requirement approval preceded implementation. Hashes and review findings are recorded in review-log.md.
Current unit verification: 52 passed, including real slow-drip HTTP and malformed nested JSON.
The repository English checker passed with 4911 extracted messages. Examples remain outside some extractor coverage.
Real Ollama requests, both collector APIs, browser chat, mobile layout, and pre-fix comparison evidence are under the isolated lab evidence directory.

The criteria checkbox covers this bot work order only, not the full parent parity requirement. Release and goal completion remain unproven.

Local component handoff: independently reviewed, actual model/browser receipts retained, exact receiver suite759passed and separate operator proof1passed. PR7080 CI all applicable checks green before latest upstream reconciliation. Status in_review; merged/released/cloud verification remains required before user-facing completion.
