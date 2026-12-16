# WO-PHX-004 review log

Requirement/blueprint independently approved before implementation, SHA-256 5cba60ea79cedc1bbd0998f12a2030bfbba8d777a556a713ee535f1f95a2a516. Review resolved selector-vs-authority, source expiry, old key/generation cache reuse and in-flight erasure lifecycle races. Implementation and deployed verification are pending.

## Foundation implementation review

Review found and resolved an upload fingerprint mismatch, best-effort publication acknowledgements, stale epoch registration, pending replacement deletion, unknown content expiry, missing leased errors, time sampled before asynchronous crypto work, silent authoritative heartbeat writes, and treating a failed cache read as proven absence. Each received regression coverage; actual daemon-to-cloud ingest, actual heartbeat routes, and native PostgreSQL queue/epoch boundaries supplement isolated crypto tests.

Independent final foundation approval: OSS scope c676d43b05846b4bc49576f7f18d77ddc8e4120d2367f6e6e464c61f349c69ad; cloud scope 9c0734fe978831d98efab7f09754d9cf345ebaf52a63db0d173a45b2a9c93e0c. Reviewer ran 101 OSS tests and 145 cloud tests including native PostgreSQL. Public protocol record and traceability metadata were separately reviewed at 53830358959f7fc1ca647e264efecc54ff88745e3ef74e10223506b5acc2a3fe.

Verdict: APPROVED for foundation code and component records. The browser bridge, cross-component assembly, exact candidate CI, public release and served hosted proof remain pending. The complete parent feature matrix and hosted authoring remain active.

## Browser consumption and cloud component review

Independent review found two integration blockers: the browser expected64hex cache IDs while the real relay emits32, and cached validation could resume after invalidation with unchanged context and republish an unmanaged copy. The browser now accepts the actual server identity shape and rejects every continuation across a monotonic lifecycle generation. The browser fixture derives identifiers from the actual server cache_key function. The earliest managed-content deadline survives cache eviction, request setup has a cancellable75second deadline, and16distinct in-flight jobs bound browser work.

Actual Chromium component suite42cases passes; an isolated test plugin removing only lifecycle advancement makes both expiry and explicit-invalidation regressions fail. The UI export-consumption guard was separately verified against its exact previously committed bytes: red before, green after. Evidence directories: ui-managed-consumption-correction and cloud-quality-cached-validation-frozen under the isolated quality lab. These are component proofs, not deployed cloud evidence.

Independent APPROVED cloud seven-file integration scope SHA-256 ad4756a6634b0c5f769ee83ef95575a9a6f2a3ef7a5162314e870ce488004a61. OSS UI final file SHA-256 d1ecdc449290a1016ae68b4fd667fca881cfd352099aaf57af0ac24721d3886a. Reviewer independently ran42browser+2policy and145foundation cases including native PostgreSQL. Root ran258cloud/route-policy/CI cases plus96subtests, with no skips and only existing deprecation warnings. Route audit: zero errors and one pre-existing onboarding warning.

The full exact46-file receiver list passes837tests with one operator-only skip and two existing compatibility-listener teardown warnings. Current protocol/UI group101passes. AC coverage533/601,68legacy uncovered unchanged; generated module map and CI-file coverage guards pass.

Verdict: APPROVED for these code components. The Dockerfile remains at the old published package intentionally until a verified quality release exists. Published OSS/Pro artifacts, final matching cloud pin, integrated CI, actual hosted encrypted read and full parent parity remain required open gates.

## Opaque-token lookup versus password hashing

Independent security assessment classified CodeQL alerts1165through1168 as password-KDF category false positives. Alert1165 fingerprints live configuration inside a short-lived process-local authority. Alert1166 preserves the existing SHA256 account-token owner identifier required by cloud routing. Alerts1167/1168 reproduce that wire identifier with inert unit fixtures. Issuance uses server-generated opaque bearers and includes legacy issuance forms; no assertion that every supported credential has the same length or entropy is made. These paths do not store or verify human-chosen passwords.

The reviewer recommended preserving the exact owner-lookup wire digest, HKDF and AES contracts and documenting only these alert-specific classifications. A password KDF would change the routing identifier; renaming or hiding data flow to evade analysis is unnecessary. Primary rule guidance: https://codeql.github.com/codeql-query-help/python/py-weak-sensitive-data-hashing/. Source comments and the portable protocol record now state the purpose. Template autoescape and exception-response findings are separate corrections, not covered by this classification.

The repository API recorded alerts1165/1166/1167/1168 as dismissed with the alert-specific reason false positive after independent review. This does not classify the separate template/error-response findings. No scan configuration, query, baseline or test assertion is disabled.
