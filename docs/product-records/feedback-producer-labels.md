# Feedback producer labels

Feedback can come from a person, code, an AI model, an agent, or a decision process. An authorized local reviewer can record this label without changing the actual authenticated actor or claiming verified producer identity. The optional quality plugin persists the label; the browser provides the existing local authoring flow and encrypted hosted reads remain read-only.

The feedback create/update body accepts optional source_kind: human, code, llm, agent or decision. Values are exact lowercase strings. An omitted create retains the Human default and gets source_kind_attribution=legacy-default; an explicit choice gets owner-declared. This attribution field is server-derived and cannot be sent by callers. Updates that omit kind preserve the prior kind and basis, including absence. An inherited label does not prove a new producer execution.

Changes require the existing reason and ETag, append a revision, and retain prior history. Retraction preserves the label and rejects attempts to change it. Existing OS-account authorization, source binding, entitlement, finite score/config checks, privacy, retention, erasure and capacity limits still apply. No identity, role, ingest enrollment, permission or evaluator execution comes from a producer label. No historical label is backfilled. Mandatory privacy rescrub and erasure remain effective.

A supporting plugin adds a bounded feedback_producer descriptor to existing feedback list metadata and typed capabilities. The browser reuses its existing list request. Creates require a producer choice. Revisions default to Keep recorded producer and send no new kind unless the reviewer explicitly selects one. A legacy collector gets no unsupported field or dead non-Human control. Non-Human records cannot be revised against a legacy writer that would reset their label to Human.

Public acceptance criteria:

- AC-PHX-FOR-101.1: All five exact producer labels are accepted; invalid values and types fail without a persisted revision.
- AC-PHX-FOR-101.2: Create defaults, explicit declaration basis and omitted-update preservation distinguish legacy labels from owner declarations without altering old revisions.
- AC-PHX-FOR-101.3: Changes use reason and ETag with immutable history; retraction preserves producer metadata and rejects reclassification.
- AC-PHX-FOR-101.4: Producer fields never replace verified actor, ownership scope, source binding or entitlement and never attest to runtime execution.
- AC-PHX-FOR-101.5: Capabilities and feedback-list metadata share one bounded descriptor; the interface adds no capability request or poller.
- AC-PHX-FOR-101.6: The form requires an explicit create choice, preserves omitted revision labels and safely supports older clients and plugins without silent Human substitution.
- AC-PHX-FOR-101.7: Local and hosted reads show label, basis and actual actor separately with inert text, scope cancellation and existing privacy/retention limits.
- AC-PHX-FOR-101.8: Installed compatibility and browser evidence distinguish metadata-label support from human identity, automated evaluation and hosted mutation capability.

Human judgments require actual human input; automation cannot invent them. Test fixtures establish contracts, not actual human feedback. UI rollback can retain the updated backend. Backend downgrade after non-Human records exist requires stopping feedback authoring first; do not rewrite stored labels to Human.
