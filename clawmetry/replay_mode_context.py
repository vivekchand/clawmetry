"""Bounded temporal mode context from the replay page's own read transaction."""

FIELDS = ("permission", "sandbox", "collaboration")
MARKER = "_clawmetry_content_withheld"


def mode_chip(value):
    """Return only small, already privacy-scanned mode chip fields."""
    unknown = {MARKER: ["mode_context_unavailable"]}
    if not isinstance(value, dict) or MARKER in value:
        return unknown, False
    result = {}
    for key in FIELDS:
        item = value.get(key)
        if item is None:
            continue
        if not isinstance(item, str) or not item or len(item) > 64:
            return unknown, False
        result[key] = item
    return (result, True) if result else (unknown, False)


def read_mode_before(cursor, session_id, first, decode):
    """A later unavailable mode must mask any earlier known mode."""
    cursor.execute("""
        SELECT CASE WHEN coalesce(octet_length(mode),0)<=1048576 THEN mode ELSE NULL END
        FROM replay_events WHERE session_id=? AND kind='mode.changed'
          AND (ts < ? OR (ts = ? AND span_id < ?))
        ORDER BY ts DESC,span_id DESC LIMIT 1
    """, [session_id, first["ts"], first["ts"], first["span_id"]])
    raw = cursor.fetchone()
    if raw is None:
        return None, True
    return mode_chip(decode(raw[0]))
