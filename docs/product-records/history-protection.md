# Local session history protection

## Requirement

Runtime cleanup can delete session files before a user reviews them.
For example, Claude Code can remove old sessions after 30 days.
Users who install ClawMetry after weeks of work need a local copy of each remaining session.

### Acceptance criteria

- On the first daemon start, copy each available session file before ingestion starts.
- Keep the original files intact. Preserve each byte and the relative path.
- Check again each hour. Replace changed copies and keep copies after the source disappears.
- Report copy counts and reasons for skipped files. Continue startup if the archive fails.
- Show the file count, byte count and source time range for each runtime.
- Support human and JSON output for both operations.

A manual backup alone leaves new installations at risk. Parsed events cannot reproduce every source byte.
This change excludes recovery, archive ingestion and uploads. The daemon reads and sends the same data as before.

## Blueprint

Run the first check in `sync.run_daemon` after the process lock and before ingestion.
Local setup and normal connect both start this daemon. The lock excludes duplicate starts.
For `--defer-sync` or `--no-daemon`, call the same check in `cli._cmd_connect` because these options skip daemon startup.
Use the main sync loop and a monotonic clock for later checks.
Keep `_build_first_run` free of writes because it only reports progress.

In `history_archive.py`, scan Claude Code projects, Codex sessions and OpenClaw agent session directories for JSONL files.
Reject links outside the source tree. Copy to private temporary files and replace each destination atomically.
Use `history-archive/<runtime>/` beside the local store.
Keep source and archive paths, size, SHA-256, source modification time and first and last observation times in `manifest.json`.
Use a nonblocking file lock so concurrent commands cannot overwrite manifest updates.
Use size and hash to skip unchanged copies. Retain entries after runtime cleanup.
Expose `archive_history` and `archive_status` through `clawmetry archive-history` with optional `--status` and `--json`.
Verify these contracts in `tests/test_history_archive.py`.

## Risks and rollback

The archive retains sensitive transcripts locally beyond runtime cleanup. It consumes disk space without a size limit.
Large collections can delay startup. Files can disappear between checks.
Remove the hooks to stop collection. Keep existing copies until the owner decides to remove them.
