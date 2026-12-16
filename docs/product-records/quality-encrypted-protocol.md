# Encrypted quality read protocol

## Problem and outcome

People reviewing saved feedback and dataset examples need the same precise application and ownership boundary when the viewer and collector run in different processes. Passing a node or owner identifier alone cannot grant content access. Remote query results also need a finite lifetime so an old key, expired source or delayed response cannot keep a managed copy available indefinitely.

This component supplies sealed read requests, process-local authorization proofs and bounded result leases. It composes with the local quality API and a separately authorized hosted relay. It does not grant authoring, source ownership, evaluator execution or arbitrary database access. Full hosted delivery also requires the relay, browser bridge, deployed package and actual connected-machine verification; component tests alone do not establish that outcome.

## Acceptance criteria

- AC-PHX-QPROTO-201.1: Read requests protect application and record selectors with authenticated encryption, bind the routing machine and fingerprint, and use keys separated from other protocols and response encryption.
- AC-PHX-QPROTO-201.2: A process-local read proof is created only from the authenticated heartbeat admission path after validating the configured machine/account, request binding, deadline and current local ownership. Serialized scope identifiers, role flags and ordinary generic RPC arguments cannot supply this proof.
- AC-PHX-QPROTO-201.3: Only declared reads and exact supported fields are accepted. Page size is an integer from 1 to 100. Current dataset-head discovery is distinct from explicit version reads; examples and export require a positive explicit version. Invalid supplied versions never fall back to the current head.
- AC-PHX-QPROTO-201.4: Result leases bind request, machine, key epoch and ownership generation and end within 15 seconds, admission expiry and the earliest verified content expiry. Unknown expiry is rejected; zero explicitly means verified no content expiry. Binding and current time are checked after asynchronous key operations before a browser accepts content.
- AC-PHX-QPROTO-201.5: Python and browser implementations agree on request identity, encryption and the established node-key normalization, including Unicode and legacy key encodings. Wrong keys, nodes, fingerprints, generations and altered ciphertext fail closed.
- AC-PHX-QPROTO-201.6: Arguments stay within 8 KiB, sealed envelopes within 16 KiB, and decoded responses within 1 MiB. Browser decompression and ciphertext reads stop at their limits; invalid UTF8 and malformed responses cannot become recorded content.
- AC-PHX-QPROTO-201.7: The existing daemon dispatch passes the opaque proof directly to the quality read seam, seals the response, and returns the request fingerprint and finite lease. Plugin errors return bounded, content-free authenticated error results instead of exposing prompts or backend diagnostics.
- AC-PHX-QPROTO-201.8: Managed-copy fencing provides a conservative 95-second deadline for unknown or invalidated replicas, stable within one live store. Existing startup and retention maintenance hooks resume accepted bounded erasure work without a new recurring poller, including unlimited-retention mode.

## Blueprint

`clawmetry/quality_protocol.py` owns `quality-review/1`, strict argument and envelope parsing, purpose-specific HKDF/HMAC/AES-GCM operations, read authority and managed-copy deadlines. It reuses the established node-key normalization rather than redefining an encoding. The opaque authority holds a live store reference and configured account/key binding, revalidating those and the protected local ownership generation at use. There is no dictionary deserializer or public constructor for remote authority.

`clawmetry/static/js/quality-protocol.js` implements the matching browser contract with WebCrypto. It limits ciphertext and decompression before retaining a response and checks current time after awaited cryptographic binding operations. Decrypted pages still require the caller's current context and lease at reuse and rendering; the protocol does not authorize a hosted viewer by itself.

The authenticated daemon heartbeat path is the sole production mint caller. It opens the sealed selectors, verifies server admission and current installation scope, calls the existing daemon-owned store read with the opaque proof, and encrypts the result under the response purpose. Unknown operations do not enter a generic callable or SQL interface. Capability scope discovery stays in the encrypted system snapshot; plaintext heartbeat metadata contains only protocol readiness and opaque epoch digests.

The domain erasure outbox owns persistent completion status. The protocol's conservative managed deadline covers a 75-second admitted request, a 15-second cache lease and five seconds of bounded clock tolerance. Local fencing occurs immediately; managed erasure cannot be declared complete merely because one process has deleted its own rows. Explicit user downloads are outside managed-copy recall guarantees.

## Risks and rollback

The main risks are confusing selectors with permission, accepting stale asynchronous results, incompatible key normalization, oversized compressed responses and false erasure completion. Exact opaque proof types, current store/generation checks, independent cross-language vectors, finite leases, stream bounds and persisted erasure deadlines address them. Unknown source expiry remains unavailable rather than becoming unlimited.

Disabling protocol readiness stops new hosted reads while retaining local quality data and existing authorized local workflows. Older collectors report an unavailable capability. Rollback must continue already accepted erasure maintenance and cannot turn an unknown managed replica state into a completed deletion.

## Review and verification

The parent requirement and blueprint were independently reviewed before implementation. This public record describes only the portable component contract. Independent foundation review approved its implementation after cross-runtime, authority, asynchronous expiry and dispatch regressions. Hosted relay authorization, browser integration, native platform checks, packaging and deployed verification remain separate delivery gates.

The account ownership digest preserves the existing SHA256 identifier for machine-issued opaque bearer credentials, including legacy credentials. It is not a human-password verifier. The configuration digest is an in-process mutation binding for a short-lived read authority, not a persisted verifier. Payload keys remain separately derived with HKDF and ciphertext uses AES-GCM.
