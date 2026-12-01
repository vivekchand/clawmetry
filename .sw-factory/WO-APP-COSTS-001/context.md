# Work Order Entity Index: WO-APP-COSTS-001

**Initialized At (UTC):** 2026-12-01T21:21:04Z
**Current Status:** in_progress

## Work Order

- WO-APP-COSTS-001: Custom application model usage and connected Costs (`7e63341e-229f-4677-9691-6863cb80120d`)

## Requirements

- Custom application Costs (`docs/product-records/application-costs.md`)
- Application observability (`docs/product-records/application-observability.md`)

## Blueprints

- Application accounting and Costs (`docs/product-records/application-costs-blueprint.md`)

## Referenced Blueprints

Blueprints reached through `@…` mentions and links while reading linked blueprints.

- Application history (`docs/product-records/application-history-blueprint.md`)
- OTel ingest (`docs/blueprints/otel-sdk-and-ingest.md`)
- Local Agent Observability (`Hosted MCP unavailable; local architecture mirrors reviewed`)

## Delivery

- Branch: feat/application-costs
- Pull Request URL: 


## Current execution

- Isolated WT: application-costs; branch feat/application-costs.
- Prior history WO is independently APPROVED and verified live on published955.
  Documentation-only closeout PR6811 merged8cd2e21216ddac5e5c8566ab62b2dba84d222d5a after45successful checks and the existing Scorecard skip.
- Source survey found no competing application-accounting PR. Pro's open ChatGPT
  adapter PR329 is separate; preserve that work when pairing profile changes.
- Plan exists before code. Architecture review round1 requested concrete bridge,
  shared-revision, coverage and lifecycle clarifications; records updated and
  revised plan independently APPROVED before integration.
- Pure custom_operations.py identity/numeric primitives and two new test files:
  68tests pass on the Python3.12 test venv, independently repeated. Narrow numeric/identity foundation APPROVED; no integration changed yet.
- Actual receiver compatibility listener4318 exists and is running. Earlier
  preparation's unproven default-endpoint bug claim was corrected; do not change
  the SDK to8900 by assumption. Verify its no-endpoint quickstart in acceptance.
- Frozen preparation is /private/tmp/custom-ai-next-accounting-contract.txt;
  commercial sections stay private and are not copied into these public records.
- Plan still requires paired Pro/source/cloud release and actual newly instrumented
  model-call/browser proof, not only fixture or pure parser success.

## Active Work Order

Private backlog: https://github.com/vivekchand/clawmetry-cloud/issues/2844.
The technical Work Order mirror is in the private cloud product-record directory.
The retired hosted Factory service is not a prerequisite. The local execution
records use the portable skill, as allowed by docs/PRODUCT_RECORDS.md.

## User-directed incremental delivery

The user requested focused incremental shipping. Current acceptance is
docs/product-records/application-costs-first-view.md. The broader Costs FRD and
blueprint remain target context, not all claimed for this increment. The first
view retains typed metadata on the existing span row and uses explicit row/byte
limits. Reported USD only; estimates and large-volume rollups follow separately.
