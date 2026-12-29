# Node encryption sync v1

## Requirement

Operators can wait a full heartbeat for a privacy change. An unrelated reply
can also undo their choice. New users need a choice before the first upload.

1. Apply an explicit boolean from an authenticated upload reply for this node.
   Ignore missing or malformed values. Keep encryption on if a write fails.
2. Refresh all eligible heartbeat caches after either change, even for unchanged
   data. Keep collection cursors and key setup intact. Do not rewrite archives.
3. Ask once on fresh interactive connections. Environment settings take priority
   over flags. Default to encryption for unattended setup and ambiguous input.
   Preserve the existing preference on reconnect. Warn when storage is plain.

Waiting for a heartbeat can leave uploads in the old mode. Asking on every
connect can overwrite a choice from Settings. Disabling encryption exposes
synced content without a key. Re-enable it in Settings for subsequent uploads.
A client rollback restores heartbeat-only updates and cannot recall plain data.

## Blueprint

In clawmetry/sync.py, share the atomic node mirror across heartbeat, event,
snapshot, cache, log and stream replies. Invalidate Brain and Memory fingerprints
and pending acknowledgments and clear Q1 timers. Rebuild other cache entries
from current data. In clawmetry/cli.py and clawmetry/connect_e2e.py, resolve
the preference before authentication. Include e2e_enabled in /auth only for
a fresh connection. Persist an explicit opt-out after successful authentication.

Tests in tests/test_e2e_cloud_setting.py cover replies (1), refresh gates (2),
and connection choices, authentication payloads and mirror writes (3).
