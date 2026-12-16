# Implementation plan: WO-PHX-004

Approved requirement/blueprint: encrypted quality review, reviewed SHA-256 5cba60ea79cedc1bbd0998f12a2030bfbba8d777a556a713ee535f1f95a2a516. Scope is read transport and lifecycle fencing; hosted mutations remain a later required parent delivery.

## Reuse and boundaries

Reuse node-key normalization, cryptography AES-GCM/HKDF, existing authenticated heartbeat queue, fresh team/history visibility policy, existing opaque cache backend, quality_auth process-local proofs, daemon writer, shared encrypted snapshot, and current frontend GET paths. Root owns new quality_protocol.py, sync.py hooks, cloud heartbeat relay/bridge and focused tests. Parent owns quality_auth/store/domain engine; frontend agent owns templates/quality frontend. No npm, new recurring poller, cloud plaintext content or generic mutation RPC.

## Components and sequence

1. Add strict crypto/argument/authority/lease regression tests before implementation. Purpose-separate request MAC/encryption and result keys from history. Preserve runtime-stable node key normalization. ReadAuthority is nonserializable and privately minted only by authenticated heartbeat handling; selectors are not authority.
2. Implement bounded request/response leases and managed_read_deadline/invalidate_managed_reads. Unknown replica state conservatively fences for95seconds, with durable erasure deadline owned by the domain outbox. Earliest verified content expiry caps all results.
3. Add daemon heartbeat dispatch and capability/scope descriptor inside the existing encrypted snapshot. Reuse retention tick and ready hook for bounded maintenance outside store locks.
4. Extend cloud queue/admission/upload/cache with fresh current-node/viewer authorization, opaque epoch registration, fingerprints,75second admission and15second result leases. Reject caller-owned permission flags and expired/changed-epoch uploads/hits.
5. Add on-demand browser bridge, in-flight deduplication, cancellation on node/account/key/generation changes, authenticated result binding and bounded expiry callback. Hosted mutations remain an explicit local-authoring state.
6. Run independent exact-candidate review. Prove real non-sensitive support content through local and hosted encrypted read after release, and retain browser/served-artifact evidence.

## Validation

Crypto cross-runtime vectors, ciphertext tamper/wrong node/key/fingerprint, duplicate/unknown/nonfinite/deep fields, exact bounds, direct/generic/public authority forgery, expiry during pending work, source expiry before cache TTL, key/owner/generation rotation with identical fingerprint, revoked existing-cache viewer, late pre-erasure upload, timeout/cancellation/dedup/no off-tab polling, local/Pro query contract and existing history relay regressions. Real browser and actual model receipts establish delivery; fixtures only establish isolated cases. PR/greenCI/release/cloud rollout follow repository FLYWHEEL.
