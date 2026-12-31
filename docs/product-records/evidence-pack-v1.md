# Signed evidence pack v1 for digital sessions (REQ-EVD-PACK-001)

## Requirement

When an agent does something expensive, wrong or suspicious, the team
investigating it has to reconstruct what happened from scattered logs:
what the agent did, in what order, what a human approved and why, and
which detector scores were attached, with some way to show the record
was not edited afterwards. ClawMetry already records all of that, and
the physical edge product already exports it as a signed, hash-chained
evidence pack. Digital sessions have no equivalent export: the OSS
`session_manifest.py` pins a frozen session directory of files, but
there is no verifiable pack built from a session's recorded events,
approvals and detector incidents.

This build adds that pack, in the edge format, not a second format:
one session's entries hash-chained into a journal, pinned by a
`clawmetry-session-manifest/v1` manifest, with an HMAC-signed bundle
beside it, and a verifier that names the record or field at fault when
anything was changed.

Non-goals: no public-key signatures (HMAC is symmetric; the edge has
the same stated limit and the same later slice), no cloud upload, no
new collection. The pack is built from records the product already
keeps. Model scores are carried as provenance-labelled estimates
inside the record, never as findings of fact.

## Blueprint

`clawmetry/evidence_pack.py`, stdlib plus `clawmetry.session_manifest`
(for the shared format string) and `clawmetry.redaction`.

- Entries: ordered `{kind, payload}` items of kind `session`,
  `event`, `approval` or `incident`. `entries_from_session` assembles
  them from store-shaped data: a session identity block first, then
  events, approvals and incidents in caller order. Approvals are
  stamped with measured provenance and incidents with derived
  provenance and the detector name, per `clawmetry.provenance`, unless
  already stamped. Payloads over 64 KB are replaced by a digest stub,
  so an omission stays visible in the chain.
- Records: each entry becomes a record `{seq, event_id, kind, ts?,
  payload, prev_hash, hash}` chained exactly as the edge journal
  chains (`clawmetry_edge.journal`): canonical JSON, the hash covers
  the record without the hash field, genesis is 64 zeroes.
- Pack layout: `records.jsonl` (the journal), `manifest.json` (the v1
  pin with `source: "records"`, the record projections the edge
  manifest uses, the chain head and the journal digest) and, when a
  key is supplied, `bundle.json` (pin + records + HMAC-SHA256 over the
  canonical pair, the edge bundle shape). Payloads pass through the
  ingest redactor (secrets and PII) before chaining unless the caller
  opts out.
- The manifest receipt is the SHA-256 of manifest.json. It must be
  kept outside the pack; that is what anchors the pin, the same
  contract as the edge and directory pins.
- `verify_pack` checks the manifest structure, the chain, the
  projections, the journal digest, the receipt when given, and the
  bundle signature when a key is given. Every failure names the record
  (position and event_id) or the manifest field. Without the key the
  signature is reported as unchecked, never as passed.
- Command line: `python -m clawmetry.evidence_pack build --input
  export.json --out DIR [--key-file F]`, and `verify DIR [--key-file
  F] [--receipt HEX]` with exit code 0 or 1.

## Tests

`tests/test_evidence_pack.py`: a built pack verifies, with and without
a key; the receipt matches and then fails after a manifest edit; a
tampered payload, a deleted record, a reordered pair and an edited
manifest session id are each detected and named; a wrong key fails the
signature; an unsigned pack verifies its chain and reports the
signature as unchecked; provenance stamps land on approvals and
incidents; a secret-shaped string in a payload is redacted before
chaining; oversize payloads become digest stubs.
