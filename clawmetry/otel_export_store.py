"""clawmetry/otel_export_store.py — OtelExportStoreMixin for LocalStore.

The read the periodic OTLP exporter pages through. It orders by INGEST
(``created_at`` then ``id``), not by the event's own time: paging on the
event timestamp with a newest-first limit dropped everything behind the
newest page and could never see an event that arrived late with an older
time (P-021).

``created_at`` is stamped under the store's write lock, at the insert
(``LocalStore._insert_event_rows_locked`` and the few direct inserts), so it
follows commit order. Rows younger than ``settle_ms`` are withheld so a
millisecond bucket is closed before a reader moves past it. A system clock
that steps backwards further than the settle window can still place a row
behind a reader.

Requires the consuming class to supply ``self._fetch`` (LocalStore does).
"""
from __future__ import annotations

import time
from typing import Any

_PAGE_COLS = (
    "id, agent_type, node_id, agent_id, session_id, workspace_id, "
    "event_type, ts, data, cost_usd, token_count, model, created_at"
)
_MAX_PAGE = 2000


class OtelExportStoreMixin:
    def query_events_ingest_page(
        self,
        *,
        after_created_at: int = 0,
        after_id: str = "",
        limit: int = 500,
        settle_ms: int = 2000,
    ) -> list[dict[str, Any]]:
        """Events strictly after ``(after_created_at, after_id)``, oldest first.

        Pass the last row's ``created_at`` and ``id`` back to continue. The
        pair is unique and the order total, so repeated calls visit every
        row once with no gap, whatever their event timestamps are.
        """
        from clawmetry.local_store import _EVENT_COLS, _row_to_event

        try:
            after_ms = max(int(after_created_at or 0), 0)
            page = max(1, min(int(limit), _MAX_PAGE))
            settle = max(int(settle_ms), 0)
        except (TypeError, ValueError):
            return []
        horizon = int(time.time() * 1000) - settle
        sql = f"""
            SELECT {_PAGE_COLS}
            FROM events
            WHERE (created_at > ? OR (created_at = ? AND id > ?))
              AND created_at <= ?
            ORDER BY created_at ASC, id ASC
            LIMIT ?
        """  # nosec B608 - the only interpolation is the literal column list above
        rows = self._fetch(sql, [after_ms, after_ms, str(after_id or ""), horizon, page])
        out = []
        for row in rows:
            event = _row_to_event(row[:-1], _EVENT_COLS)
            event["created_at"] = row[-1]
            out.append(event)
        return out
