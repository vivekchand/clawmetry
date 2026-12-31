# OCSF bridge for the evidence pack (REQ-EVD-OCSF-001)

## Requirement

NVIDIA OpenShell emits every allow and deny decision as an OCSF
v1.8.0 event, and its own documentation is plain about the limit of
that record: the gateway keeps at most 2,000 log lines per sandbox in
memory, the records are not persisted, and export to a SIEM is
best-effort. A team that runs OpenShell and later has to answer "what
did the agent do, and who or what allowed it" has no durable,
verifiable store for those decisions. ClawMetry's evidence pack
(REQ-EVD-PACK-001) is exactly that store for ClawMetry sessions, but
it cannot yet take OCSF events in, and ClawMetry incidents cannot
leave in the format SIEMs already ingest.

This build adds the bridge in both directions, in the pack's own
format, not a second one:

- Ingest: OCSF v1.8.0 events (the OpenShell classes, and any other
  producer's) become evidence pack entries, hash-chained and signed
  with the pack, each stamped with measured provenance naming the
  producing product, so an OpenShell deployment's decisions land
  inside a signed, replayable record.
- Emit: a ClawMetry detector incident becomes an OCSF Detection
  Finding (class 2004), so a SIEM that consumes OpenShell events
  consumes ClawMetry incidents the same way.

Non-goals: no OTLP transport (JSONL in and out; a shipper can move
the files), no live tailing of a gateway, no claim that an ingested
event is true. Ingest proves the record was not edited after it was
packed; the producer's own honesty is the producer's. No change to
what OpenShell or ClawMetry enforce: the bridge moves records, it
does not make decisions.

Stacking note: the pack format this builds on is PR #7303
(`feat/evidence-pack-v1`), unmerged at the time of writing, so this
branch is stacked on it and this PR's base is that branch.

## Blueprint

`clawmetry/ocsf_bridge.py`, stdlib plus `clawmetry.evidence_pack`.

- Ingest validation is deliberately narrow: an event must be a JSON
  object with an integer `class_uid`, a `metadata.version` in the
  OCSF 1.x line, and an integer epoch-millisecond `time`. Anything
  else is skipped and counted, never raised: a foreign log line must
  not stop a pack build. `parse_ocsf_jsonl` applies the same rule per
  line and reports how many lines it skipped.
- An accepted event becomes one pack entry of kind `ocsf_event`. The
  payload is the event itself, plus a `provenance` stamp in the
  evidence pack's vocabulary: basis `measured` (a record the producer
  wrote), source `ocsf:<product name>`, and the event's class. A
  payload over the pack's 64 KB entry bound is replaced by the same
  digest stub the pack uses elsewhere, so the omission stays visible
  in the chain.
- Emit maps an incident to a Detection Finding: `class_uid` 2004,
  `category_uid` 2, `activity_id` 1 (Create), `type_uid` 200401,
  `metadata.version` "1.8.0", product identity ClawMetry, the
  incident title and detail as the finding's title and description,
  and the ClawMetry linkage (session id, runtime, detector kind,
  framework tags) under `unmapped`, which is where OCSF puts fields
  the schema does not define. Severity maps from the incident's own
  severity word; an unknown word maps to OCSF severity 0 (Unknown),
  never to a invented level.
- Command line, mirroring `clawmetry.evidence_pack`: `python -m
  clawmetry.ocsf_bridge ingest --input events.jsonl --session
  session.json --out DIR [--key-file F]` builds a pack whose entries
  are the ingested events under the given session identity, and
  `emit --input incidents.json` writes OCSF JSONL to stdout.

## Tests

`tests/test_ocsf_bridge.py`: the two documented OpenShell sample
events (an allowed and a denied network connection) parse and ingest;
a pack built from ingested events verifies, and a tampered payload
inside it is detected and named by the verifier; an incident emits
with the Detection Finding shape and severity mapping; the round
trip (incident to OCSF to pack entry to verified pack, payload read
back unchanged) holds; malformed lines and non-OCSF objects are
skipped and counted, not fatal; an oversize event becomes a digest
stub.
