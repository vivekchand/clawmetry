# Digital session manifest v1

## Requirement SM-1

An incident reviewer can read a transcript after someone edits it or removes a file.
The remaining files alone cannot show what changed.
The reviewer needs to compare a frozen session directory with the copy available at the time of the incident.

The session producer must export one stable directory and pass its existing session ID to the reviewer.
Use that ID with `clawmetry session-manifest pin --dir DIR --session-id ID --out PIN`.
Keep the pin outside the directory. Save the receipt separately in a trusted incident log.
For a comparison, use `clawmetry session-manifest diff --dir DIR --pin PIN --pin-sha256 HEX`.

### Acceptance criteria

1. The worked example for session s42 must produce the shared v1 receipt. A second write must preserve the first pin.
2. A reviewer can identify additions, removals and edits by path. An edit shows both digests and sizes.
   A rename gives one removal and one addition. Report supplied metadata changes separately.
3. Reject an invalid receipt before reading any field. Reject ambiguous pins, unsafe paths and partial inventories.
4. Without a pin, verification must state that it made no historical comparison.
   Report confirmed deletions as changes. Report unavailable bytes for a listed file as incomplete.
   Show both findings when a known change takes precedence.

### Scope and risk

This tool does not integrate with the daemon, sign evidence or prove who made a change.
A directory digest alone cannot locate an edit. A receipt beside the pin could change with it.
Anyone who can replace both trusted inputs can conceal changes. Paths and identifiers can disclose private information.
Restrict access to the pin and the report. Stop writers before inspection because a scan cannot freeze the directory.
To roll back, stop using the command. Keep the evidence and receipt. No store migration is necessary.

## Blueprint

The CLI registers a local command in `cli_cmds`. The standard library module `session_manifest` reads every regular file.
It canonicalises the operator-supplied root. It rejects links and special files at or below the root. It checks file identity and size during reads.
It writes the digital profile of `clawmetry-session-manifest/v1` with an exclusive create, mode 0600 and fsync.
SHA-256 covers compact ASCII JSON with sorted keys and one final LF.
The loader verifies the receipt before decoding and checks the canonical form.
Comparison uses directory entries only. It never opens paths from a pin or derives an ID from a filename.
The Python caller can supply session metadata. A directory alone supplies no metadata for comparison.

Use `verify --dir DIR` for a readability check. With both pin arguments, verify and diff give the same result.
The JSON option returns one `clawmetry-verification/v1` object.
Success returns 0. Differences and failed evidence checks return 1.
Usage errors, inaccessible inputs, invalid pins and incomplete comparisons return 2.
The acceptance tests are in `tests/test_session_manifest.py`.
